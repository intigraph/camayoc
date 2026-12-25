#!/usr/bin/env python3
"""Quarantine planes: register them, label them, and route writes by sourceKind.

This is camayoc-s0h's implementation. Until now the planes in
`docs/design/ingress.md` §2 were a table: an `inferred`-tagged node landed in
exactly the same graph an `observed` one did, and quarantine was skill
discipline plus a string.

**The ordering here is the whole point and it is not a preference.** Registering
the planes without labelling them produces separate graphs that every query
still reads at equal trust — the *appearance* of quarantine without the
substance, which is worse than none because it is unfalsifiable from the
outside. So `ensure_planes` does both or neither, and `plane_for` refuses to
route a write into a plane that has not been labelled.

Requires the quipu routes added for this bead: `POST /graph/create` and
`POST /graph/label`. Against an older quipu both 404 and this reports the plane
as UNAVAILABLE rather than silently writing to ROOT — the failure mode being
guarded against is precisely a routing layer that looks implemented and is not.

Usage:
    python3 scripts/planes.py ensure          # register + label all planes
    python3 scripts/planes.py status          # what exists, what is labelled
    python3 scripts/planes.py plane observed  # the graph IRI for a sourceKind
"""

from __future__ import annotations

try:
    import quipu_auth
except ModuleNotFoundError:
    from scripts import quipu_auth

import argparse
import errno
import http.client
import json
import os
import re
import socket
import sys
import urllib.error
import urllib.request
import urllib.parse
from pathlib import Path

SERVER = os.environ.get("QUIPU_SERVER", "http://localhost:3030").rstrip("/")
# Explicit in-process override used by callers that load a selected token file.
# Ambient credentials are resolved for each request, including file rotation.
AUTH = None


def auth_token() -> str | None:
    """Resolve environment, explicit file and canonical credentials without legacy fallback."""
    try:
        return quipu_auth.token(AUTH) or None
    except (OSError, UnicodeError, ValueError):
        raise PlaneError("Unreadable or invalid bearer credential; " + quipu_auth.HELP) from None

#: The namespace planes live under. A parameter, never a hardcoded hostname —
#: camayoc's own convention (CLAUDE.md).
PLANE_NS = os.environ.get("CAMAYOC_PLANE_NS", "https://camayoc.local/plane/")

#: The trust chain these ranks are comparable within. A rank without its chain
#: is not comparable, which is why quipu's label API demands both.
TRUST_CHAIN = f"{PLANE_NS}chain/provenance"

#: The planes, exactly as `docs/design/ingress.md` §2 defines them.
#:
#: `rank` orders them within TRUST_CHAIN: higher is more trusted. The gap
#: between declared/records (30, 20) and inferred (0) is deliberate — a
#: promotion out of quarantine should have to cross visible distance, not
#: increment.
PLANES: dict[str, dict] = {
    "crew:records": {
        "iri": f"{PLANE_NS}crew/records",
        "contents": "task lifecycle, decisions, outcomes",
        "source_kinds": ["observed"],
        "rank": 20,
        "trust_iri": f"{PLANE_NS}trust/high",
        "data_kind": "knowledge",
    },
    "crew:declared": {
        "iri": f"{PLANE_NS}crew/declared",
        "contents": "conventions, directives, standing human decisions",
        "source_kinds": ["declared"],
        "rank": 30,
        "trust_iri": f"{PLANE_NS}trust/human-root",
        "data_kind": "knowledge",
    },
    "crew:inferred": {
        "iri": f"{PLANE_NS}crew/inferred",
        "contents": "model-written summaries, diagnoses, lessons",
        "source_kinds": ["inferred"],
        "rank": 0,
        "trust_iri": f"{PLANE_NS}trust/low",
        "data_kind": "knowledge",
    },
}

#: sourceKind -> plane key. The routing table, derived from PLANES so the two
#: cannot disagree.
ROUTES: dict[str, str] = {
    kind: name for name, spec in PLANES.items() for kind in spec["source_kinds"]
}


#: Bytes kept of an error answer. A shape refusal names its constraint and node
#: at about 250, and a caller that stores 500 characters still keeps all of it.
ERROR_BODY_LIMIT = 400


