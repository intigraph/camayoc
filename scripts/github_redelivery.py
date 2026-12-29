#!/usr/bin/env python3
"""Find GitHub webhook deliveries the receiver lost and ask GitHub to send them again.

Runbook: docs/runbooks/github-redelivery.md.

    github_redelivery.py lookup --spool DB            on the receiver host, GUIDs on stdin
    github_redelivery.py run [--mode report|plan|send] ... --lookup-command ARGV...
                                                      where a GitHub credential exists

`run` does one pass and exits; the default mode is `off`, which does nothing.
A delivery is a gap only when no attempt was answered 2xx, its newest attempt
has settled, the event is not one the receiver ignores, and its GUID is not in
the receiver's spool. A 409 is not a gap but a `replay`: the receiver had the same
body before. Whatever cannot be read is UNKNOWN, and nothing is sent.
Sending starts with one probe; the rest follows only when the probe is in the
spool, or the same receiver was seen to accept something after it.

`send` asks only for the event kinds named in --events, at most --max-sends of
them, and with --only-guids only for the GUIDs in that file. `plan` takes the same
options, chooses in the same way and prints the choice. It cannot send, and it
leaves the state and the metrics file as they are.

Only delivery metadata is read. The single-delivery endpoint, which returns the
body, is never called. `gh` holds the credential; nothing here reads it, and the
error output of `gh` and of the lookup command is discarded, not repeated.

Exit codes: 0 complete (or mode off), 1 internal error, 2 usage, 3 refused
(lock taken, state or input file not usable), 4 unknown (the spool or a gate
could not be read, or no repository could), 5 partial (a repository failed, the
pass was stopped, a gate is closed, or the probe did not arrive).
"""

from __future__ import annotations

import argparse
from contextlib import closing
from datetime import datetime, timezone
import fcntl
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import time
from typing import NamedTuple
import urllib.parse
import urllib.request

LOOKUP_SCHEMA = "camayoc-github-redelivery-lookup/1"
STATE_SCHEMA = "camayoc-github-redelivery-state/1"
REPORT_SCHEMA = "camayoc-github-redelivery-report/1"
MAX_GUIDS = 5000
MAX_REPLY = 16 << 20  # bytes accepted from one HTTP reply

COMPLETE, INTERNAL, REFUSED, UNKNOWN, PARTIAL = 0, 1, 3, 4, 5  # 2 is argparse's usage error

# `waiting` (newest attempt too young) and `unknown` (spool not read) are open
# deliveries without a verdict yet. They are kept so that no pass forgets them.
CLOSED = ("stored", "delivered", "ignored")
RESULTS = CLOSED + ("gap", "sent", "replay", "gave_up", "expired", "waiting", "unknown")
OPEN_GAPS = ("gap", "sent")  # sent, but not proven to have arrived
CHOOSING = ("plan", "send")  # the modes that choose what to send; only one of them sends
EVERY_KIND = "all"
REPLAY = 409  # the receiver had this GUID, or the same body under another GUID

REQUESTS = "camayoc_github_ingress_requests_total"
TROUBLE = REQUESTS + '{verdict=~"deadline|busy|spool_full|spool_error|spool_uncertain"}'
ACCEPTED = REQUESTS + '{verdict="accepted"}'
LAST_ACCEPTED = "camayoc_github_ingress_last_accepted_timestamp_seconds"
MAX_CLOCK_AHEAD = 60  # seconds the receiver's clock may be ahead of ours
PROBE_POLL, PROBE_CALL = 5, 10  # seconds between two looks for the probe, and for one question

_GUID = re.compile(r"[0-9A-Fa-f]{8}-(?:[0-9A-Fa-f]{4}-){3}[0-9A-Fa-f]{12}")
_REPO = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,99}/(?!\.\.?$)[A-Za-z0-9_.-]{1,100}")  # no path steps
_EVENT = re.compile(r"[a-z_]{1,64}")
_CURSOR = re.compile(r"[?&]cursor=([A-Za-z0-9%._~=+-]+)(?:[&#]|$)")
_LINK = re.compile(r"<([^<>]*)>([^<]*)")
_STAMP = re.compile(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.\d+)?(Z|[+-]\d\d:\d\d)")
_ATTEMPTS = re.compile(r"repos/[^/?]+/[^/?]+/hooks/\d+/deliveries/\d+/attempts")


class Refused(Exception):
    """This pass must not start. Nothing was changed."""


class Stop(Exception):
    """GitHub refused, or the quota floor was reached. No further call in this pass."""


class RepositoryError(Exception):
    """One repository could not be read. The others go on."""


class Unreadable(Exception):
    """An answer that a decision depends on is missing or not understood."""


# ---- lookup: the receiver host's half ---------------------------------------

def read_guids(stream) -> list[str]:
    raw = stream.read(MAX_GUIDS * 40 + 1)
    try:
        guids = raw.decode("ascii").splitlines()
    except UnicodeDecodeError:
        raise ValueError("input is not a list of GUIDs") from None
    if len(guids) > MAX_GUIDS or len(raw) > MAX_GUIDS * 40:
        raise ValueError(f"more than {MAX_GUIDS} GUIDs")
    if any(not _GUID.fullmatch(guid) for guid in guids) or len(set(guids)) != len(guids):
        raise ValueError("invalid or repeated GUID")
    return guids


def lookup(spool: Path, guids: list[str]) -> dict:
    """Which GUIDs the spool holds. One read-only snapshot; no body is selected."""
    stored = {}
    uri = spool.resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=2, isolation_level=None)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        # The receiver keeps a receipt here after the delivery row itself is purged.
        receipts = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                              "AND name='recruitment_events'").fetchone()
        for guid in guids:
            row = db.execute("SELECT state FROM deliveries WHERE id=?", (guid,)).fetchone()
            if row is None and receipts and db.execute(
                    "SELECT 1 FROM recruitment_events WHERE delivery=?", (guid,)).fetchone():
                row = ("purged",)
            if row is not None:
                stored[guid] = row[0]
        pending = db.execute(
            "SELECT COUNT(*) FROM deliveries WHERE state IN ('pending','hydrate')").fetchone()[0]
    return {"schema": LOOKUP_SCHEMA, "asked": len(guids), "stored": stored, "pending": pending}


