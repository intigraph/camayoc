#!/usr/bin/env python3
"""Land grouped Desire Path desires in Quipu as one snapshot per host.

Desire Path (dp) records failed and refused agent tool calls in a per-host
SQLite store, ``~/.dp/desires.db``. This connector reads that store READ-ONLY,
groups its rows by (category, tool, subject, rejection reason) and emits one
``aegis:DesireGroup`` per group, valid against ``shapes/desire-path.shapes.ttl``.
The dp store remains the only feedback store; Quipu holds a replaceable
projection, so ``desire_proposals`` can rank gaps across hosts.

    # Turtle on stdout, for review or `quipu knot --shapes`
    scripts/dp-desires-to-quipu.py --db ~/.dp/desires.db

    # A POST /knot body that replaces this host's previous snapshot
    scripts/dp-desires-to-quipu.py --knot-json > body.json

    # Or post it directly
    scripts/dp-desires-to-quipu.py --post http://quipu:3030 --token-file ~/.quipu/token

Categories come from dp's own ``category`` column. A producer that has not
set one can still mark a row with a metadata key: ``rejection_reason`` makes it
a rejected-call, ``requested_scope`` an access-request and ``missing_command``
a missing-command. Uncategorized rows are skipped unless
``--include-uncategorized`` is given; they are then grouped by tool alone.

Nothing from a row's tool input, error body or session ID is emitted, because
those carry arbitrary command output. Subjects are structural keys only.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import socket
import sqlite3
import sys
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

SHAPES = Path(__file__).resolve().parent.parent / "shapes" / "desire-path.shapes.ttl"
# Follow the pack's vocabulary when a deployment rebases its namespace.
ONTOLOGY = re.search(r"(?m)^@prefix aegis:\s+<([^>]+)>", SHAPES.read_text()).group(1)

KNOWN = {
    "env-need", "turn-pattern", "argument-desire", "correction",
    "missing-command", "rejected-call", "access-request",
}
UNCATEGORIZED = "uncategorized"
SUBJECT_MAX = 256
REASON_MAX = 512

# dp's own env-need extraction (internal/analyze/categorize.go), kept in step.
ENV_NEED_RES = [
    re.compile(r"(?:bash|sh|/bin/\w+):\s+(\S+):\s+(?:command )?not found"),
    re.compile(r"command not found:\s+(\S+)"),
    re.compile(r"(\S+):\s+not found in PATH"),
]
# Only the command name is kept; a secret could sit in any later word.
SAFE_TOKEN = re.compile(r"^[A-Za-z0-9_.+:/@-]{1,128}$")


@dataclass
class Group:
    category: str
    tool: str
    subject: str
    reason: str
    count: int = 0
    sessions: set[str] = field(default_factory=set)
    reported_sessions: int = 0
    first: str = ""
    last: str = ""

    @property
    def session_count(self) -> int:
        """Distinct session IDs, or dp's own count for rows that carry none."""
        return max(len(self.sessions), self.reported_sessions)

    def add(self, session: str, ts: str, reported_sessions: int = 0) -> None:
        self.count += 1
        if session:
            self.sessions.add(session)
        self.reported_sessions = max(self.reported_sessions, reported_sessions)
        if not self.first or ts < self.first:
            self.first = ts
        if not self.last or ts > self.last:
            self.last = ts


def bounded(text: str, limit: int) -> str:
    """Collapse whitespace and cut to at most ``limit`` characters."""
    return " ".join(text.split())[:limit]


def metadata(raw: str | None) -> dict:
    if not raw:
        return {}
    try:
        value = json.loads(raw)
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def command_name(tool_input: str | None) -> str:
    """The first non-assignment token of a Bash command, if it looks safe."""
    try:
        command = json.loads(tool_input or "{}").get("command", "")
    except (ValueError, AttributeError):
        return ""
    for token in str(command).split():
        if "=" in token and not token.startswith("-"):
            continue
        return token if SAFE_TOKEN.match(token) else ""
    return ""