class PlaneError(RuntimeError):
    """A plane operation failed. Never swallowed into a silent ROOT write.

    ``transport`` is set only by ``_post`` for a failure of the request itself
    after it was sent ("timeout", "server_error" or "connection"): the store may
    or may not have applied it. Failures before the send leave it ``None``.
    """

    transport: str | None = None


#: http.client failures raised while READING a response, i.e. after the send.
_RESPONSE_FAILURES = (http.client.IncompleteRead, http.client.BadStatusLine,
                      http.client.LineTooLong, http.client.UnknownProtocol,
                      http.client.UnknownTransferEncoding)


class _TrackedHTTPConnection(http.client.HTTPConnection):
    """Records, per request, that the connection was established (aegis-4fl.6)."""

    def __init__(self, *args, tracker=None, **kwargs):
        super().__init__(*args, **kwargs)
        self._tracker = tracker

    def connect(self):
        super().connect()
        if self._tracker is not None:
            self._tracker["established"] = True


class _TrackedHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, *args, tracker=None, **kwargs):
        super().__init__(*args, **kwargs)
        self._tracker = tracker

    def connect(self):
        super().connect()  # TCP and TLS handshake both complete before marking
        if self._tracker is not None:
            self._tracker["established"] = True


def _never_sent(reason) -> bool:
    """A URLError reason that proves no byte of the request left this client."""
    if isinstance(reason, str):
        return True
    if isinstance(reason, (ConnectionRefusedError, socket.gaierror)):
        return True
    return isinstance(reason, OSError) and reason.errno in (
        errno.ENETUNREACH, errno.EHOSTUNREACH, errno.EADDRNOTAVAIL)


_REAL_URLOPEN = urllib.request.urlopen


def _open(req, tracker, timeout=15):
    """urlopen through connections that report connect completion into ``tracker``.

    If urlopen has been interposed (a test's network guard or fake, or other
    instrumentation), defer to it: it must keep intercepting every request.
    Connect completion is then UNKNOWN (None), which classifies conservatively."""
    if urllib.request.urlopen is not _REAL_URLOPEN:
        return urllib.request.urlopen(req, timeout=timeout)
    tracker["established"] = False
    class HTTP(urllib.request.HTTPHandler):
        def http_open(self, request):
            return self.do_open(lambda *a, **k: _TrackedHTTPConnection(*a, tracker=tracker, **k), request)

    class HTTPS(urllib.request.HTTPSHandler):
        def https_open(self, request):
            return self.do_open(lambda *a, **k: _TrackedHTTPSConnection(*a, tracker=tracker, **k), request,
                                context=self._context)
    return urllib.request.build_opener(HTTP(), HTTPS()).open(req, timeout=timeout)


def _transport(exc: PlaneError, kind: str) -> PlaneError:
    exc.transport = kind
    return exc


_UNSAFE_HEADER = re.compile(r"[^\x21-\x7e ]")


def provenance_headers(client: str, env=None) -> dict[str, str]:
    """Structured write provenance (aegis-7zp4rc): X-Quipu-Agent, -Harness,
    -Model, -Session, -Host, filled from facts the environment holds, never
    typed by an agent. The same header contract as the stack's other writers:

    1. explicit QUIPU_AGENT / QUIPU_HARNESS / QUIPU_MODEL / QUIPU_SESSION / QUIPU_HOST;
    2. an agent session when one is running this script (SHANTY_AGENT,
       CLAUDECODE / CODEX_HOME, selected harness session ID, SHANTY_MODEL);
    3. otherwise the producer names itself: agent = its client label, harness = cron.

    Codex uses CODEX_SESSION_ID then CODEX_THREAD_ID; Claude uses
    CLAUDE_CODE_SESSION_ID. A field that cannot be filled is omitted, never guessed. Values are
    single-line printable ASCII, at most 128 characters: no header injection."""
    env = os.environ if env is None else env
    in_session = env.get("CLAUDECODE") == "1" or bool(env.get("CODEX_HOME"))
    harness = env.get("QUIPU_HARNESS") or (
        "claude" if env.get("CLAUDECODE") == "1" else "codex" if env.get("CODEX_HOME") else "cron")
    session = env.get("QUIPU_SESSION") or (
        (env.get("CODEX_SESSION_ID") or env.get("CODEX_THREAD_ID"))
        if harness == "codex" else env.get("CLAUDE_CODE_SESSION_ID"))
    raw = {
        "Agent": env.get("QUIPU_AGENT") or (env.get("SHANTY_AGENT") if in_session else None) or client,
        "Harness": harness,
        "Model": env.get("QUIPU_MODEL") or env.get("SHANTY_MODEL"),
        "Session": session,
        "Host": env.get("QUIPU_HOST") or socket.gethostname(),
    }
    out = {}
    for field, value in raw.items():
        text = _UNSAFE_HEADER.sub("", str(value or "")).strip()[:128]
        if text:
            out[f"X-Quipu-{field}"] = text
    return out


