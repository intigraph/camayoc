"""The handoff of a proposed decision to the curator (connector/core/handoff.py, connector/curator).

The live cases run both halves against a real quipu-server on a throwaway store,
with an in-process transport between them. The transport cases talk mutual TLS to
a loopback listener that lives only as long as its test.
"""
import http.server
import ipaddress
import json
import ssl
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import test_connector_writes as writes
from camayoc_cli import memory, quipu
from quipu_bin_guard import requires_quipu_memory_server
from scratch_curator import CONNECTOR, ScratchCurator, decision_proposals

card, core, front, handoff = writes.card, writes.core, writes.front, writes.handoff
A, B, DECISION = writes.A, writes.B, writes.DECISION
TUPLE = {"decision": "https://example.test/d/1", "request": "urn:camayoc:decision-request:" + "ab" * 32,
         "seed": B["itemPrefix"] + "demo-1", "itemRevision": 7}


def raw(value) -> bytes:
    return json.dumps(value).encode()


class Format(unittest.TestCase):
    def test_only_the_exact_four_keys_are_a_handoff(self):
        self.assertEqual(TUPLE, handoff.decode(handoff.encode(TUPLE)))
        good = handoff.encode(TUPLE).decode()
        bad = {"extra key": raw({**TUPLE, "expiresAt": 1}), "not an object": raw([TUPLE]), "empty": b"",
               "a key twice": good.replace("{", '{"itemRevision":6,', 1).encode(), "not UTF-8": b"\xff",
               "a trailing value": good.encode() + b"{}", "too long": good.encode() + b" " * handoff.MAX_BODY,
               "too deep": b"[" * 8000}
        bad |= {f"no {key}": raw({k: v for k, v in TUPLE.items() if k != key}) for key in TUPLE}
        bad |= {f"itemRevision {v!r}": raw({**TUPLE, "itemRevision": v})
                for v in (0, -1, 7.0, "7", True, None, 2 ** 53)}
        bad |= {f"{key} {v!r}": raw({**TUPLE, key: v}) for key in ("decision", "request", "seed")
                for v in ("", "demo-1", 7, None, ["https://example.test/x"], "https://example.test/> } #",
                          "https://example.test/x\n", "https://example.test/\ud800")}
        for name, body in bad.items():
            with self.subTest(name), self.assertRaises(ValueError):
                handoff.decode(body)

    def test_an_answer_counts_only_if_it_is_exactly_for_this_handoff(self):
        ok = {"outcome": "created", **TUPLE, "requestRevision": 1, "expiresAt": 1900000000}
        self.assertEqual(ok, handoff.read_reply(201, raw(ok), TUPLE))
        self.assertEqual("existing", handoff.read_reply(200, raw({**ok, "outcome": "existing"}), TUPLE)["outcome"])
        for status, outcome in ((400, "invalid"), (403, "forbidden"), (404, "missing"), (409, "conflict"),
                                (503, "unavailable")):
            with self.subTest(outcome), self.assertRaisesRegex(handoff.Refused, outcome):
                handoff.read_reply(status, raw({"outcome": outcome}), TUPLE)
        unclear = [(503, {"outcome": "unknown"}), (200, ok), (201, {**ok, "itemRevision": 8}),
                   (201, {**ok, "itemRevision": 7.0}), (201, {**ok, "requestRevision": True}),
                   (201, {**ok, "note": "x"}), (201, {"outcome": "created"}), (409, {"outcome": "missing"}),
                   (409, {"outcome": "conflict", "detail": "x"}), (409, {"outcome": ["conflict"]}), (409, {}),
                   (302, {"outcome": "created"}), (500, {"outcome": "unavailable"}), (502, "bad gateway")]
        for status, reply in unclear:
            with self.subTest(status=status, reply=reply), self.assertRaises(handoff.Unresolved):
                handoff.read_reply(status, raw(reply), TUPLE)
        with self.assertRaises(handoff.Unresolved):
            handoff.read_reply(409, b'{"outcome":"conflict","outcome":"conflict"}', TUPLE)


class Transport:
    """Answers with a fixed result, or raises it."""

    def __init__(self, result):
        self.result, self.posts = result, 0

    def check(self):
        pass

    def post(self, body):
        self.posts += 1
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


