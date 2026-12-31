"""Offline checks for the connector's issuer boundary."""
import base64
import contextlib
import io
import json
import os
import secrets
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from unittest.mock import patch

import test_connector_core as core

TOKEN = secrets.token_hex(16)
SECRET = secrets.token_hex(16)
ACTIVE = json.dumps({**core.TOKENS["good"], "exp": 4102444800}).encode()
REQUEST = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
           "params": {"name": "quipu_search", "arguments": {"query": "example"}}}


class Introspection(core.ConnectorCase):
    def setUp(self):
        super().setUp()
        self.config.introspection_client_id = "client"
        self.config.introspection_secret = SECRET

    def test_endpoint_policy(self):
        for url in ("http://issuer.example.test/i", "ftp://127.0.0.1/i", "https:///i",
                    "http://127.0.0.1.example.test/i", "https://issuer.example.test:bad/i"):
            with self.subTest(url=url), self.assertRaises(core.front.ConfigError):
                core.front.Introspector(replace(self.config, introspection_url=url))
        for url in ("https://issuer.example.test/i", "http://[::1]/i"):
            core.front.Introspector(replace(self.config, introspection_url=url))

    def check_failure(self, status=200, body=b"", location=None, slow=False, length=True):
        class Reply(core.Issuer):
            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                if slow:
                    time.sleep(0.3)
                    return
                self.send_response(status)
                if location:
                    self.send_header("Location", location)
                if length:
                    self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        log = io.StringIO()
        core.Quipu.calls.clear()
        with patch.object(self.issuer, "RequestHandlerClass", Reply), contextlib.redirect_stderr(log):
            response, headers, message = self.post(REQUEST, TOKEN)
        self.assertEqual(503, response)
        self.assertNotIn("WWW-Authenticate", headers)
        self.assertGreater(int(headers["Retry-After"]), 0)
        self.assertNotIn("token", str(message).lower())
        for value in (TOKEN, SECRET, base64.b64encode(f"client:{SECRET}".encode()).decode()):
            self.assertNotIn(value, str((headers, message)) + log.getvalue())
        self.assertEqual([], core.Quipu.calls)
        with patch.dict(core.TOKENS, {TOKEN: core.TOKENS["good"]}):
            self.assertFalse(self.call("quipu_search", {"query": "example"}, TOKEN)["isError"])
        self.assertEqual(1, len(core.Quipu.calls))

    def test_redirect_never_contacts_second_server(self):
        hits = []

        class Destination(core.Issuer):
            def handle(self):
                hits.append(True)
                super().handle()

            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(ACTIVE)

            do_POST = do_GET

        other = core._serve(Destination)
        self.addCleanup(other.server_close)
        self.addCleanup(other.shutdown)
        try:
            self.check_failure(302, location=f"http://127.0.0.1:{other.server_port}/i")
        finally:
            self.assertEqual([], hits)

    def test_ignores_environment_proxy(self):
        proxy = core._serve(core.Issuer)
        self.addCleanup(proxy.server_close)
        self.addCleanup(proxy.shutdown)
        env = {"http_proxy": f"http://127.0.0.1:{proxy.server_port}"}
        with patch.dict(os.environ, env, clear=True), patch.object(urllib.request, "_opener", None):
            with patch.object(proxy, "finish_request", wraps=proxy.finish_request) as received:
                self.server.connector.introspector.principal("good")
                received.assert_not_called()

    def test_endpoint_errors(self):
        for status in (401, 403, 500):
            with self.subTest(status=status):
                self.check_failure(status, f"{TOKEN} {SECRET}".encode())

    def test_unusable_answer(self):
        for body in (b"not JSON", b"[]", b"{}", b'{"active":"true"}',
                     ACTIVE.replace(b"4102444800", b"NaN")):
            with self.subTest(body=body):
                self.check_failure(body=body)

    def test_size_limit(self):
        for length in (True, False):
            with self.subTest(length=length):
                self.check_failure(body=ACTIVE.ljust(65537), length=length)

    def test_timeout(self):
        with patch.object(core.front, "INTROSPECTION_TIMEOUT_S", 0.1):
            self.check_failure(slow=True)

    def test_silent_issuer_releases_all_listener_slots(self):
        capacity = core.front.MAX_REQUESTS
        entered = threading.Semaphore(0)
        release = threading.Event()

        class Silent(core.Issuer):
            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                entered.release()
                release.wait(8)

        log = io.StringIO()
        slots = self.server.slots
        with patch.object(self.issuer, "RequestHandlerClass", Silent), \
                patch.object(core.front, "INTROSPECTION_TIMEOUT_S", 2), \
                contextlib.redirect_stderr(log), ThreadPoolExecutor(capacity) as pool:
            deadline = time.monotonic() + 5
            pending = []
            try:
                # Stagger connections so the listen backlog is never the bottleneck.
                for _ in range(capacity):
                    pending.append(pool.submit(self.post, REQUEST, TOKEN))
                    self.assertTrue(entered.acquire(timeout=1))
                self.assertFalse(slots.acquire(blocking=False))
                for request in pending:
                    status, headers, _ = request.result(timeout=deadline - time.monotonic())
                    self.assertEqual(503, status)
                    self.assertIn("Retry-After", headers)
                    self.assertNotIn("WWW-Authenticate", headers)
                with contextlib.ExitStack() as held:
                    for _ in range(capacity):
                        self.assertTrue(slots.acquire(timeout=deadline - time.monotonic()))
                        held.callback(slots.release)
                self.assertLess(time.monotonic(), deadline)
            finally:
                release.set()

        self.assertEqual([], core.Quipu.calls)
        self.assertNotIn(TOKEN, log.getvalue())
        self.assertNotIn(SECRET, log.getvalue())
        records = [json.loads(line) for line in log.getvalue().splitlines()]
        self.assertEqual([(503, "-")] * capacity,
                         [(r["status"], r["identity"]) for r in records])
        with patch.dict(core.TOKENS, {TOKEN: core.TOKENS["good"]}):
            self.assertFalse(self.call("quipu_search", {"query": "example"}, TOKEN)["isError"])
