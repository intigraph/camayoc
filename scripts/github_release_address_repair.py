#!/usr/bin/env python3
"""Replace the temporary draft address stored on a published release.

An earlier version stored the address of a draft release
(.../releases/tag/untagged-<hash>). The shape allows one address, so every later
delivery of that release is refused. Three separate steps:

  plan   read the store, one release per query, and list old and new address
  check  read again and say whether each listed release is still as planned
  apply  the same check, then replace; needs --confirm and the plan's SHA-256

``apply`` changes one triple per release and only if the stored address and tag
are exactly those of the plan. It stops at the first unexpected answer. A repeat
skips what is done. ``reverse`` writes the plan that puts the old values back.

``apply`` ends by itself when the hour is used up or a quiet minute begins, and
says so; run it again later. Every write is noted beside the plan before it is
sent, so the count per hour also holds after a restart. Two dry runs are equal
if they print the same ``result_sha256``.

The hourly limit counts per plan file, not per store. Use exactly one plan file
and never copy or move it: another file starts a count of its own. The plan that
``reverse`` writes is such a file, so its writes are counted extra.

The input of ``plan`` has one JSON object per line: node_id, tag and url, as
GitHub reports them for the published release.

Run it only when no drain writes draft addresses any more; else they come back.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path
from urllib.parse import unquote

import github_ingress as gi
import planes

CLIENT = gi.CLIENT
SOURCE = "github:release-address-repair"
_URL = re.compile(r"(https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/releases/tag/)([^\s\"<>\\?#]+)")
_NODE = re.compile(r"[A-Za-z0-9_-]{1,200}=*")
_COUNT = ("The hourly limit counts per plan file, not per store. Use exactly one plan file and never copy or "
          "move it: another file starts a count of its own. A reverse plan is counted extra.")


class Stop(Exception):
    """Unexpected input or answer; nothing after it was tried."""


def subject(node_id: str) -> str:
    return f"<{gi._base_ns()}{gi.node_name(node_id)}>"


def wanted(row: dict) -> tuple[str, str, str]:
    """(node id, tag, address) of one input line, or Stop."""
    try:
        node, tag, url = row["node_id"], row["tag"], row["url"]
        match = _URL.fullmatch(url)
        good = _NODE.fullmatch(node) and tag and match and unquote(match[2]) == tag and not is_draft(url)
    except (KeyError, TypeError):
        good = False
    if not good:
        raise Stop(f"input line is not a published release: {json.dumps(row)[:200]}")
    return node, tag, url


def is_draft(url: str) -> bool:
    match = _URL.fullmatch(url)
    return bool(match and re.fullmatch(r"untagged-[0-9a-f]+", match[2]))


def stored(node_id: str) -> tuple[list[str], list[str]]:
    """(addresses, tags) of one release, read by its exact subject."""
    ns, who = gi._base_ns(), subject(node_id)
    query = (f"SELECT ?tag ?url WHERE {{ GRAPH <{gi.graph_iri()}> {{ {who} a <{ns}GitHubRelease> ; "
             f"<{ns}githubTagName> ?tag . OPTIONAL {{ {who} <{ns}githubUrl> ?url . }} }} }}")
    answer = planes._post("/query", {"query": query}, client=CLIENT)
    if not isinstance(answer.get("rows"), list) or answer.get("truncated"):
        raise Stop(f"{node_id}: incomplete answer")
    return (sorted({row["url"] for row in answer["rows"] if row.get("url")}),
            sorted({row["tag"] for row in answer["rows"]}))


def judge(node: str, tag: str, new: str) -> dict:
    """What the plan says about one release. Only state "replace" is ever written."""
    urls, tags = stored(node)
    out = {"node_id": node, "tag": tag, "old": urls[0] if len(urls) == 1 else None, "new": new}
    if not tags:
        state = "not-stored"
    elif tags != [tag]:
        state = "tag-differs"
    elif not urls:
        state = "no-address"  # nothing blocks the next delivery
    elif len(urls) > 1:
        state = "several-addresses"
    elif urls == [new]:
        state = "right"
    elif not is_draft(urls[0]):
        state = "not-a-draft-address"
    elif urls[0].rsplit("/releases/", 1)[0].lower() != new.rsplit("/releases/", 1)[0].lower():
        state = "repository-differs"
    else:
        state = "replace"
    return out | {"state": state}


def update_for(row: dict) -> str:
    """Exactly one triple out, one in, and only while old address and tag still hold."""
    ns, who, graph = gi._base_ns(), subject(row["node_id"]), f"GRAPH <{gi.graph_iri()}>"
    old, new, tag = (json.dumps(row[k], ensure_ascii=False) for k in ("old", "new", "tag"))
    return (f"DELETE {{ {graph} {{ {who} <{ns}githubUrl> {old} . }} }} "
            f"INSERT {{ {graph} {{ {who} <{ns}githubUrl> {new} . }} }} "
            f"WHERE {{ {graph} {{ {who} a <{ns}GitHubRelease> ; <{ns}githubUrl> {old} ; "
            f"<{ns}githubTagName> {tag} . }} }}")


def digest(rows: list) -> str:
    return hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest()


def load(path: Path) -> list[dict]:
    doc = json.loads(path.read_text())
    if doc.get("sha256") != digest(doc["releases"]) or doc.get("graph") != gi.graph_iri():
        raise Stop("the plan was changed or belongs to another graph")
    return doc["releases"]


def write(path: Path, rows: list[dict]) -> str:
    doc = {"graph": gi.graph_iri(), "sha256": digest(rows), "releases": rows}
    with path.open("x") as handle:  # never over an existing plan
        json.dump(doc, handle, indent=1, sort_keys=True)
    return doc["sha256"]


def now(row: dict) -> str:
    """planned, done or changed, from a fresh read."""
    urls, tags = stored(row["node_id"])
    if tags != [row["tag"]]:
        return "changed"
    return "planned" if urls == [row["old"]] else "done" if urls == [row["new"]] else "changed"


class Limits:
    """At most ``per_hour`` writes in any 60 minutes, none in the quiet minutes."""

    def __init__(self, log: Path, per_hour: int, quiet: tuple[int, int]):
        self.log, self.per_hour, self.quiet = log, per_hour, quiet

    def refusal(self) -> str | None:
        at, (first, last) = time.time(), self.quiet
        # A minute earlier than asked: a write that starts now must also end before.
        minutes = {int(at // 60) % 60, int(at // 60 + 1) % 60}
        inside = range(first, last + 1) if first <= last else [*range(first, 60), *range(last + 1)]
        if minutes & set(inside):
            return "quiet minutes"
        lines = self.log.read_text().splitlines() if self.log.exists() else []
        if sum(json.loads(line)["at"] > at - 3600 for line in lines) >= self.per_hour:
            return "hour used up"
        return None

    def note(self, node_id: str) -> None:
        with self.log.open("a") as handle:
            handle.write(json.dumps({"at": time.time(), "node_id": node_id}) + "\n")
            handle.flush()
            os.fsync(handle.fileno())


def minute_range(text: str) -> tuple[int, int]:
    match = re.fullmatch(r"([0-5]?[0-9])-([0-5]?[0-9])", text)
    if not match:
        raise argparse.ArgumentTypeError("expected minutes of the hour, for example 10-20")
    return int(match[1]), int(match[2])


def positive(text: str) -> int:
    if not re.fullmatch(r"[1-9][0-9]*", text):
        raise argparse.ArgumentTypeError("expected a number above 0")
    return int(text)


def run(rows: list[dict], *, confirm: bool, limit: int | None, pause: float, actor: str,
        limits: Limits | None = None, seen: list | None = None) -> dict:
    out: dict = {}
    for row in [r for r in rows if r["state"] == "replace"]:
        state = now(row)
        if seen is not None:
            seen.append([row["node_id"], state])
        if state == "changed":
            if confirm:
                raise Stop(f"{row['node_id']}: no longer as planned; {out}")
        elif state == "planned" and confirm:
            if limit is not None and out.get("replaced", 0) >= limit:
                break
            if limits is None:
                raise Stop("no limits given")
            if reason := limits.refusal():
                out["paused"] = reason
                break
            limits.note(row["node_id"])
            result = planes._post("/update", {"actor": actor, "source": SOURCE, "update": update_for(row)},
                                  client=CLIENT, form=True)
            if (result.get("conforms") is False or (result.get("asserted"), result.get("retracted")) != (1, 1)
                    or now(row) != "done"):
                raise Stop(f"{row['node_id']}: replacement not confirmed; {out}")
            state = "replaced"
        out[state] = out.get(state, 0) + 1
        time.sleep(pause)
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0], epilog=_COUNT)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("plan", "reverse", "check", "apply"):
        p = sub.add_parser(name, epilog=_COUNT)
        p.add_argument("input", type=Path)
        if name in ("plan", "reverse"):
            p.add_argument("--out", type=Path, required=True)
        if name != "reverse":
            p.add_argument("--pause", type=float, default=1.0, help="seconds between releases")
        if name == "apply":
            p.add_argument("--expect-sha256", required=True, help="the approved plan")
            p.add_argument("--confirm", action="store_true", help="without it nothing is written")
            p.add_argument("--max-per-hour", type=positive, required=True,
                           help="writes in any 60 minutes, counted for this plan file only")
            p.add_argument("--quiet-minutes", type=minute_range, required=True, metavar="FIRST-LAST",
                           help="minutes of every hour without a write, both included")
            p.add_argument("--limit", type=positive, help="replace at most this many, then end")
            p.add_argument("--actor", required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "plan":
            lines = [json.loads(line) for line in args.input.read_text().splitlines() if line.strip()]
            asked = [wanted(row) for row in lines]
            if len({node for node, _, _ in asked}) != len(asked):
                raise Stop("a release is listed twice")
            rows = []
            for item in asked:
                rows.append(judge(*item))
                time.sleep(args.pause)
            states: dict[str, int] = {}
            for row in rows:
                states[row["state"]] = states.get(row["state"], 0) + 1
                print(f"{row['state']}\t{row['node_id']}\t{row['old']}\t{row['new']}")
            print(json.dumps({"states": states, "sha256": write(args.out, rows)}))
        elif args.command == "reverse":
            rows = [dict(r, old=r["new"], new=r["old"]) for r in load(args.input) if r["state"] == "replace"]
            print(json.dumps({"releases": len(rows), "sha256": write(args.out, rows)}))
        else:
            rows = load(args.input)
            confirm = args.command == "apply" and args.confirm
            if args.command == "apply" and args.expect_sha256 != digest(rows):
                raise Stop("this is not the approved plan")
            limits = (Limits(args.input.with_name(args.input.name + ".writes"), args.max_per_hour,
                             args.quiet_minutes) if confirm else None)
            seen: list = []
            out = run(rows, confirm=confirm, limit=getattr(args, "limit", None), pause=args.pause,
                      actor=getattr(args, "actor", ""), limits=limits, seen=seen)
            print(json.dumps({"written": confirm, "states": out, "plan_sha256": digest(rows),
                              "result_sha256": digest(seen)}))
            return 1 if out.get("changed") else 0
    except (Stop, planes.PlaneError, ValueError, OSError) as exc:
        print(f"STOPPED: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
