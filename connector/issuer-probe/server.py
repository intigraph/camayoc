"""Throwaway OAuth-protected MCP echo server for the issuer probe.

A resource server only: it never issues tokens. It serves RFC 9728
protected-resource metadata naming one authorization server, answers an
unauthenticated call with 401 and a ``resource_metadata`` pointer, validates a
bearer token through RFC 7662 introspection, and admits only allowlisted
subjects. One tool, ``echo``, reports which operator the token mapped to.

Standard library only. Stateless POST /mcp with JSON responses, matching the
request pattern the Claude app was measured to use. Not production code: no
Quipu access, no writes, nothing stored.
"""

from __future__ import annotations

import base64
import json
import os
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable

PROTOCOL_VERSION = "2025-06-18"
PRM_PATH = "/.well-known/oauth-protected-resource"
MCP_PATH = "/mcp"


@dataclass(frozen=True)
class Config:
    resource: str  # exact MCP URL as entered in Claude, e.g. https://host/mcp
    issuer: str  # authorization server issuer URL, listed first
    introspection_url: str
    client_id: str  # the probe's own client at the issuer, for introspection
    client_secret: str
    # subject (or username) -> operator entity label; anything else is refused
    allowlist: dict[str, str] = field(default_factory=dict)
    scopes: tuple[str, ...] = ("openid", "profile", "offline_access")

    @property
    def base(self) -> str:
        p = urllib.parse.urlsplit(self.resource)
        return f"{p.scheme}://{p.netloc}"

    @property
    def metadata_url(self) -> str:
        return self.base + PRM_PATH

    @classmethod
    def from_env(cls) -> "Config":
        allow = {}
        for pair in filter(None, os.environ.get("PROBE_ALLOWLIST", "").split(",")):
            subject, _, label = pair.partition("=")
            if not subject or not label:
                raise SystemExit(f"PROBE_ALLOWLIST entry {pair!r} is not subject=Label")
            allow[subject] = label
        secret_file = os.environ["PROBE_CLIENT_SECRET_FILE"]
        with open(secret_file, encoding="utf-8") as fh:
            secret = fh.read().strip()
        return cls(
            resource=os.environ["PROBE_RESOURCE"],
            issuer=os.environ["PROBE_ISSUER"],
            introspection_url=os.environ["PROBE_INTROSPECTION_URL"],
            client_id=os.environ["PROBE_CLIENT_ID"],
            client_secret=secret,
            allowlist=allow,
        )


class IntrospectionUnavailable(Exception):
    """The issuer could not be asked; the call is refused, never admitted."""


@dataclass(frozen=True)
class Verdict:
    status: int  # 200 admit, 401 re-authenticate, 403 refuse, 503 issuer down
    principal: str | None = None
    reason: str = ""


def introspect(cfg: Config, token: str, timeout: float = 5.0) -> dict:
    body = urllib.parse.urlencode({"token": token}).encode()
    req = urllib.request.Request(cfg.introspection_url, data=body, method="POST")
    req.add_header("Content-Type", "application/x-www-form-urlencoded")
    cred = base64.b64encode(f"{cfg.client_id}:{cfg.client_secret}".encode()).decode()
    req.add_header("Authorization", f"Basic {cred}")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read())
    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
        raise IntrospectionUnavailable(str(exc)) from exc


def judge(cfg: Config, token: str | None, ask: Callable[[Config, str], dict] = introspect) -> Verdict:
    if not token:
        return Verdict(401, reason="no bearer token")
    try:
        info = ask(cfg, token)
    except IntrospectionUnavailable as exc:
        return Verdict(503, reason=f"issuer unreachable: {exc}")
    if info.get("active") is not True:
        return Verdict(401, reason="token inactive")
    if info.get("iss") not in (None, cfg.issuer):
        return Verdict(401, reason="token from another issuer")
    aud = info.get("aud")
    auds = [aud] if isinstance(aud, str) else list(aud or [])
    if cfg.resource not in auds:
        return Verdict(401, reason="token not bound to this resource")
    for key in ("sub", "username"):
        subject = info.get(key)
        if subject is not None and str(subject) in cfg.allowlist:
            return Verdict(200, principal=cfg.allowlist[str(subject)])
    return Verdict(403, reason="subject not allowlisted")


