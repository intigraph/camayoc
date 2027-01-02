#!/usr/bin/env python3
"""GitHub activity -> governed Quipu episodes: one ingress (aegis-c01c.3).

Design: docs/design/github-ingress.md. Shapes: shapes/github.shapes.ttl.
Admission data: mappings/github.json (its sha256 rides in every source).

    github_ingress.py map EVENT FILE --actor A          one payload -> /episode body
    github_ingress.py replay DIR --actor A [--post]     recorded deliveries, end to end
    github_ingress.py serve --secret-file F --spool DB --repo O/N ... --actor A [--no-drain]
    github_ingress.py poll  --spool DB --repo O/N ... --actor A [--once]
    github_ingress.py drain --spool DB --actor A [--post] [--loop SECONDS]
    github_ingress.py status --spool DB

Every transport puts deliveries into ONE SQLite spool and one drain maps them,
so the webhook receiver and the budgeted poller cannot disagree about meaning:

- receiver: HMAC-SHA256 (X-Hub-Signature-256) over the exact body, checked in
  constant time BEFORE any JSON parse; an empty or missing secret refuses
  everything. Spool first, then 202; a known X-GitHub-Delivery answers 409.
  Internet-facing hardening (aegis-xxoa.5): only POST on the one path (405 for
  other methods there, a bare 404 elsewhere), error answers carry no body, a
  body cap, a header-count cap, a bounded number of concurrent requests, an
  optional event allowlist, and a token bucket on REJECTED
  requests that answers 429 before reading the body once it is spent. Every
  request logs one line: verdict, status, event and delivery id (each only if
  well-formed), never a body or a header value. `--no-drain` holds no Quipu
  credential: a separate `drain --post --loop` process writes.
- poller: only through `gh` (it holds the credential; the aegis-izs shim meters
  it), ETag conditional reads, an hourly budget and a rate-limit reserve. A
  403/429 ends the cycle and persists a backoff; a failed object fetch stays
  retryable in the spool (state `hydrate`), never quarantined unless 404/410.
- spool: REDACTED before it touches disk (no commits, pusher, emails or text;
  a body becomes its @-mentions), mode 0600 (0660 with --spool-group-shared,
  for a receiver and a drain that run as different users), kept
  --retain-days (default 2).
- drain: payload -> episode in the ONE `github` operational graph. The activity key (payload fields only) is
  recorded in the spool, so the same change from both transports is written
  once. Activity identities survive retries, including a lost batch response.
  Due deliveries share one episode up to --batch-limit; conflicting node
  representations split writes. Permanent batch refusals are bisected until
  each delivery can be settled independently. An event the mapping cannot
  place is QUARANTINED with its reason.
  Full repository metadata is asserted when its content differs from the
  digest last written (spool table repo_assertions). Otherwise the repository
  node is omitted; inGitHubRepository edges still resolve to its existing IRI.
  Only refusal of an edge-only reference forces a full node on retry.
  Transport failures leave the digest check in effect.

Only identifiers, times, verdict words and @-mentions leave the payload:
never comment, review or PR bodies, commit messages or logs.
"""

from __future__ import annotations

import argparse
import collections
from contextlib import contextmanager
import errno
import hashlib
import hmac
import ipaddress
import json
import os
import re
import socket
import sqlite3
import stat
import subprocess
import sys
import threading
import time
import urllib.error
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import NamedTuple

from ingest_cdevents import Quarantined, event_month
from github_ingress_spool_metrics import publish_spool_metrics

ROOT = Path(__file__).resolve().parents[1]
MAPPING_FILE = ROOT / "mappings" / "github.json"
GRAPH_NAME = "github"
RETAIN_DAYS = 14  # minimum settled evidence window (aegis-ov41 / aegis-i76h)
BODY_REPLAY_TTL = 2 * 86400  # independent bounded in-memory replay cache
RUN_SCAN_LIMIT = 100  # maximum mappings or supersessions per SQLite transaction
RUN_SCAN_SECONDS = 10.0
INDEX_YIELD_SECONDS = 1.0  # index work before the spool's writer lock is left free for a moment
INDEX_GAP_SECONDS = 0.12  # that moment; SQLite retries a busy lock at least every 0.1 second
INDEX_PAUSE_SECONDS = 5.0  # pause of `drain --loop` while the run index is incomplete; no write can happen then
CHECK_SCAN_LIMIT = 1000  # stored check runs read per transaction, once per spool or changed rules
CHECK_HISTORY_DAYS = 90  # GitHub reruns for 30 days; the rest is run time, delivery and drain lag
MAX_PENDING = 10000  # above this the receiver answers 503 instead of filling the disk
MAX_PENDING_CEILING = 100000  # bound for serve --max-pending (~4 GB of spool)
GROUP = "github"
CLIENT = "camayoc-github-ingress"
MAX_BODY = 5 * 1024 * 1024
MAX_HEADERS = 64  # GitHub sends about 20; the stdlib's own ceiling is 100
MAX_CONCURRENT = 32  # requests in flight; more get 503 and count as busy
LISTEN_QUEUE = 128  # connections the kernel holds until the receiver takes them
BUSY_SECONDS = 1.0  # a refused client may send its headers, then read its answer, this long each
REQUEST_DEADLINE = 10.0  # seconds for one whole request: headers, body and answer
REJECT_BURST = 30  # rejected requests allowed back to back ...
REJECT_RATE = 1.0  # ... then this many per second; beyond that, 429 before reading
_EVENT = re.compile(r"[a-z_]{1,64}")
_DELIVERY = re.compile(r"[0-9A-Fa-f-]{8,64}")
_BUSY_EVENT = re.compile(rb"\r\nX-GitHub-Event:[ \t]*([a-z_]{1,64})[ \t]*\r\n", re.I)
_BUSY_DELIVERY = re.compile(rb"\r\nX-GitHub-Delivery:[ \t]*([0-9A-Fa-f-]{36})[ \t]*\r\n", re.I)
_BUSY_ANSWER = b"HTTP/1.0 503 Service Unavailable\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
API = "https://api.github.com"
ZERO_SHA = "0" * 40
OPEN_PAGE = 100  # one page of open PRs per repo per cycle; a full page is treated as truncated

_SHA = re.compile(r"^[0-9a-f]{40}$")
_NODE = re.compile(r"^[A-Za-z0-9_-]+$")
_REPO = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_FENCE = re.compile(r"```.*?```|`[^`\n]*`", re.S)
_MENTION = re.compile(r"(?<![A-Za-z0-9_`/.@-])@([A-Za-z0-9](?:[A-Za-z0-9]|-(?=[A-Za-z0-9])){0,38})(?![A-Za-z0-9_/-])")
_GUID = re.compile(r"[0-9A-Fa-f]{8}(-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12}")  # whole, never cut short
_REVIEW_STATES = {"approved", "changes_requested", "commented", "dismissed"}
_STATUSES = {"queued", "in_progress", "completed", "requested", "waiting", "pending"}
#: Deliveries acknowledged without a write (aegis-n0wc): a second non-terminal
#: transition of one run. Readers take the latest fact per run and treat any
#: non-completed status as pending (Chaski ci_state), so `workflow_run.requested`
#: already records "pending" and `completed` records the outcome. The repeat
#: cost one Quipu /episode per run during CI bursts. Kept: check_run.created (but see
#: aegis-okdh below), workflow_run.requested and every completed. Residual risk
#: (ian, n0wc): if a requested delivery is lost, the run is unseen until it
#: completes.
_REPEAT_TRANSITIONS = {("workflow_run", "in_progress")}
#: aegis-okdh: a GitHub Actions job's check_run.created is acknowledged without
#: a write, too. Its run's workflow_run.requested (kept) already holds the commit
#: "pending" in Chaski ci_state until workflow_run.completed, and
#: check_run.completed records the job's outcome. Matched on the redacted
#: html_url (.../actions/runs/<run>/job/<job>), the only field the spool keeps
#: that names the app; any other check run (another app, an unrecognised URL)
#: keeps its created row, since nothing else marks it in flight. Same residual
#: risk as above: a lost requested leaves the run unseen until it completes.
_ACTIONS_JOB_URL = re.compile(r"https://github\.com/[^/\s]+/[^/\s]+/actions/runs/(\d+)/job/\d+")
#: A passed job writes nothing: its workflow_run.completed records the outcome.
#: Readers take the newest run of a check name, so a pass is still written when
#: any run of that check on the commit ended another way, or when the spool
#: cannot show that it would have seen one.
_CHECK_PASSED = {"success", "skipped"}
_ACTIONS_APP_ID = 15368
_RUN_EVENT = re.compile(r"[a-z_]{1,64}")
CHECK_SKIPPED = "passed GitHub Actions job: its workflow_run.completed records the outcome"
_CONCLUSIONS = {"success", "failure", "neutral", "cancelled", "skipped", "timed_out",
                "action_required", "stale", "startup_failure"}


class Ignored(Exception):
    """A delivery that is acknowledged and writes nothing (ping)."""


def receive_ignored(event: str, payload: object, mapping: dict) -> str | None:
    """Shared receiver and drain decision. Leave unknowns in the spool."""
    action = payload.get("action") if isinstance(payload, dict) else None
    rule = mapping["events"].get(event)
    if not rule or not isinstance(action, str):
        return None
    if action in rule.get("ignored", ()):
        return f"{event}.{action} carries no modelled fact (mapping 'ignored')"
    if action not in (rule["actions"] or ()):
        return None
    if (event, action) in _REPEAT_TRANSITIONS:
        return f"{event}.{action} repeats a non-terminal state already recorded"
    if event == "check_run" and action == "created":
        run = payload.get("check_run")
        url = run.get("html_url") if isinstance(run, dict) else None
        if isinstance(url, str) and _ACTIONS_JOB_URL.fullmatch(url):
            return ("check_run.created of a GitHub Actions job: its workflow_run.requested "
                    "already records the pending state")
    return None


class MissingField(Quarantined):
    """A required field is absent; `hydrate` names the object's API URL, if any."""

    def __init__(self, message: str, hydrate: str | None = None):
        super().__init__(message)
        self.hydrate = hydrate


class MissingPullRequestField(MissingField):
    """A trimmed pull request lacks a required field after hydration."""


# ---- mapping ----------------------------------------------------------------

def load_mapping(path: Path = MAPPING_FILE) -> tuple[dict, str]:
    raw = path.read_bytes()
    return json.loads(raw), hashlib.sha256(raw).hexdigest()


def admitted_kinds(mapping: dict) -> set[str]:
    kinds = set()
    for event, rule in mapping["events"].items():
        if rule["actions"] is None:
            kinds.add(event)
        else:
            kinds.update(f"{event}.{a}" for a in rule["actions"])
    return kinds


def node_name(node_id: str) -> str:
    """Entity node name for a GitHub node id. Ids outside [A-Za-z0-9_-] (legacy
    base64) are hashed, never sanitized: sanitizing could merge two ids."""
    if _NODE.fullmatch(node_id):
        return f"github.{node_id}"
    return "github.b" + hashlib.sha256(node_id.encode()).hexdigest()[:32]


def _digest(*parts: object) -> str:
    return hashlib.sha256("\0".join(str(p) for p in parts).encode()).hexdigest()


def _need(obj: object, key: str, where: str, kind: type | tuple = str) -> object:
    value = obj.get(key) if isinstance(obj, dict) else None
    if value is None or (isinstance(value, str) and not value.strip()) or not isinstance(value, kind) \
            or isinstance(value, bool) and kind is not bool:
        hydrate = obj.get("url") if isinstance(obj, dict) and isinstance(obj.get("url"), str) else None
        error = MissingPullRequestField if where == "pull_request" else MissingField
        raise error(f"required field {where}.{key} absent or malformed", hydrate)
    return value


def _opt(obj: object, key: str, kind: type | tuple = str) -> object:
    value = obj.get(key) if isinstance(obj, dict) else None
    if isinstance(value, bool) and kind is not bool:
        return None
    return value if isinstance(value, kind) and value != "" else None


def _login(obj: object) -> str | None:
    return _opt(obj, "login") if isinstance(obj, dict) else None


