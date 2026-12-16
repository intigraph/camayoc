"""The issuer-probe resource server, over real loopback HTTP.

A fake RFC 7662 introspection endpoint stands in for the issuer. The cases are
the ones the phone session cannot tell apart on its own: an unauthenticated call
gets the 401 that starts Claude's sign-in, a valid token for a stranger is
refused, a token for another resource is refused, and an unreachable issuer
refuses the call instead of admitting it.
"""

from __future__ import annotations

import base64
import importlib.util
import json
import os
import sys
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

os.environ.setdefault("PROBE_QUIET", "1")
ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "issuer_probe_server", ROOT / "connector" / "issuer-probe" / "server.py"
)
probe = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = probe
_spec.loader.exec_module(probe)

RESOURCE_HOST = "probe.example.ts.net"
ISSUER = "https://idp.example.ts.net"

TOKENS = {
    "good": {"active": True, "iss": ISSUER, "sub": "1001", "username": "op@example.com",
             "aud": ["static-claude", f"https://{RESOURCE_HOST}/mcp"]},
    "stranger": {"active": True, "iss": ISSUER, "sub": "2002", "username": "x@example.com",
                 "aud": ["static-claude", f"https://{RESOURCE_HOST}/mcp"]},
    "other-aud": {"active": True, "iss": ISSUER, "sub": "1001",
                  "aud": ["static-claude", "https://elsewhere.example/mcp"]},
    "other-iss": {"active": True, "iss": "https://evil.example", "sub": "1001",
                  "aud": [f"https://{RESOURCE_HOST}/mcp"]},
}


class FakeIntrospection(BaseHTTPRequestHandler):
    seen_auth: list[str] = []

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        form = urllib.parse.parse_qs(self.rfile.read(length).decode())
        FakeIntrospection.seen_auth.append(self.headers.get("Authorization", ""))
        body = json.dumps(TOKENS.get(form.get("token", [""])[0], {"active": False})).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


def _serve(handler):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


class IssuerProbeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.idp = _serve(FakeIntrospection)
        cls.cfg = probe.Config(
            resource=f"https://{RESOURCE_HOST}/mcp",
            issuer=ISSUER,
            introspection_url=f"http://127.0.0.1:{cls.idp.server_address[1]}/introspect",
            client_id="probe-rs",
            client_secret="probe-rs-secret",
            allowlist={"1001": "Stiwi"},
        )
        cls.rs = _serve(probe.make_handler(cls.cfg))
        cls.url = f"http://127.0.0.1:{cls.rs.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        for srv in (cls.rs, cls.idp):
            srv.shutdown()
            srv.server_close()

    def call(self, path="/mcp", token=None, payload=None, method="POST"):
        data = None if payload is None else json.dumps(payload).encode()
        req = urllib.request.Request(self.url + path, data=data, method=method)
        req.add_header("Content-Type", "application/json")
        if token:
            req.add_header("Authorization", f"Bearer {token}")
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                raw = resp.read()
                return resp.status, dict(resp.headers), json.loads(raw) if raw else None
        except urllib.error.HTTPError as err:
            raw = err.read()
            return err.code, dict(err.headers), json.loads(raw) if raw else None

    def test_protected_resource_metadata_names_the_issuer_first(self):
        for path in ("/.well-known/oauth-protected-resource",
                     "/.well-known/oauth-protected-resource/mcp"):
            status, _, doc = self.call(path, method="GET")
            self.assertEqual(status, 200)
            self.assertEqual(doc["resource"], f"https://{RESOURCE_HOST}/mcp")
            self.assertEqual(doc["authorization_servers"], [ISSUER])

    def test_unauthenticated_call_gets_401_with_resource_metadata(self):
        status, headers, _ = self.call(payload={"jsonrpc": "2.0", "id": 1, "method": "initialize"})
        self.assertEqual(status, 401)
        self.assertEqual(
            headers["WWW-Authenticate"],
            f'Bearer resource_metadata="https://{RESOURCE_HOST}/.well-known/oauth-protected-resource"',
        )

    def test_allowlisted_token_runs_echo_as_the_mapped_operator(self):
        FakeIntrospection.seen_auth.clear()
        status, _, init = self.call(token="good", payload={"jsonrpc": "2.0", "id": 1, "method": "initialize"})
        self.assertEqual(status, 200)
        self.assertIn("tools", init["result"]["capabilities"])
        _, _, listed = self.call(token="good", payload={"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        self.assertEqual([t["name"] for t in listed["result"]["tools"]], ["echo"])
        self.assertTrue(listed["result"]["tools"][0]["annotations"]["readOnlyHint"])
        _, _, out = self.call(token="good", payload={
            "jsonrpc": "2.0", "id": 3, "method": "tools/call",
            "params": {"name": "echo", "arguments": {"text": "hello"}}})
        self.assertEqual(out["result"]["content"][0]["text"], "hello (operator: Stiwi)")
        expected = "Basic " + base64.b64encode(b"probe-rs:probe-rs-secret").decode()
        self.assertTrue(FakeIntrospection.seen_auth)
        self.assertTrue(all(a == expected for a in FakeIntrospection.seen_auth))

    def test_notification_is_accepted_without_body(self):
        status, _, body = self.call(token="good", payload={"jsonrpc": "2.0", "method": "notifications/initialized"})
        self.assertEqual((status, body), (202, None))

    def test_unknown_method_is_method_not_found(self):
        _, _, out = self.call(token="good", payload={"jsonrpc": "2.0", "id": 9, "method": "server/discover"})
        self.assertEqual(out["error"]["code"], -32601)

    def test_non_allowlisted_subject_is_refused(self):
        status, _, body = self.call(token="stranger", payload={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        self.assertEqual(status, 403)
        self.assertEqual(body["error"], "subject not allowlisted")

    def test_token_for_another_resource_or_issuer_is_rejected(self):
        for tok in ("other-aud", "other-iss", "unknown"):
            status, headers, _ = self.call(token=tok, payload={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
            self.assertEqual(status, 401, tok)
            self.assertIn('error="invalid_token"', headers["WWW-Authenticate"], tok)

    def test_unreachable_issuer_refuses_instead_of_admitting(self):
        cfg = probe.Config(
            resource=self.cfg.resource, issuer=ISSUER,
            introspection_url="http://127.0.0.1:9/introspect",
            client_id="x", client_secret="y", allowlist={"1001": "Stiwi"},
        )
        verdict = probe.judge(cfg, "good")
        self.assertEqual(verdict.status, 503)
        self.assertIsNone(verdict.principal)


if __name__ == "__main__":
    unittest.main()