def env_need_subject(error: str, tool_input: str | None) -> str:
    for pattern in ENV_NEED_RES:
        match = pattern.search(error or "")
        if match and SAFE_TOKEN.match(match.group(1)):
            return match.group(1)
    return command_name(tool_input)


def categorize(category: str | None, meta: dict) -> str:
    if category in KNOWN:
        return category
    if category:
        return ""  # a dp category this connector does not model yet
    if meta.get("rejection_reason"):
        return "rejected-call"
    if meta.get("requested_scope"):
        return "access-request"
    if meta.get("missing_command"):
        return "missing-command"
    return UNCATEGORIZED


def subject_of(category: str, tool: str, error: str, tool_input: str | None, meta: dict) -> str:
    """The structural grouping key for a row; never raw input or output."""
    if category == UNCATEGORIZED:
        return tool
    if category == "env-need":
        return env_need_subject(error, tool_input) or tool
    if category == "argument-desire":
        # The rule names the desired argument form; the pipeline shape around it varies.
        rules = [d.get("rule") for d in meta.get("argument_desires") or [] if isinstance(d, dict)]
        rules = sorted({r for r in rules if isinstance(r, str) and r})
        if rules:
            return ",".join(rules)
    for key in ("missing_command", "requested_scope", "pattern", "command_shape"):
        value = meta.get(key)
        if isinstance(value, str) and value.strip():
            return value
    return command_name(tool_input) or tool


def reason_of(category: str, meta: dict) -> str:
    if category != "rejected-call":
        return ""
    code = meta.get("rejection_reason")
    if isinstance(code, str) and len(code) <= REASON_MAX and re.fullmatch(r"[A-Za-z0-9_-]+", code):
        return code
    return "unspecified"


def instant(raw: str) -> tuple[datetime, Decimal]:
    """Keep subsecond precision beyond datetime's microseconds for inclusive cutoffs."""
    text = raw.strip().replace("Z", "+00:00")
    fraction = re.search(r"\.\d+", text)
    if fraction:
        text = text[:fraction.start()] + text[fraction.end():]
    moment = datetime.fromisoformat(text)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc), Decimal(fraction.group() if fraction else "0")


def timestamp(raw: str) -> str:
    """Normalise dp's RFC 3339 timestamps to second-precision UTC."""
    return instant(raw)[0].strftime("%Y-%m-%dT%H:%M:%SZ")


def read_groups(db: Path, include_uncategorized: bool, since: str | None) -> list[Group]:
    uri = f"file:{db}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=60)
    try:
        conn.execute("PRAGMA query_only = ON")
        sql = ("SELECT tool_name, tool_input, error, category, session_id, timestamp, metadata "
               "FROM desires")
        cutoff = instant(since) if since is not None else None
        groups: dict[tuple, Group] = {}
        for tool, tool_input, error, category, session, ts, meta_raw in conn.execute(sql):
            meta = metadata(meta_raw)
            cat = categorize(category, meta)
            if not cat or (cat == UNCATEGORIZED and not include_uncategorized):
                continue
            seen = instant(ts)
            if cutoff is not None and seen < cutoff:
                continue
            tool = bounded(tool or "", SUBJECT_MAX) or "unknown"
            subject = bounded(subject_of(cat, tool, error or "", tool_input, meta), SUBJECT_MAX)
            reason = reason_of(cat, meta)
            key = (cat, tool, subject or tool, reason)
            group = groups.setdefault(key, Group(*key))
            reported = meta.get("sessions")
            reported = reported if isinstance(reported, int) and reported > 0 else 0
            group.add(session or "", seen[0].strftime("%Y-%m-%dT%H:%M:%SZ"), reported)
    finally:
        conn.close()
    return sorted(groups.values(), key=lambda g: (g.category, g.tool, g.subject, g.reason))