def _instant(value: object, where: str) -> str:
    """RFC 3339 from the payload (epoch seconds accepted for push), validated."""
    if isinstance(value, int) and not isinstance(value, bool):
        value = datetime.fromtimestamp(value, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    if not isinstance(value, str):
        raise MissingField(f"time {where} absent")
    event_month(value)
    return value


def mentions(*texts: object) -> list[str]:
    """Logins @-mentioned outside code, lower-cased, sorted. The text is discarded."""
    found = set()
    for text in texts:
        if isinstance(text, str):
            found.update(m.lower() for m in _MENTION.findall(_FENCE.sub(" ", text)))
    return sorted(found)


def _sha(value: object) -> str | None:
    return value if isinstance(value, str) and _SHA.match(value) else None


def _repository(payload: dict) -> dict:
    repo = payload.get("repository")
    full_name = _need(repo, "full_name", "repository")
    if not _REPO.match(full_name):
        raise Quarantined(f"repository.full_name {full_name!r} is not owner/name")
    node_id = _need(repo, "node_id", "repository")
    props = {"githubNodeId": node_id, "githubFullName": full_name}
    if _opt(repo, "id", int) is not None:
        props["githubDatabaseId"] = repo["id"]
    if _opt(repo, "html_url"):
        props["githubUrl"] = repo["html_url"]
    return {"name": node_name(node_id), "type": "GitHubRepository", "description": full_name,
            "properties": props}


def _positive(value: object) -> int | None:
    return value if type(value) is int and 0 < value < 2**63 else None


def _known(**fields: object) -> dict:
    """Identity fields that are present and usable. A reader treats a missing one
    as unknown, so nothing is guessed and nothing malformed refuses the delivery."""
    return {k: v for k, v in fields.items() if v is not None}


def _known_instant(value: object) -> str | None:
    try:
        return _instant(value, "time") if isinstance(value, str) else None
    except Quarantined:
        return None


def _run_pull_requests(run: dict, repo_id: object) -> str | None:
    """Sorted numbers of this repository's pull requests, or None if any is unclear."""
    numbers = set()
    for pr in run.get("pull_requests") or ():
        try:
            number, owner = _positive(pr["number"]), pr["base"]["repo"]["id"]
        except (TypeError, KeyError):
            return None
        if number is None or _positive(owner) is None or owner != repo_id:
            return None
        numbers.add(number)
    return ",".join(map(str, sorted(numbers))) or None


def _entity(cls: str, obj: dict, where: str, repo: dict, *, number: bool = False,
            extra: dict | None = None, label: str | None = None) -> dict:
    node_id = _need(obj, "node_id", where)
    props: dict = {"githubNodeId": node_id}
    if number:
        props["githubNumber"] = _need(obj, "number", where, int)
    if _opt(obj, "id", int) is not None:
        props["githubDatabaseId"] = obj["id"]
    if _opt(obj, "html_url"):
        props["githubUrl"] = obj["html_url"]
    author = _login(obj.get("user") or obj.get("author"))
    if author and cls in ("GitHubPullRequest", "GitHubIssue", "GitHubDiscussion", "GitHubComment", "GitHubReview"):
        props["githubAuthorLogin"] = author
    if cls in ("GitHubPullRequest", "GitHubIssue", "GitHubDiscussion") and _opt(obj, "created_at"):
        props["githubCreatedAt"] = _instant(obj["created_at"], f"{where}.created_at")
    props.update(extra or {})
    return {"name": node_name(node_id), "type": cls,
            "description": label or f"{repo['properties']['githubFullName']} {where} {node_id}",
            "properties": props}


def _thread(payload: dict, key: str, repo: dict) -> dict:
    obj = payload.get(key)
    is_pr = key == "pull_request" or (isinstance(obj, dict) and "pull_request" in obj)
    cls = "GitHubDiscussion" if key == "discussion" else "GitHubPullRequest" if is_pr else "GitHubIssue"
    full = repo["properties"]["githubFullName"]
    number = _need(obj, "number", key, int)
    entity = _entity(cls, obj, key, repo, number=True, label=f"{full}#{number}")
    if key == "issue" and is_pr:
        # A comment describes the issue behind the pull request. That issue has its
        # own database id, and its creation time can be a second later. The shape
        # allows one time, so only the pull request's own payload states these two.
        for name in ("githubCreatedAt", "githubDatabaseId"):
            entity["properties"].pop(name, None)
    return entity


def _label(payload: dict, repo: dict) -> dict:
    label = payload.get("label")
    name = _need(label, "name", "label")
    if _opt(label, "node_id"):
        return _entity("GitHubLabel", label, "label", repo, extra={"githubName": name}, label=name)
    key = _digest(repo["properties"]["githubNodeId"], name.casefold())[:32]
    return {"name": "github.label." + key, "type": "GitHubLabel",
            "description": name, "properties": {"githubName": name}}


def episode_for(event: str, payload: object, *, actor: str, occurred_at: str | None = None,
                mapping: dict | None = None, mapping_sha: str | None = None) -> tuple[dict, str]:
    """(the governed /episode body, the activity key digest) for one delivery.

    Raises Ignored (ping, an action the mapping lists as 'ignored', or a
    repeat non-terminal transition in _REPEAT_TRANSITIONS), Quarantined (unmapped, malformed) or MissingField
    (a Quarantined that names the object to hydrate). `occurred_at` overrides
    the payload's own time, for the poller (Events API created_at)."""
    if mapping is None or mapping_sha is None:
        mapping, mapping_sha = load_mapping()
    if event == "ping":
        raise Ignored("ping")
    if not isinstance(payload, dict):
        raise Quarantined("payload is not a JSON object")
    rule = mapping["events"].get(event)
    if rule is None:
        raise Quarantined(f"no mapping for GitHub event {event!r}")
    action = payload.get("action")
    skip = receive_ignored(event, payload, mapping)
    if skip is not None:
        raise Ignored(skip)
    if rule["actions"] is None:
        kind = event
    elif action in rule["actions"]:
        kind = f"{event}.{action}"
    else:
        raise Quarantined(f"action {action!r} of {event!r} is not mapped")
    repo = _repository(payload)
    full = repo["properties"]["githubFullName"]
    nodes = [repo]
    edges: list[dict] = []
    state: dict = {}
    texts: list[object] = []
    branches = {}
    label = None

    def add_branch(owner, ref):
        if not ref.removeprefix("refs/heads/").strip():
            raise Quarantined("empty branch ref")
        name = "github.branch." + _digest(owner["properties"]["githubNodeId"], ref)[:32]
        branches[name] = (owner, ref)

    if event == "push":
        ref = _need(payload, "ref", "push")
        before = _sha(payload.get("before"))
        after = _sha(payload.get("after"))
        if not ref.startswith("refs/") or not before or not after:
            raise Quarantined("push needs refs/... and 40-hex before/after")
        subject = {"name": "github.push." + _digest(repo["properties"]["githubNodeId"], ref, before, after)[:32],
                   "type": "GitHubPush", "description": f"{full} {ref} {before[:12]}..{after[:12]}",
                   "properties": {"githubRef": ref, "githubBeforeSha": before, "githubAfterSha": after}}
        if ref.startswith("refs/heads/"):
            add_branch(repo, ref)
        if isinstance(payload.get("forced"), bool):
            subject["properties"]["githubForced"] = payload["forced"]
        key = _digest(kind, repo["properties"]["githubNodeId"], ref, before, after)
        when = (payload.get("repository") or {}).get("pushed_at")
        if after != ZERO_SHA:
            state["commitSha"] = after
    else:
        obj = payload.get(rule["object"])
        if not isinstance(obj, dict):
            raise MissingField(f"payload has no {rule['object']} object")
        cls = rule["class"]
        node_id = _need(obj, "node_id", rule["object"])
        if event == "pull_request":
            subject = _thread(payload, "pull_request", repo)
            head = _need(_need(obj, "head", "pull_request", dict), "sha", "pull_request.head")
            base = _need(_need(obj, "base", "pull_request", dict), "ref", "pull_request.base")
            add_branch(repo, "refs/heads/" + base)
            side = obj["head"]
            head_repo = side.get("repo")
            if _opt(side, "ref") and isinstance(head_repo, dict):
                # Events API stubs can identify the base repository by database id alone.
                if _opt(head_repo, "node_id") and _opt(head_repo, "full_name"):
                    add_branch(_repository({"repository": head_repo}), "refs/heads/" + side["ref"])
                elif (_opt(head_repo, "id", int) is not None
                      and head_repo["id"] == repo["properties"].get("githubDatabaseId")):
                    add_branch(repo, "refs/heads/" + side["ref"])
            st = _need(obj, "state", "pull_request")
            if st not in ("open", "closed"):
                raise Quarantined(f"pull_request.state {st!r} is not open/closed")
            merged = obj.get("merged")
            if not isinstance(merged, bool):
                merged = obj.get("merged_at") is not None
            state.update(githubState=st, githubMerged=merged, githubBaseRef=base)
            if _sha(head):
                state["commitSha"] = head
            if isinstance(obj.get("draft"), bool):
                state["githubDraft"] = obj["draft"]
            if isinstance(obj.get("mergeable"), bool):
                state["githubMergeable"] = obj["mergeable"]
            if obj.get("mergeable_state") in {"clean", "dirty", "blocked", "behind", "unstable", "has_hooks", "draft", "unknown"}:
                state["githubMergeableState"] = obj["mergeable_state"]
            if _sha(obj["base"].get("sha")):
                state["githubBaseSha"] = obj["base"]["sha"]
            if merged:
                mc = _sha(obj.get("merge_commit_sha"))
                if not mc:
                    raise MissingField("merged pull request without merge_commit_sha", obj.get("url"))
                state["githubMergeCommitSha"] = mc
            if action in ("opened", "edited"):
                texts.append(obj.get("body"))
            when = {"opened": obj.get("created_at"), "closed": obj.get("closed_at")}.get(action, obj.get("updated_at"))
            if action in ("labeled", "unlabeled"):
                label = _label(payload, repo)
                nodes.append(label)
                key = _digest(kind, node_id, label["name"], when)
                if action == "labeled":
                    edges.append({"source": subject["name"], "target": label["name"], "relation": "githubLabel"})
            elif action == "observed":
                # Legacy list sightings retain their semantic identity. Detail
                # transitions also bind their once-retained observation time:
                # a return to a prior state is a new append-only observation.
                key = _digest(kind, node_id, head, st, merged, obj.get("updated_at"),
                              state.get("githubBaseSha"), state.get("githubMergeable"),
                              state.get("githubMergeableState"), state.get("githubDraft"))
                if occurred_at is not None:
                    key = _digest(key, _instant(occurred_at, "PR observation time"))
            else:
                key = _digest(kind, node_id, {"opened": "", "closed": obj.get("closed_at"),
                                              "synchronize": head}.get(action, obj.get("updated_at")))
        elif event == "issues":
            subject = _thread(payload, "issue", repo)
            st = _need(obj, "state", "issue")
            if st not in ("open", "closed"):
                raise Quarantined(f"issue.state {st!r} is not open/closed")
            state["githubState"] = st
            if action in ("opened", "edited"):
                texts.append(obj.get("body"))
            when = {"opened": obj.get("created_at"), "closed": obj.get("closed_at")}.get(action, obj.get("updated_at"))
            key = _digest(kind, node_id, {"opened": "", "closed": obj.get("closed_at")}.get(action, obj.get("updated_at")))
        elif event == "discussion":
            subject = _thread(payload, "discussion", repo)
            texts.append(obj.get("body"))
            when = obj.get("created_at") if action == "created" else obj.get("updated_at")
            key = _digest(kind, node_id, "" if action == "created" else obj.get("updated_at"))
        elif event in ("pull_request_review", "pull_request_review_comment", "issue_comment", "discussion_comment"):
            thread = _thread(payload, rule["thread"], repo)
            nodes.append(thread)
            subject = _entity(cls, obj, rule["object"], repo)
            edges.append({"source": subject["name"], "target": thread["name"], "relation": "onGitHubThread"})
            texts.append(obj.get("body"))
            if event == "pull_request_review":
                verdict = str(_need(obj, "state", "review")).lower()
                if verdict not in _REVIEW_STATES:
                    raise Quarantined(f"review.state {verdict!r} is not mapped")
                state["reviewState"] = verdict
                if _sha(obj.get("commit_id")):
                    state["commitSha"] = obj["commit_id"]
                pr_time = (payload.get("pull_request") or {}).get("updated_at")
                when = obj.get("submitted_at") if action == "submitted" else (obj.get("updated_at") or pr_time)
                key = _digest(kind, node_id, "" if action in ("submitted", "dismissed") else obj.get("submitted_at"))
            else:
                if _sha(obj.get("commit_id")):
                    state["commitSha"] = obj["commit_id"]
                when = obj.get("created_at") if action == "created" else obj.get("updated_at")
                key = _digest(kind, node_id, "" if action == "created" else obj.get("updated_at"))
        elif event in ("check_run", "check_suite", "workflow_run"):
            head = _sha(_need(obj, "head_sha", rule["object"]))
            if not head:
                raise Quarantined(f"{rule['object']}.head_sha is not 40-hex")
            extra = {"commitSha": head}
            if event != "check_suite":
                extra["githubName"] = _need(obj, "name", rule["object"])
            if event == "check_run":
                app = obj.get("app")
                extra |= _known(githubAppId=_positive(app.get("id")) if isinstance(app, dict) else None)
            elif event == "workflow_run":
                trigger = obj.get("event")
                extra |= _known(
                    githubWorkflowId=_positive(obj.get("workflow_id")),
                    githubRunEvent=trigger if isinstance(trigger, str) and _RUN_EVENT.fullmatch(trigger) else None)
            subject = _entity(cls, obj, rule["object"], repo, extra=extra,
                              label=f"{full} {event} {node_id}")
            status = _need(obj, "status", rule["object"])
            if status not in _STATUSES:
                raise Quarantined(f"{rule['object']}.status {status!r} is not mapped")
            conclusion = obj.get("conclusion")
            if conclusion is not None and conclusion not in _CONCLUSIONS:
                raise Quarantined(f"{rule['object']}.conclusion {conclusion!r} is not mapped")
            state.update(githubStatus=status, commitSha=head)
            if conclusion:
                state["githubConclusion"] = conclusion
            if event == "workflow_run":
                attempt = _need(obj, "run_attempt", "workflow_run", int)
                state["githubRunAttempt"] = attempt
                # On the activity, because they can change: pull requests open and
                # close, and a run held for approval gets a new created_at when it starts.
                # A second value on the run itself would refuse the episode.
                state |= _known(githubCreatedAt=_known_instant(obj.get("created_at")),
                                githubRunStartedAt=_known_instant(obj.get("run_started_at")),
                                githubRunPullRequests=_run_pull_requests(obj, payload["repository"].get("id")))
                branch = _opt(obj, "head_branch")
                when = {"requested": obj.get("created_at"),
                        "in_progress": obj.get("run_started_at") or obj.get("updated_at")}.get(action, obj.get("updated_at"))
                key = _digest(kind, node_id, attempt, status, conclusion)
            else:
                branch = _opt(obj if event == "check_suite" else obj.get("check_suite") or {}, "head_branch")
                when = (obj.get("updated_at") if event == "check_suite" else
                        obj.get("completed_at") if action == "completed" else obj.get("started_at"))
                key = _digest(kind, node_id, status, conclusion)
            if branch:
                state["githubBaseRef"] = branch
        elif event == "release":
            subject = _entity(cls, obj, "release", repo, extra={"githubTagName": _need(obj, "tag_name", "release")},
                              label=f"{full} {obj.get('tag_name')}")
            if obj.get("draft") is not False or "/releases/tag/untagged-" in (_opt(obj, "html_url") or ""):
                # A draft's address is temporary and changes when it is published.
                # An episode only adds, and the shape allows one address. If the
                # payload does not say, leave it out: a missing address can still
                # be added, a wrong one refuses every later delivery.
                subject["properties"].pop("githubUrl", None)
            if isinstance(obj.get("prerelease"), bool):
                state["githubPrerelease"] = obj["prerelease"]
            when = obj.get("published_at") or obj.get("created_at")
            key = _digest(kind, node_id)
        else:  # admitted in data but not implemented in code: refuse, never guess
            raise Quarantined(f"event {event!r} is mapped but has no record builder")

    occurred = _instant(occurred_at if occurred_at is not None else when, f"{kind} time")
    edges.append({"source": subject["name"], "target": repo["name"], "relation": "inGitHubRepository"})
    for node in nodes[1:]:  # the thread a review or comment belongs to
        edges.append({"source": node["name"], "target": repo["name"], "relation": "inGitHubRepository"})
    for name, (owner, ref) in branches.items():
        if owner["name"] != repo["name"]:
            nodes.append(owner)
        nodes.append({"name": name, "type": "GitHubBranch", "description": ref,
                      "properties": {"githubRef": ref}})
        edges.append({"source": name, "target": owner["name"], "relation": "inGitHubRepository"})
    props = {"sourceKind": "observed", "githubEventKind": kind, "githubActivityKey": key,
             "occurredAt": occurred}
    sender = _login(payload.get("sender"))
    if sender:
        props["githubActorLogin"] = sender
    props.update(state)
    named = mentions(*texts)
    if named:
        props["githubMentions"] = named
    activity = {"name": f"github.activity.{key[:32]}", "type": "GitHubActivity",
                "description": f"{kind} on {subject['description']}", "properties": props}
    if label:
        edges.append({"source": activity["name"], "target": label["name"], "relation": "githubLabel"})
    edges += [{"source": activity["name"], "target": subject["name"], "relation": "aboutGitHubEntity"},
              {"source": activity["name"], "target": repo["name"], "relation": "inGitHubRepository"}]
    body = {
        "name": f"github:{key[:32]}",
        "graph": graph_iri(),
        "group_id": GROUP,
        "episode_body": f"GitHub {kind} in {full}",
        "source": f"github:mapping={mapping_sha[:16]}:{kind}:{key[:32]}",
        "actor": actor,
        "nodes": [activity, subject] + nodes,
        "edges": edges,
    }
    return body, key


def graph_iri() -> str:
    """The ONE operational graph every GitHub record lands in, beside the planes
    under the same parameterized namespace root (never a hardcoded host)."""
    import planes  # deferred: the mapper is pure; only the IRI comes from here
    return planes.PLANE_NS.replace("/plane/", "/operational/") + GRAPH_NAME


# ---- authentication ---------------------------------------------------------

def verify_signature(secret: bytes, header: str | None, body: bytes) -> bool:
    """GitHub's X-Hub-Signature-256: 'sha256=' + hex HMAC-SHA256 of the body.
    An empty secret verifies nothing (fail closed)."""
    if not secret or not header or not header.startswith("sha256="):
        return False
    expected = hmac.new(secret, body, hashlib.sha256).hexdigest().encode()
    given = header[len("sha256="):].strip().lower().encode("utf-8", "replace")
    return hmac.compare_digest(expected, given)


def read_secret(path: Path) -> bytes:
    try:
        return path.read_bytes().strip()
    except OSError:
        return b""


# ---- redaction: the spool keeps only what the mapper reads -----------------

_KEEP = {"node_id", "id", "number", "html_url", "url", "state", "merged", "merged_at", "merge_commit_sha",
         "draft", "created_at", "updated_at", "closed_at", "submitted_at", "commit_id", "name", "head_sha",
         "head_branch", "status", "conclusion", "workflow_id", "run_attempt", "run_started_at", "started_at", "completed_at",
         "tag_name", "prerelease", "published_at", "full_name", "pushed_at", "mergeable", "mergeable_state"}
_LOGIN = {"user", "author", "actor", "triggering_actor", "sender"}


def _slim(obj: object) -> object:
    if not isinstance(obj, dict):
        return obj
    out = {k: v for k, v in obj.items() if k in _KEEP and not isinstance(v, (dict, list))}
    for k in _LOGIN & set(obj):
        if isinstance(obj[k], dict) and isinstance(obj[k].get("login"), str):
            out[k] = {"login": obj[k]["login"]}
    for side in ("head", "base"):
        if isinstance(obj.get(side), dict):
            out[side] = {k: obj[side][k] for k in ("sha", "ref") if k in obj[side]}
            if side == "head" and "repo" in obj[side]:
                repo = obj[side]["repo"]
                out[side]["repo"] = ({k: repo[k] for k in ("node_id", "full_name", "id") if k in repo}
                                     if isinstance(repo, dict) else None)
    if isinstance(obj.get("check_suite"), dict) and "head_branch" in obj["check_suite"]:
        out["check_suite"] = {"head_branch": obj["check_suite"]["head_branch"]}
    if "pull_request" in obj:  # an issue that is a PR: keep only the marker
        out["pull_request"] = {}
    if isinstance(obj.get("body"), str):  # text never stored; its mentions are
        out["body"] = " ".join("@" + m for m in mentions(obj["body"]))
    return out


def _slim_run_pull(pr: object) -> dict:
    """Number and base repository ID only; an unclear entry stays visible as such."""
    try:
        return {"number": _positive(pr["number"]), "base": {"repo": {"id": _positive(pr["base"]["repo"]["id"])}}}
    except (TypeError, KeyError):
        return {}


def redact(payload: object) -> object:
    """The payload with only the fields the mapper (and poll hydration) reads.
    Drops commits, head_commit, pusher, emails and text; a body becomes its
    @-mentions, so a replay maps byte-identically."""
    if not isinstance(payload, dict):
        return payload
    out: dict = {}
    for k in ("action", "ref", "before", "after", "forced", "_raw_action", "_hydrate"):
        if k in payload:
            out[k] = payload[k]
    for k, v in payload.items():
        if k == "sender" and isinstance(v, dict):
            out[k] = {"login": v.get("login")} if isinstance(v.get("login"), str) else {}
        elif k in ("repository", "label", "pull_request", "review", "comment", "issue", "check_run",
                 "check_suite", "workflow_run", "release", "discussion"):
            out[k] = _slim(v)
            if k == "check_run" and isinstance(v, dict) and "app" in v:
                app = v["app"]
                app_id = app.get("id") if isinstance(app, dict) else None
                out[k]["app"] = {"id": app_id if isinstance(app_id, int) else None}
            if k == "workflow_run" and isinstance(v, dict):
                if isinstance(v.get("event"), str):
                    out[k]["event"] = v["event"]
                if isinstance(v.get("pull_requests"), list):
                    out[k]["pull_requests"] = [_slim_run_pull(pr) for pr in v["pull_requests"]]
    return out


# ---- spool ------------------------------------------------------------------

SCHEMA = """
CREATE TABLE IF NOT EXISTS deliveries (
  id TEXT PRIMARY KEY, event TEXT NOT NULL, body BLOB NOT NULL, occurred_at TEXT,
  received_at REAL NOT NULL, state TEXT NOT NULL DEFAULT 'pending', attempts INTEGER NOT NULL DEFAULT 0,
  next_at REAL NOT NULL DEFAULT 0, activity TEXT, reason TEXT);
CREATE INDEX IF NOT EXISTS deliveries_due ON deliveries (state, next_at);
CREATE INDEX IF NOT EXISTS deliveries_pending_order ON deliveries (received_at, id)
  WHERE state='pending';
CREATE INDEX IF NOT EXISTS deliveries_run_order ON deliveries (received_at, id)
  WHERE state='pending' AND attempts=0 AND event IN ('workflow_run','check_run');
-- Derived work queue. Triggers also cover older receivers and requeues.
CREATE TABLE IF NOT EXISTS run_index (
  id TEXT PRIMARY KEY, next_at REAL NOT NULL, dirty INTEGER NOT NULL DEFAULT 1,
  identity TEXT, stamp TEXT);
CREATE INDEX IF NOT EXISTS run_dirty ON run_index(next_at,id) WHERE dirty=1;
CREATE INDEX IF NOT EXISTS run_latest ON run_index(identity,stamp,id);
CREATE TABLE IF NOT EXISTS run_groups (identity TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS run_config (scope TEXT PRIMARY KEY);
CREATE TRIGGER IF NOT EXISTS run_added AFTER INSERT ON deliveries
WHEN NEW.state='pending' AND NEW.attempts=0 AND NEW.event IN ('workflow_run','check_run')
BEGIN
  INSERT INTO run_index(id,next_at) VALUES(NEW.id,NEW.next_at);
END;
CREATE TRIGGER IF NOT EXISTS run_changed AFTER UPDATE ON deliveries
WHEN OLD.event IN ('workflow_run','check_run') OR NEW.event IN ('workflow_run','check_run')
BEGIN
  DELETE FROM run_index WHERE id=OLD.id;
  INSERT INTO run_index(id,next_at) SELECT NEW.id,NEW.next_at
    WHERE NEW.state='pending' AND NEW.attempts=0 AND NEW.event IN ('workflow_run','check_run');
END;
CREATE TRIGGER IF NOT EXISTS run_removed AFTER DELETE ON deliveries
WHEN OLD.event IN ('workflow_run','check_run')
BEGIN
  DELETE FROM run_index WHERE id=OLD.id;
END;
-- Checks seen ending in anything but a pass. Kept apart from deliveries, so a
-- written, retried, superseded or purged failure still protects its reruns.
CREATE TABLE IF NOT EXISTS check_bad (check_key TEXT PRIMARY KEY, seen_at REAL NOT NULL) WITHOUT ROWID;
-- When each workflow run was first created. Read from its first attempt.
CREATE TABLE IF NOT EXISTS run_created (run_id INTEGER PRIMARY KEY, created_at REAL NOT NULL);
-- Passes to judge (skipped=0) and passes settled without a write (skipped=1).
CREATE TABLE IF NOT EXISTS check_passes (id TEXT PRIMARY KEY, check_key TEXT NOT NULL,
  stamp TEXT NOT NULL, run_id INTEGER NOT NULL, skipped INTEGER NOT NULL DEFAULT 0) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS check_passes_key ON check_passes(check_key);
CREATE INDEX IF NOT EXISTS check_passes_new ON check_passes(id) WHERE skipped=0;
-- The one-time read of stored rows. Every failure of a run created at or after
-- complete_since is in check_bad; NULL until the read ends.
CREATE TABLE IF NOT EXISTS check_scan (last_id TEXT NOT NULL, complete_since REAL);
CREATE TRIGGER IF NOT EXISTS check_pass_removed AFTER DELETE ON deliveries WHEN OLD.event='check_run'
BEGIN
  DELETE FROM check_passes WHERE id=OLD.id;
END;
-- Retention purge runs every drain pass; without this index it scanned the
-- whole table, bodies included, each time. Existing spools build it on open.
CREATE INDEX IF NOT EXISTS deliveries_received ON deliveries (received_at);
CREATE TABLE IF NOT EXISTS activities (key TEXT PRIMARY KEY, delivery TEXT NOT NULL, written_at REAL NOT NULL);
-- Only the verified webhook receiver inserts here, never poll/replay hydration.
CREATE TABLE IF NOT EXISTS recruitment_events (
  delivery TEXT PRIMARY KEY, event TEXT NOT NULL, body BLOB NOT NULL,
  received_at REAL NOT NULL, state TEXT NOT NULL DEFAULT 'pending', reason TEXT);
CREATE TABLE IF NOT EXISTS etags (url TEXT PRIMARY KEY, etag TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS repos (full_name TEXT PRIMARY KEY, body TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS budget (hour INTEGER PRIMARY KEY, spent INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS state (key TEXT PRIMARY KEY, value REAL NOT NULL);
CREATE TABLE IF NOT EXISTS open_prs (repo TEXT NOT NULL, node_id TEXT NOT NULL, url TEXT NOT NULL,
  number INTEGER, updated_at TEXT, PRIMARY KEY (repo, node_id));
CREATE TABLE IF NOT EXISTS pr_observations (repo TEXT NOT NULL, node_id TEXT NOT NULL,
  state_key TEXT NOT NULL, sequence INTEGER NOT NULL, PRIMARY KEY (repo, node_id));
-- aegis-xxoa.5.1: digest of the repository node last WRITTEN to the store, so
-- its metadata is asserted once per change instead of once per delivery.
CREATE TABLE IF NOT EXISTS repo_assertions (node TEXT PRIMARY KEY, digest TEXT NOT NULL);
"""

RUN_WINNER = ("SELECT id,stamp FROM run_index WHERE identity=? AND next_at<=? "
              "ORDER BY stamp DESC,id DESC LIMIT 1")
MERGED_AT_RECEIVE = "superseded at receive by delivery "

# Range-bounded by deliveries_received: a pass reads only expired rows.
PURGE_BATCH = 50
PURGE_PASS_SECONDS = 3.0
PURGE_PAUSE_SECONDS = 0.005
# Each delete trigger can remove at most one row by primary key.
PURGE_SQL = f"""SELECT d.rowid, 1
    + (d.event='check_run' AND EXISTS (SELECT 1 FROM check_passes WHERE id=d.id))
    + (d.event IN ('workflow_run','check_run') AND EXISTS (SELECT 1 FROM run_index WHERE id=d.id))
    FROM deliveries AS d INDEXED BY deliveries_received
    WHERE received_at<? AND state NOT IN ('pending','hydrate','superseded')
    ORDER BY received_at LIMIT {PURGE_BATCH}"""
PURGE_HISTORY = (
    f"DELETE FROM check_bad WHERE check_key IN "
    f"(SELECT check_key FROM check_bad WHERE seen_at<? LIMIT {PURGE_BATCH})",
    f"DELETE FROM run_created WHERE run_id IN "
    f"(SELECT run_id FROM run_created WHERE created_at<? LIMIT {PURGE_BATCH})",
)


def _secure_spool_file(path: str, mode: int, group_shared: bool) -> None:
    """Tighten a spool file we own; verify one another user owns.

    Only a file's owner may chmod it. The split drain runs as a different
    user from the receiver that created the spool, so for a foreign-owned
    file it checks the mode instead and refuses anything looser than the
    shared 0660: no world bits, never executable, and group read/write only
    when the spool is group_shared. Absent files are skipped.
    """
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return
    if not stat.S_ISREG(st.st_mode):
        raise PermissionError(f"spool path is not a regular file: {path}")
    if st.st_uid == os.geteuid():
        os.chmod(path, mode)
        return
    perms = stat.S_IMODE(st.st_mode)
    if not group_shared:
        raise PermissionError(f"owner-only spool file is owned by another user: {path}")
    if perms & ~0o660 or perms & 0o060 != 0o060:
        raise PermissionError(f"shared spool file {path} has mode {perms:04o}; expected 0660")


REPO_REFUSAL = "refused without repository metadata: "


def sortable_instant(stamp: str) -> str:
    event_month(stamp)
    # Keep arbitrary fractional precision on Python 3.10 as well.
    fraction = re.search(r"\.(\d+)", stamp)
    seconds = re.sub(r"\.\d+", "", stamp).replace("Z", "+00:00")
    utc = datetime.fromisoformat(seconds).astimezone(timezone.utc)
    return utc.isoformat()[:19] + (fraction[1].rstrip("0") if fraction else "")


def run_candidate(event, raw, occurred_at, *, actor, repos, mapping, mapping_sha):
    """Shared by the read-only preview and the persistent drain index.

    Only rows of one check run, or of one attempt of one workflow run, can
    replace each other. Equal names prove nothing: two workflows, two triggers
    or two jobs may share one. A completed row that did not pass is not a
    candidate, so no later result removes it before it is written."""
    try:
        payload = json.loads(raw)
        repo, obj = payload["repository"], payload[event]
        if payload.get("_hydrate") or (repos is not None and repo["full_name"] not in repos):
            return None
        episode_for(event, payload, actor=actor, occurred_at=occurred_at,
                    mapping=mapping, mapping_sha=mapping_sha)
        workflow = None
        if event == "workflow_run" and "workflow_id" in obj:
            workflow = _need(obj, "workflow_id", event, int)
            if workflow <= 0:
                return None
        app = None
        if event == "check_run" and "app" in obj:
            app = _need(obj["app"], "id", "app", int)
            if app <= 0:
                return None
        identity = [event, repo["full_name"], repo["node_id"], obj["head_sha"], obj["name"], workflow, app,
                    obj["node_id"], obj.get("run_attempt")]
        # Never order by receipt time, poll override or a previous transition.
        action = payload["action"]
        if action == "completed" and obj["conclusion"] not in _CHECK_PASSED:
            return None
        if (action == "completed") != (obj["status"] == "completed"):
            return None
        if event == "workflow_run":
            stamp = obj.get("created_at") if action == "requested" else obj.get("updated_at")
        elif action == "completed":
            stamp = obj.get("completed_at")
        elif action == "created":
            stamp = obj.get("started_at") or obj.get("created_at")
        else:
            return None
        return _digest(json.dumps(identity)), sortable_instant(stamp)
    except (Ignored, Quarantined, ValueError, TypeError, KeyError, AttributeError, OverflowError):
        return None


def _run_id(text: str) -> int | None:
    """An Actions run ID SQLite can hold, or None. Bounded before conversion."""
    digits = text.lstrip("0")
    if not digits.isascii() or not 0 < len(digits) <= 19:
        return None
    return value if (value := int(digits)) < 2**63 else None


def check_outcome(raw) -> tuple[str, bool, str | None, int | None] | None:
    """(check key, passed, completion instant, Actions run ID) of a check run.

    A repeat request (``rerequested``) is not a pass: it leaves the check queued
    until a later result is written. None for ``created``, or when the key or
    conclusion cannot be read. The key is looser than the
    coalescing identity: readers rank by check name, and older rows carry no app
    ID. Matching too much only writes more passes."""
    try:
        payload = json.loads(raw)
        run, node = payload["check_run"], payload["repository"]["node_id"]
        sha, name, conclusion = run["head_sha"], run["name"], run.get("conclusion")
        if payload["action"] == "created" or not all(isinstance(v, str) and v for v in (node, sha, name)):
            return None
        if payload["action"] != "completed":
            return _digest("check", node, sha.lower(), name), False, None, None
        if not isinstance(conclusion, str) or not conclusion:
            return None
        app = run.get("app")
        job = _ACTIONS_JOB_URL.fullmatch(run.get("html_url") or "")
        actions = job and (app is None or app.get("id") == _ACTIONS_APP_ID)
        key = _digest("check", node, sha.lower(), name)
    except (ValueError, TypeError, KeyError, AttributeError):
        return None
    try:
        stamp = sortable_instant(run["completed_at"])
    except (Quarantined, ValueError, TypeError, KeyError, AttributeError, OverflowError):
        stamp = None
    return key, conclusion in _CHECK_PASSED, stamp, _run_id(job[1]) if actions else None


def run_creation(raw) -> tuple[int, float] | None:
    """(run ID, first creation time) of a workflow run delivery.

    Only a first attempt is trusted: GitHub can give a later one a new created_at."""
    try:
        run = json.loads(raw)["workflow_run"]
        if run["run_attempt"] != 1:
            return None
        created = datetime.fromisoformat(run["created_at"].replace("Z", "+00:00"))
        if type(run["id"]) is not int or not 0 < run["id"] < 2**63 or created.tzinfo is None:
            return None
        return run["id"], created.timestamp()
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
        return None


_DELIVERY_UUID = re.compile(r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}", re.IGNORECASE)
MAX_REQUEUE_IDS = 500


def _validate_requeue_ids(ids):
    if (not 1 <= len(ids) <= MAX_REQUEUE_IDS
            or any(not isinstance(i, str) or not _DELIVERY_UUID.fullmatch(i) for i in ids)
            or len({i.lower() for i in ids}) != len(ids)):
        raise ValueError(f"--ids requires 1..{MAX_REQUEUE_IDS} distinct delivery UUIDs")


class _Row:
    """One delivery that waits to be stored, and what became of it."""

    def __init__(self, delivery: str, values: tuple, verified_webhook: bool,
                 candidate: tuple[str, str] | None = None, passed: bool = False):
        self.delivery, self.values, self.verified_webhook = delivery, values, verified_webhook
        self.candidate = candidate  # (identity, instant) when the receiver may merge it
        self.passed = passed  # only a passed state may replace others at receive
        self.merged: list[str] = []
        self.outcome: str | None = None
        self.error: BaseException | None = None
        self.done = False


class Spool:
    """The one durable queue every transport feeds. Thread-safe by a lock."""

    def __init__(self, path: str, *, group_shared: bool = False, read_only: bool = False):
        if read_only:
            self.conn = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True,
                                        check_same_thread=False, isolation_level=None, timeout=10)
            self.lock = threading.Lock()
            return
        # The db and its -wal/-shm are owner-only (0600). group_shared (0660)
        # lets a credential-free receiver and a separate drain user share it;
        # the directory's group decides who that is. Never world-readable.
        mode = 0o660 if group_shared else 0o600
        old = os.umask(0o007 if group_shared else 0o077)
        try:
            if path != ":memory:":
                # O_NOFOLLOW: a symlinked spool path is refused before anything
                # is created or opened through it (the check below re-verifies).
                try:
                    os.close(os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, mode))
                except OSError as exc:
                    if os.path.islink(path):
                        raise PermissionError(f"spool path is not a regular file: {path}") from exc
                    raise
            self.conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None, timeout=10)
            self.lock = threading.Lock()
            self.waiting: collections.deque[_Row] = collections.deque()
            with self.lock:
                if path != ":memory:":
                    self.conn.execute("PRAGMA journal_mode=WAL")
                self.conn.execute("PRAGMA synchronous=FULL")
                self.conn.executescript(SCHEMA)
        finally:
            os.umask(old)
        if path != ":memory:":
            try:
                for suffix in ("", "-wal", "-shm"):
                    _secure_spool_file(path + suffix, mode, group_shared)
            except BaseException:
                self.conn.close()
                raise

    def add(self, delivery: str, event: str, payload: object, *, occurred_at: str | None = None,
            now: float | None = None, state: str = "pending", reason: str | None = None,
            verified_webhook: bool = False, merge: dict | None = None,
            merged: list[str] | None = None) -> str:
        """Spool one delivery, REDACTED first: raw bodies never touch disk.

        `merge` holds the run_candidate arguments of a receiver that supersedes
        waiting run states itself; `merged` receives the IDs it superseded.

        Deliveries that wait for the lock are stored together: whoever gets it
        writes all of them in one commit, so a slow disk costs one commit and not
        one per delivery. add() returns only after the commit that holds its row.

        A sqlite3.Error raised before the commit carries `not_stored = True`: the
        delivery is provably absent. Without it, COMMIT included, the outcome is open."""
        now = time.time() if now is None else now
        body = json.dumps(redact(payload), sort_keys=True).encode()
        candidate, passed = None, False
        if merge is not None and state == "pending" and event in ("workflow_run", "check_run"):
            candidate = run_candidate(event, body, occurred_at, **merge)
            # A completed state is a candidate only if it passed.
            passed = candidate is not None and payload["action"] == "completed"
        row = _Row(delivery, (delivery, event, body, occurred_at, now, state, reason), verified_webhook,
                   candidate, passed)
        self.waiting.append(row)
        with self.lock:
            if not row.done:  # only the holder of the lock takes rows, so ours is still waiting
                self._store([self.waiting.popleft() for _ in range(len(self.waiting))])
        if row.error is not None:
            raise row.error
        if merged is not None and row.outcome == "accepted":
            merged.extend(row.merged)
        return row.outcome

    def _store(self, rows: list[_Row]) -> None:
        """Write the rows in one transaction and settle each. Needs the lock."""
        def fail(which, exc, absent):
            if absent and isinstance(exc, sqlite3.Error):
                exc.not_stored = True
            for row in which:
                row.outcome, row.error = None, exc

        written, committing = [], False
        try:
            self.conn.execute("BEGIN IMMEDIATE")
            for row in rows:
                self.conn.execute("SAVEPOINT delivery")
                try:
                    row.outcome = self._insert(row)
                except sqlite3.Error as exc:
                    if not self.conn.in_transaction:
                        raise  # SQLite gave up the whole transaction
                    self.conn.execute("ROLLBACK TO delivery")
                    fail([row], exc, absent=True)
                else:
                    written.append(row)
                self.conn.execute("RELEASE delivery")
            committing = any(row.outcome == "accepted" for row in written)
            self.conn.execute("COMMIT" if committing else "ROLLBACK")
        except BaseException as exc:
            try:
                if self.conn.in_transaction:
                    self.conn.execute("ROLLBACK")
            finally:
                fail([row for row in rows if row.error is None], exc, absent=not committing)
            if not isinstance(exc, Exception):
                raise
        finally:
            for row in rows:
                row.done = True

    def _insert(self, row: _Row) -> str:
        # Recruitment retains delivery tombstones after ordinary graph
        # history is pruned. A verified redelivery is still a replay;
        # do not reinsert it or collide with the independent inbox.
        if row.verified_webhook and self.conn.execute(
                "SELECT 1 FROM recruitment_events WHERE delivery=?", (row.delivery,)).fetchone():
            return "duplicate"
        cur = self.conn.execute(
            "INSERT OR IGNORE INTO deliveries (id, event, body, occurred_at, received_at, state, reason) "
            "VALUES (?,?,?,?,?,?,?)", row.values)
        if cur.rowcount != 1:
            return "duplicate"
        if row.verified_webhook:
            delivery, event, body, _, now, _, _ = row.values
            self.conn.execute(
                "INSERT INTO recruitment_events (delivery,event,body,received_at) VALUES (?,?,?,?)",
                (delivery, event, body, now))
        if row.candidate is not None:
            self._merge(row)
        return "accepted"

    def _merge(self, row: _Row) -> None:
        """Supersede older waiting states of this row's run, if this row passed and is the newest.

        The replacement is always the row stored in this transaction, so no drain
        can be sending it. Any other newer row may be in flight, and its write may
        still be refused: then this row stays pending, as without the rule.
        Only unattempted pending rows are in run_index. The row stays dirty, so the
        drain still maps it and decides for itself."""
        identity, stamp = row.candidate
        now = row.values[4]
        self.conn.execute("UPDATE run_index SET identity=?,stamp=? WHERE id=?", (identity, stamp, row.delivery))
        if not row.passed or self.conn.execute(RUN_WINNER, (identity, now)).fetchone()[0] != row.delivery:
            return
        reason = MERGED_AT_RECEIVE + row.delivery
        for delivery, event, raw, received_at in self.conn.execute(
                "SELECT id,event,body,received_at FROM deliveries WHERE id IN (SELECT id FROM run_index "
                "WHERE identity=? AND stamp<? AND next_at<=? LIMIT ?)",
                (identity, stamp, now, RUN_SCAN_LIMIT)).fetchall():
            # The drain will not index this row, and its run may have an earlier creation time.
            self._index_history(self.conn, event, raw, received_at)
            self.conn.execute(
                "UPDATE deliveries SET state='superseded', "
                "reason=CASE WHEN reason IS NULL THEN ? ELSE reason || char(10) || ? END WHERE id=?",
                (reason, reason, delivery))
            row.merged.append(delivery)

    def pending(self) -> int:
        with self.lock:
            return self.conn.execute(
                "SELECT COUNT(*) FROM deliveries WHERE state IN ('pending','hydrate')").fetchone()[0]

    def recruitment_pending(self) -> int:
        with self.lock:
            return self.conn.execute(
                "SELECT COUNT(*) FROM recruitment_events WHERE state='pending'").fetchone()[0]

    def observe_pr(self, repo: str, node: str, state_key: str, payload: dict, now: float) -> str:
        """Atomically queue a transition and remember only its consecutive state.

        Cursor and queue commit together; a failed write cannot swallow a later
        retry. Retained pending bytes and observation time never change.
        """
        body = json.dumps(redact(payload), sort_keys=True).encode()
        at = datetime.fromtimestamp(now, tz=timezone.utc).isoformat().replace("+00:00", "Z")
        with self.lock:
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                last = self.conn.execute(
                    "SELECT state_key, sequence FROM pr_observations WHERE repo=? AND node_id=?",
                    (repo, node)).fetchone()
                if last and last[0] == state_key:
                    self.conn.execute("COMMIT")
                    return "duplicate"
                sequence = last[1] + 1 if last else 1
                delivery = f"poll:pr-detail-v2:{node}:{sequence}:{state_key}"
                self.conn.execute(
                    "INSERT INTO deliveries (id, event, body, occurred_at, received_at, state) "
                    "VALUES (?,?,?,?,?,'pending')", (delivery, 'pull_request', body, at, now))
                self.conn.execute("INSERT OR REPLACE INTO pr_observations VALUES (?,?,?,?)",
                                  (repo, node, state_key, sequence))
                self.conn.execute("COMMIT")
                return "accepted"
            except BaseException:
                self.conn.execute("ROLLBACK")
                raise

    def due_hydration(self, now: float, limit: int = 50) -> list[tuple]:
        with self.lock:
            return self.conn.execute(
                "SELECT id, event, body, attempts FROM deliveries WHERE state='hydrate' AND next_at<=? "
                "ORDER BY received_at, id LIMIT ?", (now, limit)).fetchall()

    def hydrated(self, delivery: str, payload: object) -> None:
        body = json.dumps(redact(payload), sort_keys=True).encode()
        with self.lock:
            self.conn.execute("UPDATE deliveries SET body=?, state='pending', next_at=0, reason=NULL WHERE id=?",
                              (body, delivery))

    def get_state(self, key: str, default: float = 0.0) -> float:
        with self.lock:
            row = self.conn.execute("SELECT value FROM state WHERE key=?", (key,)).fetchone()
        return float(row[0]) if row else default

    def set_state(self, key: str, value: float) -> None:
        with self.lock:
            self.conn.execute("INSERT OR REPLACE INTO state (key, value) VALUES (?,?)", (key, value))

    def state_prefix(self, prefix: str) -> dict[str, float]:
        """Every state value whose key starts with ``prefix`` (suffix -> value)."""
        with self.lock:
            rows = self.conn.execute("SELECT key, value FROM state WHERE substr(key, 1, ?) = ?",
                                     (len(prefix), prefix)).fetchall()
        return {key[len(prefix):]: float(value) for key, value in rows}

    def clear_state_prefix(self, prefix: str) -> None:
        with self.lock:
            self.conn.execute("DELETE FROM state WHERE substr(key, 1, ?) = ?", (len(prefix), prefix))

    def set_aside(self, delivery: str, attempts: int, now: float, reason: str) -> None:
        """Keep the delivery pending, counted, and out of the head of the due order."""
        self._reschedule(delivery, attempts, now + SET_ASIDE_SECONDS, self.receipt(delivery) + reason)

    def receipt(self, delivery: str) -> str:
        """The original request identity survives restarts, batch splits and backoff."""
        with self.lock:
            row = self.conn.execute("SELECT reason FROM deliveries WHERE id=?", (delivery,)).fetchone()
        reason = (row[0] or "").removeprefix(REPO_REFUSAL)
        return reason.partition(" ")[0] + " " if reason.startswith("reconcile:") else ""

    def has(self, delivery: str) -> bool:
        with self.lock:
            return self.conn.execute("SELECT 1 FROM deliveries WHERE id=?", (delivery,)).fetchone() is not None

    def due(self, now: float, limit: int = 50, *, events: tuple[str, ...] | None = None) -> list[tuple]:
        with self.lock:
            return self._due(now, limit, events)

    def _due(self, now, limit, events):
        # Filter before LIMIT so unmapped deliveries cannot starve a full batch.
        event_filter = ""
        if events is not None:
            event_filter = " AND event IN (" + ",".join("?" for _ in events) + ")"
        return self.conn.execute(
            "SELECT id, event, body, occurred_at, attempts FROM deliveries INDEXED BY deliveries_pending_order "
            f"WHERE state='pending' AND next_at<=?{event_filter} ORDER BY received_at, id LIMIT ?",
            (now, *(events or ()), limit)).fetchall()

    def supersession_plan(self, now: float, **context) -> dict[str, str]:
        """Full read-only preview, including spools predating the index."""
        candidates = []
        latest = {}
        with self.lock:
            for delivery, event, raw, occurred_at in self.conn.execute(
                    "SELECT id,event,body,occurred_at FROM deliveries WHERE state='pending' "
                    "AND attempts=0 AND event IN ('workflow_run','check_run') AND next_at<=?", (now,)):
                candidate = run_candidate(event, raw, occurred_at, **context)
                if candidate:
                    identity, when = candidate
                    candidates.append((delivery, identity, when))
                    latest[identity] = max(latest.get(identity, (when, delivery)), (when, delivery))
        return {delivery: latest[identity][1] for delivery, identity, when in candidates
                if latest[identity][0] > when}

    @contextmanager
    def _run_transaction(self):
        with self.lock:
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                yield self.conn
                self.conn.execute("COMMIT")
            except BaseException:
                self.conn.execute("ROLLBACK")
                raise

    def _reduce_runs(self, db, now):
        """Consume a bounded set of groups. Leave large groups queued until exhausted."""
        changed = 0
        groups = db.execute("SELECT identity FROM run_groups LIMIT ?", (RUN_SCAN_LIMIT,)).fetchall()
        for (identity,) in groups:
            winner = db.execute(RUN_WINNER, (identity, now)).fetchone()
            if winner:
                reason = f"superseded pending state by delivery {winner[0]}"
                changed += db.execute(
                    "UPDATE deliveries SET state='superseded', "
                    "reason=CASE WHEN reason IS NULL THEN ? ELSE reason || char(10) || ? END "
                    "WHERE id IN (SELECT id FROM run_index WHERE identity=? AND stamp<? "
                    "AND next_at<=? LIMIT ?)",
                    (reason, reason, identity, winner[1], now, RUN_SCAN_LIMIT - changed)).rowcount
                if changed == RUN_SCAN_LIMIT:
                    break
            db.execute("DELETE FROM run_groups WHERE identity=?", (identity,))
        return changed

    @staticmethod
    def _index_history(db, event, raw, received_at):
        """Remember a workflow run's creation, or a check that did not pass.

        Returns how many passes a failure restored. A late failure would otherwise
        be the newest run Quipu knows, so its passes are queued again. Older ones
        too: a reader needs them to see two jobs that share a name in one attempt.
        attempts=1 keeps them out of coalescing: every outcome is written."""
        if event == "workflow_run":
            created = run_creation(raw)
            if created:
                db.execute("INSERT INTO run_created VALUES(?,?) ON CONFLICT(run_id) "
                           "DO UPDATE SET created_at=min(created_at,excluded.created_at)", created)
            return 0
        outcome = check_outcome(raw)
        if outcome is None or outcome[1]:
            return 0
        key = outcome[0]
        db.execute("INSERT INTO check_bad VALUES(?,?) ON CONFLICT(check_key) "
                   "DO UPDATE SET seen_at=max(seen_at,excluded.seen_at)", (key, received_at))
        passes = db.execute("SELECT id FROM check_passes WHERE check_key=? AND skipped=1",
                            (key,)).fetchall()
        restored = 0
        for (delivery,) in passes:
            restored += db.execute("UPDATE deliveries SET state='pending', attempts=1, next_at=0, reason=NULL "
                                   "WHERE id=? AND state='skipped'", (delivery,)).rowcount
            db.execute("DELETE FROM check_passes WHERE id=?", (delivery,))
        return restored

    @staticmethod
    def _index_pass(db, delivery, raw, eligible):
        db.execute("DELETE FROM check_passes WHERE id=?", (delivery,))
        outcome = check_outcome(raw)
        if eligible and outcome and outcome[1] and outcome[2] and outcome[3]:
            key, _, stamp, run_id = outcome
            db.execute("INSERT INTO check_passes(id,check_key,stamp,run_id) VALUES(?,?,?,?)",
                       (delivery, key, stamp, run_id))

    def _scan_history(self, db, now):
        """Read one page of the stored run deliveries, whatever their state."""
        cursor = db.execute("SELECT last_id FROM check_scan").fetchone()[0]
        page = db.execute("SELECT id,event,body,received_at FROM deliveries WHERE id>? "
                          "AND event IN ('workflow_run','check_run') ORDER BY id LIMIT ?",
                          (cursor, CHECK_SCAN_LIMIT)).fetchall()
        if page:
            # Later arrivals are indexed when they become due, wherever their ID sorts.
            restored = sum(self._index_history(db, *row[1:]) for row in page)
            db.execute("UPDATE check_scan SET last_id=?", (page[-1][0],))
            return restored
        # Rows older than the retention window may have been purged unread, and
        # nothing is known from before the first delivery.
        first = db.execute("SELECT min(received_at) FROM deliveries").fetchone()[0]
        db.execute("UPDATE check_scan SET complete_since=?", (max(now - RETAIN_DAYS * 86400, first or 0),))
        return 0

    @staticmethod
    def _skip_passes(db, now):
        """Settle a bounded page of passes. Unproven history keeps the pass."""
        since = max(db.execute("SELECT complete_since FROM check_scan").fetchone()[0],
                    now - CHECK_HISTORY_DAYS * 86400)
        skipped = 0
        for delivery, key, run_id in db.execute(
                "SELECT id,check_key,run_id FROM check_passes WHERE skipped=0 LIMIT ?",
                (RUN_SCAN_LIMIT,)).fetchall():
            clean = (db.execute("SELECT 1 FROM run_created WHERE run_id=? AND created_at>=?",
                                (run_id, since)).fetchone()
                     and not db.execute("SELECT 1 FROM check_bad WHERE check_key=?", (key,)).fetchone())
            if clean and db.execute(
                    "UPDATE deliveries SET state='skipped', reason=? WHERE id=? AND state='pending' "
                    "AND attempts=0", (CHECK_SKIPPED, delivery)).rowcount:
                db.execute("UPDATE check_passes SET skipped=1 WHERE id=?", (delivery,))
                skipped += 1
            else:
                db.execute("DELETE FROM check_passes WHERE id=?", (delivery,))
        return skipped

    def select_due(self, now, limit, *, actor, repos, mapping, mapping_sha, counts=None):
        """Complete the due index before choosing winners or releasing any writes.

        ``counts`` receives the passes settled without a write, and those restored."""
        counts = {} if counts is None else counts

        def count(outcome, number):
            if number:
                counts[outcome] = counts.get(outcome, 0) + number

        scope = _digest("runs-v3", mapping_sha, json.dumps(sorted(repos) if repos is not None else None))
        deadline = time.monotonic() + RUN_SCAN_SECONDS
        changed = 0
        began = time.perf_counter()
        while time.monotonic() < deadline:
            if time.perf_counter() - began >= INDEX_YIELD_SECONDS:
                # Back-to-back transactions can keep a waiting receiver out for the whole pass.
                time.sleep(INDEX_GAP_SECONDS)
                began = time.perf_counter()
            with self._run_transaction() as db:
                if not db.execute("SELECT 1 FROM run_config WHERE scope=?", (scope,)).fetchone():
                    # One metadata-only seed for legacy spools or changed admission rules.
                    db.execute("DELETE FROM run_config")
                    db.execute("DELETE FROM run_groups")
                    db.execute("DELETE FROM run_index")
                    db.execute("INSERT INTO run_index(id,next_at) SELECT id,next_at FROM deliveries "
                               "INDEXED BY deliveries_run_order WHERE state='pending' AND attempts=0 "
                               "AND event IN ('workflow_run','check_run')")
                    # An older drain may have settled failures since the last scan.
                    # Its run dates are not trusted either. Runs new enough to prove
                    # history after this scan still have their first attempt stored.
                    db.execute("DELETE FROM run_created")
                    db.execute("DELETE FROM check_scan")
                    db.execute("INSERT INTO check_scan VALUES('',NULL)")
                    db.execute("INSERT INTO run_config VALUES(?)", (scope,))
                dirty = db.execute(
                    "SELECT id FROM run_index WHERE dirty=1 AND next_at<=? ORDER BY next_at,id LIMIT ?",
                    (now, RUN_SCAN_LIMIT)).fetchall()
                if dirty:
                    for (delivery,) in dirty:
                        *row, received_at = db.execute(
                            "SELECT event,body,occurred_at,received_at FROM deliveries WHERE id=?",
                            (delivery,)).fetchone()
                        candidate = run_candidate(*row, actor=actor, repos=repos, mapping=mapping,
                                                  mapping_sha=mapping_sha)
                        if candidate:
                            db.execute("INSERT OR IGNORE INTO run_groups VALUES(?)", (candidate[0],))
                        db.execute("UPDATE run_index SET dirty=0,identity=?,stamp=? WHERE id=?",
                                   (*(candidate or (None, None)), delivery))
                        count("restored", self._index_history(db, row[0], row[1], received_at))
                        if row[0] == "check_run":
                            self._index_pass(db, delivery, row[1], candidate is not None)
                elif db.execute("SELECT 1 FROM run_groups LIMIT 1").fetchone():
                    changed += self._reduce_runs(db, now)
                elif db.execute("SELECT 1 FROM check_scan WHERE complete_since IS NULL AND "
                                "EXISTS (SELECT 1 FROM check_passes)").fetchone():
                    # Judge a pass only when every stored failure is known. Skipped
                    # passes need this too: an older drain may have written failures.
                    count("restored", self._scan_history(db, now))
                elif db.execute("SELECT 1 FROM check_passes WHERE skipped=0 LIMIT 1").fetchone():
                    count("skipped", self._skip_passes(db, now))
                else:
                    # No insert, hydration or retry can race the completeness check.
                    return self._due(now, limit, ("ping", *mapping["events"])), changed
        return None, changed

    def index_progress(self, now: float) -> dict:
        """How far the run index is: its step, and rows read of rows to read.

        ``map`` reads the due pending runs, ``history`` every stored delivery in
        ID order, and ``settle`` drops superseded states and proven passes. Only
        keys are counted, never bodies, so this stays cheap on a large spool."""
        def one(sql, *args):
            return self.conn.execute(sql, args).fetchone()[0]

        with self.lock:
            dirty = one("SELECT COUNT(*) FROM run_index WHERE dirty=1 AND next_at<=?", now)
            if dirty:
                total = one("SELECT COUNT(*) FROM run_index")
                return {"step": "map", "read": total - dirty, "total": total}
            # The same conditions, in the same order, as select_due.
            scan = self.conn.execute(
                "SELECT last_id FROM check_scan WHERE complete_since IS NULL AND EXISTS (SELECT 1 FROM check_passes) "
                "AND NOT EXISTS (SELECT 1 FROM run_groups)").fetchone()
            if scan:
                return {"step": "history", "read": one("SELECT COUNT(*) FROM deliveries WHERE id<=?", scan[0]),
                        "total": one("SELECT COUNT(*) FROM deliveries")}
            total = one("SELECT COUNT(*) FROM run_index")
            return {"step": "settle", "read": total, "total": total}

    def settle(self, delivery: str, state: str, *, reason: str | None = None, activity: str | None = None) -> None:
        with self.lock:
            self.conn.execute("UPDATE deliveries SET state=?, reason=?, activity=? WHERE id=?",
                              (state, reason, activity, delivery))

    def written(self, delivery: str, activity: str, now: float) -> None:
        with self.lock:
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                self.conn.execute("INSERT OR IGNORE INTO activities (key, delivery, written_at) VALUES (?,?,?)",
                                  (activity, delivery, now))
                self.conn.execute("UPDATE deliveries SET state='written', reason=NULL, activity=? WHERE id=?",
                                  (activity, delivery))
                self.conn.execute("COMMIT")
            except BaseException:
                self.conn.execute("ROLLBACK")
                raise

    def activity_written(self, key: str) -> bool:
        with self.lock:
            return self.conn.execute("SELECT 1 FROM activities WHERE key=?", (key,)).fetchone() is not None

    def retry(self, delivery: str, attempts: int, now: float, reason: str) -> None:
        delay = min(5 * 2 ** attempts, 900)
        self._reschedule(delivery, attempts, now + delay, reason)

    def needs_repository(self, delivery: str) -> bool:
        """A refused reference needs a full retry even if a peer restored the digest."""
        with self.lock:
            row = self.conn.execute("SELECT reason FROM deliveries WHERE id=?", (delivery,)).fetchone()
        return bool(row and (row[0] or "").startswith(REPO_REFUSAL))

    def _reschedule(self, delivery: str, attempts: int, next_at: float, reason: str) -> None:
        # Preserve the existing spool marker through timeouts and set-asides
        # until the store gives a definitive answer to the full write.
        if attempts and self.needs_repository(delivery) and not reason.startswith(REPO_REFUSAL):
            reason = REPO_REFUSAL + reason
        with self.lock:
            # The receiver can supersede a row while its write is under way. That
            # write now decides: a row that was sent once is retried until settled.
            self.conn.execute("UPDATE deliveries SET attempts=?, next_at=?, reason=?, "
                              "state=CASE state WHEN 'superseded' THEN 'pending' ELSE state END WHERE id=?",
                              (attempts + 1, next_at, reason[:500], delivery))

    def requeue(self, reason_like: str, limit: int | None = None, *,
                ids: list[str] | None = None, apply: bool = False) -> dict:
        """Preview or release one exact set or oldest-first batch of quarantines."""
        if not reason_like.strip():
            raise ValueError("--reason-like must not be empty or whitespace")
        if (ids is None) == (limit is None):
            raise ValueError("provide exactly one of --limit or --ids")
        where = "state='quarantined' AND instr(reason, ?) > 0"
        params = (reason_like,)
        if ids is not None:
            ids = list(ids)
            _validate_requeue_ids(ids)
            where += " AND id IN (" + ",".join("?" for _ in ids) + ")"
            params = (reason_like, *ids)
        elif not 1 <= limit <= 5000:
            raise ValueError("--limit must be between 1 and 5000")

        # Serialize the entire check and release against both shared and peer connections.
        with self.lock:
            self.conn.execute("BEGIN IMMEDIATE" if apply else "BEGIN")
            try:
                if ids is not None:
                    rows = self.conn.execute("SELECT id FROM deliveries WHERE " + where, params).fetchall()
                    if len(rows) != len(ids) or {row[0] for row in rows} != set(ids):
                        raise ValueError("requested deliveries do not all match")
                    matched = len(rows)
                else:
                    matched = self.conn.execute(
                        "SELECT COUNT(*) FROM deliveries WHERE " + where, params).fetchone()[0]
                    rows = self.conn.execute(
                        "SELECT id, received_at FROM deliveries WHERE " + where +
                        " ORDER BY received_at, id LIMIT ?", (*params, limit)).fetchall()
                moved = 0
                if apply:
                    # Retain the reason until the drain records its next outcome.
                    moved = self.conn.executemany(
                        "UPDATE deliveries SET state='pending', attempts=0, next_at=0 "
                        "WHERE id=? AND state='quarantined' AND instr(reason, ?) > 0",
                        [(row[0], reason_like) for row in rows]).rowcount
                    if moved != len(rows):
                        raise ValueError("incomplete requeue")
                result = dict(matched=matched, selected=len(rows), moved=moved,
                              remaining_matched=matched - moved)
                if ids is None:
                    result.update(oldest=rows[0][1] if rows else None,
                                  newest=rows[-1][1] if rows else None)
                self.conn.execute("COMMIT")
                return result
            except BaseException:
                if self.conn.in_transaction:
                    self.conn.execute("ROLLBACK")
                raise

    def counts(self) -> dict:
        with self.lock:
            return dict(self.conn.execute("SELECT state, COUNT(*) FROM deliveries GROUP BY state").fetchall())

    def purge(self, retain_days: float, now: float) -> int:
        """Give each table a turn. Return deliveries and log all committed mutations."""
        end = time.monotonic() + PURGE_PASS_SECONDS
        history = now - max(CHECK_HISTORY_DAYS, retain_days) * 86400
        work = collections.deque([(PURGE_SQL, now - max(RETAIN_DAYS, retain_days) * 86400)])
        work.extend((sql, history) for sql in PURGE_HISTORY)
        deliveries = total = 0
        longest = 0.0
        try:
            while work and time.monotonic() < end:
                sql, cutoff = work.popleft()
                if not self.lock.acquire(blocking=False):
                    break
                start = time.monotonic()
                try:
                    deadline = min(end, start + 1.0) - 0.05
                    batch = self._purge_batch(sql, cutoff, deadline)
                finally:
                    self.lock.release()
                    longest = max(longest, time.monotonic() - start)
                if batch is None:
                    break
                count, mutations, more = batch
                total += mutations
                if sql == PURGE_SQL:
                    deliveries += count
                if more:
                    work.append((sql, cutoff))
                if count and work:
                    time.sleep(min(PURGE_PAUSE_SECONDS, max(0, end - time.monotonic())))
        finally:
            sys.stderr.write(f"github-ingress purge rows={total} longest_lock_seconds={longest:.6f}\n")
        return deliveries

    def _purge_batch(self, sql: str, cutoff: float, deadline: float) -> tuple[int, int, bool] | None:
        """Return direct deletes, all mutations and whether to schedule another turn."""
        # SQLite skips the progress callback during busy waits and filesystem I/O.
        # Allow a receiver commit to finish, reserving time for this wait.
        if self.conn.in_transaction:
            return None
        timeout = self.conn.execute("PRAGMA busy_timeout").fetchone()[0]
        self.conn.execute("PRAGMA busy_timeout=50")
        try:
            self.conn.set_progress_handler(lambda: time.monotonic() >= deadline, 100)
            if time.monotonic() >= deadline:
                return None
            # Keep trigger costs stable from selection through deletion.
            self.conn.execute("BEGIN IMMEDIATE")
            before = self.conn.total_changes
            if sql == PURGE_SQL:
                candidates = self.conn.execute(sql, (cutoff,)).fetchall()
                remaining = PURGE_BATCH
                ids = []
                for rowid, cost in candidates:
                    if cost > remaining:
                        break
                    remaining -= cost
                    ids.append((rowid,))
                more = len(ids) < len(candidates) or len(candidates) == PURGE_BATCH
                count = self.conn.executemany("DELETE FROM deliveries WHERE rowid=?", ids).rowcount
            else:
                count = self.conn.execute(sql, (cutoff,)).rowcount
                more = count == PURGE_BATCH
            mutations = self.conn.total_changes - before
            if mutations > PURGE_BATCH:
                raise RuntimeError("purge exceeded row budget")
            if time.monotonic() >= deadline:
                return None
            self.conn.commit()
            return count, mutations, more
        except sqlite3.OperationalError as exc:
            if getattr(exc, "sqlite_errorname", "") in ("SQLITE_BUSY", "SQLITE_INTERRUPT") or (
                    str(exc) in ("database is locked", "interrupted")):
                return None
            raise
        finally:
            self.conn.set_progress_handler(None, 0)
            if self.conn.in_transaction:
                self.conn.rollback()
            self.conn.execute(f"PRAGMA busy_timeout={timeout}")

    # poller state
    def etag(self, url: str) -> str | None:
        with self.lock:
            row = self.conn.execute("SELECT etag FROM etags WHERE url=?", (url,)).fetchone()
        return row[0] if row else None

    def set_etag(self, url: str, etag: str) -> None:
        with self.lock:
            self.conn.execute("INSERT OR REPLACE INTO etags (url, etag) VALUES (?,?)", (url, etag))

    def repo(self, full_name: str) -> dict | None:
        with self.lock:
            row = self.conn.execute("SELECT body FROM repos WHERE full_name=?", (full_name,)).fetchone()
        return json.loads(row[0]) if row else None

    def set_repo(self, full_name: str, body: dict) -> None:
        with self.lock:
            self.conn.execute("INSERT OR REPLACE INTO repos (full_name, body) VALUES (?,?)",
                              (full_name, json.dumps(body, sort_keys=True)))

    def repo_asserted(self, node: str) -> str | None:
        """Digest of the repository node this spool last saw written, if any."""
        with self.lock:
            row = self.conn.execute("SELECT digest FROM repo_assertions WHERE node=?", (node,)).fetchone()
        return row[0] if row else None

    def set_repo_asserted(self, node: str, digest: str | None) -> None:
        """Record (or with None, forget) the written repository digest."""
        with self.lock:
            if digest is None:
                self.conn.execute("DELETE FROM repo_assertions WHERE node=?", (node,))
            else:
                self.conn.execute("INSERT OR REPLACE INTO repo_assertions (node, digest) VALUES (?,?)",
                                  (node, digest))

    def open_prs(self, repo: str) -> dict[str, tuple]:
        """node_id -> (url, number, updated_at) of the PRs the last full sweep saw open."""
        with self.lock:
            rows = self.conn.execute("SELECT node_id, url, number, updated_at FROM open_prs WHERE repo=?",
                                     (repo,)).fetchall()
        return {r[0]: r[1:] for r in rows}

    def set_open_prs(self, repo: str, prs: dict[str, tuple]) -> None:
        with self.lock:
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                self.conn.execute("DELETE FROM open_prs WHERE repo=?", (repo,))
                self.conn.executemany(
                    "INSERT INTO open_prs (repo, node_id, url, number, updated_at) VALUES (?,?,?,?,?)",
                    [(repo, node, *row) for node, row in prs.items()])
                self.conn.execute("COMMIT")
            except BaseException:
                self.conn.execute("ROLLBACK")
                raise

    def spend(self, now: float, limit: int) -> bool:
        """Take one request from this hour's budget; False when it is spent."""
        hour = int(now // 3600)
        with self.lock:
            row = self.conn.execute("SELECT spent FROM budget WHERE hour=?", (hour,)).fetchone()
            spent = row[0] if row else 0
            if spent >= limit:
                return False
            self.conn.execute("INSERT OR REPLACE INTO budget (hour, spent) VALUES (?,?)", (hour, spent + 1))
            self.conn.execute("DELETE FROM budget WHERE hour<?", (hour - 48,))
        return True


# ---- drain ------------------------------------------------------------------

def episode_content_hash(body: dict) -> str:
    """Quipu episode_content_hash for the node and edge fields emitted here."""
    parts = [f"name={body['name']}", "replace_snapshot=false", f"body={body['episode_body']}",
             f"source={body['source']}", f"group={body['group_id']}"]
    nodes = []
    for node in body["nodes"]:
        props = sorted(f"{key}={json.dumps(value, ensure_ascii=False, separators=(',', ':'))}"
                       for key, value in node.get("properties", {}).items())
        nodes.append(f"node:{node['name']}|{node['type']}|{node['description']}|{','.join(props)}")
    parts.extend(sorted(nodes))
    parts.extend(sorted(f"edge:{e['source']}|{e['relation']}|{e['target']}|" for e in body["edges"]))
    # FNV-1a over UTF-8, without a trailing newline.
    value = 0xcbf29ce484222325
    for byte in "\n".join(parts).encode():
        value = ((value ^ byte) * 0x100000001b3) & 0xffffffffffffffff
    return f"{value:016x}"


def _base_ns() -> str:
    ns = os.environ.get("QUIPU_BASE_NS")
    if not ns:
        shapes = (ROOT / "shapes/github.shapes.ttl").read_text()
        ns = re.search(r"@prefix aegis:\s+<([^>]+)>", shapes).group(1)
    return ns


def label_retraction(body: dict) -> dict:
    """Match the exact PR membership in the same graph. Replays may match zero rows."""
    ns = _base_ns()
    pr = body["nodes"][1]["name"]
    label = next(n["name"] for n in body["nodes"] if n["type"] == "GitHubLabel")
    triple = f"<{ns}{pr}> <{ns}githubLabel> <{ns}{label}> ."
    pattern = f"GRAPH <{body['graph']}> {{ {triple} }}"
    return {"actor": body["actor"], "source": body["source"],
            "update": f"DELETE {{ {pattern} }} WHERE {{ {pattern} }}"}


def _refresh_repository(body: dict, node: dict) -> bool:
    """Replace only changed metadata on an existing repository, atomically.

    A cold spool cannot tell a new repository from one written by an earlier
    source. Leave creation to /episode. For an existing node the delivery
    needs only its edges, including on replay after a lost response.
    """
    import planes
    ns = _base_ns()
    subject = f"<{ns}{node['name']}>"
    graph = f"GRAPH <{body['graph']}>"
    existing = f"{graph} {{ {subject} a <{ns}GitHubRepository> . }}"
    answer = planes._post("/query", {"query": f"ASK {{ {existing} }}"}, client=CLIENT)
    if answer.get("result") is not True:
        return False

    # The node ID determines the subject. Missing optional fields carry no
    # information. The episode description mirrors the repository full name.
    props = node["properties"]
    fields = {ns + k: props[k] for k in ("githubFullName", "githubDatabaseId", "githubUrl") if k in props}
    fields["http://www.w3.org/2000/01/rdf-schema#comment"] = node["description"]
    values = " ".join(f"(<{p}> {json.dumps(v, ensure_ascii=False)})" for p, v in fields.items())
    update = (
        f"DELETE {{ {graph} {{ {subject} ?p ?old . }} }} "
        f"INSERT {{ {graph} {{ {subject} ?p ?new . }} }} "
        f"WHERE {{ VALUES (?p ?new) {{ {values} }} {existing} "
        f"OPTIONAL {{ {graph} {{ {subject} ?p ?old . }} }} "
        "FILTER (!BOUND(?old) || ?old != ?new) }"
    )
    result = planes._post("/update", {"actor": body["actor"], "source": body["source"],
                                      "update": update}, client=CLIENT, form=True)
    if (result.get("conforms") is False or type(result.get("asserted")) is not int
            or type(result.get("retracted")) is not int or not 0 <= result["asserted"] <= len(fields)):
        raise RuntimeError("unconfirmed repository update")
    return True


class Writer:
    """Posts episodes; registers and labels the github graph once."""

    batch = True

    def __init__(self):
        self.ensured: set[str] = set()
        self.index_prs = os.environ.get("CAMAYOC_GITHUB_PR_INDEX") == "1"

    def __call__(self, body: dict) -> None:
        import planes
        import windows
        graph = body["graph"]
        if graph not in self.ensured:
            # Register AND label, both or neither (the windows/planes discipline);
            # one operational graph, never frozen by month.
            planes._post("/graph/create", {"graph": graph}, client=CLIENT)
            planes._post("/graph/label", {"graph": graph, "actor": CLIENT,
                                          "timestamp": body["nodes"][0]["properties"]["occurredAt"],
                                          **windows.WINDOW_LABEL}, client=CLIENT)
            self.ensured.add(graph)
        body = dict(body, nodes=[n for n in body["nodes"]
                                 if n["type"] != "GitHubRepository" or not _refresh_repository(body, n)])
        if self.index_prs:
            import github_pr_index
            body = github_pr_index.marked(body)
        try:
            result = planes._post("/episode", body, client=CLIENT)
            if result.get("conforms") is False:
                raise EpisodeRefused("validation refused")
        except planes.PlaneError as exc:
            # Only the episode POST can be a permanent refusal of these exact
            # bytes. A 400 from /graph/create or /graph/label is about the
            # graph, not the delivery, and must keep retrying (wu, PR #261).
            if permanent_refusal(exc):
                raise EpisodeRefused("episode refused") from exc
            if stop_reason(exc):
                raise EpisodeUncertain("episode uncertain", body) from exc
            raise

        try:
            self.finish(body)
        except Exception as exc:
            if self.index_prs:
                # Resume the accepted batch by receipt even if a retry would
                # elide different repository metadata or split the batch.
                raise EpisodeUncertain("episode uncertain", body) from exc
            raise

    @staticmethod
    def confirmed(graph: str, name: str, expected: str) -> bool:
        """False only for a successful empty lookup. Partial evidence stays pending."""
        import planes
        if not re.fullmatch(r"github:(?:[a-f0-9]{32}|batch:[a-f0-9]{64})", name):
            raise ValueError("invalid pending episode name")
        ns = _base_ns()
        iri = f"<{ns}episode_{name.replace(':', '_')}>"
        query = f"""SELECT DISTINCT ?at ?hash WHERE {{ GRAPH <{graph}> {{
            {iri} ?p ?o .
            OPTIONAL {{ {iri} <http://www.w3.org/ns/prov#generatedAtTime> ?at }}
            OPTIONAL {{ {iri} <{ns}contentHash> ?hash }}
        }} }} LIMIT 2"""
        result = planes._post("/query", {"query": query}, client=CLIENT)
        rows = result["rows"]
        if (not isinstance(rows, list) or result.get("truncated") or "error" in result
                or result.get("count", len(rows)) != len(rows)):
            raise ValueError("incomplete episode lookup")
        if not rows:
            return False
        at = rows[0].get("at")
        if isinstance(at, dict) and at.get("datatype") in (
                "xsd:dateTime", "http://www.w3.org/2001/XMLSchema#dateTime"):
            at = at.get("value")
        if (len(rows) != 1 or not isinstance(at, str)
                or not at.strip() or rows[0].get("hash") != expected):
            raise ValueError("incomplete or conflicting episode evidence")
        return True

    def finish(self, body: dict) -> None:
        import planes
        if self.index_prs:
            import github_pr_index
            from functools import partial
            github_pr_index.maintain(partial(planes._post, client=CLIENT), _base_ns(), body)
        if body["nodes"][0]["properties"]["githubEventKind"] == "pull_request.unlabeled":
            result = planes._post("/update", label_retraction(body), client=CLIENT, form=True)
            if type(result.get("retracted")) is not int or result["retracted"] not in (0, 1):
                raise RuntimeError("unconfirmed label retraction")


class EpisodeUncertain(Exception):
    """Read back a sent episode before resuming unfinished work."""

    def __init__(self, message: str, sent: dict):
        super().__init__(message)
        # Repository refresh may have removed nodes from the original batch.
        self.receipt = f"reconcile:{sent['name']}:{episode_content_hash(sent)} "


class EpisodeRefused(Exception):
    """The episode POST refused these bytes via HTTP 400 or conforms:false."""


def permanent_refusal(exc: BaseException) -> bool:
    """True only for an HTTP 400 answer: a deterministic refusal of fixed bytes.
    401/403 (credentials), 404 (routing), 408/429/5xx and transport or read
    timeouts stay retryable; an indeterminate write is never quarantined.
    The drain acts on it only through EpisodeRefused, which the Writer raises
    for the /episode POST alone."""
    cause = exc.__cause__
    return isinstance(cause, urllib.error.HTTPError) and cause.code == 400


def print_writer(body: dict) -> None:
    print(json.dumps(body, sort_keys=True), flush=True)


def repository_digest(body: dict) -> tuple[str, str] | None:
    """(name, content digest) of the episode's repository node, or None."""
    for node in body.get("nodes", []):
        if node.get("type") == "GitHubRepository":
            return node["name"], _digest(json.dumps(node, sort_keys=True))
    return None


def elide_repository(body: dict, written_digest: str | None) -> tuple[dict, bool]:
    """Omit an unchanged repository node, retaining edge-only IRI references.

    Quipu attributes every node to the delivery's episode, even a typed
    identity stub. Edge-only endpoints resolve to the same repository IRI
    without adding repository facts (aegis-xxoa.5.1).
    """
    found = repository_digest(body)
    if found is None or written_digest is None or found[1] != written_digest:
        return body, False
    return dict(body, nodes=[n for n in body["nodes"]
                             if n["name"] != found[0]]), True


def compatible_episodes(bodies: list[dict], candidate: dict) -> bool:
    """Keep conflicting representations of a shared node in separate writes."""
    # An unlabel must finish its graph update before any subsequent relabel.
    if any(b["nodes"][0]["properties"]["githubEventKind"] == "pull_request.unlabeled"
           for b in [*bodies, candidate]):
        return False
    nodes = {node["name"]: node for body in bodies for node in body["nodes"]}
    return all(node["name"] not in nodes or nodes[node["name"]] == node
               for node in candidate["nodes"])


def merged_nodes(bodies: list[dict], candidate: dict) -> int:
    """How many nodes one write of these bodies would carry at most."""
    return len({node["name"] for body in [*bodies, candidate] for node in body["nodes"]})


def merge_episodes(bodies: list[dict]) -> dict:
    """One deterministic episode, retaining activity identities and source evidence."""
    nodes: dict[str, dict] = {}
    for node in (node for body in bodies for node in body["nodes"]):
        # As with separate writes: a later payload that leaves a property out
        # does not take back what an earlier one stated.
        earlier = nodes.get(node["name"], {}).get("properties", {})
        nodes[node["name"]] = {**node, "properties": {**earlier, **node.get("properties", {})}}
    edges = {json.dumps(edge, sort_keys=True): edge for body in bodies for edge in body["edges"]}
    identity = _digest(*(json.dumps(body, sort_keys=True) for body in bodies))
    return dict(bodies[0], name=f"github:batch:{identity}",
                source="github:batch:" + identity,
                episode_body="\n".join(body["source"] + " " + body["episode_body"] for body in bodies),
                nodes=list(nodes.values()), edges=list(edges.values()))


BATCH_SIZE_STATE = "drain_batch_size"
#: aegis-4fl: cumulative stopped passes by reason (state key prefix; exported as a counter).
STOPPED_STATE = "drain_batches_stopped_total:"
#: aegis-4fl: consecutive stopped passes headed by the same delivery (prefix + delivery id).
STOP_HEAD_STATE = "drain_stop_head:"
#: A delivery heading this many consecutive stopped passes is set aside (head-of-line guard).
STOP_HEAD_LIMIT = 3
SET_ASIDE_SECONDS = 3600


def _exception_chain(exc: BaseException):
    # A write rejected with 401 keeps the HTTPError as suppressed context.
    seen = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        yield exc
        exc = exc.__cause__ or exc.__context__


def drain_diagnostic(exc: BaseException) -> str:
    """Only structured status and fixed categories may reach the spool or stderr."""
    for current in _exception_chain(exc):
        if isinstance(current, urllib.error.HTTPError):
            code = current.code
            # Implicit cleanup can log the server's reason in a ResourceWarning.
            try:
                current.close()
            except Exception:
                pass
            if type(code) is int and 100 <= code <= 599:
                return f"HTTP {code}"
    if isinstance(exc, EpisodeRefused):
        return "validation refused"
    if isinstance(exc, sqlite3.OperationalError):
        return "database error"
    return stop_reason(exc) or "failure"


def stop_reason(exc: BaseException) -> str | None:
    """Why an /episode write is INDETERMINATE enough to stop the pass, or None.

    aegis-4fl: after a client timeout, a broken connection or response, a 5xx
    or a 408, the rest of the pass would only queue more doomed requests at a
    store that just failed to answer. Only the transport boundary
    (planes._post) can tell a failure of a SENT request from a local error
    raised before any send, so only its ``transport`` mark counts. A definite
    refusal (EpisodeRefused) never reaches here; 401/403/404/429 and local
    errors keep today's per-delivery retry and let the pass continue."""
    for current in _exception_chain(exc):
        kind = getattr(current, "transport", None)
        if type(kind) is str and kind in ("timeout", "server_error", "connection"):
            return kind
    return None


def record_stop(spool: Spool, stop, now: float, out: dict) -> None:
    """Count a stopped pass and apply the head-of-line guard (aegis-4fl).

    A delivery that heads STOP_HEAD_LIMIT consecutive stopped passes is set aside
    (still pending, attempts counted) so one poison delivery cannot wedge the drain.
    A pass that does not stop clears the streak."""
    if stop is None:
        spool.clear_state_prefix(STOP_HEAD_STATE)
        return
    reason, head = stop
    delivery, attempts = head[0], head[5]
    if out.get("deferred"):
        out["stopped"] = 1  # visible in the pass summary only when work was held back
    key = STOPPED_STATE + reason
    spool.set_state(key, spool.get_state(key) + 1)
    streak = spool.state_prefix(STOP_HEAD_STATE).get(delivery, 0) + 1
    spool.clear_state_prefix(STOP_HEAD_STATE)
    if streak >= STOP_HEAD_LIMIT:
        # settle() already counted this pass's attempt; set aside without a second count.
        spool.set_aside(delivery, attempts, now,
                        f"set aside: headed {streak} consecutive stopped passes ({reason})")
        out["set_aside"] = 1
        return
    spool.set_state(STOP_HEAD_STATE + delivery, streak)


def log_write(body: dict, rows: int, seconds: float, result: str) -> None:
    """One line per /episode write: sizes, time and a fixed result word, never content.

    ``bytes`` is the merged episode before the writer trims repository metadata.
    ``seconds`` includes the writer's own follow-up requests. A failed log must
    not change the outcome of a write that already landed."""
    try:
        line = json.dumps({"rows": rows, "nodes": len(body["nodes"]),
                           "bytes": len(json.dumps(body, sort_keys=True).encode()),
                           "seconds": round(seconds, 3), "result": result}, sort_keys=True)
        sys.stderr.write(f"github-ingress write {line}\n")
    except Exception:  # noqa: BLE001
        pass


class LocalReceipt(NamedTuple):
    delivery: str
    attempt: int | None
    parent: int | None
    result: str
    disposition: str


class AttemptTrace:
    """Bounded local observations for one serial drain across passes."""

    def __init__(self, capacity: int = 1024):
        if type(capacity) is not int or not 1 <= capacity <= MAX_PENDING:
            raise ValueError(f"capacity must be between 1 and {MAX_PENDING}")
        self._rows = collections.deque(maxlen=capacity)
        self._key = os.urandom(32)
        self._calls = 0

    def snapshot(self) -> tuple[LocalReceipt, ...]:
        return tuple(self._rows)

    def _record(self, delivery, attempt, parent, result, disposition):
        token = hmac.digest(self._key, delivery.encode(), "sha256").hex()
        self._rows.append(LocalReceipt(token, attempt, parent, result, disposition))


def drain_once(spool: Spool, *, actor: str, writer, repos: set[str] | None = None,
               now: float | None = None, mapping: tuple[dict, str] | None = None,
               batch_limit: int = 50, node_limit: int = 0,
               trace: AttemptTrace | None = None) -> dict:
    """Map due deliveries and return per-delivery outcome counts.

    Writers advertising ``batch = True`` receive compatible merged episodes;
    other callables retain the single-delivery interface. ``batch_limit`` bounds
    both due rows per pass and deliveries per write.

    The deliveries per write adapt: an indeterminate failure of a multi-delivery
    write (typically a read timeout on a slow store) halves the persisted write
    size, and a pass with no indeterminate failure doubles it back toward
    ``batch_limit``. Without this, a merged body slower than the client timeout
    retries the same oversized batch on every pass and the drain stalls.

    The store needs time per node, not per delivery. ``node_limit`` closes a
    write before its merged body has more nodes than that; 0 means no limit. A
    single delivery is never split, however many nodes it has.
    """
    now = time.time() if now is None else now
    mapping, sha = mapping or load_mapping()
    out: dict[str, int] = {}
    batching = bool(getattr(writer, "batch", False))
    if not 1 <= batch_limit <= MAX_PENDING:
        raise ValueError(f"batch_limit must be between 1 and {MAX_PENDING}")
    if node_limit < 0:
        raise ValueError("node_limit must not be negative")
    stored = int(spool.get_state(BATCH_SIZE_STATE, batch_limit)) if batching else 1
    size = max(1, min(batch_limit, stored))
    shrunk: list[int] = []
    landed = [0]
    stopped: list = []  # [(reason, head entry)] once an indeterminate write stops the pass

    def tally(outcome: str) -> None:
        out[outcome] = out.get(outcome, 0) + 1

    pending = []

    def observe(delivery, disposition, attempt=None, parent=None, result="reconcile"):
        if trace is not None:
            try:
                trace._record(delivery, attempt, parent, result, disposition)
            except Exception:  # Diagnostics must never reschedule a write.
                pass

    def settle(entry, exc=None, receipt=""):
        delivery, key, body, repo, elided, attempts = entry
        if exc is not None:
            if isinstance(exc, EpisodeRefused) and elided:
                # The store refused a body that relied on the repository already
                # being there (e.g. sh:class on inGitHubRepository after a store
                # rebuild). Forget the digest and retry: the next attempt asserts
                # the repository in full, and only that one can be judged permanent.
                spool.set_repo_asserted(repo[0], None)
                spool.retry(delivery, attempts, now, REPO_REFUSAL + drain_diagnostic(exc))
                tally("retry")
                return "retry"
            if isinstance(exc, EpisodeRefused):
                # Only an isolated, full delivery can be judged permanently refused.
                spool.settle(delivery, "quarantined", reason="permanent refusal: " + drain_diagnostic(exc))
                tally("refused")
                return "quarantined"
            spool.retry(delivery, attempts, now, receipt + drain_diagnostic(exc))
            tally("retry")
            return "retry"
        spool.written(delivery, key, now)
        if repo is not None and not elided:
            spool.set_repo_asserted(*repo)
        tally("written")
        return "written"

    def prepare(entry):
        delivery, key, body, attempts = entry
        repo = repository_digest(body)
        if repo is not None and not (attempts and spool.needs_repository(delivery)):
            body, elided = elide_repository(body, spool.repo_asserted(repo[0]))
        else:
            elided = False
        return delivery, key, body, repo, elided, attempts

    def flush(entries, parent=None):
        if not entries:
            return
        if stopped:
            # aegis-4fl: the store just failed to answer. Leave the rest of the pass
            # untouched (pending, attempts unchanged) for the next loop.
            out["deferred"] = out.get("deferred", 0) + len(entries)
            return
        # Compare full nodes for batching. Only decide what to omit immediately
        # before writing, since an earlier split may have changed the digest.
        prepared = [prepare(entry) for entry in entries]
        bodies = [entry[2] for entry in prepared]
        body = bodies[0] if len(bodies) == 1 else merge_episodes(bodies)
        # A metadata update may commit even if the following episode fails.
        # Invalidate before sending so a crash cannot leave a stale cache hit.
        for node in body["nodes"]:
            if node["type"] == "GitHubRepository":
                spool.set_repo_asserted(node["name"], None)
        attempt = None
        if trace is not None:
            trace._calls += 1
            attempt = trace._calls
        result, began = "failed", time.perf_counter()
        try:
            try:
                writer(body)
                result = "written"
            except EpisodeRefused:
                result = "refused"
                raise
            except Exception as exc:
                if isinstance(exc, EpisodeUncertain) or stop_reason(exc):
                    result = "uncertain"
                raise
            finally:
                if batching:
                    log_write(body, len(entries), time.perf_counter() - began, result)
        except EpisodeRefused as exc:
            if len(entries) == 1:
                disposition = settle(prepared[0], exc)
                observe(prepared[0][0], disposition, attempt, parent, result)
                return
            drain_diagnostic(exc)  # Close the rejected response before splitting.
        except Exception as exc:  # noqa: BLE001 - indeterminate writes stay retryable
            if len(entries) > 1:
                shrunk.append(max(1, len(entries) // 2))
            receipt = exc.receipt if isinstance(exc, EpisodeUncertain) else ""
            for entry in prepared:
                disposition = settle(entry, exc, receipt)
                observe(entry[0], disposition, attempt, parent, result)
            reason = stop_reason(exc)
            if reason is not None:
                stopped.append((reason, prepared[0]))
            return
        else:
            landed[0] += 1
            for entry in prepared:
                disposition = settle(entry)
                observe(entry[0], disposition, attempt, parent, result)
            return

        # Isolate a batch refusal outside the handler so child exceptions
        # cannot inherit the parent's HTTP status through __context__.
        for entry in prepared:
            observe(entry[0], "split", attempt, parent, result)
        middle = len(entries) // 2
        flush(entries[:middle], attempt)
        flush(entries[middle:], attempt)

    rows, superseded = spool.select_due(now, batch_limit, actor=actor, repos=repos,
                                        mapping=mapping, mapping_sha=sha, counts=out)
    if superseded:
        out["superseded"] = superseded
    if rows is None:
        out["coalescing"] = 1
        return out
    confirmations = {}
    for delivery, event, raw, occurred_at, attempts in rows:
        if stopped:
            tally("deferred")
            continue
        try:
            payload = json.loads(raw)
            full = ((payload.get("repository") or {}).get("full_name") if isinstance(payload, dict) else None)
            if repos is not None and event != "ping" and full not in repos:
                spool.settle(delivery, "foreign", reason="repository not watched")
                tally("foreign")
                continue
            body, key = episode_for(event, payload, actor=actor, occurred_at=occurred_at,
                                    mapping=mapping, mapping_sha=sha)
        except Ignored:
            spool.settle(delivery, "ignored", reason="ignored event")
            tally("ignored")
            continue
        except (Quarantined, ValueError) as exc:
            reason = "invalid pull_request" if isinstance(exc, MissingPullRequestField) else "invalid delivery"
            spool.settle(delivery, "quarantined", reason=reason)
            tally("quarantined")
            continue
        if spool.activity_written(key):
            spool.settle(delivery, "duplicate", activity=key, reason="activity already written")
            tally("duplicate")
            continue
        receipt = spool.receipt(delivery) if attempts else ""
        if receipt and confirmations.get(receipt) is not False:
            flush(pending)
            pending = []
            if stopped:
                tally("deferred")
                continue
            try:
                if receipt not in confirmations:
                    name, expected = receipt.strip().removeprefix("reconcile:").rsplit(":", 1)
                    confirmations[receipt] = writer.confirmed(body["graph"], name, expected)
                if confirmations[receipt]:
                    writer.finish(body)
            except Exception as exc:
                spool.retry(delivery, attempts, now, receipt + "UNKNOWN: " + drain_diagnostic(exc))
                tally("retry")
                observe(delivery, "retry")
                reason = stop_reason(exc)
                if reason:
                    stopped.append((reason, prepare((delivery, key, body, attempts))))
                continue
            if confirmations[receipt]:
                spool.written(delivery, key, now)
                tally("written")
                observe(delivery, "written")
                continue
        if pending and (any(entry[1] == key for entry in pending)
                        or not compatible_episodes([entry[2] for entry in pending], body)
                        or 0 < node_limit < merged_nodes([entry[2] for entry in pending], body)):
            flush(pending)
            pending = []
            if stopped:
                tally("deferred")
                continue
            if spool.activity_written(key):
                spool.settle(delivery, "duplicate", activity=key, reason="activity already written")
                tally("duplicate")
                continue
        pending.append((delivery, key, body, attempts))
        if not batching or len(pending) >= size:
            flush(pending)
            pending = []
    flush(pending)
    record_stop(spool, stopped[0] if stopped else None, now, out)
    if out.get("set_aside"):
        observe(stopped[0][1][0], "pending", result="set_aside")
    if batching:
        if shrunk:
            spool.set_state(BATCH_SIZE_STATE, min(shrunk))
        elif landed[0] and size < batch_limit:
            spool.set_state(BATCH_SIZE_STATE, min(batch_limit, size * 2))
    return out


# ---- webhook receiver -------------------------------------------------------

class RejectLimiter:
    """A token bucket spent only by REJECTED requests. While it is empty every
    request gets 429 before its body is read, so a flood of forged deliveries
    costs one header parse each, not a body read and an HMAC."""

    def __init__(self, burst: int = REJECT_BURST, rate: float = REJECT_RATE, clock=time.monotonic):
        self.burst, self.rate, self.clock = float(burst), float(rate), clock
        self.tokens, self.at = float(burst), clock()
        self.lock = threading.Lock()

    def _refill(self) -> None:
        now = self.clock()
        self.tokens = min(self.burst, self.tokens + (now - self.at) * self.rate)
        self.at = now

    def exhausted(self) -> bool:
        with self.lock:
            self._refill()
            return self.tokens < 1.0

    def spend(self) -> None:
        with self.lock:
            self._refill()
            self.tokens = max(0.0, self.tokens - 1.0)


class Metrics:
    """Verdict counters, optionally written as a node_exporter textfile
    (atomic rename) so alerts can see a reject spike or no accepted delivery."""

    def __init__(self, path: Path | None = None, clock=time.time):
        self.path, self.clock = path, clock
        self.counts: dict[str, int] = {}
        self.ignored: dict[tuple[str, str], int] = {}
        self.merged: dict[str, int] = {}
        # Starts at the start time, so "no accepted delivery for N hours" counts
        # from whichever is later: the last delivery or the restart.
        self.last_accepted = clock()
        self.lock = threading.Lock()  # counters only, never held during disk I/O
        self.publishing = threading.Lock()  # one textfile writer at a time

    def count(self, verdict: str) -> None:
        """Count without writing the textfile; the next record() publishes it.
        Never waits for the disk, not even while a record() does."""
        with self.lock:
            self.counts[verdict] = self.counts.get(verdict, 0) + 1

    def count_merged(self, event: str, number: int) -> None:
        """Rows superseded at receive. Like count(), published by the next record()."""
        with self.lock:
            self.merged[event] = self.merged.get(event, 0) + number

    def record(self, verdict: str, ignored: tuple[str, str] | None = None) -> None:
        with self.lock:
            self.counts[verdict] = self.counts.get(verdict, 0) + 1
            if ignored:
                self.ignored[ignored] = self.ignored.get(ignored, 0) + 1
            if verdict == "accepted":
                self.last_accepted = self.clock()
        if self.path is not None:
            self._publish()

    def _publish(self) -> None:
        # The snapshot is taken by the thread that may write now, so a later
        # file never holds older numbers than an earlier one.
        with self.publishing:
            with self.lock:
                counts, ignored = sorted(self.counts.items()), sorted(self.ignored.items())
                merged = sorted(self.merged.items())
                last_accepted = self.last_accepted
            lines = ["# HELP camayoc_github_ingress_requests_total Webhook requests by verdict since start.",
                     "# TYPE camayoc_github_ingress_requests_total counter"]
            lines += [f'camayoc_github_ingress_requests_total{{verdict="{v}"}} {n}'
                      for v, n in counts]
            lines += ["# TYPE camayoc_github_ingress_events_total counter"]
            lines += [f'camayoc_github_ingress_events_total{{event="{event}",action="{action}",'
                      f'outcome="ignored_at_receive"}} {n}'
                      for (event, action), n in ignored]
            if merged:
                lines += ["# HELP camayoc_github_ingress_merged_total Waiting run states superseded at receive.",
                          "# TYPE camayoc_github_ingress_merged_total counter"]
                lines += [f'camayoc_github_ingress_merged_total{{event="{event}"}} {n}' for event, n in merged]
            lines += ["# HELP camayoc_github_ingress_last_accepted_timestamp_seconds Last accepted delivery, or process start if none since.",
                      "# TYPE camayoc_github_ingress_last_accepted_timestamp_seconds gauge",
                      f"camayoc_github_ingress_last_accepted_timestamp_seconds {last_accepted:.0f}"]
            data = ("\n".join(lines) + "\n").encode()
            tmp = self.path.with_name(self.path.name + ".tmp")
            try:
                try:
                    tmp.write_bytes(data)
                    os.replace(tmp, self.path)
                except OSError as exc:
                    # The scraped directory is not ours to create files in: rewrite
                    # the one pre-created file we may write, in a single write.
                    # Under ProtectSystem=strict the directory is a read-only mount
                    # (EROFS) with only the file bound writable, not EACCES.
                    if exc.errno not in (errno.EACCES, errno.EPERM, errno.EROFS):
                        raise
                    fd = os.open(self.path, os.O_WRONLY | os.O_TRUNC | os.O_NOFOLLOW)
                    try:
                        os.write(fd, data)
                    finally:
                        os.close(fd)
            except OSError as exc:  # metrics never break the receiver
                sys.stderr.write(f"github-ingress metrics write failed: {type(exc).__name__}\n")


class SeenBodies:
    """Digests of recently accepted signed bodies, bounded and expiring.

    The signature covers only the body, so a captured body re-sent under a
    fresh X-GitHub-Delivery would otherwise be spooled again. GitHub's own
    redelivery keeps the delivery id (409 above), so a known body under a new
    id is a replay too. In memory only: a restart forgets, and the drain's
    activity-key ledger still stops a second write."""

    def __init__(self, limit: int = MAX_PENDING, ttl: float = BODY_REPLAY_TTL, clock=time.time):
        self.limit, self.ttl, self.clock = limit, ttl, clock
        self.seen: collections.OrderedDict[str, tuple[float, object]] = collections.OrderedDict()
        self.lock = threading.Lock()

    def reserve(self, body: bytes) -> object | None:
        """Remember a new body and return the caller's claim on it; None for a replay."""
        digest = hashlib.sha256(body).hexdigest()
        now = self.clock()
        with self.lock:
            while self.seen and (len(self.seen) > self.limit
                                 or next(iter(self.seen.values()))[0] < now - self.ttl):
                self.seen.popitem(last=False)
            if digest in self.seen:
                return None
            claim = object()
            self.seen[digest] = now, claim
            return claim

    def check_and_add(self, body: bytes) -> bool:
        """True when this body is new (and remembers it); False for a replay."""
        return self.reserve(body) is not None

    def release(self, body: bytes, claim: object) -> None:
        """Forget a body, but only for the request that reserved it."""
        digest = hashlib.sha256(body).hexdigest()
        with self.lock:
            if self.seen.get(digest, (0, None))[1] is claim:
                del self.seen[digest]


class LimitedServer(ThreadingHTTPServer):
    """At most MAX_CONCURRENT requests in flight; the rest get 503 and are counted
    and logged as busy, so GitHub's failed delivery has a trace here too.

    The accept loop never waits for a refused client or the disk: a short-lived
    thread refuses it, and beyond as many of those it is answered and counted only."""

    daemon_threads = True
    request_queue_size = LISTEN_QUEUE

    def __init__(self, address, handler, max_concurrent: int = MAX_CONCURRENT, metrics: Metrics | None = None):
        self.slots = threading.BoundedSemaphore(max_concurrent)
        self.refusals = threading.BoundedSemaphore(max_concurrent)
        self.metrics = metrics or Metrics()
        self.known_events = frozenset(load_mapping()[0]["events"])
        super().__init__(address, handler)

    def _refuse_now(self, request) -> None:
        self.metrics.count("busy")
        try:
            request.setblocking(False)
            request.send(_BUSY_ANSWER)
        except OSError:
            pass
        self.shutdown_request(request)

    @staticmethod
    def _read_for(request, seconds: float, limit: int, until: bytes | None = None) -> bytes:
        """Read until `until`, the end, `limit` bytes or `seconds` in total.
        A timeout or a broken connection returns what came before it."""
        end, data, size = time.monotonic() + seconds, b"", 0
        while size < limit and (left := end - time.monotonic()) > 0:
            try:
                request.settimeout(left)
                chunk = request.recv(65536)
            except OSError:
                break
            if not chunk:
                break
            size += len(chunk)
            if until is not None:
                data += chunk
                if until in data:
                    break
        return data

    def _claimed_ids(self, head: bytes) -> tuple[str, str]:
        """A known event and a whole delivery id from complete header lines, else "-".

        No signature was checked: they are a claim to match against GitHub's
        delivery list, never proof of a sender."""
        head = head.partition(b"\r\n\r\n")[0] + b"\r\n" if b"\r\n\r\n" in head \
            else head[:head.rfind(b"\r\n") + 2]  # drop a line that was cut short
        found = [match[1].decode() if match else "" for match in
                 (_BUSY_EVENT.search(head), _BUSY_DELIVERY.search(head))]
        return (found[0] if found[0] in self.known_events else "-",
                found[1] if _GUID.fullmatch(found[1]) else "-")

    def _refuse(self, request) -> None:
        status = "-"
        try:
            head = self._read_for(request, BUSY_SECONDS, 65536, b"\r\n\r\n")
            try:
                request.settimeout(BUSY_SECONDS)
                request.sendall(_BUSY_ANSWER)
                status = "503"
                request.shutdown(socket.SHUT_WR)
            except OSError:
                pass
            self.metrics.count("busy")
            event, delivery = self._claimed_ids(head)
            sys.stderr.write(f"github-ingress verdict=busy status={status} "
                             f"event={event} delivery={delivery} ids=unverified\n")
            # closing with unread input resets the connection and can lose the answer
            self._read_for(request, BUSY_SECONDS, MAX_BODY)
        finally:
            self.shutdown_request(request)
            self.refusals.release()

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            if not self.refusals.acquire(blocking=False):
                return self._refuse_now(request)
            try:
                threading.Thread(target=self._refuse, args=(request,), daemon=True).start()
            except RuntimeError:  # no thread available
                self.refusals.release()
                self._refuse_now(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()


class SourceAllowlist:
    """GitHub's webhook source ranges (api.github.com/meta "hooks"), read from a
    file a timer refreshes (`meta-refresh`), as a second layer behind HMAC.

    Behind Tailscale Funnel the TCP peer is always loopback; Funnel overwrites
    X-Forwarded-For with the real client address and marks the request with
    Tailscale-Funnel-Request. So the forwarded address is trusted ONLY from a
    loopback peer on a Funnel-marked request, and must be one bare address.
    Anything else has no provable origin and is refused. A missing, unreadable,
    empty or stale file refuses every request (fail closed)."""

    def __init__(self, path: Path, max_age: float = 2 * 86400, clock=time.time):
        self.path, self.max_age, self.clock = path, max_age, clock
        self.lock = threading.Lock()
        self._mtime: float | None = None
        self._nets: list = []
        self._fetched = 0.0

    def _load(self) -> None:
        try:
            mtime = self.path.stat().st_mtime
            if mtime == self._mtime:
                return
            doc = json.loads(self.path.read_text())
            nets = [ipaddress.ip_network(c, strict=False) for c in doc["hooks"]]
            fetched = float(doc["fetched_at"])
        except (OSError, ValueError, KeyError, TypeError):
            self._mtime, self._nets, self._fetched = None, [], 0.0
            return
        self._mtime, self._nets, self._fetched = mtime, nets, fetched

    def client(self, peer: str, headers) -> str | None:
        try:
            if not ipaddress.ip_address(peer).is_loopback:
                return peer
        except ValueError:
            return None
        if (headers.get_all("Tailscale-Funnel-Request") or []) != ["?1"]:
            return None
        forwarded = (headers.get_all("X-Forwarded-For") or [])
        if len(forwarded) != 1:
            return None
        return forwarded[0].strip()

    def verdict(self, peer: str, headers) -> str | None:
        """None when the source is allowed, else the refusal verdict."""
        with self.lock:
            self._load()
            age = self.clock() - self._fetched
            # A fetched_at in the future (clock skew, bad file) never ages out: refuse it.
            if not self._nets or age > self.max_age or age < -300:
                return "source_unknown"
            addr = self.client(peer, headers)
            try:
                ip = ipaddress.ip_address(addr) if addr else None
            except ValueError:
                ip = None
            if ip is None:
                return "source"
            return None if any(ip in n for n in self._nets if n.version == ip.version) else "source"


def refresh_meta(out: Path, *, fetch=None, clock=time.time) -> int:
    """Fetch api.github.com/meta and write {"fetched_at", "hooks"} atomically.
    Refuses (exit 2, file untouched) on any failure or an empty/invalid list,
    so a bad fetch never widens or empties the allowlist; staleness then
    fails the receiver closed."""
    import urllib.request
    if fetch is None:
        def fetch():
            req = urllib.request.Request("https://api.github.com/meta",
                                         headers={"Accept": "application/vnd.github+json",
                                                  "User-Agent": "camayoc-github-ingress"})
            with urllib.request.urlopen(req, timeout=30) as resp:
                return resp.read(1 << 20)
    try:
        hooks = json.loads(fetch())["hooks"]
        nets = [str(ipaddress.ip_network(c, strict=True)) for c in hooks]
    except Exception as exc:  # noqa: BLE001 - any failure leaves the old file in place
        sys.stderr.write(f"github-ingress meta-refresh refused: {type(exc).__name__}\n")
        return 2
    if not nets or not all(isinstance(c, str) for c in hooks):
        sys.stderr.write("github-ingress meta-refresh refused: empty hooks list\n")
        return 2
    data = json.dumps({"fetched_at": clock(), "hooks": nets}, sort_keys=True).encode()
    tmp = out.with_name(out.name + ".tmp")
    tmp.write_bytes(data)
    os.chmod(tmp, 0o644)
    os.replace(tmp, out)
    print(json.dumps({"outcome": "refreshed", "hooks": len(nets)}))
    return 0


def make_handler(spool: Spool, secret: bytes, repos: set[str], path: str, wake: threading.Event, *,
                 events: set[str] | None = None, max_body: int | None = None,
                 limiter: RejectLimiter | None = None, metrics: Metrics | None = None,
                 deadline: float | None = None, bodies: SeenBodies | None = None,
                 sources: SourceAllowlist | None = None, recruitment_inbox: bool = False,
                 max_pending: int | None = None, merge_superseded: bool = False):
    """The webhook handler. `events` is an optional explicit allowlist.

    `merge_superseded` lets the receiver supersede waiting run states when the
    delivery it just stored is the newest state of the same run and passed.

    `deadline` bounds one whole connection (headers, body, answer) in wall-clock
    seconds. The socket timeout alone bounds each read, so a client trickling one
    byte per read could hold a slot forever. When the deadline passes, the socket
    is shut down, the request is counted as rejected and nothing is spooled."""
    mapping, mapping_sha = load_mapping()
    merge = (dict(actor=CLIENT, repos=repos, mapping=mapping, mapping_sha=mapping_sha)
             if merge_superseded else None)
    cap = MAX_BODY if max_body is None else max_body
    # A deployment may raise the pending cap (disk, not correctness): at the cap
    # GitHub gets 503 and the delivery is lost, below it the drain only lags.
    if max_pending is not None and not 1 <= max_pending <= MAX_PENDING_CEILING:
        raise ValueError(f"max_pending must be between 1 and {MAX_PENDING_CEILING}")
    limiter = limiter or RejectLimiter()
    metrics = metrics or Metrics()
    budget = REQUEST_DEADLINE if deadline is None else deadline
    bodies = bodies if bodies is not None else SeenBodies()

    class Handler(BaseHTTPRequestHandler):
        server_version = "camayoc-github-ingress"
        sys_version = ""
        timeout = 10  # a slow client cannot hold a thread

        def _send(self, code: int, payload: dict | None = None) -> None:
            data = b"" if payload is None else json.dumps(payload, sort_keys=True).encode()
            self.send_response_only(code)
            self.send_header("Content-Length", str(len(data)))
            if data:
                self.send_header("Content-Type", "application/json")
            if code >= 400:
                self.send_header("Connection", "close")
                self.close_connection = True
            self.end_headers()
            if data:
                self.wfile.write(data)

        def _verdict(self, verdict: str, code: int, event: str = "", delivery: str = "",
                     payload: dict | None = None, *, ignored_action: str | None = None) -> None:
            if self.expired:
                return  # cut by the deadline: handle() records one deadline verdict, no answer
            self.answered = True
            if code >= 400 and verdict != "rate_limited":
                limiter.spend()
            metrics.record(verdict, (event, ignored_action) if ignored_action else None)
            ev = event if _EVENT.fullmatch(event or "") else "-"
            dl = delivery if _DELIVERY.fullmatch(delivery or "") else "-"
            sys.stderr.write(f"github-ingress verdict={verdict} status={code} event={ev} delivery={dl}\n")
            self._send(code, payload)

        def _spool_error(self, verdict: str, exc: sqlite3.Error) -> None:
            """A valid delivery whose insert failed. Counted once, before any answer: a lock
            wait can last as long as the deadline, which may pass at any point here. Expiry
            only suppresses the answer. Our own fault, so the rejection budget is not spent."""
            self.answered = True  # recorded here, so handle() adds no deadline verdict
            self.close_connection = True
            metrics.record(verdict)
            name = getattr(exc, "sqlite_errorname", type(exc).__name__)
            sys.stderr.write(f"github-ingress spool insert failed: {verdict} {name}\n")
            status = "-"
            try:
                if not self.expired:
                    self._send(503)
                    if not self.expired:
                        status = "503"
            finally:
                sys.stderr.write(f"github-ingress verdict={verdict} status={status} event=- delivery=-\n")

        def setup(self):
            super().setup()
            self.expired = False
            self.answered = False
            self.watchdog = threading.Timer(budget, self._expire)
            self.watchdog.daemon = True
            self.watchdog.start()

        def _expire(self):
            self.expired = True
            try:
                self.connection.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

        def handle(self):
            try:
                super().handle()
            except (OSError, ValueError):
                if not self.expired:
                    raise
            if self.expired and not self.answered:
                limiter.spend()
                metrics.record("deadline")
                # The cut can come before the signature check: the ids are a claim
                # to match against GitHub's delivery list, never proof of a sender.
                # It can also cut a header short: only a whole id or known event counts.
                headers = getattr(self, "headers", None)
                ev = (headers.get("X-GitHub-Event") if headers else None) or ""
                dl = (headers.get("X-GitHub-Delivery") if headers else None) or ""
                sys.stderr.write("github-ingress verdict=deadline status=- "
                                 f"event={ev if ev in mapping['events'] else '-'} "
                                 f"delivery={dl if _GUID.fullmatch(dl) else '-'} ids=unverified\n")

        def finish(self):
            self.watchdog.cancel()
            try:
                super().finish()
            except OSError:
                pass

        def log_message(self, fmt, *args):  # one verdict line per request instead; never the request line
            pass

        def log_error(self, fmt, *args):
            pass

        def send_error(self, code, message=None, explain=None):  # stdlib parse errors: bare, counted
            self._verdict("malformed", code if code in (400, 408, 414, 431) else 400)

        def _refuse_method(self) -> None:
            if limiter.exhausted():
                return self._verdict("rate_limited", 429)
            if self.path == path:
                return self._verdict("method", 405)
            return self._verdict("path", 404)

        do_GET = do_HEAD = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = do_TRACE = do_CONNECT = _refuse_method

        def do_POST(self):
            if limiter.exhausted():
                return self._verdict("rate_limited", 429)
            if self.path != path:
                return self._verdict("path", 404)
            if sources is not None:
                refused = sources.verdict(self.client_address[0], self.headers)
                if refused:
                    return self._verdict(refused, 403)
            if len(self.headers) > MAX_HEADERS:
                return self._verdict("headers", 431)
            try:
                length = int(self.headers.get("Content-Length", ""))
            except ValueError:
                return self._verdict("length", 411)
            if length < 0 or length > cap:
                return self._verdict("too_large", 413)
            body = self.rfile.read(length)
            if len(body) != length:
                return self._verdict("short_body", 400)
            if not verify_signature(secret, self.headers.get("X-Hub-Signature-256"), body):
                return self._verdict("signature", 401)
            event = self.headers.get("X-GitHub-Event", "")
            delivery = self.headers.get("X-GitHub-Delivery", "")
            if not _EVENT.fullmatch(event) or not _DELIVERY.fullmatch(delivery):
                return self._verdict("headers", 400)
            if events is not None and event not in events:
                return self._verdict("event", 400, event, delivery)
            if (self.headers.get("Content-Type") or "").split(";")[0].strip().lower() != "application/json":
                return self._verdict("content_type", 415, event, delivery)
            try:
                payload = json.loads(body)
            except ValueError:
                return self._verdict("json", 400, event, delivery)
            if event == "ping":
                return self._verdict("ping", 200, event, delivery, {"outcome": "pong"})
            full = (payload.get("repository") or {}).get("full_name") if isinstance(payload, dict) else None
            if full not in repos:
                return self._verdict("ignored", 202, event, delivery,
                                     {"outcome": "ignored", "reason": "repository not watched"})
            skip = receive_ignored(event, payload, mapping)
            full = MAX_PENDING if max_pending is None else max_pending
            if skip is None and (spool.pending() >= full or
                                 recruitment_inbox and spool.recruitment_pending() >= full):
                return self._verdict("spool_full", 503, event, delivery)
            if self.expired:
                return  # the deadline already closed this connection; spool nothing
            if spool.has(delivery):
                # A validly signed delivery id seen before is a replay: refused, never re-spooled.
                return self._verdict("replay", 409, event, delivery)
            claim = bodies.reserve(body)
            if claim is None:
                # The same signed body under a fresh delivery id: a captured replay.
                return self._verdict("replay_body", 409, event, delivery)
            if skip is not None:
                return self._verdict("ignored", 202, event, delivery,
                                     {"outcome": "ignored", "reason": skip, "delivery": delivery},
                                     ignored_action=payload["action"])
            merged: list[str] = []
            try:
                outcome = spool.add(delivery, event, payload, verified_webhook=recruitment_inbox,
                                    **({"merge": merge, "merged": merged} if merge else {}))
            except sqlite3.Error as exc:
                if not getattr(exc, "not_stored", False):
                    # The row may be stored. Keep the replay protection.
                    return self._spool_error("spool_uncertain", exc)
                # Proven absent: the sender's redelivery must not look like a replay.
                bodies.release(body, claim)
                return self._spool_error("spool_error", exc)
            if outcome != "accepted":
                # Stored before under this ID, so its body stays a known one.
                return self._verdict("replay", 409, event, delivery)
            if merged:
                metrics.count_merged(event, len(merged))
                for old in merged:
                    sys.stderr.write("github-ingress merged rule=superseded_run_state "
                                     f"event={event} delivery={old if _DELIVERY.fullmatch(old) else '-'}\n")
            wake.set()
            self._verdict("accepted", 202, event, delivery, {"outcome": outcome, "delivery": delivery})

    return Handler


def run_drain_loop(spool: Spool, *, actor: str, writer, repos: set[str], wake: threading.Event,
                   stop: threading.Event, period: float = 15.0, retain_days: float = RETAIN_DAYS,
                   spool_metrics_file: Path | None = None, batch_limit: int = 50,
                   node_limit: int = 0) -> None:
    while not stop.is_set():
        try:
            counts = drain_once(spool, actor=actor, writer=writer, repos=repos, batch_limit=batch_limit,
                                node_limit=node_limit)
            if counts:
                sys.stderr.write(f"github-ingress drain {json.dumps(counts, sort_keys=True)}\n")
            spool.purge(retain_days, time.time())
            publish_spool_metrics(spool, spool_metrics_file)
        except Exception as exc:  # noqa: BLE001 - the loop must survive one bad tick
            sys.stderr.write(f"github-ingress drain error {drain_diagnostic(exc)}\n")
        wake.wait(period)
        wake.clear()


# ---- poller -----------------------------------------------------------------

class GhTransport:
    """GET through `gh api -i`: gh holds the credential, nothing here reads it."""

    def get(self, path: str, etag: str | None = None) -> tuple[int, dict, bytes]:
        cmd = ["gh", "api", "-i", path]
        if etag:
            cmd[3:3] = ["-H", f"If-None-Match: {etag}"]
        proc = subprocess.run(cmd, capture_output=True, timeout=60, check=False)
        return parse_http(proc.stdout)


def parse_http(raw: bytes) -> tuple[int, dict, bytes]:
    head, sep, body = raw.partition(b"\r\n\r\n")
    if not sep:
        head, sep, body = raw.partition(b"\n\n")
    lines = head.decode("latin-1").splitlines()
    if not lines or not lines[0].startswith("HTTP/"):
        return 0, {}, b""
    status = int(lines[0].split()[1])
    headers = {}
    for line in lines[1:]:
        name, _, value = line.partition(":")
        headers[name.strip().lower()] = value.strip()
    return status, headers, body


class RateLimited(Exception):
    """GitHub said stop (403/429): the cycle ends and a backoff is persisted."""


class Unavailable(Exception):
    """This cycle cannot make the request (budget spent, transient error)."""


class Poller:
    """Budgeted, ETag'd reads of the Events API and Actions runs into the spool.

    A 403 or 429 ends the cycle at once and persists `backoff_until` (from
    Retry-After, else x-ratelimit-reset when remaining is 0, else exponential),
    and no call at all is made until it passes. A trimmed Events API object is
    spooled as `hydrate`; its fetch is retried with attempts and backoff, and
    only a real 404/410 lets it through unhydrated (to be quarantined)."""

    def __init__(self, spool: Spool, transport, repos: list[str], *, budget_per_hour: int = 300,
                 reserve: int = 1000, mapping: tuple[dict, str] | None = None,
                 observe_mergeability: bool = False):
        self.spool, self.transport, self.repos = spool, transport, repos
        self.budget, self.reserve = budget_per_hour, reserve
        self.mapping, self.sha = mapping or load_mapping()
        self.poll_interval = 60
        self.observe_mergeability = observe_mergeability

    def _back_off(self, now: float, headers: dict, receipt: dict) -> None:
        retry_after = headers.get("retry-after", "")
        reset = headers.get("x-ratelimit-reset", "")
        n = int(self.spool.get_state("backoff_n"))
        if retry_after.isdigit():
            until = now + int(retry_after)
        elif headers.get("x-ratelimit-remaining") == "0" and reset.isdigit():
            until = float(reset)
        else:
            until = now + min(60 * 2 ** n, 3600)
        until = max(until, now + 1)
        self.spool.set_state("backoff_until", until)
        self.spool.set_state("backoff_n", n + 1)
        receipt["rate_limited"] = until

    def _get(self, path: str, now: float, receipt: dict, *, etag_key: str | None = None,
             counted: bool = True) -> tuple[int, dict, bytes]:
        if counted and not self.spool.spend(now, self.budget):
            receipt["over_budget"] = True
            raise Unavailable("hourly budget spent")
        status, headers, body = self.transport.get(path, self.spool.etag(etag_key) if etag_key else None)
        if counted:
            receipt["requests"] = receipt.get("requests", 0) + 1
        if headers.get("x-poll-interval", "").isdigit():
            self.poll_interval = max(self.poll_interval, int(headers["x-poll-interval"]))
        if status in (403, 429):
            self._back_off(now, headers, receipt)
            raise RateLimited(f"{path}: HTTP {status}")
        return status, headers, body

    def _json(self, path: str, now: float, receipt: dict, *, etag_key: str | None = None):
        """Parsed body, "304", or None (an error, recorded in the receipt)."""
        status, headers, body = self._get(path, now, receipt, etag_key=etag_key)
        if status == 304:
            receipt["not_modified"] = receipt.get("not_modified", 0) + 1
            return "304"
        if status != 200:
            receipt.setdefault("errors", []).append(f"{path}: HTTP {status}")
            return None
        try:
            parsed = json.loads(body)
        except ValueError:
            receipt.setdefault("errors", []).append(f"{path}: body is not JSON")
            return None
        if etag_key and headers.get("etag"):
            self.spool.set_etag(etag_key, headers["etag"])
        return parsed

    def _repo(self, full: str, now: float, receipt: dict) -> dict | None:
        cached = self.spool.repo(full)
        if cached:
            return cached
        got = self._json(f"/repos/{full}", now, receipt)
        if isinstance(got, dict) and got.get("node_id"):
            keep = {k: got.get(k) for k in ("id", "node_id", "name", "full_name", "html_url", "default_branch")}
            self.spool.set_repo(full, keep)
            return keep
        return None

    def normalize(self, ev: dict, repo: dict) -> tuple[str, dict] | None:
        """One Events API event -> (webhook event name, webhook-shaped payload).
        Objects the Events API trims are named in `_hydrate` for a later fetch."""
        api = self.mapping["events_api"]
        event = api["types"].get(ev.get("type"))
        if event is None:
            return None
        raw = ev.get("payload") or {}
        sender = {"login": (ev.get("actor") or {}).get("login")}
        if event == "push":
            return event, {"ref": raw.get("ref"), "before": raw.get("before"), "after": raw.get("head"),
                           "repository": repo, "sender": sender}
        payload = dict(raw)
        if "action" in payload:
            payload["_raw_action"] = payload["action"]
            payload["action"] = api["actions"].get(ev["type"], {}).get(payload["action"], payload["action"])
        payload["repository"] = repo
        payload["sender"] = sender
        pr = payload.get("pull_request")
        if isinstance(pr, dict) and not pr.get("node_id") and isinstance(pr.get("url"), str):
            payload["_hydrate"] = {"pull_request": pr["url"]}
        return event, payload

    @staticmethod
    def _apply(event: str, payload: dict, key: str, full: dict) -> None:
        trimmed = payload.get(key) or {}
        if event != "pull_request" or payload.get("action") == "observed":
            # A sighting describes the PR as fetched, so its fetched state stands.
            payload[key] = full
            return
        # The fetched object is the PR NOW; the event's own head/base and action
        # decide the state it left at the event.
        full = dict(full)
        for side in ("head", "base"):
            if isinstance(trimmed.get(side), dict):
                full[side] = {**(full.get(side) or {}), **trimmed[side]}
        full.pop("draft", None)
        action = payload.get("action")
        full["state"] = "closed" if action == "closed" else ("open" if action in ("opened", "reopened") else full.get("state"))
        full["merged"] = payload.get("_raw_action") == "merged"
        payload[key] = full

    def hydrate_due(self, now: float, receipt: dict) -> None:
        cache: dict[str, object] = {}
        for delivery, event, raw, attempts in self.spool.due_hydration(now):
            payload = json.loads(raw)
            try:
                for key, url in (payload.get("_hydrate") or {}).items():
                    if url not in cache:
                        if not url.startswith(API + "/"):
                            cache[url] = "gone"
                        else:
                            status, _, body = self._get(url[len(API):], now, receipt)
                            if status == 200:
                                cache[url] = json.loads(body)
                                receipt["hydrated"] = receipt.get("hydrated", 0) + 1
                            elif status in (404, 410):
                                cache[url] = "gone"
                            else:
                                cache[url] = Unavailable(f"{url}: HTTP {status}")
                    if isinstance(cache[url], Unavailable):
                        raise cache[url]  # one failed fetch defers every event naming it
                    if cache[url] != "gone":
                        self._apply(event, payload, key, cache[url])
            except (Unavailable, ValueError) as exc:
                self.spool.retry(delivery, attempts, now, f"hydration: {exc}")
                receipt["hydration_retry"] = receipt.get("hydration_retry", 0) + 1
                if isinstance(exc, Unavailable) and receipt.get("over_budget"):
                    break
                continue
            except RateLimited:
                self.spool.retry(delivery, attempts, now, "hydration: rate limited")
                raise
            payload.pop("_hydrate", None)
            payload.pop("_raw_action", None)
            self.spool.hydrated(delivery, payload)  # gone objects stay trimmed: drain quarantines

    def cycle(self, now: float | None = None) -> dict:
        now = time.time() if now is None else now
        receipt: dict = {"at": now}
        until = self.spool.get_state("backoff_until")
        if now < until:
            receipt["skipped"] = f"backoff until {until:.0f}"
            return receipt
        try:
            status, _, body = self._get("/rate_limit", now, receipt, counted=False)  # free
            try:
                remaining = json.loads(body)["resources"]["core"]["remaining"] if status == 200 else None
            except (ValueError, KeyError, TypeError):
                remaining = None
            receipt["remaining"] = remaining
            if remaining is None or remaining < self.reserve:
                receipt["skipped"] = "rate limit unknown" if remaining is None else "below reserve"
                return receipt
            for full in self.repos:
                try:
                    self._poll_repo(full, now, receipt)
                except Unavailable:
                    break
            try:
                self.hydrate_due(now, receipt)
            except Unavailable:
                pass
        except RateLimited:
            return receipt
        self.spool.set_state("backoff_n", 0)
        return receipt

    def _spool(self, delivery: str, event: str, payload: dict, now: float, receipt: dict,
               occurred_at: str | None = None) -> None:
        state = "hydrate" if payload.get("_hydrate") else "pending"
        outcome = self.spool.add(delivery, event, payload, occurred_at=occurred_at, now=now, state=state)
        receipt[outcome] = receipt.get(outcome, 0) + 1

    def _poll_repo(self, full: str, now: float, receipt: dict) -> None:
        repo = self._repo(full, now, receipt)
        if repo is None:
            receipt.setdefault("errors", []).append(f"{full}: repository unknown")
            return
        page = self._json(f"/repos/{full}/events?per_page=100", now, receipt, etag_key=f"events:{full}")
        if isinstance(page, list):
            for ev in sorted(page, key=lambda e: (e.get("created_at") or "", e.get("id") or "")):
                delivery = f"poll:{ev.get('id')}"
                if not ev.get("id") or self.spool.has(delivery):
                    continue
                shaped = self.normalize(ev, repo)
                if shaped is not None:
                    self._spool(delivery, shaped[0], shaped[1], now, receipt, occurred_at=ev.get("created_at"))
        self._sweep_open_prs(full, repo, now, receipt)
        runs = self._json(f"/repos/{full}/actions/runs?per_page=20", now, receipt, etag_key=f"runs:{full}")
        if isinstance(runs, dict):
            for run in runs.get("workflow_runs") or []:
                action = {"completed": "completed", "in_progress": "in_progress"}.get(run.get("status"), "requested")
                delivery = f"poll:run:{run.get('id')}:{run.get('run_attempt')}:{run.get('status')}:{run.get('conclusion')}"
                if self.spool.has(delivery):
                    continue
                payload = {"action": action, "workflow_run": run, "repository": repo,
                           "sender": {"login": (run.get("triggering_actor") or run.get("actor") or {}).get("login")}}
                self._spool(delivery, "workflow_run", payload, now, receipt)


    def _sweep_open_prs(self, full: str, repo: dict, now: float, receipt: dict) -> None:
        """Record every open PR, including one with no recent event (aegis-xxoa.5).

        The Events API only reaches the last ~100 events, so a quiet open PR is
        never seen there. One ETag'd list call per repo per cycle spools each open
        PR as a `pull_request.observed` sighting, deduplicated on its node id,
        head, state and update time. A PR that was open at the last full sweep and
        is missing now is fetched once (hydration) and recorded as it is: closed,
        merged or still open. A list of a full page is TRUNCATED: it adds sightings
        but never lets an absence count, so no PR is ever presumed closed."""
        page = self._json(f"/repos/{full}/pulls?state=open&per_page={OPEN_PAGE}", now, receipt,
                          etag_key=f"pulls-open:{full}")
        if page == "304" and self.observe_mergeability:
            # Base changes need not invalidate the open-list ETag. Detail
            # checks use retained identities and the same budget and backoff.
            for node, (_, number, _) in self.spool.open_prs(full).items():
                self._observe_pr(full, repo, node, number, now, receipt)
            return
        if not isinstance(page, list):
            return  # 304 (unchanged), or an error already in the receipt
        seen: dict[str, tuple] = {}
        complete = True
        for pr in page:
            if not isinstance(pr, dict):
                receipt["malformed_prs"] = receipt.get("malformed_prs", 0) + 1
                complete = False
                continue
            node, url = pr.get("node_id"), pr.get("url")
            if not isinstance(node, str) or not isinstance(url, str):
                complete = False
                continue
            if node in seen:
                complete = False
                continue  # a duplicate page row cannot establish a complete sweep
            seen[node] = (url, pr.get("number"), pr.get("updated_at"))
            if self.observe_mergeability:
                self._observe_pr(full, repo, node, pr.get("number"), now, receipt)
                continue
            head = (pr.get("head") or {}).get("sha")
            delivery = f"poll:pr-open:{node}:{head}:{pr.get('updated_at')}"
            if not self.spool.has(delivery):
                payload = {"action": "observed", "pull_request": pr, "repository": repo, "sender": None}
                self._spool(delivery, "pull_request", payload, now, receipt)
        if not complete or len(page) >= OPEN_PAGE:
            receipt.setdefault("truncated", []).append(full)
            return
        for node, (url, number, updated) in self.spool.open_prs(full).items():
            if node in seen:
                continue
            delivery = f"poll:pr-gone:{node}:{updated}"
            if not self.spool.has(delivery):
                trimmed = {"node_id": node, "url": url, "number": number}
                payload = {"action": "observed", "pull_request": trimmed, "repository": repo,
                           "sender": None, "_hydrate": {"pull_request": url}}
                self._spool(delivery, "pull_request", payload, now, receipt)
        self.spool.set_open_prs(full, seen)


    def _observe_pr(self, full, repo, node, number, now, receipt):
        if type(number) is not int or number < 1:
            receipt["malformed_prs"] = receipt.get("malformed_prs", 0) + 1
            return
        pr = self._json(f"/repos/{full}/pulls/{number}", now, receipt)
        if (not isinstance(pr, dict) or pr.get("node_id") != node
                or pr.get("number") != number):
            receipt.setdefault("errors", []).append(f"{full}#{number}: PR detail identity unknown")
            return
        head, base = pr.get("head"), pr.get("base")
        if not isinstance(head, dict) or not isinstance(base, dict):
            receipt.setdefault("errors", []).append(f"{full}#{number}: head/base unknown")
            return
        state_key = _digest(head.get("sha"), base.get("sha"), base.get("ref"), pr.get("state"),
                            pr.get("merged"), pr.get("updated_at"), pr.get("draft"),
                            pr.get("mergeable"), pr.get("mergeable_state"))
        payload = {"action": "observed", "pull_request": pr, "repository": repo, "sender": None}
        outcome = self.spool.observe_pr(full, node, state_key, payload, now)
        receipt[outcome] = receipt.get(outcome, 0) + 1


# ---- CLI --------------------------------------------------------------------

def _replay(directory: Path, *, actor: str, writer, spool: Spool) -> dict:
    """Recorded deliveries ({headers, body}) through the spool and drain."""
    for path in sorted(directory.glob("*.json")):
        rec = json.loads(path.read_text())
        spool.add(rec["headers"]["X-GitHub-Delivery"], rec["headers"]["X-GitHub-Event"], rec["body"])
    return drain_once(spool, actor=actor, writer=writer)


def _read_index_progress(spool: Spool) -> dict | None:
    """Index progress for the log and the gauges; None when it cannot be read."""
    try:
        return spool.index_progress(time.time())
    except Exception as exc:  # a report must not stop the drain
        sys.stderr.write(f"github-ingress index progress unknown: {type(exc).__name__}\n")
        return None


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv

    class Parser(argparse.ArgumentParser):
        def error(self, message):
            # argparse can echo unrecognized arguments, including private selectors.
            if argv[:1] == ["requeue"] and any(arg.split("=", 1)[0] == "--ids" for arg in argv):
                message = "invalid requeue arguments"
            super().error(message)

    ap = Parser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    m = sub.add_parser("map", help="one payload -> /episode body")
    m.add_argument("event")
    m.add_argument("input", type=Path)
    m.add_argument("--actor", required=True)
    r = sub.add_parser("replay", help="recorded deliveries through spool and drain")
    r.add_argument("directory", type=Path)
    r.add_argument("--actor", required=True)
    r.add_argument("--spool", default=":memory:")
    r.add_argument("--post", action="store_true")
    s = sub.add_parser("serve", help="webhook receiver + drain")
    s.add_argument("--listen", default="127.0.0.1:3040")
    s.add_argument("--path", default="/hooks/github")
    s.add_argument("--secret-file", type=Path, required=True)
    s.add_argument("--recruitment-inbox", action="store_true",
                   help="append verified webhook recruitment wakes (off until separate drain is installed)")
    s.add_argument("--no-drain", action="store_true",
                   help="receive and spool only; hold no Quipu credential (run `drain --loop` separately)")
    s.add_argument("--max-body", type=int, default=MAX_BODY, help="bytes; larger bodies get 413 unread")
    s.add_argument("--max-concurrent", type=int, default=MAX_CONCURRENT)
    s.add_argument("--max-pending", type=int, default=MAX_PENDING,
                   help=f"pending deliveries before the receiver answers 503 (1..{MAX_PENDING_CEILING})")
    s.add_argument("--merge-superseded", action="store_true",
                   help="supersede a waiting run state at receive when a newer passed one of the same run arrives "
                        "(default: off; receiver and drain must run the same release)")
    s.add_argument("--request-deadline", type=float, default=REQUEST_DEADLINE,
                   help="seconds for one whole request (headers, body, answer)")
    s.add_argument("--metrics-file", type=Path, help="node_exporter textfile for verdict counters")
    s.add_argument("--source-allowlist", type=Path,
                   help="meta-refresh output; refuse (403) any request not from GitHub's hook ranges")
    s.add_argument("--source-max-age", type=float, default=2 * 86400,
                   help="seconds; an older allowlist refuses every request")
    mr = sub.add_parser("meta-refresh", help="write GitHub's webhook source ranges for --source-allowlist")
    mr.add_argument("--out", type=Path, required=True)
    p = sub.add_parser("poll", help="budgeted poller + drain")
    p.add_argument("--budget-per-hour", type=int, default=300)
    p.add_argument("--reserve", type=int, default=1000)
    p.add_argument("--interval", type=int, default=60)
    p.add_argument("--once", action="store_true")
    p.add_argument("--observe-mergeability", action="store_true",
                   help="read PR detail snapshots through the existing request budget")
    for cmd in (s, p):
        cmd.add_argument("--spool", required=True)
        cmd.add_argument("--repo", action="append", required=True, help="owner/name; repeat")
        cmd.add_argument("--actor", required=True)
        cmd.add_argument("--dry-run", action="store_true", help="print episodes instead of posting")
        cmd.add_argument("--retain-days", type=float, default=RETAIN_DAYS)
    d = sub.add_parser("drain", help="one drain pass over the spool, or a loop of them")
    d.add_argument("--spool", required=True)
    d.add_argument("--actor", required=True)
    output = d.add_mutually_exclusive_group()
    output.add_argument("--post", action="store_true")
    output.add_argument("--preview-coalescing", action="store_true",
                        help="read-only count of superseded candidates across the spool, then exit")
    d.add_argument("--repo", action="append", help="owner/name; repeat (default: every repository)")
    d.add_argument("--loop", type=float, metavar="SECONDS",
                   help="keep draining every SECONDS, purging past --retain-days")
    d.add_argument("--retain-days", type=float, default=RETAIN_DAYS)
    for cmd in (s, p, d):
        cmd.add_argument("--write-node-limit", type=int, default=0,
                         help="most nodes in one merged /episode write; 0 = no limit (default)")
        cmd.add_argument("--batch-limit", type=int, default=50,
                         help=f"due deliveries per pass and at most per write (1..{MAX_PENDING}; default: 50)")
        cmd.add_argument("--spool-metrics-file", type=Path,
                         help="separate node_exporter textfile for quarantine count and freshness")
        cmd.add_argument("--spool-group-shared", action="store_true",
                         help="spool files 0660, for a receiver and a drain that run as different users")
    st = sub.add_parser("status", help="spool counts by state")
    st.add_argument("--spool", required=True)
    rq = sub.add_parser("requeue", allow_abbrev=False,
                        help="preview or release matching quarantines in bounded batches")
    rq.add_argument("--spool", required=True)
    rq.add_argument("--reason-like", required=True, help="literal, case-sensitive reason substring")
    selection = rq.add_mutually_exclusive_group(required=True)
    selection.add_argument("--ids", nargs="+", action="extend", metavar="UUID",
                           help=f"exact delivery UUIDs (1..{MAX_REQUEUE_IDS})")
    selection.add_argument("--limit", type=int, help="oldest deliveries to select (1..5000)")
    rq.add_argument("--spool-group-shared", action="store_true")
    mode = rq.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true", help="write the selected batch (default: preview)")
    mode.add_argument("--dry-run", action="store_true", help="explicit preview; writes nothing")
    args = ap.parse_args(argv)
    if args.cmd == "requeue":
        if not args.reason_like.strip():
            ap.error("--reason-like must not be empty or whitespace")
        if args.limit is not None and not 1 <= args.limit <= 5000:
            ap.error("--limit must be between 1 and 5000")
        try:
            if args.ids is not None:
                _validate_requeue_ids(args.ids)
            spool = Spool(args.spool, group_shared=args.spool_group_shared, read_only=not args.apply)
            try:
                receipt = spool.requeue(args.reason_like, args.limit, ids=args.ids, apply=args.apply)
            finally:
                spool.conn.close()
        except (ValueError, sqlite3.Error, OSError):
            if args.ids is None:
                raise
            ap.exit(1, "exact requeue refused\n")
        print(json.dumps(receipt, sort_keys=True))
        return 0
    if hasattr(args, "batch_limit") and not 1 <= args.batch_limit <= MAX_PENDING:
        ap.error(f"--batch-limit must be between 1 and {MAX_PENDING}")
    if getattr(args, "write_node_limit", 0) < 0:
        ap.error("--write-node-limit must not be negative")

    if args.cmd == "map":
        try:
            body, _ = episode_for(args.event, json.loads(args.input.read_text()), actor=args.actor)
        except Ignored as exc:
            print(json.dumps({"outcome": "ignored", "reason": str(exc)}))
            return 0
        except (Quarantined, ValueError) as exc:
            print(json.dumps({"outcome": "quarantined", "input": str(args.input), "error": str(exc)}))
            return 2
        print(json.dumps(body, sort_keys=True))
        return 0
    if args.cmd == "replay":
        counts = _replay(args.directory, actor=args.actor, writer=Writer() if args.post else print_writer,
                         spool=Spool(args.spool))
        print(json.dumps({"replay": counts}, sort_keys=True))
        return 0
    if args.cmd == "meta-refresh":
        return refresh_meta(args.out)
    if args.cmd == "status":
        print(json.dumps(Spool(args.spool).counts(), sort_keys=True))
        return 0
    if args.cmd == "drain":
        for full in args.repo or []:
            if not _REPO.match(full):
                ap.error(f"--repo {full!r} is not owner/name")
        repos = set(args.repo) if args.repo else None
        if args.preview_coalescing:
            spool = Spool(args.spool, read_only=True)
            try:
                mapping, sha = load_mapping()
                spool.conn.execute("BEGIN")
                plan = spool.supersession_plan(time.time(), actor=args.actor, repos=repos,
                                               mapping=mapping, mapping_sha=sha)
                print(json.dumps({"pending": spool.counts().get("pending", 0), "would_supersede": len(plan)}))
            finally:
                spool.conn.close()
            return 0
        spool = Spool(args.spool, group_shared=args.spool_group_shared)
        writer = Writer() if args.post else print_writer
        while True:
            try:
                counts = drain_once(spool, actor=args.actor, writer=writer, repos=repos,
                                    batch_limit=args.batch_limit, node_limit=args.write_node_limit)
            except Exception as exc:
                sys.stderr.write(f"github-ingress drain error {drain_diagnostic(exc)}\n")
                return 1
            # A pass that ended inside the index wrote nothing and called no store.
            # The pass itself says so; the progress read below is only a report.
            building = bool(counts.get("coalescing"))
            index = _read_index_progress(spool) if building else {}
            print(json.dumps({**counts, "index": index or "unknown"} if building else counts, sort_keys=True),
                  flush=True)
            if args.loop is not None:
                spool.purge(args.retain_days, time.time())
            if index is not None:  # unknown: keep the prior snapshot, its timestamp shows its age
                publish_spool_metrics(spool, args.spool_metrics_file, index=index)
            if args.loop is None:
                return 0
            pause = max(args.loop, 1.0)
            # Only the index may go on early. Every pass that could write keeps the
            # full pause after it, so two writing passes are never closer than --loop.
            time.sleep(min(pause, INDEX_PAUSE_SECONDS) if building else pause)

    for full in args.repo:
        if not _REPO.match(full):
            ap.error(f"--repo {full!r} is not owner/name")
    spool = Spool(args.spool, group_shared=args.spool_group_shared)
    repos = set(args.repo)
    writer = print_writer if args.dry_run else Writer()
    wake, stop = threading.Event(), threading.Event()
    if args.cmd == "serve":
        if args.spool_metrics_file and (args.no_drain or (args.metrics_file and
                args.spool_metrics_file.resolve() == args.metrics_file.resolve())):
            ap.error("--spool-metrics-file needs an active drain and a separate receiver textfile")
        secret = read_secret(args.secret_file)
        if not secret:
            sys.stderr.write("github-ingress: secret file empty or unreadable; every delivery will be refused\n")
        host, _, port = args.listen.rpartition(":")
        if args.max_body < 1 or args.max_concurrent < 1 or not 0 < args.request_deadline <= 60:
            ap.error("--max-body and --max-concurrent must be positive; --request-deadline in (0, 60]")
        if not 1 <= args.max_pending <= MAX_PENDING_CEILING:
            ap.error(f"--max-pending must be between 1 and {MAX_PENDING_CEILING}")
        metrics = Metrics(args.metrics_file)
        metrics.record("started")
        server = LimitedServer((host or "127.0.0.1", int(port)),
                               make_handler(spool, secret, repos, args.path, wake, max_body=args.max_body,
                                            metrics=metrics, deadline=args.request_deadline,
                                            recruitment_inbox=args.recruitment_inbox,
                                            max_pending=args.max_pending,
                                            merge_superseded=args.merge_superseded,
                                            sources=(SourceAllowlist(args.source_allowlist, args.source_max_age)
                                                     if args.source_allowlist else None)),
                               max_concurrent=args.max_concurrent, metrics=metrics)
        if not args.no_drain:
            worker = threading.Thread(target=run_drain_loop, daemon=True, kwargs=dict(
                spool=spool, actor=args.actor, writer=writer, repos=repos, wake=wake, stop=stop,
                retain_days=args.retain_days, spool_metrics_file=args.spool_metrics_file,
                batch_limit=args.batch_limit, node_limit=args.write_node_limit))
            worker.start()
        try:
            server.serve_forever()
        finally:
            stop.set()
            wake.set()
        return 0
    poller = Poller(spool, GhTransport(), args.repo, budget_per_hour=args.budget_per_hour,
                    reserve=args.reserve, observe_mergeability=args.observe_mergeability)
    while True:
        receipt = poller.cycle()
        receipt["drain"] = drain_once(spool, actor=args.actor, writer=writer, repos=repos, batch_limit=args.batch_limit,
                                node_limit=args.write_node_limit)
        spool.purge(args.retain_days, time.time())
        publish_spool_metrics(spool, args.spool_metrics_file)
        print(json.dumps(receipt, sort_keys=True), flush=True)
        if args.once:
            return 0
        time.sleep(max(args.interval, poller.poll_interval))


if __name__ == "__main__":
    raise SystemExit(main())