class RequestBudgetExceeded(BaseException):
    """The next Quipu request would exceed this call's request cap; nothing was sent.

    A BaseException on purpose. Verdict code turns ordinary failures into
    UNKNOWN (an ASK that raised, a native reader that failed), and a refusal
    to send must never become a verdict: it has to reach the process boundary,
    which exits nonzero instead of exceeding the cap.
    """


#: Requests sent through `_post` since the last `start_request_budget`, and the
#: cap that refuses the next one (None: uncapped, still counted).
_request_cap: int | None = None
_requests_sent = 0


def start_request_budget(max_requests: int | None = None) -> None:
    """Reset the request counter and arm (or disarm, with None) the hard cap."""
    global _request_cap, _requests_sent
    if max_requests is not None and (type(max_requests) is not int or max_requests < 1):
        raise ValueError("max_requests must be an integer >= 1")
    _request_cap, _requests_sent = max_requests, 0


def requests_sent() -> int:
    return _requests_sent


def _charge(path: str) -> None:
    """Count one request about to be sent; refuse it if the cap is spent.

    The single choke point: every camayoc HTTP request to Quipu goes through
    `_post`, and this runs immediately before the request leaves, so a request
    refused for credentials (never sent) is not counted and a request that is
    sent and then fails is.
    """
    global _requests_sent
    if _request_cap is not None and _requests_sent >= _request_cap:
        raise RequestBudgetExceeded(
            f"{path}: request {_requests_sent + 1} refused, cap is {_request_cap}")
    _requests_sent += 1


