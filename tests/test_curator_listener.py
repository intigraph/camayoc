"""Real HTTPS handoffs over loopback with temporary keys and an in-memory desk."""
import ipaddress
import json
import socket
import ssl
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from connector.curator import listener
from connector.curator.decision_proposals import card, contract

CALLER = "urn:test:connector"
HOST = "127.0.0.1"
DECISION = "https://example.test/decision/1"
SEED = "https://example.test/item/1"
FIELDS = {"by": ["urn:test:operator"], "chose": ["Private title"], "decidedIn": [SEED]}
PROPOSAL = {"decision": DECISION, "request": card.request_id(DECISION, FIELDS), "seed": SEED, "itemRevision": 1}
BODY = contract.encode(PROPOSAL)


class Listener(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import ec

        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.root = Path(temp.name)
        now = datetime.now(timezone.utc)

        def issue(name, issuer=None, names=(), *, expired=False, cn=None):
            key = ec.generate_private_key(ec.SECP256R1())
            subject = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, cn or name)])
            parent, signer = issuer or (subject, key)
            builder = (x509.CertificateBuilder().subject_name(subject).issuer_name(parent)
                       .public_key(key.public_key()).serial_number(x509.random_serial_number())
                       .not_valid_before(now - timedelta(days=2))
                       .not_valid_after(now + timedelta(days=-1 if expired else 1))
                       .add_extension(x509.BasicConstraints(ca=not issuer, path_length=None), critical=True)
                       .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
                       .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(signer.public_key()),
                                      critical=False))
            if names:
                builder = builder.add_extension(x509.SubjectAlternativeName(names), critical=False)
            if not issuer:
                builder = builder.add_extension(x509.KeyUsage(
                    digital_signature=True, key_cert_sign=True, crl_sign=True, content_commitment=False,
                    key_encipherment=False, data_encipherment=False, key_agreement=False,
                    encipher_only=False, decipher_only=False), critical=True)
            pem = serialization.Encoding.PEM
            (cls.root / f"{name}.pem").write_bytes(builder.sign(signer, hashes.SHA256()).public_bytes(pem))
            path = cls.root / f"{name}.key"
            path.touch(mode=0o600)
            path.write_bytes(key.private_bytes(pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
            return subject, key

        ca = issue("ca")
        uri = x509.UniformResourceIdentifier(CALLER)
        other = x509.UniformResourceIdentifier("urn:test:other")
        issue("server", ca, [x509.IPAddress(ipaddress.ip_address(HOST))])
        issue("wrong", ca, [x509.DNSName("wrong.test")])
        issue("client", ca, [uri])
        issue("foreign", issue("foreign-ca"), [uri])
        issue("expired", ca, [uri], expired=True)
        issue("other", ca, [other])
        issue("none", ca, [x509.DNSName("client.test")])
        issue("two", ca, [uri, other])
        issue("cn", ca, cn=CALLER)

    def setUp(self):
        self.cards = []
        self.desk = Mock()
        self.desk.item.return_value = SEED, 1
        self.desk.look.side_effect = lambda iri: (FIELDS, False, self.cards[-1] if self.cards else None,
                                                  {"status": "proposed"})
        self.publish = lambda request, previous: self.cards.append(request)
        self.settings = self.root / "settings.json"

    def configure(self, server="server", **overrides):
        config = dict(address=HOST, port=0, authority=str(self.root / "ca.pem"), connector=CALLER,
                      certificate=str(self.root / f"{server}.pem"), key=str(self.root / f"{server}.key"))
        self.settings.write_text(json.dumps({**config, **overrides}))
        return self.settings

    def start(self, server="server"):
        self.server = listener.listen(self.configure(server), desk=self.desk, publish=self.publish)
        self.addCleanup(self.server.server_close)
        self.server.receiver.post = Mock(wraps=self.server.receiver.post)
        self.post = self.server.receiver.post
        thread = threading.Thread(target=self.server.serve_forever, args=(0.01,))
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.server.shutdown)

    def client(self, name="client"):
        port = self.server.server_address[1]
        config = contract.HandoffConfig(f"https://{HOST}:{port}", str(self.root / "ca.pem"),
                                        str(self.root / f"{name}.pem"), str(self.root / f"{name}.key"),
                                        str(self.root))
        return contract.Https(config, timeout=2)

    def test_created_then_existing(self):
        self.start()
        with self.assertLogs(listener.LOG, "INFO") as logs:
            for status, outcome in [(201, "created"), (200, "existing")]:
                code, reply = self.client().post(BODY)
                self.assertEqual(status, code)
                self.assertEqual(outcome, contract.read_reply(code, reply, PROPOSAL)["outcome"])
            self.server.shutdown()
            self.server.server_close()
        self.assertEqual(len(self.cards), 1)
        self.post.assert_called_with(CALLER, BODY)
        self.assertEqual(len(logs.records), 2)
        for record in logs.records:
            self.assertRegex(record.getMessage(), rf'^time=\d+ status=20[01] outcome=(created|existing) caller="{CALLER}"$')

    def rejected_by_tls(self, client):
        with self.assertRaises((contract.NotSent, ssl.SSLError, ConnectionError)):
            client.post(BODY)
        self.post.assert_not_called()
        self.assertFalse(self.cards)

    def test_missing_certificate(self):
        self.start()
        client = self.client()
        client.context = ssl.create_default_context(cafile=str(self.root / "ca.pem"))
        self.rejected_by_tls(client)

    def test_foreign_certificate(self):
        self.start()
        self.rejected_by_tls(self.client("foreign"))

    def test_expired_certificate(self):
        self.start()
        self.rejected_by_tls(self.client("expired"))

    def test_wrong_server_name(self):
        self.start("wrong")
        with patch("http.client.HTTPSConnection.request") as request, self.assertRaises(contract.NotSent):
            self.client().post(BODY)
        request.assert_not_called()
        self.post.assert_not_called()

    def test_only_one_matching_uri(self):
        self.start()
        for name in ("other", "none", "two", "cn"):
            with self.subTest(name=name):
                self.assertEqual(403, self.client(name).post(BODY)[0])
        conn = self.client("other")._connect()
        try:
            conn.request("POST", contract.PATH, BODY, {"X-Caller": CALLER, "X-Forwarded-Client-Cert": CALLER})
            self.assertEqual(403, conn.getresponse().status)
        finally:
            conn.close()
        self.assertFalse(self.cards)

    def test_framing_and_route(self):
        self.start()
        for method, path, headers, expected in [
            ("POST", "/unknown", "", 404), ("GET", contract.PATH, "", 405),
            ("PUT", contract.PATH, "", 405), ("POST", contract.PATH, "", 411),
            ("POST", contract.PATH, "Content-Length: 8193\r\n", 413),
            ("POST", contract.PATH, "Content-Length: 1\r\nContent-Length: 1\r\n", 400),
            ("POST", contract.PATH, "Transfer-Encoding: chunked\r\nContent-Length: 1\r\n", 400),
        ]:
            with self.subTest(method=method, path=path, headers=headers):
                conn = self.client()._connect()
                try:
                    conn.send(f"{method} {path} HTTP/1.1\r\n{headers}\r\n".encode())
                    self.assertEqual(int(conn.sock.recv(256).split()[1]), expected)
                finally:
                    conn.close()
        self.post.assert_not_called()
        self.assertEqual(400, self.client().post(b'{"itemRevision":1,' + BODY[1:])[0])
        self.assertFalse(self.cards)
        self.assertEqual(201, self.client().post(BODY.ljust(8192))[0])

    def test_lost_reply_blocks_retry(self):
        self.start()
        journal = contract.Journal(self.root)
        client = self.client()
        with patch.object(ssl.SSLSocket, "sendall", autospec=True, side_effect=self.drop_reply):
            with self.assertRaisesRegex(contract.Unresolved, "lost"):
                contract.Curator(client, journal).send(PROPOSAL)
        with self.assertRaisesRegex(contract.Unresolved, "not sent again"):
            contract.Curator(client, journal).send(PROPOSAL)
        self.post.assert_called_once()
        self.assertEqual(len(self.cards), 1)

    @staticmethod
    def drop_reply(sock, data, *args, **kwargs):
        if sock.server_side:
            raise ConnectionResetError
        return SENDALL(sock, data, *args, **kwargs)

    def test_silent_handshake_and_read(self):
        self.start()
        with socket.create_connection(self.server.server_address, timeout=2):
            conn = self.client()._connect()
            try:
                self.assertEqual(201, self.client().post(BODY)[0])
            finally:
                conn.close()

    def test_startup_guards(self):
        with patch("socket.socket.bind") as bind:
            self.assertIsNone(listener.listen(desk=self.desk, publish=self.publish))
            with self.assertRaises(FileNotFoundError):
                listener.listen(self.root / "absent", desk=self.desk, publish=self.publish)
            with self.assertRaises(ValueError):
                listener.listen(self.configure(), desk=self.desk, publish=None)
            bundle = self.root / "bundle.pem"
            bundle.write_bytes((self.root / "ca.pem").read_bytes() + (self.root / "foreign-ca.pem").read_bytes())
            for bad in [dict(address=a) for a in ("", "0.0.0.0", "::")] + [dict(authority=str(bundle))]:
                with self.subTest(bad=bad), self.assertRaises(ValueError):
                    listener.listen(self.configure(**bad), desk=self.desk, publish=self.publish)
            key = self.root / "server.key"
            key.chmod(0o644)
            self.addCleanup(key.chmod, 0o600)
            with self.assertRaises(ValueError):
                listener.listen(self.configure(), desk=self.desk, publish=self.publish)
            bind.assert_not_called()


SENDALL = ssl.SSLSocket.sendall