class OneAttempt(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.journal = handoff.Journal(temp.name)

    def test_only_a_definite_end_allows_another_attempt(self):
        cases = [("not sent", handoff.NotSent("x"), handoff.NotSent, True),
                 ("refused", (409, raw({"outcome": "conflict"})), handoff.Refused, True),
                 ("unavailable", (503, raw({"outcome": "unavailable"})), handoff.Refused, True),
                 ("unknown", (503, raw({"outcome": "unknown"})), handoff.Unresolved, False),
                 ("no answer", TimeoutError(), handoff.Unresolved, False),
                 ("unreadable", (200, b"<html>"), handoff.Unresolved, False)]
        for number, (name, result, error, again) in enumerate(cases, 1):
            with self.subTest(name):
                one, transport = {**TUPLE, "itemRevision": number}, Transport(result)
                with self.assertRaises(error):
                    handoff.Curator(transport, self.journal).send(one)
                # A new object: what is remembered is on disk, so a restart keeps it.
                with self.assertRaises(error):
                    handoff.Curator(transport, handoff.Journal(self.journal.directory)).send(one)
                self.assertEqual(2 if again else 1, transport.posts)
                self.assertEqual(0 if again else 1, len(list(self.journal.directory.glob(f"*-{number}.json"))))

    def test_out_of_order_replies_keep_each_proposals_card_on_replay(self):
        first, second = TUPLE["decision"], "https://example.test/d/2"
        seed, revision = TUPLE["seed"], TUPLE["itemRevision"]
        fields = {iri: {**writes.RIKUY["fields"], "decidedIn": [seed], "chose": [choice]}
                  for iri, choice in ((first, "Print on paper"), (second, "Publish online"))}
        expected = {iri: card.request_id(iri, data) for iri, data in fields.items()}
        self.assertNotEqual(expected[first], expected[second])
        cards, posts, completed, pending = {}, [], [], []

        def look(iri):
            return fields[iri], False, cards.get(iri), {"status": "proposed", "signed": False}

        def post(body):
            proposal = handoff.decode(body)
            iri = proposal["decision"]
            posts.append((iri, proposal["request"]))
            request = card.build_request(iri, fields[iri], revision=1, item_revision=revision,
                                         expires_at=1900000000 + len(posts))
            cards[iri] = request
            # Finish the other desk's handoff before returning the first reply.
            if len(posts) == 1:
                submit(second)
                pending.extend(handoff.decode(path.read_bytes()) for path in self.journal.directory.glob("*.json"))
            return 201, raw({**proposal, "outcome": "created", "requestRevision": 1,
                             "expiresAt": request["expiresAt"]})

        transport = Transport(None)
        transport.post = post
        curator = handoff.Curator(transport, self.journal)

        def submit(iri):
            desk = card.CardDesk(None, None, curator=curator, clock=lambda: 1800000000)
            desk.look = look
            desk.item = lambda item: (item, revision)
            result = desk.hand_over(iri, seed, revision)
            completed.append((iri, result["card"], result["published"]))

        submit(first)
        self.assertEqual([{**TUPLE, "request": expected[first]}], pending)
        self.assertEqual([], list(self.journal.directory.iterdir()))
        submit(first)
        submit(second)
        self.assertEqual([(second, expected[second], True), (first, expected[first], True),
                          (first, expected[first], False), (second, expected[second], False)], completed)
        self.assertEqual([(first, expected[first]), (second, expected[second])], posts)

    def test_a_journal_that_cannot_be_cleaned_changes_no_answer(self):
        transport = Transport((409, raw({"outcome": "conflict"})))
        curator = handoff.Curator(transport, self.journal)
        with patch.object(Path, "unlink", side_effect=PermissionError()):
            with self.assertRaises(handoff.Refused):
                curator.send(TUPLE)
            curator.settle(TUPLE)
        with self.assertRaises(handoff.Unresolved):
            curator.send(TUPLE)
        self.assertEqual(1, transport.posts)

    def test_a_handoff_that_is_not_valid_is_not_sent(self):
        transport = Transport(TimeoutError())
        with self.assertRaises(handoff.NotSent):
            handoff.Curator(transport, self.journal).send({**TUPLE, "seed": "demo-1"})
        self.assertEqual((0, []), (transport.posts, list(self.journal.directory.iterdir())))

    def test_without_a_journal_nothing_is_sent(self):
        transport = Transport((409, raw({"outcome": "conflict"})))
        curator = handoff.Curator(transport, handoff.Journal(self.journal.directory / "absent"))
        for call in (curator.check, lambda: curator.send(TUPLE)):
            with self.assertRaises(handoff.NotSent):
                call()
        self.assertEqual(0, transport.posts)


class TwoProposals(unittest.TestCase):
    """One handoff has no known end. Another one, for another proposal, does not depend on it."""

    LOST = TUPLE
    # The same item revision on purpose: only the request tells the two journal entries apart.
    OTHER = {**TUPLE, "decision": "https://example.test/d/2", "seed": B["itemPrefix"] + "demo-2",
             "request": "urn:camayoc:decision-request:" + "cd" * 32}
    RECEIPT = {"outcome": "created", **OTHER, "requestRevision": 1, "expiresAt": 1900000000}

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory, self.posts, self.transport = Path(temp.name), [], Transport(None)
        self.transport.post = self.answer

    def answer(self, body):
        """The mock curator: no answer for the one proposal, a receipt for the other."""
        self.posts.append(handoff.decode(body))
        if self.posts[-1] == self.LOST:
            raise TimeoutError()
        return 201, raw(self.RECEIPT)

    def restarted(self):
        """A connector that knows only what is on disk."""
        return handoff.Curator(self.transport, handoff.Journal(self.directory))

    def pending(self):
        return {path.name: handoff.decode(path.read_bytes()) for path in self.directory.iterdir()}

    def test_a_lost_answer_does_not_hold_up_another_proposal_after_a_restart(self):
        with self.assertRaises(handoff.Unresolved):
            self.restarted().send(self.LOST)
        self.assertEqual([self.LOST], list(self.pending().values()))
        curator = self.restarted()
        self.assertEqual(self.RECEIPT, curator.send(self.OTHER))
        for sender in (curator, self.restarted()):
            with self.assertRaisesRegex(handoff.Unresolved, "was not sent again"):
                sender.send(self.LOST)
        self.assertEqual([self.LOST, self.OTHER], self.posts)
        self.assertIn(self.LOST, self.pending().values())

    def test_settling_one_handoff_keeps_the_evidence_of_the_other(self):
        with self.assertRaises(handoff.Unresolved):
            self.restarted().send(self.LOST)
        evidence = self.pending()
        curator = self.restarted()
        curator.send(self.OTHER)
        self.assertEqual(2, len(self.pending()))
        curator.settle(self.OTHER)
        self.assertEqual(evidence, self.pending(), "the same file still names the same proposal")
        with self.assertRaisesRegex(handoff.Unresolved, "was not sent again"):
            self.restarted().send(self.LOST)
        self.assertEqual([self.LOST, self.OTHER], self.posts)
        self.assertEqual(([self.LOST], evidence), (list(evidence.values()), self.pending()))


class Listener(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        self.server.seen.append((self.path, self.rfile.read(int(self.headers["Content-Length"]))))
        if self.server.answer == "slow":
            self.server.release.wait(10)
            return
        status, headers, body = self.server.answer
        self.send_response(status)
        for key, value in headers.items():
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_GET = do_POST

    def log_message(self, *args):
        pass


class QuietServer(http.server.ThreadingHTTPServer):
    def handle_error(self, *args):  # a refused handshake is what some cases want
        pass


class MutualTls(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            from cryptography import x509
        except ImportError:
            raise unittest.SkipTest("cryptography is not installed") from None
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import ec
        from cryptography.x509.oid import NameOID
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.dir, now = Path(temp.name), datetime.now(timezone.utc)

        def make(name, issuer=None, ca=False):
            key = ec.generate_private_key(ec.SECP256R1())
            subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
            builder = (x509.CertificateBuilder().subject_name(subject).public_key(key.public_key())
                       .issuer_name(issuer[0].subject if issuer else subject)
                       .serial_number(x509.random_serial_number())
                       .not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=1))
                       .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True)
                       .add_extension(x509.SubjectAlternativeName(
                           [x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), critical=False)
                       .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
                       .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(
                           (issuer[1] if issuer else key).public_key()), critical=False))
            if ca:
                builder = builder.add_extension(x509.KeyUsage(
                    digital_signature=True, key_cert_sign=True, crl_sign=True, content_commitment=False,
                    key_encipherment=False, data_encipherment=False, key_agreement=False, encipher_only=False,
                    decipher_only=False), critical=True)
            cert = builder.sign(issuer[1] if issuer else key, hashes.SHA256())
            (cls.dir / f"{name}.pem").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
            (cls.dir / f"{name}.key").write_bytes(key.private_bytes(
                serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
            return cert, key

        authority = make("authority", ca=True)
        make("curator", authority)
        make("connector", authority)
        make("stranger")

    def listen(self, answer):
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(self.dir / "curator.pem", self.dir / "curator.key")
        context.load_verify_locations(self.dir / "authority.pem")
        context.verify_mode = ssl.CERT_REQUIRED
        server = QuietServer(("127.0.0.1", 0), Listener)
        server.socket = context.wrap_socket(server.socket, server_side=True)
        server.answer, server.seen, server.release = answer, [], threading.Event()
        threading.Thread(target=server.serve_forever, args=(.05,), daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.addCleanup(server.release.set)
        return server

    def settings(self, port, client="connector", authority="authority"):
        return {"origin": f"https://127.0.0.1:{port}", "authority": str(self.dir / f"{authority}.pem"),
                "certificate": str(self.dir / f"{client}.pem"), "key": str(self.dir / f"{client}.key"),
                "journal": str(self.dir)}

    def client(self, port, timeout=5.0, **kwargs):
        return handoff.Https(handoff.HandoffConfig(**self.settings(port, **kwargs)), timeout)

    def test_one_post_to_the_one_path(self):
        server = self.listen((409, {}, raw({"outcome": "conflict"})))
        client = self.client(server.server_port)
        client.check()
        self.assertEqual([], server.seen, "a check sends no request")
        with patch.dict("os.environ", {"HTTPS_PROXY": "http://127.0.0.1:1", "ALL_PROXY": "http://127.0.0.1:1"}):
            self.assertEqual((409, raw({"outcome": "conflict"})), client.post(b"{}"))
        self.assertEqual([("/v1/decision-proposals", b"{}")], server.seen)

    def test_a_redirect_is_not_followed(self):
        other = self.listen((201, {}, b"{}"))
        server = self.listen((307, {"Location": f"https://127.0.0.1:{other.server_port}/x"}, b""))
        status, body = self.client(server.server_port).post(b"{}")
        with self.assertRaises(handoff.Unresolved):
            handoff.read_reply(status, body, TUPLE)
        self.assertEqual((1, []), (len(server.seen), other.seen))

    def test_a_slow_curator_ends_as_unresolved_after_one_request(self):
        server = self.listen("slow")
        curator = handoff.Curator(self.client(server.server_port, timeout=.5), handoff.Journal(self.dir))
        started = time.monotonic()
        with self.assertRaises(handoff.Unresolved):
            curator.send(TUPLE)
        self.assertLess(time.monotonic() - started, 5)
        self.assertEqual(1, len(server.seen))

    def test_both_sides_must_prove_who_they_are(self):
        server = self.listen((409, {}, raw({"outcome": "conflict"})))
        with self.assertRaises(handoff.NotSent):
            self.client(server.server_port, authority="stranger").check()
        with self.assertRaises((handoff.NotSent, OSError)):
            self.client(server.server_port, client="stranger").post(b"{}")
        with self.assertRaises(handoff.NotSent):
            self.client(core.closed_port()).check()
        self.assertEqual([], server.seen)

    def test_the_handoff_is_off_unless_it_is_switched_on_and_configured(self):
        path, cards = self.dir / "curator.json", self.dir / "card.json"
        good = self.settings(443)
        cards.write_text(json.dumps({"boundary": B, "operators": {"Operator": {**writes.WHO, "audience": "x"}}}))
        env = {"CONNECTOR_RESOURCE": core.RESOURCE, "CONNECTOR_ISSUER": core.ISSUER,
               "CONNECTOR_INTROSPECTION_URL": "http://x/i", "CONNECTOR_SUBJECTS": "op-1=Operator",
               "CONNECTOR_CLIENTS": "chat-app",
               "CONNECTOR_READ_GRAPHS": core.ALLOWED[0], "CONNECTOR_CARD_FILE": str(cards)}
        on = {**env, "CONNECTOR_CURATOR_HANDOFF": "on", "CONNECTOR_CURATOR_FILE": str(path)}
        path.write_text(json.dumps(good))
        self.assertEqual("127.0.0.1", front.Config.from_env(on).curator.transport.host)
        for name, off in (("nothing set", env), ("file only", {**env, "CONNECTOR_CURATOR_FILE": str(path)}),
                          ("empty", {**on, "CONNECTOR_CURATOR_HANDOFF": ""}),
                          ("off", {**on, "CONNECTOR_CURATOR_HANDOFF": "off"}),
                          ("no file", {**env, "CONNECTOR_CURATOR_HANDOFF": "on"})):
            with self.subTest(name):
                self.assertIsNone(front.Config.from_env(off).curator)
        with self.assertRaises(front.ConfigError):
            front.Config.from_env({**on, "CONNECTOR_CURATOR_HANDOFF": "yes"})
        bad = [{**good, "origin": origin} for origin in (
            "http://127.0.0.1", "https://", "https://a.test/", "https://a.test/x", "https://a.test?x",
            "https://u:p@a.test", "https://a.test:x", "a.test")]
        bad += [{**good, "extra": "x"}, {**good, "key": ""}, {**good, "certificate": str(self.dir / "none")},
                {k: v for k, v in good.items() if k != "journal"}, []]
        for data in bad:
            path.write_text(json.dumps(data))
            with self.subTest(data=str(data)[:60]), self.assertRaises(front.ConfigError):
                front.Config.from_env(on)


@requires_quipu_memory_server
class Handoff(writes.ScratchStore):
    def args(self, **changes):
        return {**DECISION, "about": self.about, "decidedIn": self.item, **changes}

    def record(self, **changes):
        result = self.call("record_decision", self.args(**changes))
        return result["isError"], result["content"][0]["text"], result.get("structuredContent", {})

    def tuple(self, iri, **changes):
        fields, _ = self.curator.desk.decision(iri)
        return {"decision": iri, "request": card.request_id(iri, fields), "seed": B["itemPrefix"] + self.item,
                "itemRevision": 3, **changes}

    def ask(self, body, caller=CONNECTOR, curator=None):
        status, reply = (curator or self.curator).service.post(
            caller, body if isinstance(body, bytes) else raw(body))
        return status, json.loads(reply)

    def refused(self, status, outcome, body, **kwargs):
        before = self.api("/watermark")
        self.assertEqual((status, {"outcome": outcome}), self.ask(body, **kwargs))
        self.assertEqual(before, self.api("/watermark"), "the store has a new transaction")

    def unpublished(self, **changes):
        """A stored proposal without a card."""
        with patch.object(ScratchCurator, "post", side_effect=handoff.NotSent("the curator can't be reached")):
            error, _, data = self.record(**changes)
        self.assertTrue(error)
        self.assertEqual(("proposed", False), (data["status"], data["published"]))
        return data["iri"]

    # -- the curator's half -----------------------------------------------------------------

    def test_a_card_is_created_once_and_then_exists(self):
        one = self.tuple(self.unpublished())
        status, reply = self.ask(one)
        [request] = self.cards()
        self.assertEqual((201, {"outcome": "created", **one, "requestRevision": 1,
                                "expiresAt": request["expiresAt"]}), (status, reply))
        before = self.api("/watermark")
        self.assertEqual((200, {**reply, "outcome": "existing"}), self.ask(one))
        self.assertEqual(before, self.api("/watermark"))
        # The answer is not an approval, and it can't be used as one.
        self.assertEqual(("proposed", False), tuple(self.status(one["decision"])[k] for k in ("status", "signed")))
        self.assertTrue(self.call("declare_decision", {"iri": one["decision"]})["isError"])

    def test_the_curator_checks_the_caller_first_and_then_every_part(self):
        one = self.tuple(self.unpublished())
        for caller in (None, "", "urn:x:someone-else"):
            self.refused(403, "forbidden", b"not even JSON", caller=caller)
        self.refused(400, "invalid", {**one, "note": "x"})
        self.refused(404, "missing", {**one, "decision": one["decision"] + "x"})
        self.refused(409, "conflict", {**one, "request": "urn:camayoc:decision-request:" + "0" * 64})
        self.refused(409, "conflict", {**one, "seed": B["itemPrefix"] + "demo-none"})
        self.refused(409, "conflict", {**one, "seed": "https://elsewhere.test/item/" + self.item})
        self.refused(409, "conflict", {**one, "itemRevision": 2})
        self.refused(409, "conflict", {**one, "itemRevision": 4})
        self.set_item(4)
        self.refused(409, "conflict", one)
        self.set_item(3, "https://schema.org/CompletedActionStatus")
        self.refused(409, "conflict", one)
        self.set_item(3)
        self.rewrite(one["decision"], "Burn the press")
        self.refused(409, "conflict", one)
        self.rewrite(one["decision"], DECISION["chose"])
        self.assertEqual(201, self.ask(one)[0], "the same tuple works once everything fits again")

    def test_a_replaced_proposal_or_one_without_a_signer_gets_no_card(self):
        old = self.tuple(self.unpublished())
        self.propose_later(chose="Ship the audio edition")
        self.refused(409, "conflict", old)
        self.setUp()
        one = self.tuple(self.unpublished())
        with patch.object(card.CardDesk, "operator", side_effect=card.CardError("no key")):
            self.refused(409, "conflict", one)

    def test_a_store_that_does_not_answer_is_unavailable_before_and_unknown_after(self):
        one = self.tuple(self.unpublished())
        real, reads = card.CardDesk.look, []

        def second_read_fails(desk, iri):
            reads.append(iri)
            if len(reads) == 2:
                raise quipu.Unreachable("connection lost")
            return real(desk, iri)

        with patch.object(card.CardDesk, "look", side_effect=quipu.Unreachable("connection lost")):
            self.refused(503, "unavailable", one)
        with patch.object(card.CardDesk, "look", second_read_fails):
            self.assertEqual((503, {"outcome": "unknown"}), self.ask(one))
        self.assertEqual("existing", self.ask(one)[1]["outcome"])
        self.assertEqual([1], [c["revision"] for c in self.cards()])

    def test_an_item_that_changes_at_the_moment_of_publication_gets_no_card(self):
        one = self.tuple(self.unpublished())
        real = ScratchCurator.send

        def overtaken(curator, update):
            self.set_item(4)
            real(curator, update)

        with patch.object(ScratchCurator, "send", overtaken):
            self.assertEqual((409, {"outcome": "conflict"}), self.ask(one))
        self.assertEqual([], self.cards())

    def test_an_unanswered_publication_is_unknown_even_if_the_item_moved(self):
        one = self.tuple(self.unpublished())

        def lost(curator, update):
            self.set_item(4)
            raise TimeoutError()

        with patch.object(ScratchCurator, "send", lost):
            self.assertEqual((503, {"outcome": "unknown"}), self.ask(one))

    def test_concurrent_duplicates_make_one_card(self):
        for name, shared in (("one curator process", True), ("two that do not share a lock", False)):
            with self.subTest(name):
                self.setUp()
                one, replies = self.tuple(self.unpublished()), []
                curators = [self.curator] * 4 if shared else [
                    ScratchCurator(self.base, self.curator.desk.config, quipu.Client) for _ in range(2)]
                together, real = threading.Barrier(2), ScratchCurator.send

                def at_once(curator, update):
                    if not shared:
                        together.wait(20)
                    real(curator, update)

                with patch.object(ScratchCurator, "send", at_once):
                    threads = [threading.Thread(target=lambda c=c: replies.append(self.ask(one, curator=c)))
                               for c in curators]
                    for thread in threads:
                        thread.start()
                    for thread in threads:
                        thread.join(60)
                self.assertEqual(len(curators), len(replies))
                self.assertLessEqual({status for status, _ in replies}, {200, 201})
                [request] = self.cards()
                self.assertEqual({(1, request["expiresAt"])},
                                 {(r["requestRevision"], r["expiresAt"]) for _, r in replies})
                if shared:
                    self.assertEqual(1, self.curator.sent)

    def test_a_replay_never_brings_a_finished_card_back(self):
        def answered(**tap):
            return lambda: self.tap(self.cards()[0], **tap)

        def expired():
            self.curator.service.clock = self.server_desk().clock = lambda: time.time() + 8 * 86400

        cases = [("approved", answered()), ("rejected", answered(option=card.REJECT)),
                 ("deferred", answered(action="later")), ("expired", expired)]
        for name, finish in cases:
            with self.subTest(name):
                self.setUp()
                iri = self.propose()["iri"]
                finish()
                self.refused(409, "conflict", self.tuple(iri))
                before = self.api("/watermark")
                error, text, data = self.record()
                self.assertEqual((False, name, False), (error, data["status"], data["published"]), text)
                self.assertEqual(before, self.api("/watermark"))
                self.set_item(4)
                self.refused(409, "conflict", self.tuple(iri, itemRevision=4))
                self.assertEqual(name, self.record()[2]["status"])
                self.assertEqual((1, 1), (len(self.cards()), len(self.curator.handoffs)))

    # -- the connector's half ---------------------------------------------------------------

    def serve(self, config):
        built = []
        real = front.build
        with patch.object(front, "build", lambda c: built.append(real(c)) or built[0]):
            super().serve(config)
        self.connector = built[0].connector

    def server_desk(self):
        return self.connector.desk

    def pending(self):
        return [json.loads(p.read_text()) for p in self.journal.iterdir()]

    def test_a_lost_reply_is_reconciled_and_makes_no_second_card(self):
        real_post, real_look = ScratchCurator.post, card.CardDesk.look

        def lose_reply(curator, body):
            real_post(curator, body)
            raise TimeoutError()

        with patch.object(ScratchCurator, "post", lose_reply):
            self.assertTrue(self.propose()["published"], "the card is there, so the lost reply does not matter")
        self.assertEqual([], self.pending())

        self.setUp()
        connector_reads = []

        def lose_readback(desk, iri):
            if desk is self.server_desk():
                connector_reads.append(iri)
                if len(connector_reads) == 2:
                    raise quipu.Unreachable("connection lost")
            return real_look(desk, iri)

        with patch.object(ScratchCurator, "post", lose_reply), patch.object(card.CardDesk, "look", lose_readback):
            error, text, data = self.record()
        self.assertEqual((True, "unknown"), (error, data["status"]), text)
        self.assertIn("UNKNOWN whether its card is on the Brief", text)
        self.assertIn("Call decision_status", text)
        self.assertNotIn("nothing was recorded", text.lower())
        self.assertEqual([self.tuple(data["iri"])], self.pending())
        [request] = self.cards()
        again = self.propose()
        self.assertEqual((data["iri"], request["id"], False), (again["iri"], again["card"], again["published"]))
        self.assertEqual([request], self.cards())
        self.assertEqual((1, 1, []), (request["revision"], len(self.curator.handoffs), self.pending()))

    def test_an_unresolved_handoff_is_not_sent_again(self):
        with patch.object(ScratchCurator, "send", side_effect=OSError("lost")):
            error, text, data = self.record()
        self.assertEqual((True, "unknown"), (error, data["status"]), text)
        self.assertEqual([(503, {"outcome": "unknown"})], self.curator.replies)
        for restart in (False, True):
            if restart:
                self.serve(self.config)
            before = self.api("/watermark")
            error, text, again = self.record()
            self.assertEqual((True, "unknown", data["iri"]), (error, again["status"], again["iri"]), text)
            self.assertIn("was not sent again", text)
            self.assertEqual(before, self.api("/watermark"))
        self.assertEqual((1, []), (len(self.curator.handoffs), self.cards()))
        self.assertIsNone(self.status(data["iri"])["card"])
        # The old attempt is bound to the old item revision, so a new one can go once the item moves.
        self.set_item(4)
        moved = self.propose()
        self.assertEqual((data["iri"], True), (moved["iri"], moved["published"]))
        self.assertEqual([(1, 4)], [(c["revision"], c["itemRevision"]) for c in self.cards()])

    def test_switching_the_handoff_off_keeps_the_evidence(self):
        with patch.object(ScratchCurator, "send", side_effect=OSError("lost")):
            iri = self.record()[2]["iri"]
        kept = self.pending()
        self.config.curator = None
        self.serve(self.config)
        before = self.api("/watermark")
        error, text, _ = self.record(chose="Something new")
        self.assertTrue(error)
        self.assertIn("Unavailable: nothing was recorded", text)
        self.assertEqual((before, kept, 1), (self.api("/watermark"), self.pending(), len(self.curator.handoffs)))
        self.assertEqual("proposed", self.status(iri)["status"])

    def test_a_curator_known_to_be_unavailable_stops_the_call_before_any_write(self):
        before = self.api("/watermark")
        with patch.object(ScratchCurator, "check", side_effect=handoff.NotSent("the curator can't be reached")):
            for dry_run in (False, True):
                error, text, _ = self.record(dry_run=dry_run)
                self.assertTrue(error)
                self.assertIn("Unavailable: nothing was recorded. The curator can't be reached", text)
        self.assertEqual((before, []), (self.api("/watermark"), self.curator.handoffs))

    def test_a_refusal_keeps_the_proposal_and_a_later_try_uses_it(self):
        iri = self.unpublished()
        real = memory.record

        def change_item(*args, **kwargs):
            out = real(*args, **kwargs)
            self.set_item(4)
            return out

        with patch.object(memory, "record", change_item):
            error, text, data = self.record()
        self.assertEqual((True, iri, "proposed", False), (error, data["iri"], data["status"], data["published"]))
        self.assertIn("the curator refused it (conflict)", text)
        self.assertEqual(([], []), (self.cards(), self.pending()))
        again = self.propose()
        self.assertEqual((iri, True), (again["iri"], again["published"]))
        self.assertEqual(1, len(self.cards()))

    def test_an_answer_without_the_matching_card_is_unknown(self):
        def claim(change, real=None):
            def post(curator, body):
                if real:
                    real(curator, body)
                    request = self.cards()[0]
                else:
                    request = {"revision": 1, "expiresAt": int(time.time()) + 600}
                return 201, raw({"outcome": "created", **json.loads(body), "requestRevision": request["revision"],
                                 "expiresAt": request["expiresAt"], **change})
            return post

        cases = [("no card at all", claim({}), "a card that is not there"),
                 ("another revision", claim({"requestRevision": 9}, ScratchCurator.post), "do not match"),
                 ("another expiry", claim({"expiresAt": 9}, ScratchCurator.post), "do not match")]
        for name, post, message in cases:
            with self.subTest(name):
                self.setUp()
                with patch.object(ScratchCurator, "post", post):
                    error, text, data = self.record()
                self.assertEqual((True, "unknown", False), (error, data["status"], data["signed"]), text)
                self.assertIn(message, text)

    def test_an_unclear_store_write_is_never_called_nothing(self):
        real = quipu.Client.knot

        def lost_after(client, *args):
            real(client, *args)
            raise quipu.TimedOut("no answer in time")

        with patch.object(quipu.Client, "knot", lost_after):
            self.assertTrue(self.propose()["published"], "the proposal landed, so its card can follow")
        self.setUp()
        for error in (quipu.Unreachable("connection lost"), quipu.QuipuError("HTTP 500")):
            with patch.object(quipu.Client, "knot", side_effect=error):
                failed, text, _ = self.record()
            self.assertTrue(failed)
            self.assertIn("UNKNOWN whether the proposal was stored", text)
            self.assertNotIn("nothing was recorded", text.lower())
        self.assertEqual(([], []), (self.curator.handoffs, self.cards()))

    def test_calls_that_race_send_one_handoff(self):
        iri, results = self.unpublished(), []
        threads = [threading.Thread(target=lambda: results.append(self.record())) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(60)
        self.assertEqual([(False, iri)] * 4, [(error, data["iri"]) for error, _, data in results], results)
        self.assertEqual(1, sum(data["published"] for _, _, data in results))
        self.assertEqual((1, 1), (len(self.cards()), len(self.curator.handoffs)))


class CuratorSetup(unittest.TestCase):
    def test_the_curator_needs_the_identity_that_may_call_it(self):
        with self.assertRaises(ValueError):
            decision_proposals.DecisionProposals(None, None, connector="")


if __name__ == "__main__":
    unittest.main()
