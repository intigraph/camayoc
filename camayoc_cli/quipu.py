"""A small stdlib Quipu REST client for cy.

Credentials resolve exactly as scripts/quipu_auth.py does:
QUIPU_AUTH_TOKEN > QUIPU_AUTH_TOKEN_FILE > ~/.config/quipu/token. The bearer is
sent only in the Authorization header and never printed, logged or echoed in
an error. A redirect never carries it on. Writes carry the stack's X-Quipu-*
provenance headers.

A proxy is used when the standard variables name one (HTTP_PROXY, HTTPS_PROXY).
NO_PROXY=<quipu host> leaves it out for Quipu.
"""
from __future__ import annotations

import json
import email.utils
import http.client
import math
import os
import re
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from . import routing

DEFAULT_SERVER = "http://localhost:3030"
ROOT_GRAPH = "urn:quipu:graph:root"
READ_PATHS = {"/query", "/ask", "/resolve", "/health", "/search", "/entity_history"}
_UNSAFE = re.compile(r"[^\x21-\x7e ]")


class QuipuError(RuntimeError):
    """A request failed for a reason other than SHACL refusal."""


class _ReadNotStarted(QuipuError):
    """Only the server's explicit safe-read shedding contract is retryable."""

    def __init__(self, message, delay):
        super().__init__(message)
        self.delay = delay


def _retry_after(value):
    try:
        delay = float(value) if str(value).isdigit() else (
            email.utils.parsedate_to_datetime(value).timestamp() - time.time())
        return max(0.0, delay) if math.isfinite(delay) and delay <= 30 else None
    except (TypeError, ValueError, OverflowError):
        return None


class Unreachable(QuipuError):
    """Could not connect: not evidence about the store's contents."""


class TimedOut(Unreachable):
    """Connected (or tried) but no answer inside the deadline."""


class Refused(QuipuError):
    """The store answered and refused the write (SHACL or vocabulary)."""

    def __init__(self, messages: list[str], issues: list[dict] | None = None):
        super().__init__("; ".join(messages))
        self.messages = messages
        self.issues = issues or []


def server() -> str:
    return os.environ.get("QUIPU_SERVER", DEFAULT_SERVER).rstrip("/")


def token() -> str:
    value = os.environ.get("QUIPU_AUTH_TOKEN", "").strip()
    if not value:
        path = os.environ.get("QUIPU_AUTH_TOKEN_FILE") or str(Path.home() / ".config/quipu/token")
        try:
            value = Path(path).read_text(encoding="utf-8").strip()
        except (OSError, UnicodeError):
            return ""
    if value and not re.fullmatch(r"[A-Za-z0-9._~+/=-]+", value):
        raise QuipuError("the Quipu credential is unreadable or malformed; "
                         "configure QUIPU_AUTH_TOKEN, QUIPU_AUTH_TOKEN_FILE or ~/.config/quipu/token")
    return value


def has_token() -> bool:
    try:
        return bool(token())
    except QuipuError:
        return False


def provenance_headers(env=None) -> dict[str, str]:
    env = os.environ if env is None else env
    harness = env.get("QUIPU_HARNESS") or (
        "claude" if env.get("CLAUDECODE") == "1" else "codex" if env.get("CODEX_HOME") else "cli")
    raw = {
        "Agent": env.get("QUIPU_AGENT") or env.get("SHANTY_AGENT") or "camayoc-cy",
        "Harness": harness,
        "Model": env.get("QUIPU_MODEL") or env.get("SHANTY_MODEL"),
        "Session": env.get("QUIPU_SESSION") or env.get("CLAUDE_CODE_SESSION_ID")
        or env.get("CODEX_SESSION_ID") or env.get("CODEX_THREAD_ID"),
        "Host": env.get("QUIPU_HOST") or socket.gethostname(),
    }
    out = {}
    for field, value in raw.items():
        text = _UNSAFE.sub("", str(value or "")).strip()[:128]
        if text:
            out[f"X-Quipu-{field}"] = text
    return out


