"""Offline checks for the connector's issuer boundary."""
import base64
import contextlib
import http.client
import io
import json
import os
import secrets
import socket
import tempfile
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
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

    def answered(self, **claims):
        """One read with a token the issuer describes like this. None leaves a claim out."""
        claims = {k: v for k, v in {**core.TOKENS["good"], **claims}.items() if v is not None}
        core.Quipu.calls.clear()
        with patch.dict(core.TOKENS, {TOKEN: claims}):
            status, headers, _ = self.post(REQUEST, TOKEN)
        self.assertEqual(1 if status == 200 else 0, len(core.Quipu.calls))
        if status != 200:
            error = {401: "invalid_token", 403: "insufficient_scope"}[status]
            self.assertIn(f'error="{error}"', headers["WWW-Authenticate"])
        return status

    def test_only_listed_clients(self):
        self.config.clients = ["chat-app", "second-app"]
        for client in ("chat-app", "second-app"):
            self.assertEqual(200, self.answered(client_id=client))
        for client in ("some-other-app", "client", "CHAT-APP", "chat-app ", "chat-app,second-app", "",
                       ["chat-app"], {"chat-app": 1}, 7, True, None):
            with self.subTest(client=client):
                self.assertEqual(403, self.answered(client_id=client))

    def test_only_access_tokens(self):
        for kind in ("Bearer", "bearer", "BEARER", None):
            with self.subTest(kind=kind):
                self.assertEqual(200, self.answered(token_type=kind))
        for kind in ("refresh_token", "DPoP", "N_A", "Bearer ", "", ["Bearer"], 1, False):
            with self.subTest(kind=kind):
                self.assertEqual(401, self.answered(token_type=kind))

    def test_not_before(self):
        now, skew = time.time(), core.front.CLOCK_SKEW_S
        for start in (None, 0, -62135596800, now, now + skew - 10):
            with self.subTest(start=start):
                self.assertEqual(200, self.answered(nbf=start))
        for start in (now + skew + 10, 4102444800, float("inf"), float("-inf"), 10 ** 400, str(int(now)), True, [0]):
            with self.subTest(start=start):
                self.assertEqual(401, self.answered(nbf=start))

    def test_expiry_is_a_finite_number(self):
        for end in (1e999, -1e999, "4102444800", True, [4102444800]):
            with self.subTest(end=end):
                self.assertEqual(401, self.answered(exp=end))

    def test_required_scope_only_if_configured(self):
        for scope in (None, "", "email", 7):
            self.assertEqual(200, self.answered(scope=scope))
        self.config.required_scope = "memory offline_access"
        for scope in ("memory offline_access", "offline_access email memory"):
            with self.subTest(scope=scope):
                self.assertEqual(200, self.answered(scope=scope))
        for scope in (None, "", "email", "memory", "memory2 offline_access", "MEMORY offline_access",
                      ["memory", "offline_access"], 7):
            with self.subTest(scope=scope):
                self.assertEqual(403, self.answered(scope=scope))

    def test_starts_only_with_clients_and_a_whole_credential(self):
        with tempfile.TemporaryDirectory() as tmp:
            secret, empty = Path(tmp, "secret"), Path(tmp, "empty")
            secret.write_text(SECRET + "\n")
            empty.touch()
            env = {"CONNECTOR_RESOURCE": core.RESOURCE, "CONNECTOR_ISSUER": core.ISSUER,
                   "CONNECTOR_INTROSPECTION_URL": self.config.introspection_url,
                   "CONNECTOR_SUBJECTS": "op-1=Stiwi", "CONNECTOR_READ_GRAPHS": core.ALLOWED[0],
                   "CONNECTOR_CLIENTS": "chat-app, second-app", "CONNECTOR_SCOPE": "memory",
                   "CONNECTOR_INTROSPECTION_CLIENT_ID": "client",
                   "CONNECTOR_INTROSPECTION_SECRET_FILE": str(secret)}
            config = core.front.Config.from_env(env)
            self.assertEqual((["chat-app", "second-app"], "memory", "client", SECRET),
                             (config.clients, config.required_scope, config.introspection_client_id,
                              config.introspection_secret))
            for name, value in (("CLIENTS", None), ("CLIENTS", ""), ("CLIENTS", " , "),
                                ("INTROSPECTION_CLIENT_ID", None), ("INTROSPECTION_CLIENT_ID", "")):
                for file in (secret, empty):
                    changed = {**env, "CONNECTOR_INTROSPECTION_SECRET_FILE": str(file), f"CONNECTOR_{name}": value}
                    changed = {k: v for k, v in changed.items() if v is not None}
                    with self.subTest(name=name, value=value, file=file.name), \
                            self.assertRaises(core.front.ConfigError) as refused:
                        core.front.Config.from_env(changed)
                    self.assertNotIn(SECRET, str(refused.exception))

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

    def test_a_dripping_issuer_has_one_deadline(self):
        for head in (b"", b"HTTP/1.0 200 OK\r\nX-Slow: ", b"HTTP/1.0 200 OK\r\n\r\n",
                     b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n"):
            class Dripping(core.Issuer):
                def do_POST(self):
                    self.rfile.read(int(self.headers["Content-Length"]))
                    with contextlib.suppress(OSError):
                        self.wfile.write(head)
                        for _ in range(60):
                            time.sleep(0.05)
                            self.wfile.write(b" " if head.endswith(b"\r\n") and b"chunked" not in head else b"1")

            introspector = self.server.connector.introspector
            with self.subTest(head=head), patch.object(self.issuer, "RequestHandlerClass", Dripping):
                start = time.monotonic()
                with patch.object(core.front, "INTROSPECTION_TIMEOUT_S", 0.3):
                    self.assertEqual(503, self.post(REQUEST, TOKEN)[0])
                self.assertLess(time.monotonic() - start, 1)
                # What is left of the request's own time is a limit too.
                start = time.monotonic()
                with self.assertRaises(core.front.IssuerUnavailable):
                    introspector.principal(TOKEN, start + 0.3)
                self.assertLess(time.monotonic() - start, 1)
        self.assertEqual([], core.Quipu.calls)

    def test_a_slow_connection_and_a_slow_handshake_share_one_deadline(self):
        limit = 1.6
        with socket.socket() as listener, contextlib.ExitStack() as opened:
            listener.bind(("127.0.0.1", 0))
            listener.listen(0)
            address = listener.getsockname()
            # Fill the backlog, so that the next connection must ask again after a second.
            for _ in range(10):
                try:
                    opened.enter_context(socket.create_connection(address, timeout=0.2))
                except TimeoutError:
                    break
            else:
                self.skipTest("this system does not hold connections back when the backlog is full")
            stop, accepted = threading.Event(), []

            def accept():
                """Make room after a while, then never answer the handshake."""
                stop.wait(0.3)
                listener.settimeout(0.05)
                while not stop.is_set():
                    with contextlib.suppress(TimeoutError):
                        client = listener.accept()[0]
                        accepted.append((client, time.monotonic()))

            thread = threading.Thread(target=accept)
            thread.start()
            introspector = core.front.Introspector(
                replace(self.config, introspection_url=f"https://127.0.0.1:{address[1]}/i"))
            try:
                start = time.monotonic()
                with patch.object(core.front, "INTROSPECTION_TIMEOUT_S", limit), \
                        self.assertRaises(core.front.IssuerUnavailable):
                    introspector.principal(TOKEN)
                took = time.monotonic() - start
            finally:
                stop.set()
                thread.join()
                for client, _ in accepted:
                    client.close()
        # The connection itself was slow, and the handshake got only what was left.
        self.assertGreater(accepted[-1][1] - start, 0.5)
        self.assertGreater(took, limit - 0.1)
        self.assertLess(took, limit + 0.3)

    def wait(self, settled):
        end = time.monotonic() + 3
        while not settled() and time.monotonic() < end:
            time.sleep(0.01)

    @contextlib.contextmanager
    def junk(self, count=40):
        """The issuer thinks about made-up tokens for long. More of them wait than there are places."""
        asked, release = [], threading.Event()

        class Thinking(core.Issuer):
            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                asked.append(body)
                if b"junk" in body:
                    release.wait(8)
                self.rfile = io.BytesIO(body)
                super().do_POST()

        def send(n):
            with contextlib.suppress(OSError, http.client.HTTPException):
                return self.post(REQUEST, f"junk-{n}")[0]

        with patch.object(self.issuer, "RequestHandlerClass", Thinking), ThreadPoolExecutor(count) as pool, \
                contextlib.redirect_stderr(io.StringIO()):
            try:
                pending = [pool.submit(send, n) for n in range(count)]
                # Until only those that wait for the issuer are left.
                self.wait(lambda: sum(not p.done() for p in pending) <= core.front.MAX_UNCONFIRMED <= len(asked))
                yield asked, release, pending
            finally:
                release.set()

    def attempt(self, token):
        try:
            return self.post(REQUEST, token)[:2]
        except (OSError, http.client.HTTPException) as exc:
            return type(exc).__name__, {}

    def test_junk_tokens_leave_places_for_a_confirmed_one(self):
        self.assertEqual(200, self.attempt("good")[0])
        with patch.dict(core.TOKENS, {TOKEN: core.TOKENS["good"]}), self.junk() as (asked, release, pending):
            for _ in range(5):
                self.assertEqual(200, self.attempt("good")[0])
            # A new token has to wait its turn, and is told to come back.
            before = len(asked)
            status, headers = self.attempt(TOKEN)
            self.assertEqual((503, "5"), (status, headers.get("Retry-After")))
            self.assertNotIn("WWW-Authenticate", headers)
            self.assertEqual(before, len(asked))
            release.set()
            answers = [request.result(5) for request in pending]
            self.assertEqual(core.front.MAX_UNCONFIRMED, answers.count(401))
            self.assertLessEqual(set(answers), {401, 503, None})  # None: there was no place at all
            self.assertEqual(200, self.attempt(TOKEN)[0])

    def test_a_new_token_gets_a_place_while_others_send_junk(self):
        class Slow(core.Issuer):
            def do_POST(self):
                time.sleep(0.2)
                super().do_POST()

        clients, tries, stop = 16, 10, threading.Event()

        def flood(n):
            count = 0
            while not stop.is_set():
                count += 1
                self.attempt(f"junk-{n}-{count}")

        self.assertEqual(200, self.attempt("good")[0])
        fresh = {f"{TOKEN}-{n}": core.TOKENS["good"] for n in range(tries)}
        with patch.dict(core.TOKENS, fresh), patch.object(self.issuer, "RequestHandlerClass", Slow), \
                contextlib.redirect_stderr(io.StringIO()), ThreadPoolExecutor(clients) as pool:
            try:
                for n in range(clients):
                    pool.submit(flood, n)
                time.sleep(0.5)
                answers = [(self.attempt(token)[0], self.attempt("good")[0]) for token in fresh]
            finally:
                stop.set()
        new, confirmed = zip(*answers)
        self.assertGreaterEqual(new.count(200), 9, new)
        self.assertEqual((200,) * tries, confirmed)

    def test_slow_headers_and_junk_tokens_together_leave_eight_places(self):
        front = core.front
        self.assertEqual(8, front.MAX_REQUESTS - front.MAX_SLOW_HEADERS - front.MAX_UNCONFIRMED)

    def test_a_confirmed_token_gets_through_slow_headers_and_junk_together(self):
        self.assertEqual(200, self.attempt("good")[0])
        slots = self.server.slots
        with contextlib.ExitStack() as opened, contextlib.redirect_stderr(io.StringIO()):
            for _ in range(core.front.MAX_SLOW_HEADERS):
                client = opened.enter_context(socket.create_connection(self.server.server_address, timeout=2))
                client.sendall(b"POST /mcp HTTP/1.1\r\nX-Slow: ")
            self.wait(lambda: slots._value == core.front.MAX_REQUESTS - core.front.MAX_SLOW_HEADERS)
            with self.junk() as (asked, _, _):
                self.assertEqual([200] * 30, [self.attempt("good")[0] for _ in range(30)])
                self.assertEqual(core.front.MAX_UNCONFIRMED, sum(b"junk" in body for body in asked))
        self.wait(lambda: slots._value == core.front.MAX_REQUESTS)
        self.assertEqual(core.front.MAX_REQUESTS, slots._value)

    def test_the_front_limits_every_answer_that_junk_gets(self):
        with self.junk() as (_, release, pending):
            release.set()
            answers = {request.result(5) for request in pending} - {None}
        self.assertEqual({401, 503}, answers)
        readme = (core.ROOT / "connector/core/README.md").read_text(encoding="utf-8")
        front = readme.partition("## Before it is exposed")[2].partition("\n## ")[0]
        rule = next(line for line in front.splitlines() if "answers for each source address" in line)
        for status in answers:
            self.assertIn(str(status), rule)

    def test_a_confirmed_token_is_still_checked_every_time(self):
        with patch.dict(core.TOKENS, {TOKEN: core.TOKENS["good"]}):
            self.assertEqual(200, self.attempt(TOKEN)[0])
            for claims, refused in (({"active": False}, 401), ({**core.TOKENS["good"], "sub": "x"}, 403)):
                with self.subTest(refused=refused), self.junk() as (asked, _, _):
                    before = len(asked)
                    self.assertEqual(200, self.attempt(TOKEN)[0])
                    self.assertEqual(before + 1, len(asked))
                    core.Quipu.calls.clear()
                    with patch.dict(core.TOKENS, {TOKEN: claims}):
                        self.assertEqual(refused, self.attempt(TOKEN)[0])
                        # It has lost its place, so it now waits with the others.
                        self.assertEqual(503, self.attempt(TOKEN)[0])
                    self.assertEqual([], core.Quipu.calls)
                self.assertEqual(200, self.attempt(TOKEN)[0])

    def test_confirmed_tokens_are_few_and_not_stored_as_text(self):
        introspector = self.server.connector.introspector
        many = {f"{TOKEN}-{n}": core.TOKENS["good"] for n in range(core.front.MAX_CONFIRMED + 5)}
        with patch.dict(core.TOKENS, many):
            for token in many:
                introspector.principal(token)
        for token in ("nonsense", "stranger"):
            with self.assertRaises((core.front.Unauthorized, core.front.Forbidden)):
                introspector.principal(token)
        self.assertEqual(core.front.MAX_CONFIRMED, len(introspector.confirmed))
        self.assertNotIn(TOKEN, repr(vars(introspector)))

    def test_silent_issuer_releases_all_listener_slots(self):
        capacity = core.front.MAX_REQUESTS
        entered = threading.Semaphore(0)
        release = threading.Event()

        class Silent(core.Issuer):
            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                entered.release()
                release.wait(8)

        with patch.dict(core.TOKENS, {TOKEN: core.TOKENS["good"]}):
            self.assertEqual(200, self.attempt(TOKEN)[0])  # only a confirmed token may take every place
        core.Quipu.calls.clear()
        log = io.StringIO()
        slots = self.server.slots
        # The server logs and gives the place back just after it has answered.
        self.wait(lambda: slots._value == capacity)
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