def literal(text: str) -> str:
    return json.dumps(text, ensure_ascii=False)


def group_iri(host: str, group: Group) -> str:
    key = "\x1f".join((host, group.category, group.tool, group.subject, group.reason))
    return f"<{ONTOLOGY}desire-group-{hashlib.sha256(key.encode()).hexdigest()[:24]}>"


def to_turtle(host: str, groups: list[Group]) -> str:
    lines = [
        f"@prefix aegis: <{ONTOLOGY}> .",
        "@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .",
        "@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .",
        "",
    ]
    for g in groups:
        props = [
            ("a", "aegis:DesireGroup"),
            ("rdfs:label", literal(bounded(f"{g.category}: {g.tool} {g.subject}", 512))),
            ("aegis:desireCategory", literal(g.category)),
            ("aegis:desireTool", literal(g.tool)),
            ("aegis:desireSubject", literal(g.subject)),
        ]
        if g.reason:
            props.append(("aegis:rejectionReason", literal(g.reason)))
        props += [
            ("aegis:desireHost", literal(host)),
            ("aegis:occurrenceCount", f'"{g.count}"^^xsd:integer'),
            ("aegis:sessionCount", f'"{g.session_count}"^^xsd:integer'),
            ("aegis:firstSeen", f'"{g.first}"^^xsd:dateTime'),
            ("aegis:lastSeen", f'"{g.last}"^^xsd:dateTime'),
        ]
        body = " ;\n    ".join(f"{p} {o}" for p, o in props)
        lines.append(f"{group_iri(host, g)}\n    {body} .\n")
    return "\n".join(lines)


def knot_body(host: str, turtle: str, with_shapes: bool) -> dict:
    """A POST /knot request that replaces this host's previous snapshot."""
    body = {
        "turtle": turtle,
        "replace_snapshot": True,
        "snapshot": f"desire-path:{host}",
        "source": "desire-path",
    }
    if with_shapes:
        body["shapes"] = SHAPES.read_text()
    return body


def post(server: str, body: dict, token_file: Path | None) -> dict:
    headers = {"Content-Type": "application/json"}
    if token_file:
        headers["Authorization"] = f"Bearer {token_file.read_text().strip()}"
    request = urllib.request.Request(
        server.rstrip("/") + "/knot", data=json.dumps(body).encode(), headers=headers, method="POST"
    )
    with urllib.request.urlopen(request, timeout=120) as response:
        return json.loads(response.read() or b"{}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--db", type=Path, default=Path.home() / ".dp" / "desires.db")
    parser.add_argument("--host", default=socket.gethostname(),
                        help="host label for this store (default: this hostname)")
    parser.add_argument("--include-uncategorized", action="store_true")
    out = parser.add_mutually_exclusive_group()
    out.add_argument("--since", help="preview only desires at or after this RFC 3339 timestamp")
    out.add_argument("--knot-json", action="store_true", help="print a POST /knot body")
    out.add_argument("--post", metavar="SERVER", help="POST the snapshot to SERVER/knot")
    parser.add_argument("--token-file", type=Path, help="bearer token file for --post")
    parser.add_argument("--no-inline-shapes", action="store_true",
                        help="omit inline shapes (the server already loads desire-path)")
    args = parser.parse_args(argv)

    if not args.db.is_file():
        print(f"dp-desires-to-quipu: no dp store at {args.db}", file=sys.stderr)
        return 2
    host = bounded(args.host, 255)
    groups = read_groups(args.db, args.include_uncategorized, args.since)
    turtle = to_turtle(host, groups)
    if args.knot_json or args.post:
        body = knot_body(host, turtle, not args.no_inline_shapes)
        if args.post:
            print(json.dumps(post(args.post, body, args.token_file)))
        else:
            print(json.dumps(body))
    else:
        sys.stdout.write(turtle)
    print(f"dp-desires-to-quipu: {len(groups)} groups from {args.db}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