class Client:
    def __init__(self, base: str | None = None, timeout: float = 15.0, *, deadline=None, provenance_env=None,
                 written: str | None = None):
        """`written` names a graph: queries go to the store that takes the writes to it, not to the home store."""
        self.base = (base or server()).rstrip("/")
        self.timeout = timeout
        self.deadline = deadline
        self.provenance_env = provenance_env
        self.written = written

    def _open(self, req, timeout):
        return urllib.request.urlopen(req, timeout=timeout)

    def _request(self, path: str, body: dict | None = None, timeout: float | None = None) -> dict:
        if path not in READ_PATHS:
            return self._request_once(path, body, timeout)
        # One time budget covers admission, every send and every Retry-After.
        # Never retry writes, generic 429s, or reads that may have started.
        deadline = time.monotonic() + (timeout or self.timeout)
        if self.deadline is not None:
            deadline = min(deadline, self.deadline)
        for attempt in range(3):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimedOut("Quipu safe-read retry deadline reached")
            try:
                return self._request_once(path, body, remaining)
            except _ReadNotStarted as exc:
                if attempt == 2:
                    raise QuipuError(f"{exc}; safe-read retry limit reached (3 attempts)") from None
                if exc.delay >= deadline - time.monotonic():
                    raise TimedOut(f"{exc}; Retry-After exceeds remaining safe-read deadline") from None
                time.sleep(exc.delay)

    def _request_once(self, path: str, body: dict | None = None, timeout: float | None = None) -> dict:
        headers = {"Content-Type": "application/json", "X-Quipu-Client": "camayoc-cy", **provenance_headers(self.provenance_env)}
        try:
            sent = ("/knot", {"graph": self.written}) if self.written and path == "/query" else (path, body)
            endpoint, reference = routing.destination(self.base, *sent)
            bearer = routing.credential(reference) if reference else token()
        except routing.RoutingError as exc:
            raise QuipuError(str(exc)) from None
        data = None if body is None else json.dumps(body).encode()
        if path == "/update" and body is not None:  # the SPARQL protocol has no JSON body; `graph` only routes it
            headers["Content-Type"] = "application/x-www-form-urlencoded"
            data = urllib.parse.urlencode({k: v for k, v in body.items() if k != "graph"}).encode()
        req = urllib.request.Request(endpoint + path, data=data, headers=headers,
                                     method="GET" if body is None else "POST")
        if bearer:
            req.add_unredirected_header("Authorization", f"Bearer {bearer}")
        request_timeout = timeout or self.timeout
        if self.deadline is not None:
            remaining = self.deadline - time.monotonic()
            if remaining <= 0:
                raise TimedOut('Quipu replay deadline reached')
            request_timeout = min(request_timeout, remaining)
        try:
            with self._open(req, request_timeout) as resp:
                raw = resp.read()
        except urllib.error.HTTPError as exc:
            try:
                detail = exc.read()[:4000].decode(errors="replace")
            except (http.client.HTTPException, OSError):
                detail = "the error text was cut off"  # the status alone still counts
            retry_after = exc.headers.get("Retry-After")
            exc.close()
            if exc.code == 401:
                raise QuipuError("Quipu refused the credential (HTTP 401); configure QUIPU_AUTH_TOKEN, "
                                 "QUIPU_AUTH_TOKEN_FILE or ~/.config/quipu/token with an accepted one") from None
            try:
                parsed = json.loads(detail)
            except (ValueError, RecursionError):
                parsed = None
            if not isinstance(parsed, dict):
                parsed = {"error": detail}
            if (exc.code == 429 and path in READ_PATHS
                    and parsed.get("code") == "read_not_started"
                    and parsed.get("read_started") is False):
                delay = _retry_after(retry_after)
                if delay is not None:
                    raise _ReadNotStarted(
                        f"{path} failed: HTTP 429 {str(parsed.get('error', detail))[:300]}", delay) from None
            if exc.code == 400 and path == "/knot" and "unknown rdf:type" in str(parsed.get("error", "")):
                raise Refused([f"Not recorded: this store has no agent-memory shapes loaded ({parsed['error'][:160]})."]) from None
            if exc.code == 400 and path == "/update":
                # /update answers a shape refusal as one text; the shapes' own messages are in it.
                _, found, text = str(parsed.get("error", "")).partition("Violation: ")
                parts = text.removesuffix(". No facts were written").split("; Violation: ")
                if found:  # drop the trailing " [blank node] (subject)" of each
                    raise Refused(list(dict.fromkeys(
                        re.sub(r"( \[[^\]]*\])?( \([^()\s]*\))?$", "", part) for part in parts))) from None
            if "unknown graph" in str(parsed.get("error", "")):
                raise QuipuError("the camayoc plane graphs are not registered on this store; register and label "
                                 "them with `python3 scripts/planes.py ensure` (camayoc repo) first") from None
            raise QuipuError(f"{path} failed: HTTP {exc.code} {str(parsed.get('error', detail))[:300]}") from None
        except (socket.timeout, TimeoutError):
            raise TimedOut(f"Quipu at {endpoint} gave no answer in time") from None
        except (urllib.error.URLError, ConnectionError, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            if isinstance(reason, (socket.timeout, TimeoutError)):
                raise TimedOut(f"Quipu at {endpoint} gave no answer in time") from None
            raise Unreachable(f"Quipu unreachable at {endpoint}: {reason}") from None
        except http.client.HTTPException as exc:
            raise QuipuError(f"the answer to {path} was cut off or is not HTTP ({type(exc).__name__})") from None
        try:
            return json.loads(raw or b"{}")
        except (ValueError, RecursionError):
            raise QuipuError(f"the answer to {path} is not readable JSON") from None

    def health(self, timeout: float | None = None) -> dict:
        return self._request("/health", timeout=timeout)

    def query(self, sparql: str, timeout: float | None = None, *, require_complete=False) -> list[dict]:
        result = self._request("/query", {"query": sparql, "verbose": True}, timeout=timeout)
        if require_complete and (result.get("truncated") or "rows" not in result):
            raise QuipuError("entity lookup incomplete; nothing registered")
        return result.get("rows", [])

    def ask(self, name: str, params: dict) -> dict:
        return self._request("/ask", {"name": name, "params": params})

    def search(self, query: str, **scope) -> dict:
        return self._request("/search", {"query": query, "mode": "hybrid", **scope})

    def resolve(self, name: str, top_k: int = 3) -> list[dict]:
        try:
            return self._request("/resolve", {"name": name, "top_k": top_k}).get("candidates", [])
        except QuipuError:
            return []

    def knot(self, turtle: str, graph: str | None, actor: str, source: str) -> dict:
        body = {"turtle": turtle, "actor": actor, "source": source}
        if graph:
            body["graph"] = graph
        out = self._request("/knot", body)
        if out.get("conforms") is False:
            issues = out.get("issues") or []
            raise Refused(refusal_lines(issues) or ["Not recorded: the store refused the write."], issues)
        return out

    def write_if(self, turtle: dict[str, str], guard: str, actor: str, source: str) -> bool:
        """Write one Turtle block of full IRIs per graph, only if `guard` holds. False: nothing was written.

        Quipu checks the guard and writes in one transaction, so of two calls that
        rest on the same state only the first one writes. That needs one store:
        graphs routed to different stores are refused before anything is sent.
        """
        try:
            stores = {routing.destination(self.base, "/knot", {"graph": graph}) for graph in turtle}
        except routing.RoutingError as exc:
            raise Refused([f"Not recorded. Nothing was written: {exc}."]) from None
        if len(stores) != 1:
            raise Refused(["Not recorded. Nothing was written. The memory planes are routed to different stores, "
                           "which cannot check and write in one step."])
        blocks = " ".join(f"GRAPH {_iri(graph)} {{ {text} }}" for graph, text in turtle.items())
        out = self._request("/update", {"graph": next(iter(turtle)), "actor": actor, "source": source,
                                        "update": f"INSERT {{ {blocks} }} WHERE {{ {guard} }}"})
        if not isinstance(out, dict) or not isinstance(out.get("asserted"), int):
            raise QuipuError("/update did not say whether it wrote")
        return out["asserted"] > 0

    def delete_subjects(self, subjects: list[str], graph: str, actor: str, source: str) -> dict:
        """Retract every fact of `subjects` in one named graph; /retract only knows ROOT."""
        wanted = " ".join(_iri(subject) for subject in subjects)
        return self._request("/update", {
            "graph": graph, "actor": actor, "source": source,
            "update": f"DELETE {{ GRAPH {_iri(graph)} {{ ?s ?p ?o }} }} "
                      f"WHERE {{ GRAPH {_iri(graph)} {{ VALUES ?s {{ {wanted} }} ?s ?p ?o }} }}"})


def _iri(text: str) -> str:
    if not re.fullmatch(r'[a-z][a-z0-9+.-]*:[^\s<>"{}|\\^`\x00-\x1f\x7f]+', text, re.IGNORECASE):
        raise QuipuError("not an IRI; nothing was sent")
    return f"<{text}>"


def refusal_lines(issues: list[dict]) -> list[str]:
    """One line per refusing constraint, naming its property; warnings last.

    A store answers a refused write with every result, violations and warnings
    alike. Only violations refuse. Two violations often share one generic
    message ("MinCount(1) not satisfied"), so a line whose message does not
    name its property gets the property path appended, and a warning is
    labelled so it is not read as the cause.
    """
    refusing = [i for i in issues if str(i.get("severity", "Violation")) != "Warning"]
    lines: list[str] = []
    for issue in refusing or issues:
        path = issue.get("path")
        msg = issue.get("message") or f"violates {issue.get('component')}"
        # A shape's own message that already names the property stays as written.
        local = re.split(r"[#/]", str(path or ""))[-1].lower()
        line = f"{msg} ({path})" if local and local not in msg.lower() else msg
        if line not in lines:
            lines.append(line)
    if refusing:
        for issue in issues:
            if issue not in refusing and issue.get("message"):
                line = f"warning, not the cause of the refusal: {issue['message']}"
                if line not in lines:
                    lines.append(line)
    return lines


def value(cell):
    """A /query cell as a plain string (typed literals arrive as objects)."""
    if isinstance(cell, dict):
        return str(cell.get("value", ""))
    return "" if cell is None else str(cell)
