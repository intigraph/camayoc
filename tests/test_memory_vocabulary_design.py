"""Offline compatibility experiment. All RDF lives in synthetic graphs."""
import json
import unittest
from pathlib import Path

from rdflib import Graph, Literal, Namespace, RDF, RDFS, URIRef

ROOT = Path(__file__).resolve().parents[1]
DEFS = json.loads((ROOT / "camayoc_cli/data/definitions.json").read_text())
OLD = Namespace(DEFS["namespace"])
CORE = Namespace("https://w3id.org/intigraph/camayoc/core/ns#")
QUIPU = Namespace("https://w3id.org/intigraph/quipu/ns#")
BASE = "https://fixture.invalid/mem/"
ROOTS = (OLD + "mem/", BASE + "mem/", BASE)
CREW = URIRef("urn:fixture:crew")
TERMS = {
    "mapping": {
        CORE: "Directive appliesTo contentHash reviewAfter sourceKind expiresAt",
        QUIPU: "issuedBy trackedBy governedBy",
    },
    "agent-memory": {
        CORE: ("MemoryTopic naturalKey recordedAt recordedBy rule topic alias supersedes "
               "supersededAt issuedOn why verbatim MemoryDirectiveShape "
               "MemoryDirectiveBodyShape MemoryTopicShape"),
    },
    "stage-two": {CORE: "supersededBy"},
}
PAIRS = {OLD[name]: ns[name] for groups in TERMS.values()
         for ns, names in groups.items() for name in names.split()}


def location(base, path):
    root = base.rstrip("/") + "/"
    return URIRef(root + ("" if root.endswith("/mem/") else "mem/") + path)


def view(graph):
    """Project exact vocabulary positions for the shipped legacy read template."""
    reverse = {target: source for source, target in PAIRS.items()}
    result = Graph()
    for s, p, o in graph:
        p = reverse.get(p, p)
        if p == RDF.type:
            o = reverse.get(o, o)
        elif p == OLD.appliesTo and o == CREW:
            o = OLD.crew
        result.add((s, p, o))
    return result


def recall(graph):
    query = DEFS["entities"]["directive"]["recall"][0]["template"]
    for plane in ("declared", "records", "inferred"):
        query = query.replace("FROM <{" + plane + "}>", "")
    query = query.replace("{appliesTo}", "urn:fixture:reader").replace(
        "{now}", "2026-01-03T00:00:00Z")
    return {row.iri: str(row.body) for row in graph.query(query) if row.iri}


def topic_for(graph, name):
    read = view(graph)
    matches = {s for s in read.subjects(RDF.type, OLD.MemoryTopic)
               for p in (RDFS.label, OLD.alias) for value in read.objects(s, p)
               if str(value).casefold() == name.casefold()}
    if len(matches) > 1:
        raise ValueError("ambiguous topic")
    return next(iter(matches), location(BASE, "topic/" + name))


def current(graph, path):
    read = view(graph)
    keys = {URIRef(root + path) for root in ROOTS}
    return {s for key in keys for s in read.subjects(OLD.naturalKey, key)
            if (s, OLD.contentHash, None) in read and (s, OLD.sourceKind, None) in read
            and (s, OLD.supersededBy, None) not in read}


def directive(graph, root, topic, day, modern):
    key = URIRef(root + "directive/crew/" + str(topic).split("/")[-1])
    version = URIRef(f"{key}/202601{day:02}T000000Z")
    body = Literal(f"Example {day}")
    terms = PAIRS if modern else {}
    graph.add((version, RDF.type, terms.get(OLD.Directive, OLD.Directive)))
    graph.add((version, RDFS.label, body))
    fields = {
        OLD.naturalKey: key, OLD.sourceKind: Literal("declared"),
        OLD.recordedAt: Literal(f"2026-01-{day:02}T00:00:00Z"),
        OLD.recordedBy: Literal("fixture"), OLD.contentHash: Literal(f"example-{day}"),
        OLD.reviewAfter: Literal("2026-04-01"), OLD.rule: body,
        OLD.issuedBy: URIRef("urn:fixture:issuer"), OLD.appliesTo: CREW if modern else OLD.crew,
        OLD.topic: topic,
    }
    for p, value in fields.items():
        graph.add((version, terms[p] if modern else p, value))
    return version


class MemoryVocabularyDesign(unittest.TestCase):
    def test_exact_pairs_and_publication_gaps(self):
        for source, groups in TERMS.items():
            data = json.loads((ROOT / f"namespaces/intigraph/{source}.json").read_text())
            if source != "mapping":
                self.assertIs(data["published"], False)
            pairs = {p["old"]: p["new"] for p in data["pairs"]}
            self.assertNotIn(str(OLD.crew), pairs)
            for ns, names in groups.items():
                for name in names.split():
                    self.assertEqual(pairs[str(OLD[name])], str(ns[name]))

    def test_single_memory_segment(self):
        for base in (BASE, BASE.rstrip("/"), "https://fixture.invalid/"):
            for path in ("topic/example", "directive/crew/example"):
                self.assertEqual(str(location(base, path)), BASE + path)

    def test_topic_reuse_and_collision(self):
        graph = Graph()
        topic = topic_for(graph, "example")
        graph.add((topic, RDF.type, CORE.MemoryTopic))
        graph.add((topic, RDFS.label, Literal("example")))
        graph.add((topic, CORE.alias, Literal("alternate")))
        self.assertEqual(topic_for(graph, "ALTERNATE"), topic)
        other = URIRef(ROOTS[0] + "topic/example")
        graph.add((other, RDF.type, OLD.MemoryTopic))
        graph.add((other, RDFS.label, Literal("example")))
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            topic_for(graph, "example")

    def test_mixed_recall_and_replacement(self):
        for root in ROOTS[:2]:
            with self.subTest(root=root):
                graph = Graph()
                topic = URIRef(root + "topic/example")
                graph.add((topic, RDF.type, OLD.MemoryTopic))
                graph.add((topic, RDFS.label, Literal("example")))
                graph.add((topic, OLD.alias, Literal("alternate")))
                old = directive(graph, root, topic, 1, False)
                other = directive(graph, BASE, topic_for(graph, "other"), 2, True)
                self.assertEqual(recall(graph), {old: "Example 1"})
                self.assertEqual(recall(view(graph)), {old: "Example 1", other: "Example 2"})
                path = "directive/crew/example"
                self.assertEqual(current(graph, path), {old})
                reused = topic_for(graph, "alternate")
                self.assertEqual(reused, topic)
                new = directive(graph, BASE, reused, 2, True)
                self.assertIn((new, CORE.topic, topic), graph)
                self.assertEqual(current(graph, path), {old, new})
                graph.add((new, CORE.supersedes, old))
                graph.add((old, CORE.supersededBy, new))
                graph.add((old, CORE.supersededAt, Literal("2026-01-02T00:00:00Z")))
                self.assertEqual(current(graph, path), {new})
                self.assertEqual(recall(view(graph)), {new: "Example 2", other: "Example 2"})
                self.assertIn((new, OLD.supersedes, old), view(graph))
                self.assertIn((old, OLD.supersededBy, new), view(graph))
