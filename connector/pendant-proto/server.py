"""Read-only MCP front for one pinned Quipu repository pendant (aegis-3j0d prototype).

Two tools, both read-only: ``list_questions`` returns the stored queries the pendant
declares in its queries.ttl, and ``ask`` runs one of them by name through a local
quipu-server that holds only that pendant. A name the pendant does not declare is
refused. Every answer names the pendant version it came from.

The service is unauthenticated by ruling (the data is a public release asset), so it
exposes nothing else: no write, search, SPARQL or admin tool. Each call is bounded in
rows, parameters and time.

Configuration (environment):
  PENDANT_DIR        extracted pendant (manifest.json, queries.ttl)        required
  PENDANT_RELEASE    release tag the pendant was pinned from              required
  PENDANT_SHA256     sha256 of the verified release asset                 required
  QUIPU_URL          local quipu-server holding the pendant   default http://127.0.0.1:3061
  QUERY_NAMESPACE    namespace the import installed the queries under    required
  MCP_HOST / MCP_PORT  listen address                         default 127.0.0.1:3062
  MCP_ALLOWED_HOSTS  comma-separated Host headers to accept (the public origin)
  MCP_RATE_PER_MINUTE  per-client-IP request cap                         default 60
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from collections import deque
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations

MAX_ROWS = 200
RATE_PER_MINUTE = 60
MAX_PARAMS = 8
MAX_PARAM_CHARS = 200
TIMEOUT_S = 15.0

_QUERY = re.compile(
    r'<(?P<iri>urn:quipu:query:[^>]+)>\s+a\s+quipu:StoredQuery\s*;(?P<body>.*?)\.\s*(?=\n<|\Z)', re.S)
_NAME = re.compile(r'quipu:queryName\s+"([^"]+)"')
_DESC = re.compile(r'dct:description\s+"([^"]*)"')
_PARAM = re.compile(r'\{\{\s*(\w+)\s*\}\}|\$(\w+)')
_TEMPLATE = re.compile(r'quipu:sparqlTemplate\s+"""(.*?)"""', re.S)


def load_questions(queries_ttl: str) -> dict[str, dict[str, Any]]:
    """The stored queries a pendant declares: name -> description and parameter names."""
    questions: dict[str, dict[str, Any]] = {}
    for match in _QUERY.finditer(queries_ttl):
        body = match.group("body")
        name = _NAME.search(body)
        if not name:
            continue
        template = _TEMPLATE.search(body)
        params = sorted({a or b for a, b in _PARAM.findall(template.group(1))}) if template else []
        desc = _DESC.search(body)
        questions[name.group(1)] = {
            "name": name.group(1),
            "description": desc.group(1) if desc else "",
            "parameters": params,
        }
    return questions


class Pendant:
    def __init__(self, env: dict[str, str]):
        root = Path(env["PENDANT_DIR"])
        manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
        self.version = {
            "release": env["PENDANT_RELEASE"],
            "asset_sha256": env["PENDANT_SHA256"],
            "producer": manifest.get("producer"),
            "graph_hash": manifest.get("graph_hash"),
        }
        self.questions = load_questions((root / "queries.ttl").read_text(encoding="utf-8"))
        self.quipu = env.get("QUIPU_URL", "http://127.0.0.1:3061").rstrip("/")
        self.namespace = env["QUERY_NAMESPACE"]

    def list_questions(self) -> dict[str, Any]:
        return {"pendant": self.version, "questions": list(self.questions.values())}

    def ask(self, name: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        params = params or {}
        if name not in self.questions:
            return {"pendant": self.version, "refused": True,
                    "reason": f"{name!r} is not a stored query this pendant declares",
                    "declared": sorted(self.questions)}
        expected = set(self.questions[name]["parameters"])
        bad = sorted(set(params) - expected)
        if bad or len(params) > MAX_PARAMS or any(
                not isinstance(v, (str, int, float, bool)) or len(str(v)) > MAX_PARAM_CHARS
                for v in params.values()):
            return {"pendant": self.version, "refused": True,
                    "reason": "parameters must be the query's declared names with short scalar values",
                    "unknown": bad, "declared_parameters": sorted(expected)}
        body = json.dumps({"name": f"{self.namespace}/{name}",
                           "params": {k: str(v) for k, v in params.items()}}).encode()
        req = urllib.request.Request(f"{self.quipu}/ask", data=body,
                                     headers={"Content-Type": "application/json"}, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT_S) as resp:
                data = json.load(resp)
        except urllib.error.HTTPError as exc:
            if 400 <= exc.code < 500:
                return {"pendant": self.version, "name": name, "refused": True,
                        "reason": f"the query engine refused the request (HTTP {exc.code})"}
            return {"pendant": self.version, "name": name, "error": f"query engine unavailable (HTTP {exc.code})"}
        except (urllib.error.URLError, OSError, ValueError) as exc:
            return {"pendant": self.version, "name": name, "error": f"query engine unavailable: {type(exc).__name__}"}
        # Never call a failure an empty answer: only a real rows list counts as a result set.
        if not isinstance(data, dict) or not isinstance(data.get("rows"), list) or "error" in data:
            return {"pendant": self.version, "name": name,
                    "error": "query engine returned no result set"}
        rows = data["rows"]
        out: dict[str, Any] = {
            "pendant": self.version,
            "name": name,
            "columns": data.get("columns"),
            "row_count": len(rows),
            "rows": rows[:MAX_ROWS],
            "truncated": bool(data.get("truncated")) or len(rows) > MAX_ROWS,
        }
        if not rows:
            out["result"] = "empty result"
        return out


class RateLimit:
    """ASGI middleware: at most ``per_minute`` HTTP requests per client IP per sliding minute.

    Behind the public origin the client address is the proxy's, so the LAST
    X-Forwarded-For hop (the one our proxy appends) identifies the caller.
    Earlier hops are client-supplied and never used.
    """

    def __init__(self, app, per_minute: int = RATE_PER_MINUTE, clock=time.monotonic):
        self.app, self.per_minute, self.clock = app, per_minute, clock
        self.hits: dict[str, deque] = {}
        self.lock = threading.Lock()

    @staticmethod
    def client(scope) -> str:
        # The LAST hop is the one our own proxy appended; earlier hops are client-supplied.
        values = [v for k, v in scope.get("headers") or [] if k == b"x-forwarded-for"]
        if values:
            hop = values[-1].decode("latin-1").split(",")[-1].strip()
            if hop:
                return hop
        return (scope.get("client") or ("?", 0))[0]

    def allow(self, ip: str) -> bool:
        now = self.clock()
        with self.lock:
            q = self.hits.setdefault(ip, deque())
            while q and now - q[0] >= 60.0:
                q.popleft()
            if len(q) >= self.per_minute:
                return False
            q.append(now)
            while len(self.hits) > 10000:  # hard bound: drop the oldest-seen client
                self.hits.pop(next(iter(self.hits)))
            return True

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and not self.allow(self.client(scope)):
            body = b'{"error":"rate limit: at most %d requests per minute"}' % self.per_minute
            await send({"type": "http.response.start", "status": 429,
                        "headers": [(b"content-type", b"application/json"), (b"retry-after", b"60")]})
            await send({"type": "http.response.body", "body": body})
            return
        await self.app(scope, receive, send)


def build(env: dict[str, str] | None = None) -> FastMCP:
    env = dict(os.environ if env is None else env)
    pendant = Pendant(env)
    allowed = [h.strip() for h in env.get("MCP_ALLOWED_HOSTS", "").split(",") if h.strip()]
    security = TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=["127.0.0.1:*", "localhost:*", *allowed],
        allowed_origins=["https://claude.ai", "https://claude.com", *[f"https://{h}" for h in allowed]],
    )
    server = FastMCP(
        "quipu-repository-pendant",
        instructions=(
            "Answers the competency questions of Quipu's GitHub repository pendant "
            f"({pendant.version['release']}). Call list_questions first, then ask by name. "
            "Read-only; every answer names the pendant version."
        ),
        host=env.get("MCP_HOST", "127.0.0.1"),
        port=int(env.get("MCP_PORT", "3062")),
        stateless_http=True,
        json_response=True,
        transport_security=security,
    )
    read_only = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True,
                                openWorldHint=False)

    @server.tool(annotations=read_only)
    def list_questions() -> dict[str, Any]:
        """List the questions (stored queries) the pinned Quipu repository pendant can answer,
        with descriptions and parameters, and the pendant version."""
        return pendant.list_questions()

    @server.tool(annotations=read_only)
    def ask(name: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        """Run one of the pendant's declared questions by name. Returns rows (at most 200),
        an explicit "empty result", or a refusal for an undeclared name, plus the pendant version."""
        return pendant.ask(name, params)

    return server


def main() -> None:
    import uvicorn

    server = build()
    app = RateLimit(server.streamable_http_app(),
                    int(os.environ.get("MCP_RATE_PER_MINUTE", str(RATE_PER_MINUTE))))
    uvicorn.run(app, host=server.settings.host, port=server.settings.port, log_level="warning")


if __name__ == "__main__":
    main()
