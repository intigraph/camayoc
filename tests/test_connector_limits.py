"""Loopback request budgets and access logs, with a fake issuer and dispatcher."""
import io
import json
import select
import socket
import threading
import time
import unittest
from contextlib import redirect_stderr
from unittest.mock import Mock, patch

from connector.core import server

TIMEOUT = 0.6
HEAD = b"POST /mcp HTTP/1.1\r\nAuthorization: Bearer private-token\r\n"
CALL = {"id": 1, "method": "tools/call",
        "params": {"name": "quipu_search", "arguments": {"query": "private-query"}}}


def post(msg):
    body = json.dumps(msg).encode()
    return HEAD + b"Content-Length: %d\r\n\r\n" % len(body) + body


class RequestLimits(unittest.TestCase):
    def setUp(self):
        self.log = io.StringIO()
        capture = redirect_stderr(self.log)
        capture.__enter__()
        self.addCleanup(capture.__exit__, None, None, None)
        config = server.Config("https://example.test/mcp", "issuer", "unused",
                               {"private-subject": "Operator"}, ["urn:test"], clients=["app"], port=0)
        auth = Mock()
        auth.principal.return_value = server.Principal("private-subject", "Operator")
        with patch.multiple(server, create=True, REQUEST_SECONDS=TIMEOUT,
                            MAX_REQUESTS=3, MAX_SLOW_HEADERS=1):
            self.http = server.build(config, introspector=auth)
        self.call = Mock(return_value=server.memory.Outcome(0, ["private-result"]))
        self.http.connector.call = self.call
        thread = threading.Thread(target=self.http.serve_forever, args=(0.01,))
        thread.start()
        self.addCleanup(self.http.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(self.http.shutdown)

    def connect(self, data=b""):
        client = socket.create_connection(self.http.server_address, timeout=2)
        self.addCleanup(client.close)
        client.sendall(data)
        return client

    def read(self, client):
        data = bytearray()
        try:
            while chunk := client.recv(4096):
                data.extend(chunk)
        except ConnectionResetError:
            pass
        return bytes(data)

    def test_silent(self):
        client = self.connect()
        client.settimeout(TIMEOUT * 2)
        self.assertEqual(self.read(client), b"")

    def drip(self, prefix):
        client = self.connect(prefix)
        client.settimeout(0.05)
        for _ in range(22):
            try:
                client.sendall(b"x")
                if not client.recv(4096):
                    return
            except socket.timeout:
                continue
            except ConnectionError:
                return
        self.fail("dripping client still connected")

    def test_dripping_headers(self):
        self.drip(HEAD + b"X-Private: ")

    def test_dripping_body(self):
        self.drip(HEAD + b"Content-Length: 100\r\n\r\n")

    def test_shared_deadline(self):
        client = self.connect(HEAD)
        time.sleep(TIMEOUT * 0.65)
        client.sendall(b"Content-Length: 100\r\n\r\n{")
        client.settimeout(TIMEOUT * 0.75)
        self.read(client)

    def test_short_body_never_dispatches(self):
        client = self.connect(post(CALL).replace(b"Content-Length: ", b"Content-Length: 1"))
        client.shutdown(socket.SHUT_WR)
        self.assertIn(b" 400 ", self.read(client))
        self.call.assert_not_called()

    def test_slow_headers_leave_room_for_operator(self):
        waiting = [self.connect(HEAD) for _ in range(6)]
        time.sleep(0.3)
        self.assertIn(b" 200 ", self.read(self.connect(post(CALL))))
        closed, _, _ = select.select(waiting, [], [], 0)
        self.assertGreaterEqual(len(closed), 5)

    def test_full_load_twice_and_slow_tool(self):
        for _ in range(2):
            entered = threading.Barrier(4, timeout=2)
            release = threading.Event()

            def slow(*args):
                entered.wait()
                release.wait(3)
                return self.call.return_value

            self.call.side_effect = slow
            clients = [self.connect(post(CALL)) for _ in range(3)]
            try:
                entered.wait()
                excess = self.connect()
                excess.settimeout(0.25)
                self.assertEqual(self.read(excess), b"")
                time.sleep(TIMEOUT + 0.1)
            finally:
                release.set()
            for client in clients:
                self.assertIn(b"private-result", self.read(client))
            self.assertIn(b" 400 ", self.read(self.connect(HEAD + b"Content-Length: 1\r\n\r\n!")))
            self.read(self.half_closed())

    def half_closed(self):
        client = self.connect(b"POST ")
        client.shutdown(socket.SHUT_WR)
        return client

    def test_safe_log(self):
        for request in (post(CALL), post({"id": 2, "method": "private\nmethod"}),
                        post({"id": 3, "method": "tools/call", "params": {"name": "private\ntool"}}),
                        b"GET /private-path HTTP/1.0\r\nX-Data: private-header\r\n\r\n",
                        b"POST /mcp HTTP/1.0\r\n\r\n", b"PRIVATE / HTTP/1.0\r\n\r\n"):
            self.read(self.connect(request))
        data = self.log.getvalue()
        self.assertNotIn("private", data.lower())
        rows = [json.loads(line) for line in data.splitlines()]
        self.assertEqual([row["status"] for row in rows], [200, 200, 200, 404, 401, 501])
        self.assertEqual([row["method"] for row in rows], ["tools/call", "other", "tools/call",
                                                          "other", "other", "other"])
        self.assertEqual([row["tool"] for row in rows], ["quipu_search", "-", "other", "-", "-", "-"])
        self.assertEqual([row["identity"] for row in rows], ["Operator"] * 3 + ["-"] * 3)
        for row in rows:
            self.assertGreaterEqual(row["ms"], 0)
            self.assertTrue(row["time"])