def _post(path: str, body: dict, *, client: str, form: bool = False,
          response_limit: int | None = None, write_id: str | None = None,
          operation: str | None = None) -> dict:
    split_read = path == '/query' and 'CAMAYOC_SEEDS_OWNER' in os.environ
    if split_read:
        try:
            import seed_reads
        except ModuleNotFoundError:
            from scripts import seed_reads
        seed_reads.owner()
        if 'graph' in body or ('tx' in body and not isinstance(body['tx'], dict)):
            raise PlaneError('split query requires explicit dataset and qualified history')
    if write_id is not None:
        import re
        if path != '/knot' or not isinstance(write_id, str) or not re.fullmatch('[0-9a-f]{64}', write_id):
            raise PlaneError('Invalid completion write binding')
    maximum_response = 8 * 1024 * 1024 if client == 'camayoc-cost-generation' else 262144
    if response_limit is not None and (type(response_limit) is not int or not 1 <= response_limit <= maximum_response):
        raise PlaneError("Invalid explicit response budget")
    req = urllib.request.Request(
        f"{SERVER}{path}",
        data=(urllib.parse.urlencode(body) if form else json.dumps(body, sort_keys=True)).encode(),
        headers={"Content-Type": "application/x-www-form-urlencoded" if form else "application/json", "X-Quipu-Client": client,
                 **provenance_headers(client)},
        method="POST",
    )
    if write_id is not None:
        req.add_header('X-Quipu-Write-Id', write_id)
    if operation is not None:
        req.add_header('X-Quipu-Operation', operation)
    is_write = path not in ("/query", "/search", "/search/nodes", "/search_nodes")
    if is_write:
        try:
            endpoint, headers = quipu_auth.write_destination(SERVER, path, body, AUTH)
            req.full_url = endpoint + path
        except quipu_auth.CredentialRefused as exc:
            raise PlaneError(str(exc)) from None
        req.add_header("Authorization", headers["Authorization"])
    else:
        try:
            token = auth_token()
        except PlaneError:
            token = None  # Public reads stay available with a broken write credential.
        if split_read and not token:
            raise PlaneError('split query requires central read authority')
        if token:
            req.add_header("Authorization", f"Bearer {token}")
    _charge(path)
    connection = {"established": None}  # None unknown; False/True only when tracked (aegis-4fl.6)
    try:
        with _open(req, connection) as r:
            raw = r.read() if response_limit is None else r.read(response_limit + 1)
            if response_limit is not None and len(raw) > response_limit:
                raise PlaneError("Response exceeds explicit byte budget")
            result = json.loads(raw or b"{}")
            if split_read:
                seed_reads.complete(result)
            return result
    except urllib.error.HTTPError as e:
        if e.code == 401 and is_write:
            e.close()
            raise PlaneError(str(quipu_auth.refuse(endpoint, "rejected (HTTP 401)"))) from None
        if e.code == 404:
            raise PlaneError(
                f"{path} returned 404 — this quipu has no plane routing. "
                "Writes must NOT fall back to ROOT: an unlabelled plane is "
                "quarantine's appearance without its substance."
            ) from e
        # Classify from the status FIRST: a 5xx/408 whose body then truncates or
        # stalls must still be marked indeterminate (aegis-4fl review). The body
        # is diagnostic only, so its read is bounded and best-effort.
        kind = "timeout" if e.code == 408 else "server_error" if e.code >= 500 else None
        try:
            detail = repr(e.read(ERROR_BODY_LIMIT)[:ERROR_BODY_LIMIT])
        except Exception as body_error:  # noqa: BLE001 - diagnostics never mask the status
            detail = f"<body unreadable: {type(body_error).__name__}>"
        failure = PlaneError(f"{path} failed: HTTP {e.code} {detail}")
        if kind is not None:
            _transport(failure, kind)
        raise failure from e
    except urllib.error.URLError as e:
        # Distinguished from a refusal on purpose: "could not look" is not
        # "the plane is absent".
        failure = PlaneError(f"{path} unreachable: {e.reason} — this is not evidence about the plane")
        # aegis-4fl.6 (dearing ruling on edmo-8): a failure BEFORE the connection
        # was established (refused, unresolvable, unreachable, CONNECT timeout)
        # sent nothing: DETERMINATE, unmarked. Once connected, a timeout or reset
        # while sending stays INDETERMINATE (the request may have been applied):
        # the conservative choice costs a deferral, never a duplicate write.
        # Tracked: the connect outcome decides. Untracked (interposed urlopen):
        # only a reason that itself proves nothing was sent is determinate.
        established = connection["established"]
        if established is True or (established is None and not _never_sent(e.reason)):
            timed_out = isinstance(e.reason, (TimeoutError, socket.timeout))
            _transport(failure, "timeout" if timed_out else "connection")
        raise failure from e
    except http.client.HTTPException as e:
        failure = PlaneError(
            f"{path} gave a broken answer ({type(e).__name__}); the request may have been "
            "applied — verify by reading back before retrying")
        # Only a broken RESPONSE is indeterminate: the request was already sent.
        # InvalidURL and the CannotSend*/state errors fail before transmission, so
        # they stay unmarked (determinate: nothing was sent).
        if isinstance(e, _RESPONSE_FAILURES):
            _transport(failure, "connection")
        raise failure from e
    except (TimeoutError, OSError) as e:
        # A timeout while READING the response is not a URLError, and used to
        # escape uncaught. For a write it is INDETERMINATE: the store may have
        # committed (aegis-4c3ppi chunk 02: client timeout, all 100 triples landed).
        raise _transport(PlaneError(
            f"{path} gave no answer ({type(e).__name__}: {e}); the request may have been "
            "applied — verify by reading back before retrying"
        ), "timeout" if isinstance(e, (TimeoutError, socket.timeout)) else "connection") from e


