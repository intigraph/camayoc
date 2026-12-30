"""One legacy memory, then a current write and readback, through the real writer.

The instance-base tests stub the store and the vocabulary experiment models the
writer. Here `memory.record` and `memory.recall` run unmodified against an
in-memory RDF store, so their own queries decide what counts as current. Every
fact is synthetic and sockets are refused.
"""
import hashlib
import json
import os
import re
import unittest
from unittest.mock import patch

from camayoc_cli import memory, planes, quipu
from rdflib_guard import HAVE_RDFLIB, requires_rdflib

if HAVE_RDFLIB:
    from rdflib import Graph, URIRef

LEGACY = "http://aegis.gastown.local/ontology/"
CURRENT = memory.DEFAULT_INSTANCE_BASE
ISSUER = "urn:fixture:operator"
OLD_RULE = "Use the reviewed release path."
NEW_RULE = "Use the reviewed release path and keep the receipt."
TOPIC = LEGACY + "mem/topic/release-path"
OTHER_TOPIC = LEGACY + "mem/topic/other"
OLD_KEY = LEGACY + "mem/directive/crew/release-path"
OLD = OLD_KEY + "/20260101T000000Z"
OTHER = LEGACY + "mem/directive/crew/other/20260101T000000Z"


def content_hash(rule, topic):
    fields = {"appliesTo": [LEGACY + "crew"], "issuedBy": [ISSUER], "rule": [rule], "topic": [topic]}
    return "sha256:" + hashlib.sha256(
        json.dumps(fields, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def legacy_directive(iri, rule, topic):
    return f"""<{iri}> a a:Directive ; a:naturalKey <{iri.rsplit('/', 1)[0]}> ;
        rdfs:label "Directive: {rule}" ; a:sourceKind "declared" ;
        a:recordedAt "2026-01-01T00:00:00Z"^^xsd:dateTime ; a:recordedBy "fixture" ;
        a:contentHash "{content_hash(rule, topic)}" ; a:reviewAfter "2026-04-01" ;
        a:rule "{rule}" ; a:issuedBy <{ISSUER}> ; a:appliesTo a:crew ; a:topic <{topic}> .
    <{topic}> a a:MemoryTopic ; rdfs:label "{topic.rsplit('/', 1)[1]}" .
    """


SEED = f"""@prefix a: <{LEGACY}> . @prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .
<{ISSUER}> a a:Person .
""" + legacy_directive(OLD, OLD_RULE, TOPIC) + legacy_directive(OTHER, "Label every box.", OTHER_TOPIC)


class Store:
    """The client calls record and recall make, answered from named graphs."""

    def __init__(self, graphs=None):
        self.graphs = {} if graphs is None else graphs
        self.writes = []
        if graphs is None:
            self.load(SEED, planes.plane_for("declared"))

    def load(self, turtle, graph):
        self.graphs.setdefault(graph, Graph()).parse(data=turtle, format="turtle")

    def knot(self, turtle, graph, actor, source):
        self.writes.append(turtle)
        self.load(turtle, graph)
        return {"conforms": True}

    def ask(self, name, params):
        # No stored queries here: recall falls back to its shipped template.
        raise quipu.QuipuError(f"unknown query {name}")

    def query(self, sparql, timeout=None, *, require_complete=False):
        # rdflib would fetch a FROM graph over the network, so merge exactly the
        # graphs the query names and drop the clauses.
        scope = Graph()
        for name in re.findall(r"FROM <([^>]*)>", sparql):
            for triple in self.graphs.get(name, ()):
                scope.add(triple)
        rows = scope.query(re.sub(r"FROM <[^>]*>", "", sparql))
        return [{str(k): {"value": str(v)} for k, v in row.asdict().items()} for row in rows]

    def triples(self):
        return {t for g in self.graphs.values() for t in g}

    def legacy_memory_ids(self):
        return {str(s) for s, _, _ in self.triples() if str(s).startswith(LEGACY + "mem/")}

    def objects(self, subject, name):
        return {str(o) for s, p, o in self.triples()
                if s == URIRef(subject) and p == URIRef(LEGACY + name)}


@requires_rdflib
class MixedReads(unittest.TestCase):
    def setUp(self):
        env = {k: v for k, v in os.environ.items() if not k.startswith(("CAMAYOC_", "QUIPU_"))}
        for patcher in (patch.dict(os.environ, env, clear=True),
                        patch("socket.socket.connect", side_effect=AssertionError("network used"))):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.store = Store()

    def write(self, rule, day=2):
        with patch.dict(os.environ, CAMAYOC_NOW=f"2026-01-{day:02}T00:00:00Z"):
            result = memory.record("directive", dict(
                rule=rule, issuedBy=ISSUER, appliesTo="crew", topic="release-path"), client=self.store)
        self.assertEqual(result.code, 0, result.lines)
        return result.data

    def read(self, client=None):
        with patch.dict(os.environ, CAMAYOC_NOW="2026-01-10T00:00:00Z"):
            result = memory.recall("directive", {"appliesTo": "crew"}, client=client or self.store)
        self.assertEqual(result.code, 0, result.lines)
        return sorted((row["iri"], row["body"]) for row in result.data["rows"])

    def test_current_write_replaces_the_legacy_memory_without_a_duplicate(self):
        other = (OTHER, "Label every box.")
        self.assertEqual(self.read(), sorted([(OLD, OLD_RULE), other]))
        before, ids = self.store.triples(), self.store.legacy_memory_ids()

        written = self.write(NEW_RULE)
        new = written["iri"]
        self.assertEqual((written["status"], written.get("supersedes")), ("superseded", OLD))
        self.assertTrue(new.startswith(CURRENT), new)
        self.assertEqual(self.store.legacy_memory_ids(), ids)  # no new legacy ID
        (key,) = self.store.objects(new, "naturalKey")
        self.assertTrue(key.startswith(CURRENT), key)

        self.assertEqual(self.read(), sorted([(new, NEW_RULE), other]))  # one current record each
        self.assertEqual(self.store.objects(new, "supersedes"), {OLD})
        self.assertEqual(self.store.objects(OLD, "supersededBy"), {new})
        self.assertEqual(self.store.objects(new, "topic"), {TOPIC})  # the legacy topic is reused
        self.assertLessEqual(before, self.store.triples())  # nothing legacy was rewritten

        writes = len(self.store.writes)
        self.assertEqual(self.write(NEW_RULE, day=3), {"iri": new, "status": "unchanged"})
        self.assertEqual(len(self.store.writes), writes)

    def test_second_correction_supersedes_only_the_first_and_replays_cleanly(self):
        ids = self.store.legacy_memory_ids()
        final_rule = "Keep the release receipt for one year."

        def check_current(iri, rule):
            reader = Store(self.store.graphs)
            self.assertEqual(memory.find_topic(reader, "release-path"), TOPIC)
            self.assertEqual(memory.find_topic(reader, "other"), OTHER_TOPIC)
            self.assertEqual(self.read(reader), sorted([(iri, rule), (OTHER, "Label every box.")]))
            self.assertEqual(reader.objects(iri, "topic"), {TOPIC})
            self.assertEqual(reader.legacy_memory_ids(), ids)

        check_current(OLD, OLD_RULE)
        first = self.write(NEW_RULE)["iri"]
        check_current(first, NEW_RULE)
        before = self.store.triples()
        written = self.write(final_rule, day=3)
        second = written["iri"]
        self.assertEqual((written["status"], written["supersedes"]), ("superseded", first))
        self.assertNotEqual(first, second)
        self.assertTrue(second.startswith(CURRENT), second)
        self.assertEqual(self.store.objects(second, "naturalKey"), self.store.objects(first, "naturalKey"))
        self.assertLessEqual(before, self.store.triples())
        for older, newer in ((OLD, first), (first, second)):
            self.assertEqual(self.store.objects(older, "supersededBy"), {newer})
            self.assertEqual(self.store.objects(newer, "supersedes"), {older})
        self.assertEqual(self.store.objects(second, "supersededBy"), set())
        check_current(second, final_rule)

        writes, triples = len(self.store.writes), self.store.triples()
        self.assertEqual(self.write(final_rule, day=4), {"iri": second, "status": "unchanged"})
        self.assertEqual(len(self.store.writes), writes)
        self.assertEqual(self.store.triples(), triples)
        check_current(second, final_rule)

    def test_same_content_keeps_the_legacy_record_and_writes_nothing(self):
        before = self.store.triples()
        self.assertEqual(self.write(OLD_RULE), {"iri": OLD, "status": "unchanged"})
        self.assertEqual(self.store.writes, [])
        self.assertEqual(self.store.triples(), before)

    def test_control_a_writer_blind_to_the_legacy_base_leaves_two_current_records(self):
        with patch.object(memory, "instance_bases", return_value=[CURRENT]):
            new = self.write(NEW_RULE)["iri"]
        self.assertEqual([iri for iri, _ in self.read() if iri != OTHER], sorted([OLD, new]))

    def test_control_the_legacy_base_setting_is_what_mints_a_legacy_id(self):
        ids = self.store.legacy_memory_ids()
        with patch.dict(os.environ, {memory.ENV_INSTANCE_BASE: LEGACY}):
            new = self.write(NEW_RULE)["iri"]
        self.assertEqual(self.store.legacy_memory_ids() - ids, {new})


if __name__ == "__main__":
    unittest.main()