# ---- transports -------------------------------------------------------------

def execute(argv: list[str], data: bytes, timeout: float) -> tuple[int, bytes]:
    """Run one command without a shell. Its error output is dropped: it may name hosts."""
    try:
        proc = subprocess.run(argv, input=data, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return -1, b""
    return proc.returncode, proc.stdout


def fetch(url: str, timeout: float) -> bytes:
    with urllib.request.urlopen(url, timeout=timeout) as reply:  # noqa: S310 - http(s) checked by the parser
        return reply.read(MAX_REPLY + 1)


class GitHub:
    """Read access through `gh api`. This class cannot send: only GET passes."""

    methods = frozenset({"GET"})

    def __init__(self, run, floor: int, timeout: float):
        self.run, self.floor, self.timeout = run, floor, timeout
        self.blocked: str | None = None

    def guard(self) -> None:
        if self.blocked:
            raise Stop(self.blocked)

    def request(self, method: str, path: str) -> tuple[int, dict, bytes]:
        from github_ingress import parse_http
        if method not in self.methods:
            raise PermissionError(f"{method} is not allowed in this mode")
        self.guard()
        _, out = self.run(["gh", "api", "-i", "-X", method, path], b"", self.timeout)
        try:
            status, headers, body = parse_http(out)
        except (ValueError, IndexError):
            status, headers, body = 0, {}, b""
        if status in (403, 429):
            self.blocked = f"http_{status}"
            raise Stop(self.blocked)
        # The quota belongs to the resource the reply names (webhook_deliveries
        # for these calls when measured). The floor holds for whichever it is.
        remaining = headers.get("x-ratelimit-remaining", "")
        if remaining.isascii() and remaining.isdigit() and headers.get("x-ratelimit-resource"):
            if int(remaining) < self.floor:
                self.blocked = "quota_floor"
        elif 200 <= status < 300:
            self.blocked = "quota_unknown"
        return status, headers, body

    def get(self, path: str, what: str) -> tuple[list, dict]:
        status, headers, body = self.request("GET", path)
        if status != 200:
            raise RepositoryError(f"{what}_http_{status}")
        try:
            page = json.loads(body)
        except ValueError:
            page = None
        if not isinstance(page, list) or not all(isinstance(item, dict) for item in page):
            raise RepositoryError(f"{what}_malformed")
        return page, headers


class SendingGitHub(GitHub):
    """Built only for --mode send. The one POST it adds is a redelivery request."""

    methods = frozenset({"GET", "POST"})

    def request(self, method: str, path: str) -> tuple[int, dict, bytes]:
        if method != "GET" and not _ATTEMPTS.fullmatch(path):
            raise PermissionError("only a redelivery request may be sent")
        return super().request(method, path)

    def redeliver(self, entry: dict) -> int:
        return self.request("POST", f"repos/{entry['repo']}/hooks/{entry['hook']}/deliveries/"
                                    f"{entry['delivery']}/attempts")[0]


# ---- reading one repository -------------------------------------------------

def instant(value: object) -> float:
    match = _STAMP.fullmatch(value) if isinstance(value, str) else None
    if not match:
        raise RepositoryError("deliveries_malformed")
    try:
        return datetime.fromisoformat(match[1] + match[2].replace("Z", "+00:00")).timestamp()
    except ValueError:
        raise RepositoryError("deliveries_malformed") from None


def iso(stamp: float) -> str:
    return datetime.fromtimestamp(stamp, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def is_count(value: object) -> bool:
    return type(value) is int and value >= 0


def next_link(headers: dict) -> str | None:
    for url, params in _LINK.findall(headers.get("link", "")):
        if re.search(r'rel="?next"?', params):
            return url
    return None


def find_hook(github: GitHub, repo: str, url: str) -> int:
    hooks, headers = github.get(f"repos/{repo}/hooks?per_page=100", "hooks")
    if next_link(headers):
        raise RepositoryError("hooks_too_many")
    found = [hook.get("id") for hook in hooks
             if isinstance(hook.get("config"), dict) and hook["config"].get("url") == url]
    if len(found) != 1:
        raise RepositoryError("hook_ambiguous" if found else "hook_not_found")
    if not is_count(found[0]):
        raise RepositoryError("hooks_malformed")
    return found[0]


def attempt(item: dict) -> dict:
    """The metadata of one delivery attempt, checked. Nothing else is kept."""
    status = item.get("status_code")
    status = 0 if status is None else status
    guid, event, action = item.get("guid"), item.get("event"), item.get("action")
    if (not isinstance(guid, str) or not _GUID.fullmatch(guid) or not is_count(item.get("id"))
            or not is_count(status) or type(item.get("redelivery")) is not bool
            or not isinstance(event, str) or not _EVENT.fullmatch(event)):
        raise RepositoryError("deliveries_malformed")
    if action is not None and not (isinstance(action, str) and _EVENT.fullmatch(action)):
        action = "other"  # free text chosen by a sender (repository_dispatch)
    # delivered_at is when the attempt ENDED, up to the delivery timeout after its start.
    return {"guid": guid, "id": item["id"], "at": instant(item.get("delivered_at")), "status": status,
            "redelivery": item["redelivery"], "event": event, "action": action}


def read_attempts(github: GitHub, repo: str, hook: int, since: float) -> list[dict]:
    """Every attempt back to `since`, newest first, or an exception: never a part."""
    attempts, cursor, seen = [], None, set()
    while True:
        # The cursor is opaque and comes only from the Link header. A delivery id
        # in its place silently returns a fraction of the deliveries.
        page, headers = github.get(f"repos/{repo}/hooks/{hook}/deliveries?per_page=100"
                                   + (f"&cursor={cursor}" if cursor else ""), "deliveries")
        attempts += [attempt(item) for item in page]
        link = next_link(headers)
        if link is None or (page and attempts[-1]["at"] < since):
            return attempts
        match = _CURSOR.search(link)
        if not match or match[1] in seen:
            raise RepositoryError("deliveries_cursor")
        cursor = match[1]
        seen.add(cursor)


def merge(guids: dict, repo: str, hook: int, attempts: list[dict], since: float) -> int:
    """Fold attempts into the tracked GUIDs. Return the failed attempts since `since`."""
    groups: dict[str, list[dict]] = {}
    for item in attempts:
        groups.setdefault(item["guid"], []).append(item)
    for guid, group in groups.items():
        delivered = any(200 <= item["status"] < 300 for item in group)
        newest = max(group, key=lambda item: (item["at"], item["id"]))
        original = next((item for item in group if not item["redelivery"]), None)
        entry = guids.get(guid)
        if entry is None:
            if newest["at"] < since or all(200 <= item["status"] < 300 for item in group):
                continue
            entry = guids[guid] = {
                "repo": repo, "hook": hook, "delivery": None, "event": newest["event"],
                "action": newest["action"], "status": newest["status"],
                "first_at": min(item["at"] for item in group), "newest_at": newest["at"],
                "result": "waiting", "tries": 0, "tried_at": None}
        if entry["result"] in CLOSED:
            continue
        if original and entry["delivery"] is None:
            entry.update(delivery=original["id"], first_at=original["at"])
        if newest["at"] >= entry["newest_at"] and entry["status"] != REPLAY:
            entry.update(newest_at=newest["at"], status=newest["status"])
        if any(item["status"] == REPLAY for item in group):
            entry["status"] = REPLAY  # whatever a later attempt says, the body did arrive
        if delivered:
            entry["result"] = "delivered"
    return sum(item["at"] >= since and not 200 <= item["status"] < 300 for item in attempts)


# ---- durable files ----------------------------------------------------------

def atomic_write(path: Path, data: str, mode: int) -> None:
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.unlink(missing_ok=True)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode)
    with os.fdopen(fd, "w", encoding="utf-8") as out:
        os.fchmod(out.fileno(), mode)
        out.write(data)
        out.flush()
        os.fsync(out.fileno())
    os.replace(tmp, path)
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def is_time(value: object) -> bool:
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


def valid_entry(guid: str, entry: object) -> bool:
    keys = {"repo", "hook", "delivery", "event", "action", "status", "first_at", "newest_at",
            "result", "tries", "tried_at"}
    return (_GUID.fullmatch(guid) is not None and isinstance(entry, dict) and set(entry) == keys
            and isinstance(entry["repo"], str) and _REPO.fullmatch(entry["repo"]) is not None
            and is_count(entry["hook"]) and (entry["delivery"] is None or is_count(entry["delivery"]))
            and isinstance(entry["event"], str)
            and (entry["action"] is None or isinstance(entry["action"], str))
            and is_count(entry["status"]) and is_time(entry["first_at"]) and is_time(entry["newest_at"])
            and entry["result"] in RESULTS and is_count(entry["tries"])
            and (is_time(entry["tried_at"]) if entry["tries"] else entry["tried_at"] is None))


class State:
    """What earlier passes learned. The caller holds the lock."""

    def __init__(self, directory: Path, used_before: bool):
        self.path = directory / "state.json"
        self.frozen = False  # True: what this pass learns is not kept
        try:
            raw = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            if used_before:
                raise Refused("state file is missing although this directory was used before") from None
            self.data = {"schema": STATE_SCHEMA, "last_success": 0, "hooks": {}, "guids": {}}
            self.save()
            return
        except (OSError, UnicodeDecodeError):
            raise Refused("state file cannot be read") from None
        try:
            self.data = json.loads(raw)
        except ValueError:
            raise Refused("state file is corrupt") from None
        data = self.data
        if not isinstance(data, dict) or data.get("schema") != STATE_SCHEMA:
            raise Refused("state file has an unknown version")
        # send_not_before is there only while a silence is waited out.
        if (set(data) - {"send_not_before"} != {"schema", "last_success", "hooks", "guids"}
                or not is_time(data["last_success"]) or not is_time(data.get("send_not_before", 0))
                or not isinstance(data["hooks"], dict) or not isinstance(data["guids"], dict)
                or not all(key.isdigit() and is_time(high) for key, high in data["hooks"].items())
                or not all(valid_entry(guid, entry) for guid, entry in data["guids"].items())):
            raise Refused("state file is corrupt")

    @property
    def guids(self) -> dict:
        return self.data["guids"]

    def save(self) -> None:
        if not self.frozen:
            atomic_write(self.path, json.dumps(self.data, sort_keys=True) + "\n", 0o600)


def take_lock(directory: Path) -> tuple[int, bool]:
    """Exclusive for the life of the process. Also says if the directory was used before."""
    try:
        directory.mkdir(mode=0o700, exist_ok=True)
        path = directory / "lock"
        used_before = path.exists()
        fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    except OSError as exc:
        raise Refused(f"state directory is not usable ({type(exc).__name__})") from None
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        raise Refused("another pass holds the lock") from None
    return fd, used_before


def read_repositories(path: Path) -> list[str]:
    try:
        lines = [line.partition("#")[0].strip() for line in path.read_text(encoding="utf-8").splitlines()]
    except (OSError, UnicodeDecodeError):
        raise Refused("repository file cannot be read") from None
    repos = [line for line in lines if line]
    if (not repos or any(not _REPO.fullmatch(repo) for repo in repos)
            or len({repo.lower() for repo in repos}) != len(repos)):
        raise Refused("repository file is empty, or has an invalid or repeated line")
    return repos


# ---- questions to the receiver side -----------------------------------------

def ask_spool(run, command: list[str], guids: list[str], batch: int, timeout: float) -> tuple[dict, int]:
    """(stored GUIDs, pending rows), or Unreadable. A short answer is no answer."""
    stored, pending = {}, 0
    for start in range(0, len(guids), batch):
        part = guids[start:start + batch]
        code, out = run(command, "".join(f"{guid}\n" for guid in part).encode(), timeout)
        try:
            answer = json.loads(out) if code == 0 else None
        except ValueError:
            answer = None
        if (not isinstance(answer, dict) or answer.get("schema") != LOOKUP_SCHEMA
                or not is_count(answer.get("asked")) or answer["asked"] != len(part)
                or not is_count(answer.get("pending")) or not isinstance(answer.get("stored"), dict)
                or not set(answer["stored"]) <= set(part)
                or not all(isinstance(value, str) for value in answer["stored"].values())):
            raise Unreadable("lookup")
        stored.update(answer["stored"])
        pending = answer["pending"]
    return stored, pending


def prometheus_rows(get, base: str, query: str, timeout: float) -> list[tuple[dict, float]]:
    try:
        raw = get(base.rstrip("/") + "/api/v1/query?" + urllib.parse.urlencode({"query": query}), timeout)
        answer = json.loads(raw)
        if answer["status"] != "success" or answer.get("warnings") or answer["data"]["resultType"] != "vector":
            raise ValueError
        rows = [(dict(row["metric"]), float(row["value"][1])) for row in answer["data"]["result"]]
    except Exception:  # noqa: BLE001 - any failure to read a gate has one meaning
        raise Unreadable("prometheus") from None
    if any(not math.isfinite(value) or value < 0 for _, value in rows):
        raise Unreadable("prometheus")
    return rows


def prometheus(get, base: str, query: str, timeout: float) -> list[float]:
    return [value for _, value in prometheus_rows(get, base, query, timeout)]


class Receiver(NamedTuple):
    """What one receiver published in one scrape."""

    identity: frozenset  # every label except the metric name and the verdict
    count: float | None  # accepted deliveries since its start; None: no such series
    at: float  # when it last accepted a delivery, or its start if none since


def identity(labels: dict) -> frozenset:
    return frozenset((name, value) for name, value in labels.items() if name not in ("__name__", "verdict"))


def read_receiver(get, args, now: float, timeout: float) -> Receiver:
    """The one receiver, or Unreadable. One query, so that both numbers are from one scrape."""
    rows = prometheus_rows(get, args.prometheus, f"{LAST_ACCEPTED} or {ACCEPTED}", timeout)
    times, counts = {}, {}
    for labels, value in rows:
        found = {LAST_ACCEPTED: times, REQUESTS: counts}.get(labels.get("__name__"))
        if found is None or identity(labels) in found:
            raise Unreadable("last_accepted")
        found[identity(labels)] = value
    if not times or len({labels.get("instance") for labels, _ in rows}) != 1:
        raise Unreadable("last_accepted")
    newest = max(times, key=times.get)
    if times[newest] > now + MAX_CLOCK_AHEAD:
        raise Unreadable("last_accepted")
    return Receiver(newest, counts.get(newest), times[newest])


def counter_state(before: Receiver, after: Receiver | None) -> str:
    """How the accepted counter moved between two looks. Only `newer` speaks for an arrival."""
    if after is None or after.count is None or before.count is None:
        return "missing"
    if after.identity != before.identity:
        return "other_receiver"
    if after.count < before.count:  # a start sets the time to now and the counter to zero
        return "reset" if after.at > before.at else "older"
    if (after.count, after.at) == (before.count, before.at):
        return "same"
    if after.count > before.count and after.at > before.at:
        return "newer"
    return "unclear"  # for example a restart that has counted up to the old number


def hold_sending(state: State, args, now: float) -> None:
    """Nothing reaches the receiver: later passes wait too, also one started by hand."""
    state.data["send_not_before"] = now + args.silence_wait_minutes * 60


def closed_gate(get, args, state: State, pending: int, now: float, counts: dict) -> str | None:
    """The gate that forbids sending, or None. Raises Unreadable."""
    if "send_not_before" in state.data:
        return "wait_after_silence"
    if pending >= args.max_pending:
        return "gate_pending"
    window = f"{args.verdict_window_minutes}m"
    # No series for a verdict means zero only when the metric itself is there.
    if not any(prometheus(get, args.prometheus, f"count({REQUESTS})", args.timeout)):
        raise Unreadable("receiver_metric")
    # A receiver that nothing reaches counts no trouble. Its silence is the sign.
    receiver = read_receiver(get, args, now, args.timeout)
    age = max(0, now - receiver.at)
    counts["seconds_since_accepted"] = int(age)
    silence = f"{args.max_silence_minutes}m"
    # After a restart that time is the start time, so ask for an accepted one too,
    # from this receiver: what another one accepted says nothing about it.
    accepted = [value for query in (f"increase({ACCEPTED}[{silence}])", f"{ACCEPTED} unless {ACCEPTED} offset {silence}")
                for labels, value in prometheus_rows(get, args.prometheus, query, args.timeout)
                if identity(labels) == receiver.identity]
    if age > args.max_silence_minutes * 60 or not any(accepted):
        hold_sending(state, args, now)
        return "gate_silent"
    # increase() sees nothing in a series that began inside the window, which is
    # how the first cut after a receiver restart looks. The second query does.
    for query in (f"increase({TROUBLE}[{window}])", f"{TROUBLE} unless {TROUBLE} offset {window}"):
        if any(prometheus(get, args.prometheus, query, args.timeout)):
            return "gate_receiver"
    return None


# ---- one pass ---------------------------------------------------------------

def settled(entry: dict, now: float, args) -> bool:
    """A cut delivery can still be stored a moment later; so can one just sent."""
    return now - max(entry["newest_at"], entry["tried_at"] or 0) >= args.min_age_minutes * 60


def classify(guids: dict, now: float, args, run) -> int | None:
    """Give every open GUID its result. Return the receiver's pending rows, if asked."""
    from github_ingress import receive_ignored
    ask = []
    for guid, entry in guids.items():
        if entry["result"] in CLOSED or not settled(entry, now, args):
            continue
        # The receiver's own rule, given the action alone. When it needs more of
        # the payload than that, it does not answer "ignored" and we do not guess.
        if entry["event"] == "ping" or receive_ignored(entry["event"], {"action": entry["action"]}, args.mapping):
            entry["result"] = "ignored"
        else:
            ask.append(guid)
    if not ask:
        return None
    ask.sort(key=lambda guid: (guids[guid]["first_at"], guid))
    try:
        stored, pending = ask_spool(run, args.lookup_command, ask, args.lookup_batch, args.timeout)
    except Unreadable:
        for guid in ask:
            if guids[guid]["result"] == "waiting":
                guids[guid]["result"] = "unknown"
        raise
    for guid in ask:
        entry = guids[guid]
        if guid in stored:
            entry["result"] = "stored"
        elif entry["status"] == REPLAY:
            entry["result"] = "replay"
        elif entry["tries"] >= args.max_tries:
            entry["result"] = "gave_up"
        elif now - entry["first_at"] > args.max_age_hours * 3600:
            entry["result"] = "expired"
        else:
            entry["result"] = "sent" if entry["tries"] else "gap"
    return pending


def named(entry: dict, events: frozenset) -> bool:
    return EVERY_KIND in events or entry["event"] in events


def not_due(entry: dict, read: set, now: float, args) -> str | None:
    """Why this delivery must not be sent in this pass, or None if it may be."""
    if entry["result"] not in OPEN_GAPS:
        return entry["result"]
    if not named(entry, args.events):
        return "other_kind"
    if entry["delivery"] is None:
        return "no_original"
    # Only a failure without an answer from the receiver: no status, or 5xx.
    if entry["status"] != 0 and entry["status"] < 500:
        return "answered"
    # Only hooks read in this pass: a 2xx in an unread one would be missed.
    if (entry["repo"], entry["hook"]) not in read:
        return "repository_not_read"
    return None if settled(entry, now, args) else "waiting"


def send_order(item: tuple[str, dict]) -> tuple:
    """A closed pull request first: consumers wait for it. Then oldest first."""
    guid, entry = item
    return (entry["event"], entry["action"]) != ("pull_request", "closed"), entry["first_at"], guid


def choose(guids: dict, read: set, now: float, args) -> list[str]:
    """What to ask for in this pass, in order: the probe, then the rest. At most --max-sends."""
    due = [guid for guid, entry in sorted(guids.items(), key=send_order)
           if (args.only_guids is None or guid in args.only_guids) and not_due(entry, read, now, args) is None]
    if not due:
        return []
    # Fewest tries first, among all that are due and not only the first ones: a
    # delivery that was the probe in one silence is not the probe again in the
    # next one while there is another.
    probe = min(due, key=lambda guid: guids[guid]["tries"])
    return [probe, *[guid for guid in due if guid != probe][:args.max_sends - 1]]


def left_out(guids: dict, chosen: list[str], read: set, now: float, args) -> dict:
    """Each GUID of --only-guids that is not chosen, with its state."""
    return {guid: (not_due(guids[guid], read, now, args) or guids[guid]["result"]) if guid in guids else "not_found"
            for guid in args.only_guids if guid not in chosen}


def ready_to_send(github: GitHub, get, args, clock) -> Receiver:
    """The last look before the first request, or Unreadable or Stop."""
    before = read_receiver(get, args, clock(), args.timeout)
    if before.count is None:
        raise Unreadable("accepted")
    github.guard()  # before the intent: a stop must not use up a try
    return before


def request_again(github: SendingGitHub, state: State, guid: str, clock, counts: dict) -> None:
    entry = state.guids[guid]
    entry.update(result="sent", tries=entry["tries"] + 1, tried_at=clock())
    state.save()  # durable first: after a crash the try still counts
    counts["posted"] += 1
    # The answer proves nothing. A later pass looks for a 2xx or a spool row.
    status = github.redeliver(entry)
    counts["accepted"] += 200 <= status < 300


def probe_arrived(run, get, args, guid: str, before: Receiver, clock, sleep) -> bool:
    """Wait until the probe is in the spool, or its receiver accepted anything after it.

    The counter must be seen to rise twice, no clock is compared. The first rise
    may be a delivery from before the probe that was scraped late. The number it
    led to was scraped after the probe, so a second rise is an arrival after it.
    """
    deadline = clock() + args.probe_wait
    seen, looked, rises, usable = before, False, 0, True

    def limit() -> float:
        return min(args.timeout, PROBE_CALL, max(0.1, deadline - clock()))

    for _ in range(args.probe_wait // PROBE_POLL):  # ends also if the clock is set back
        if deadline - clock() <= PROBE_POLL:
            break
        sleep(PROBE_POLL)
        if usable:
            try:
                sample = read_receiver(get, args, clock(), limit())
            except Unreadable:
                sample = None
            state = counter_state(seen, sample)
            if state == "newer":
                seen = sample
                rises += looked  # the first look may show a scrape from before the probe
                if rises == 2:
                    return True
            elif state not in ("same", "missing"):
                usable = False  # from here on only the spool can answer
            looked = looked or state != "missing"
        try:
            if ask_spool(run, args.lookup_command, [guid], 1, limit())[0]:
                return True
        except Unreadable:
            pass
    return False


def send(github: SendingGitHub, state: State, chosen: list[str], before: Receiver, args, run, get, clock, sleep,
         counts: dict) -> str | None:
    """Send the probe, then the rest if it arrived. Return the reason to stop, or None."""
    probe, *rest = chosen
    hold_sending(state, args, clock())  # saved with the intent: a crash while waiting holds too
    try:
        request_again(github, state, probe, clock, counts)
    except Stop:  # GitHub refused; that says nothing about the receiver
        del state.data["send_not_before"]
        raise
    if not probe_arrived(run, get, args, probe, before, clock, sleep):
        return "probe_not_arrived"
    del state.data["send_not_before"]
    for guid in rest:
        github.guard()
        sleep(args.send_spacing)
        request_again(github, state, guid, clock, counts)
    return None


def one_pass(args, state: State, repos: list[str], run, get, clock, sleep) -> tuple[dict, dict, float]:
    now = clock()
    guids, hooks = state.guids, state.data["hooks"]
    kind = SendingGitHub if args.mode == "send" else GitHub
    github = kind(run, args.quota_floor, args.timeout)
    counts = {"posted": 0, "accepted": 0, "seconds_since_accepted": None}
    errors, read, failed, stopped, unknown, reasons = {}, set(), 0, None, False, []
    newest_attempt = None
    if state.data.get("send_not_before", 0) <= now:
        state.data.pop("send_not_before", None)

    for repo in repos:
        try:
            hook = find_hook(github, repo, args.url)
            high = hooks.get(str(hook))
            since = (now - args.first_run_hours * 3600 if high is None
                     else high - args.overlap_hours * 3600)
            attempts = read_attempts(github, repo, hook, since)
        except RepositoryError as exc:
            errors[repo] = str(exc)
            continue
        except Stop as exc:
            stopped = str(exc)
            break
        # All pages are here. Only now may the high-water time move.
        failed += merge(guids, repo, hook, attempts, since)
        if attempts:
            newest = max(item["at"] for item in attempts)
            hooks[str(hook)] = max(high or 0, newest)
            newest_attempt = max(newest_attempt or 0, newest)
        read.add((repo, hook))
    if not read:
        unknown = True
        reasons.append("no_repository_read")

    for guid in [guid for guid, entry in guids.items() if now - entry["first_at"] > args.keep_days * 86400]:
        del guids[guid]
    pending = None
    try:
        pending = classify(guids, now, args, run)
    except Unreadable as exc:
        unknown = True
        reasons.append(f"{exc}_unknown")
    state.save()

    choice = {}
    if args.mode in CHOOSING:
        # Without the spool's answer, or after a stop, there is nothing to choose from.
        chosen = choose(guids, read, now, args) if pending is not None and stopped is None else []
        if args.mode == "plan":
            choice["would_send"] = list(chosen)
        if args.only_guids is not None:
            choice["not_chosen"] = left_out(guids, chosen, read, now, args)
        if chosen:
            try:
                reason = closed_gate(get, args, state, pending, clock(), counts)
                if not reason:
                    before = ready_to_send(github, get, args, clock)
                    if args.mode == "send":
                        reason = send(github, state, chosen, before, args, run, get, clock, sleep, counts)
                if reason:
                    reasons.append(reason)
            except Unreadable as exc:
                unknown = True
                reasons.append(f"{exc}_unknown")
            except Stop as exc:
                stopped = str(exc)

    if stopped:
        reasons.append(f"stopped_{stopped}")
    if errors:
        reasons.append("repository_error")
    results = {name: 0 for name in RESULTS}
    for entry in guids.values():
        results[entry["result"]] += 1
    oldest = min((entry["first_at"] for entry in guids.values() if entry["result"] in OPEN_GAPS), default=now)
    return {"outcome": "unknown" if unknown else "partial" if reasons else "complete", "reasons": reasons,
            "mode": args.mode, "repositories": len(repos), "repositories_read": len(read),
            "repository_errors": len(errors), "failed_attempts": failed, "results": results,
            "open_gaps": sum(results[name] for name in OPEN_GAPS),
            "open_gaps_other_kind": None if args.events is None else sum(
                entry["result"] in OPEN_GAPS and not named(entry, args.events) for entry in guids.values()),
            "oldest_gap_seconds": int(max(0, now - oldest)), "newest_attempt": newest_attempt,
            **counts, **choice}, errors, now


def report(summary: dict, errors: dict, guids: dict, now: float) -> str:
    listed = [{"guid": guid, "repo": entry["repo"], "hook_id": entry["hook"], "delivery_id": entry["delivery"],
               "event": entry["event"], "action": entry["action"], "status": entry["status"],
               "delivered_at": iso(entry["first_at"]), "result": entry["result"]}
              for guid, entry in sorted(guids.items(), key=lambda item: (item[1]["first_at"], item[0]))
              if entry["result"] in ("gap", "sent", "replay", "gave_up", "expired", "unknown")]
    return json.dumps({"schema": REPORT_SCHEMA, "at": iso(now), "mode": summary["mode"],
                       "outcome": summary["outcome"], "reasons": summary["reasons"],
                       "seconds_since_accepted": summary["seconds_since_accepted"],
                       "repository_errors": errors, "gaps": listed}, indent=1, sort_keys=True) + "\n"


def gap_metrics(prefix: str, guids: dict, mapping: dict, now: float) -> list[str]:
    """Count each open GUID once, using its first attempt even after a retry."""
    ages = {"push": [], "pull_request": [], "issue_comment": []}
    for entry in guids.values():
        if entry["result"] in OPEN_GAPS:
            event = entry["event"]
            label = event if event in mapping["events"] else "other"
            ages.setdefault(label, []).append(now - entry["first_at"])

    recent = {event: [age for age in values if 0 <= age < 3 * 3600] for event, values in ages.items()}
    ordered = sorted(age for values in recent.values() for age in values)
    start = busiest = 0
    for end, age in enumerate(ordered):
        while age - ordered[start] >= 3600:
            start += 1
        busiest = max(busiest, end - start + 1)

    lines = []
    for name, help_text, groups, measure in (
            ("open_gaps_by_event", "Open gaps by event.", ages, len),
            ("recent_gaps", "Open gaps first attempted in the last three hours.", recent, len),
            ("oldest_open_gap_age_by_event_seconds", "Age of the oldest open gap by event, or zero.",
             ages, lambda values: int(max(0, max(values, default=0))))):
        lines += [f"# HELP {prefix}{name} {help_text}", f"# TYPE {prefix}{name} gauge"]
        lines += [f'{prefix}{name}{{event="{event}"}} {measure(groups[event])}' for event in sorted(groups)]
    name = prefix + "recent_gaps_busiest_hour"
    lines += [f"# HELP {name} Most recent gaps in any sliding hour across all events.",
              f"# TYPE {name} gauge", f"{name} {busiest}"]
    return lines


def metrics(summary: dict, last_success: float, guids: dict, mapping: dict, now: float) -> str:
    prefix, results = "camayoc_github_redelivery_", summary["results"]
    lines = []
    for name, text, value in (
            ("failed_attempts", "Failed delivery attempts in the lists read by the last pass.",
             summary["failed_attempts"]),
            ("open_gaps", "Lost deliveries not yet proven to have arrived.", summary["open_gaps"]),
            ("oldest_open_gap_age_seconds", "Age of the oldest open gap, 0 if there is none.",
             summary["oldest_gap_seconds"]),
            ("sent", "Redelivery requests made by the last pass.", summary["posted"]),
            ("replay", "Tracked deliveries refused as a replay, never sent.", results["replay"]),
            ("gave_up", "Tracked deliveries still missing after the last allowed try.", results["gave_up"]),
            ("expired", "Tracked deliveries too old for GitHub to send again.", results["expired"]),
            ("repository_errors", "Repositories the last pass could not read.", summary["repository_errors"]),
            ("newest_attempt_timestamp_seconds", "Newest delivery attempt GitHub listed to the last pass, any status.",
             summary["newest_attempt"]),
            ("seconds_since_accepted", "Age of the receiver's last accepted delivery when the last pass read it.",
             summary["seconds_since_accepted"]),
            ("last_success_timestamp_seconds", "Last complete pass, 0 if there was none.", last_success)):
        if value is None:  # not read: no number is better than a wrong one
            continue
        lines += [f"# HELP {prefix}{name} {text}", f"# TYPE {prefix}{name} gauge", f"{prefix}{name} {int(value)}"]
    lines += [f"# HELP {prefix}mode 1 for the mode of the last pass.", f"# TYPE {prefix}mode gauge"]
    lines += [f'{prefix}mode{{mode="{mode}"}} {int(mode == summary["mode"])}' for mode in ("report", "send")]
    if summary["outcome"] == "complete":
        lines += gap_metrics(prefix, guids, mapping, now)
    if summary["reasons"]:
        lines += [f"# HELP {prefix}reason Why the last pass was not complete.", f"# TYPE {prefix}reason gauge"]
        lines += [f'{prefix}reason{{reason="{reason}"}} 1' for reason in summary["reasons"]]
    return "\n".join(lines) + "\n"


# ---- command line -----------------------------------------------------------

def whole(low: int):
    def parse(text: str) -> int:
        value = int(text)
        if value < low:
            raise argparse.ArgumentTypeError(f"must be {low} or more")
        return value
    return parse


def base_url(text: str) -> str:
    parts = urllib.parse.urlsplit(text)
    if parts.scheme not in ("http", "https") or not parts.hostname or "@" in parts.netloc or parts.query:
        raise argparse.ArgumentTypeError("must be an http(s) base URL without credentials or query")
    return text


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="Find lost GitHub webhook deliveries and have them sent again.",
                                 allow_abbrev=False)
    sub = ap.add_subparsers(dest="command", required=True)
    look = sub.add_parser("lookup", allow_abbrev=False, help="say which GUIDs from stdin the spool holds")
    look.add_argument("--spool", type=Path, required=True)
    run = sub.add_parser("run", allow_abbrev=False, help="one pass over the hook deliveries")
    run.add_argument("--mode", choices=("off", "report", "plan", "send"), default="off")
    run.add_argument("--url", help="exact config.url of the hook")
    run.add_argument("--repos", type=Path, help="file with one owner/name per line; # starts a comment")
    run.add_argument("--state", type=Path, help="directory for the lock and the state file")
    run.add_argument("--prometheus", type=base_url, help="base URL; needed to plan and send")
    run.add_argument("--max-pending", type=whole(1), metavar="N",
                     help="send only below this many pending rows; needed to plan and send")
    run.add_argument("--events", metavar="NAMES",
                     help="send only these event kinds, for example push,pull_request, or the word "
                          f"{EVERY_KIND}; needed to plan and send")
    run.add_argument("--max-sends", type=whole(1), metavar="N",
                     help="redelivery requests in this pass, the probe included; needed to plan and send")
    run.add_argument("--only-guids", type=Path, metavar="FILE",
                     help="send only deliveries in this file, one GUID per line, at most --max-sends of them")
    run.add_argument("--metrics-file", type=Path)
    run.add_argument("--report-file", type=Path)
    for flag, low, default, text in (
            ("--overlap-hours", 1, 2, "read again this far behind the high-water time"),
            ("--first-run-hours", 1, 72, "how far back the first read of a hook goes"),
            ("--min-age-minutes", 1, 15, "leave out newer attempts"),
            ("--max-age-hours", 1, 72, "GitHub cannot send older deliveries again"),
            ("--send-spacing", 0, 12, "seconds between redelivery requests"),
            ("--max-tries", 1, 2, "redelivery requests per GUID over all passes"),
            ("--quota-floor", 0, 100, "stop below this remaining GitHub quota"),
            ("--verdict-window-minutes", 1, 5, "how long the receiver must have been healthy"),
            ("--max-silence-minutes", 1, 10, "send only if the receiver accepted a delivery this recently"),
            ("--probe-wait", 10, 60, "seconds to wait for the first request of a pass to arrive"),
            ("--silence-wait-minutes", 1, 20, "send nothing for this long after a silence"),
            ("--keep-days", 1, 7, "forget deliveries older than this"),
            ("--timeout", 1, 60, "seconds for one command or HTTP request")):
        run.add_argument(flag, type=whole(low), default=default, metavar="N", help=f"{text} (default {default})")
    run.add_argument("--lookup-batch", type=whole(1), default=MAX_GUIDS, metavar="N",
                     help=f"GUIDs per lookup call (default and most: {MAX_GUIDS})")
    run.add_argument("--lookup-command", nargs=argparse.REMAINDER, metavar="ARG",
                     help="command that runs `lookup` on the receiver host, no shell; must be the last option")
    return ap


def event_kinds(text: str, mapping: dict) -> frozenset:
    """The kinds named in --events. A hook has only mapped events, so any other name is a mistake."""
    names = text.split(",")
    if names != [EVERY_KIND] and not set(names) <= set(mapping["events"]):
        raise ValueError(f"--events must be {EVERY_KIND}, or event names from mappings/github.json with commas "
                         "and no spaces between them")
    return frozenset(names)


def listed_guids(path: Path, most: int | None) -> list[str]:
    try:
        with path.open("rb") as stream:
            guids = read_guids(stream)
    except OSError:
        raise ValueError("--only-guids: the file cannot be read") from None
    except ValueError as exc:
        raise ValueError(f"--only-guids: {exc}") from None
    if not guids:
        raise ValueError("--only-guids: the file is empty")
    if most is not None and len(guids) > most:
        raise ValueError("--only-guids: the file has more GUIDs than --max-sends")
    return guids


def check_run_arguments(ap: argparse.ArgumentParser, args) -> None:
    needed = ["url", "repos", "state", "lookup_command"]
    if args.mode in CHOOSING:
        needed += ["prometheus", "max_pending", "events", "max_sends"]
    missing = ["--" + name.replace("_", "-") for name in needed if not getattr(args, name)]
    if missing:
        ap.error(f"--mode {args.mode} needs {', '.join(missing)}")
    if args.lookup_batch > MAX_GUIDS:
        ap.error(f"--lookup-batch must be {MAX_GUIDS} or less")
    if args.keep_days * 24 <= args.max_age_hours:
        ap.error("--keep-days must be longer than --max-age-hours: a forgotten try could be repeated")
    from github_ingress import MAPPING_FILE, load_mapping
    try:
        args.mapping, _ = load_mapping(MAPPING_FILE)
    except OSError:
        ap.error(f"cannot read mapping file {MAPPING_FILE}")
    try:
        if args.events is not None:
            args.events = event_kinds(args.events, args.mapping)
        if args.only_guids is not None:
            args.only_guids = listed_guids(args.only_guids, args.max_sends)
    except ValueError as exc:
        ap.error(str(exc))


def say(message: str) -> None:
    sys.stderr.write(f"github-redelivery {message}\n")


def run_command(args, run, get, clock, sleep) -> int:
    try:
        repos = read_repositories(args.repos)
        lock, used_before = take_lock(args.state)
    except Refused as exc:
        say(f"refused: {exc}")
        print(json.dumps({"mode": args.mode, "outcome": "refused"}))
        return REFUSED
    try:
        try:
            state = State(args.state, used_before)
        except Refused as exc:
            say(f"refused: {exc}")
            print(json.dumps({"mode": args.mode, "outcome": "refused"}))
            return REFUSED
        # A plan must not change what a later pass does: no try, no wait, no high-water time.
        state.frozen = args.mode == "plan"
        summary, errors, now = one_pass(args, state, repos, run, get, clock, sleep)
        for repo, error in errors.items():
            say(f"repository={repo} error={error}")
        if args.report_file:
            atomic_write(args.report_file, report(summary, errors, state.guids, now), 0o600)
        if summary["outcome"] == "complete":
            state.data["last_success"] = clock()
        state.save()
        if args.metrics_file and not state.frozen:  # the metrics speak of real passes
            text = metrics(summary, state.data["last_success"], state.guids, args.mapping, now)
            atomic_write(args.metrics_file, text, 0o644)
        print(json.dumps(summary, sort_keys=True))
        return {"complete": COMPLETE, "partial": PARTIAL, "unknown": UNKNOWN}[summary["outcome"]]
    finally:
        os.close(lock)


def main(argv: list[str] | None = None, *, run=execute, get=fetch, clock=time.time, sleep=time.sleep) -> int:
    ap = parser()
    args = ap.parse_args(argv)
    try:
        if args.command == "lookup":
            try:
                answer = lookup(args.spool, read_guids(sys.stdin.buffer))
            except ValueError as exc:
                say(f"lookup refused: {exc}")
                return REFUSED
            except (sqlite3.Error, OSError) as exc:
                say(f"lookup failed: spool unreadable ({type(exc).__name__})")
                return UNKNOWN
            print(json.dumps(answer, sort_keys=True))
            return COMPLETE
        if args.mode == "off":
            print(json.dumps({"mode": "off", "outcome": "off"}))
            return COMPLETE
        check_run_arguments(ap, args)
        return run_command(args, run, get, clock, sleep)
    except Exception as exc:  # noqa: BLE001 - a traceback could repeat arguments or replies
        say(f"internal error: {type(exc).__name__}")
        return INTERNAL


if __name__ == "__main__":
    raise SystemExit(main())
