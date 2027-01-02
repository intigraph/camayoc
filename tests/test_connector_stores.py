"""The connector against two stores that are set up in another way: with graph sets on, and with an embedding model.

Both are real quipu-servers on throwaway stores, reached on this computer only. The credentials are made up.
"""
import contextlib
import http.server
import json
import sqlite3
import ssl
import subprocess
import threading
import urllib.error
import urllib.parse
from pathlib import Path

import test_connector_writes as writes
import tiny_embedder
from camayoc_cli import planes, quipu
from quipu_bin_guard import QUIPU_GITHUB_SERVER, requires_quipu_github_server

A, LABEL = writes.A, writes.LABEL
MOVED = "https://moved.example.test/data"


class Witness(http.server.BaseHTTPRequestHandler):
    """The object store that a store with graph sets needs: keep an object once, read it, list the names."""
    objects = {}

    def do_PUT(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        known = self.objects.setdefault(urllib.parse.urlsplit(self.path).path, body) is not body
        self.answer(412 if known else 200)

    def do_GET(self):
        url = urllib.parse.urlsplit(self.path)
        if url.path != "/witness":
            body = self.objects.get(url.path)
            return self.answer(404 if body is None else 200, body or b"")
        prefix = "/witness/" + urllib.parse.parse_qs(url.query).get("prefix", [""])[0]
        keys = sorted(key.removeprefix("/witness/") for key in self.objects if key.startswith(prefix))
        self.answer(200, ("<ListBucketResult><IsTruncated>false</IsTruncated>" + f"<KeyCount>{len(keys)}</KeyCount>"
                          + "".join(f"<Contents><Key>{key}</Key></Contents>" for key in keys)
                          + "</ListBucketResult>").encode())

    def answer(self, status, body=b""):
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("ETag", '"1"')
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@requires_quipu_github_server
class GraphSetsOn(writes.ScratchStore):
    """One graph of no interest here lives in a file of its own. That alone changes what every update may say."""
    SERVER = QUIPU_GITHUB_SERVER

    @classmethod
    def before_start(cls, home):
        home.chmod(0o700)

        def keep(name, value):
            path = home / name
            path.write_text(value if isinstance(value, str) else json.dumps(value))
            path.chmod(0o600)

        def route(graph, name):
            with contextlib.closing(sqlite3.connect(home / f"{name}.db")) as db:
                [store], [epoch] = (db.execute(f"SELECT {column} FROM {table} WHERE id = 1").fetchone() for column, table
                                    in (("store_id", "store_identity"), ("epoch", "log_epoch")))
            return {"graph": graph, "file_id": name, "store_id": store, "log_epoch": epoch, "generation": 1,
                    "policy": "test"}

        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", "-subj",
                        "/CN=localhost", "-addext", "basicConstraints=critical,CA:FALSE", "-addext",
                        "subjectAltName=IP:127.0.0.1", "-keyout", "key.pem", "-out", "cert.pem"],
                       cwd=home, check=True, capture_output=True)
        (home / "cert.der").write_bytes(ssl.PEM_cert_to_DER_cert((home / "cert.pem").read_text()))
        for name in ("key.pem", "cert.pem", "cert.der"):
            (home / name).chmod(0o600)
        witness = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Witness)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(home / "cert.pem", home / "key.pem")
        witness.socket = context.wrap_socket(witness.socket, server_side=True)
        threading.Thread(target=witness.serve_forever, daemon=True).start()
        cls.addClassCleanup(witness.server_close)
        cls.addClassCleanup(witness.shutdown)

        cls.quipu("graph", "create", MOVED)
        cls.quipu("store", "adopt")
        cls.quipu("graph", "create", MOVED, db="plain.db")
        cls.quipu("db", "respace", "--into", "3", "--out", "moved.db", db="plain.db")
        cls.quipu("store", "adopt", db="moved.db")
        root = route("urn:quipu:graph:root", "store")
        keep("catalog.json", {
            "version": 1, "revision": 1, "legacy_store_id": root["store_id"], "max_graphs": 4,
            "budget": {"max_owners": 1, "queued_per_owner": 1, "readers_per_owner": 1, "max_queued": 1,
                       "max_connections": 3},
            "sets": [{"owner": route(MOVED, "moved"), "graphs": [MOVED]}],
            "legacy": {"participant": root, "graphs": [root["graph"]]}})
        keep("credentials.json", {"access_key_id": "made-up-id", "secret_access_key": "made-up-value"})
        common = (f'enabled = true\nroot = "{home}"\ninstalled_policy = "test"\nmemory_mib = 512\n'
                  f'inventory = "{home}/moved.inventory"\nprofile = "test"\nbucket = "witness"\n'
                  f'endpoint = "https://127.0.0.1:{witness.server_address[1]}"\nregion = "us-east-1"\n'
                  f'timeout_secs = 5\nwitness_ca_file = "{home}/cert.der"\n'
                  f'credentials_file = "{home}/credentials.json"\ncatalog_file = "{home}/catalog.json"\n')
        keep("enroll.toml", f'graph = "{MOVED}"\nprefix = "lineage/moved"\n{common}')
        cls.quipu("pilot", "enroll", "--journal", "moved.journal", "--unit", "full-store", "--principal",
                  "urn:test:owner", "--witness-config", "enroll.toml", "--execute", db="moved.db")
        cls.quipu("pilot", "fence", "--graph", MOVED, "--revision", "1", "--generation", "1", "--execute")
        config = home / ".bobbin/config.toml"
        keep(".bobbin/config.toml", f"{config.read_text()}[quipu.graph_sets]\n{common}"
             f'[quipu.graph_sets.prefixes]\n"{MOVED}" = "lineage/moved"\n')

    def write(self, **changes):
        result = self.call("record_directive", {**writes.DIRECTIVE, "appliesTo": self.about, **changes})
        return result["isError"], result["content"][0]["text"], result.get("structuredContent", {})

    def test_the_store_refuses_a_graph_that_is_not_named(self):
        """The control: without this refusal the next test would show nothing."""
        plane = planes.plane_for("declared")
        with self.assertRaises(urllib.error.HTTPError) as refused:
            self.update(f"INSERT {{ GRAPH <{plane}> {{ <urn:x:s> <urn:x:p> 1 }} }} WHERE {{ FILTER NOT EXISTS {{ "
                        f"VALUES ?g {{ <{plane}> }} GRAPH ?g {{ <urn:x:s> <urn:x:p> 1 }} }} }}")
        with refused.exception as answer:
            self.assertEqual(409, answer.code)
            self.assertIn("open graph reach while graph sets are enabled", answer.read().decode())
        self.assertEqual([], self.rows(f"GRAPH <{plane}> {{ <urn:x:s> ?p ?o }}"))

    def test_a_declared_record_is_written_protected_and_replaced(self):
        error, text, data = self.write()
        self.assertEqual((False, "recorded"), (error, data.get("status")), text)
        first = data["iri"]
        with writes.patch.dict(writes.os.environ, {"CAMAYOC_NOW": "2031-01-01T00:00:00Z"}):
            error, text, data = self.write(rule="Second")
            self.assertEqual((True, "exists", first), (error, data.get("status"), data.get("iri")), text)
            # Two calls that both read the first record: the condition lets only one of them write.
            real, inner = quipu.Client.write_if, []

            def overtaken(client, *args):
                if not inner:
                    inner.append(None)
                    inner[0] = self.write(rule="Overtaking", supersede=first)
                return real(client, *args)

            with writes.patch.object(quipu.Client, "write_if", overtaken):
                error, text, data = self.write(rule="Second", supersede=first)
        [(failed, said, winner)] = inner
        self.assertEqual((False, "superseded", first), (failed, winner.get("status"), winner.get("supersedes")), said)
        self.assertEqual((True, "exists", winner["iri"]), (error, data.get("status"), data.get("iri")), text)
        self.assertEqual(winner["iri"], self.facts(first, "declared")[A + "supersededBy"])
        written = self.rows(f"GRAPH <{planes.plane_for('declared')}> {{ ?s <{A}appliesTo> <{A}{self.about}> }}")
        self.assertEqual({first, winner["iri"]}, {row["s"] for row in written})