def ensure_planes(timestamp: str) -> list[dict]:
    """Register and label every plane. Both, or the plane is not usable.

    Returns one record per plane describing what happened, so a caller can
    tell a fresh registration from an existing one rather than inferring it
    from a bare success.
    """
    results = []
    for name, spec in PLANES.items():
        created = _post("/graph/create", {"graph": spec["iri"]}, client="camayoc-planes")
        labelled = _post(
            "/graph/label",
            {
                "graph": spec["iri"],
                "timestamp": timestamp,
                "trust": {
                    "iri": spec["trust_iri"],
                    "chain": TRUST_CHAIN,
                    "rank": spec["rank"],
                },
                # The dataKind axis (quipu graph-kinds-and-deep-freeze).
                # Ignored by an older quipu's strict parser? No — an older
                # /graph/label predates the key and DROPS unknown fields, and
                # a newer one parses it strictly. Either way the plane label
                # is written; `status` against a kind-aware store shows it.
                "kind": spec["data_kind"],
                "actor": "camayoc-planes",
            },
            client="camayoc-planes",
        )
        results.append(
            {
                "plane": name,
                "iri": spec["iri"],
                "g": created.get("g"),
                "newly_created": created.get("created"),
                "label_tx": labelled.get("tx_id"),
                "rank": spec["rank"],
            }
        )
    return results


def plane_for(source_kind: str, data_kind: str = "knowledge") -> str:
    """The graph IRI an episode with this `sourceKind` and `data_kind` earns.

    Routing is now 2-D (source_kind x data_kind), and the default is
    `"knowledge"` because every static plane above IS a knowledge plane —
    a documented fact about the table, not a silent fallback. Raises rather
    than defaulting on any pair with no plane: routing to ROOT would put
    model-written facts exactly where observed ones live — the single thing
    this whole mechanism exists to stop.

    `operational` data is deliberately NOT static-plane-addressed: it goes
    into time-windowed graphs so completed windows can be deep-frozen whole
    (`scripts/windows.py`, quipu graph-kinds-and-deep-freeze).
    """
    if data_kind == "operational":
        raise PlaneError(
            "operational data is window-addressed, not plane-addressed: use "
            "scripts/windows.py ensure_window(family, yyyymm) and write into "
            "the returned window graph. Static planes hold knowledge."
        )
    if data_kind != "knowledge":
        known = sorted({spec["data_kind"] for spec in PLANES.values()})
        raise PlaneError(
            f"no plane for dataKind '{data_kind}' (known plane kinds: {known}; "
            "'operational' routes via scripts/windows.py). Refusing to default "
            "to ROOT."
        )
    name = ROUTES.get(source_kind)
    if name is None:
        raise PlaneError(
            f"no plane for sourceKind '{source_kind}'. Known: {sorted(ROUTES)}. "
            "Refusing to default to ROOT."
        )
    return PLANES[name]["iri"]


def episode_body(name: str, turtle: str, source_kind: str, actor: str, source: str) -> dict:
    """An `/episode` body routed to the plane its `sourceKind` earns.

    `/episode` remains this helper's structured node/edge path. Current Quipu
    also permits arbitrary Turtle through `/knot` with a registered committed
    `graph`; the RML executor uses that path because generated predicates are
    not representable as episode edges.
    """
    return {
        "name": name,
        "graph": plane_for(source_kind),
        "episode_body": turtle,
        "source": source,
        "nodes": [],
        "edges": [],
        "actor": actor,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("ensure", help="register and label every plane")
    e.add_argument("--timestamp", default="2026-01-01T00:00:00Z")
    sub.add_parser("status", help="show the configured planes")
    pf = sub.add_parser("plane", help="the graph IRI for a sourceKind")
    pf.add_argument("source_kind")
    args = ap.parse_args()

    try:
        if args.cmd == "ensure":
            for r in ensure_planes(args.timestamp):
                state = "created" if r["newly_created"] else "already registered"
                print(f"{r['plane']:<16} {state:<18} rank={r['rank']:<3} tx={r['label_tx']}")
            print("\nAll planes registered AND labelled. Routing without labels "
                  "would be quarantine's appearance without its substance.")
        elif args.cmd == "status":
            for name, spec in PLANES.items():
                kinds = ",".join(spec["source_kinds"])
                print(f"{name:<16} rank={spec['rank']:<3} sourceKind={kinds:<10} {spec['iri']}")
        else:
            print(plane_for(args.source_kind))
    except PlaneError as exc:
        print(f"PLANE ERROR: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