ECHO_TOOL = {
    "name": "echo",
    "title": "Echo (issuer probe)",
    "description": "Returns the text with the operator the OAuth token mapped to.",
    "inputSchema": {
        "type": "object",
        "properties": {"text": {"type": "string"}},
        "required": ["text"],
    },
    "annotations": {"title": "Echo (issuer probe)", "readOnlyHint": True},
}


def rpc(message: dict, principal: str) -> dict | None:
    method = message.get("method")
    mid = message.get("id")
    if mid is None:  # notification
        return None
    if method == "initialize":
        result = {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "issuer-probe", "version": "0"},
        }
    elif method == "tools/list":
        result = {"tools": [ECHO_TOOL]}
    elif method == "tools/call":
        params = message.get("params") or {}
        if params.get("name") != "echo":
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32602, "message": "unknown tool"}}
        text = str((params.get("arguments") or {}).get("text", ""))
        result = {"content": [{"type": "text", "text": f"{text} (operator: {principal})"}]}
    elif method == "ping":
        result = {}
    else:
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"method not found: {method}"}}
    return {"jsonrpc": "2.0", "id": mid, "result": result}


def make_handler(cfg: Config, ask: Callable[[Config, str], dict] = introspect):
    class Handler(BaseHTTPRequestHandler):
        server_version = "issuer-probe"

        def _json(self, status: int, payload, headers: dict | None = None) -> None:
            body = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802
            if self.path in (PRM_PATH, PRM_PATH + MCP_PATH):
                self._json(200, {
                    "resource": cfg.resource,
                    "authorization_servers": [cfg.issuer],
                    "bearer_methods_supported": ["header"],
                    "scopes_supported": list(cfg.scopes),
                    "resource_name": "issuer probe",
                })
            elif self.path == MCP_PATH:
                self._json(405, {"error": "use POST"}, {"Allow": "POST"})
            else:
                self._json(404, {"error": "not found"})

        def do_POST(self) -> None:  # noqa: N802
            if self.path != MCP_PATH:
                self._json(404, {"error": "not found"})
                return
            auth = self.headers.get("Authorization", "")
            scheme, _, token = auth.partition(" ")
            verdict = judge(cfg, token.strip() if scheme.lower() == "bearer" else None, ask)
            if verdict.status == 401:
                challenge = f'Bearer resource_metadata="{cfg.metadata_url}"'
                if verdict.reason != "no bearer token":
                    challenge += ', error="invalid_token"'
                self._json(401, {"error": verdict.reason}, {"WWW-Authenticate": challenge})
                return
            if verdict.status != 200:
                self._json(verdict.status, {"error": verdict.reason})
                return
            length = int(self.headers.get("Content-Length") or 0)
            try:
                message = json.loads(self.rfile.read(length) or b"null")
            except ValueError:
                self._json(400, {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}})
                return
            if not isinstance(message, dict):
                self._json(400, {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "invalid request"}})
                return
            reply = rpc(message, verdict.principal or "")
            if reply is None:
                self.send_response(202)
                self.send_header("Content-Length", "0")
                self.end_headers()
            else:
                self._json(200, reply)

        def log_message(self, fmt: str, *args) -> None:
            # Never log the Authorization header; method, path and status only.
            if os.environ.get("PROBE_QUIET") != "1":
                super().log_message(fmt, *args)

    return Handler


def main() -> None:
    cfg = Config.from_env()
    port = int(os.environ.get("PROBE_PORT", "8780"))
    httpd = ThreadingHTTPServer(("127.0.0.1", port), make_handler(cfg))
    print(f"issuer probe on 127.0.0.1:{port} for {cfg.resource}; issuer {cfg.issuer}")
    httpd.serve_forever()


if __name__ == "__main__":
    main()