@requires_quipu_github_server
class SearchScope(writes.ScratchStore):
    """What ``quipu_search`` shows of a graph that is not on the list. The private text always fits the question better."""
    SERVER = QUIPU_GITHUB_SERVER
    ALLOWED, PRIVATE = "https://open.example.test/graph", "https://closed.example.test/graph"
    OPEN, SECRET, SHARED, IN_ROOT = (f"https://things.example.test/{n}" for n in ("open", "hidden", "shared", "root"))
    COMMENT = "http://www.w3.org/2000/01/rdf-schema#comment"

    @classmethod
    def before_start(cls, home):
        config = home / ".bobbin/config.toml"
        config.write_text(config.read_text() + tiny_embedder.configure(home, [
            ["boat", "ship", "vessel"], ["salary", "wages"], ["tea", "coffee"]]))

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        for graph in (cls.ALLOWED, cls.PRIVATE):
            cls.api("/graph/create", {"graph": graph})
        for graph, turtle in (
                (cls.ALLOWED, f'<{cls.OPEN}> <{LABEL}> "Harbour day" ; <{cls.COMMENT}> "We paint the boat in Quillby." . '
                              f'<{cls.SHARED}> <{LABEL}> "Tea list" . <{cls.IN_ROOT}> <{LABEL}> "Coffee list" .'),
                (cls.PRIVATE, f'<{cls.SECRET}> <{LABEL}> "ship boat Quillby" ; <{cls.COMMENT}> "ship Quillby" . '
                              f'<{cls.SHARED}> <{cls.COMMENT}> "salary of Xanthe" .'),
                (None, f'<{cls.IN_ROOT}> <{cls.COMMENT}> "salary of Yorick" .')):
            cls.api("/knot", {"actor": "test", "turtle": turtle, **({"graph": graph} if graph else {})})

    def setUp(self):
        super().setUp()
        self.config.read_graphs = [self.ALLOWED]  # so ROOT is not on the list either

    def search(self, query, **arguments):
        result = self.call("quipu_search", {"query": query, **arguments})
        self.assertFalse(result["isError"], result)
        self.assertEqual(result["structuredContent"], json.loads(result["content"][0]["text"]))
        return result["structuredContent"]["results"], result["content"][0]["text"]

    def test_only_the_allowed_record_is_found_by_meaning_and_by_word(self):
        for kind, mode, question in (("meaning", "semantic", "vessel"), ("word", "keyword", "Quillby")):
            with self.subTest(kind):
                # The control: with both graphs in scope and one place, the private record takes it. Each graph has
                # one best record, and at equal rank the name decides.
                [best] = self.api("/search", {"query": question, "mode": mode, "limit": 1, "verbose": True,
                                              "graphs": [self.ALLOWED, self.PRIVATE]})["results"]
                self.assertEqual(self.SECRET, best["entity"])
                for limit in (1, 25):
                    hits, text = self.search(question, limit=limit)
                    self.assertEqual((self.OPEN, self.ALLOWED), (hits[0]["entity"], hits[0]["graph"]))
                    self.assertEqual("Harbour day. We paint the boat in Quillby.", hits[0]["text"])
                    self.assertNotIn(self.SECRET, text)
                    self.assertNotIn(self.PRIVATE, text)

    def test_a_shared_entity_shows_only_its_text_from_the_allowed_graphs(self):
        """Quipu makes one text for meaning per entity, from every graph that has facts about it."""
        for entity, name, allowed in ((self.SHARED, "Xanthe", "Tea list"), (self.IN_ROOT, "Yorick", "Coffee list")):
            with self.subTest(name):
                raw = self.api("/search", {"query": "wages", "mode": "hybrid", "verbose": True,
                                           "graphs": [self.ALLOWED]})
                self.assertIn(name, json.dumps(raw), "the control: Quipu itself shows the other text")
                for question in ("wages", name, f"salary {name}"):
                    hits, text = self.search(question)
                    self.assertNotIn(name, text)
                    self.assertNotIn("salary", text)
                    self.assertNotIn("context", text)
                    self.assertEqual([allowed], [hit["text"] for hit in hits if hit["entity"] == entity])


if __name__ == "__main__":
    writes.unittest.main()
