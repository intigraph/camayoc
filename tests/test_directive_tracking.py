"""Exercise the CLI against a local graph with real SPARQL and admission checks."""
import io
import json
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from pyshacl import validate
from rdflib import Dataset, Graph, Literal, Namespace, RDF, RDFS, URIRef, XSD

from camayoc_cli import cli, memory, planes, quipu

ROOT = Path(__file__).resolve().parents[1]

A = Namespace(memory.ns())
Q = Namespace("https://w3id.org/intigraph/quechua/ns#")
ITEM = "sample-92x"
DUE = "2026-12-05T16:00:00Z"


class StoreFixture(unittest.TestCase):
    """A local graph with real SPARQL and admission checks; no tests of its own."""

    @classmethod
    def setUpClass(cls):
        cls.shapes = Graph().parse(ROOT / "shapes/aegis/software-factory.shapes.ttl")

    def setUp(self):
        self.enterContext(patch("rdflib.plugins.sparql.SPARQL_LOAD_GRAPHS", False))
        self.ds = Dataset()
        self.root = self.ds.graph(URIRef(quipu.ROOT_GRAPH))
        self.declared = self.ds.graph(URIRef(planes.plane_for("declared")))
        self.root.add((A.Stiwi, RDF.type, A.Person))
        self.root.add((A.ha, RDF.type, A.MemoryTopic))
        self.root.add((A.ha, RDFS.label, Literal("home-assistant-integration")))
        self.root.add((A[ITEM], RDF.type, A.WorkItem))

    def query(self, sparql, **kwargs):
        return [{key: str(value) for key, value in row.asdict().items()}
                for row in self.ds.query(sparql)]

    def knot(self, turtle, graph, actor, source):
        self.assertEqual(graph, str(self.declared.identifier))
        self.declared.parse(data=turtle, format="turtle")
        conforms, _, report = validate(self.root + self.declared,
                                       shacl_graph=self.shapes, advanced=True)
        self.assertTrue(conforms, report)

    def record(self, *extra, code=0):
        args = ["record", "directive", "--rule", "Review integrations.", "--issued-by", "Stiwi",
                "--applies-to", "crew", "--topic", "home-assistant-integration",
                "--verbatim", "Review integrations.", "--tracked-by", ITEM, "--json", *extra]
        with patch.object(quipu, "Client", return_value=self), \
                patch.object(memory, "queue_length", return_value=0), redirect_stdout(io.StringIO()) as out:
            self.assertEqual(cli.main(args), code, out.getvalue())
        return json.loads(out.getvalue())


class Tracking(StoreFixture):
    def test_deferred_tracking_round_trip(self):
        for policy in (A.first, A.second):
            self.root.add((policy, RDF.type, A.Policy))
        result = self.record("--traceability-due-at", DUE)
        subject = URIRef(result["iri"])
        self.assertEqual(self.declared.value(subject, Q.aboutWorkItem), A[ITEM])
        self.assertEqual(self.declared.value(subject, Q.traceabilityDueAt), Literal(DUE, datatype=XSD.dateTime))
        self.assertEqual(self.declared.value(subject, A.verbatim), Literal("Review integrations."))
        self.assertIsNone(self.declared.value(subject, A.governedBy))
        self.assertEqual(self.record("--traceability-due-at", DUE)["status"], "unchanged")

    def test_unique_policy_and_compatibility_link(self):
        self.root.add((A.first, RDF.type, A.Policy))
        subject = URIRef(self.record()["iri"])
        self.assertEqual(self.declared.value(subject, A.governedBy), A.first)
        self.assertEqual(self.declared.value(subject, A.trackedBy), A[ITEM])
        self.assertEqual(self.declared.value(subject, Q.aboutWorkItem), A[ITEM])

    def test_explicit_policy_and_untrusted_targets(self):
        self.root.remove((A[ITEM], RDF.type, A.WorkItem))
        self.ds.graph(URIRef(planes.plane_for("inferred"))).add((A[ITEM], RDF.type, A.WorkItem))
        self.record("--traceability-due-at", DUE, code=2)
        self.root.add((A[ITEM], RDF.type, A.WorkItem))
        self.record("--governed-by", str(A.first), code=2)
        for policy in (A.first, A.second):
            self.root.add((policy, RDF.type, A.Policy))
        self.record(code=2)
        self.assertFalse(len(self.declared))
        subject = URIRef(self.record("--governed-by", str(A.second))["iri"])
        self.assertEqual(self.declared.value(subject, A.governedBy), A.second)

    def test_backfill_preserves_plane_and_skips_conflicts(self):
        inferred = self.ds.graph(URIRef(planes.plane_for("inferred")))
        for subject in (A.good, A.conflict, A.ambiguous, A.guess):
            self.root.add((subject, RDF.type, A.Directive))
            graph = inferred if subject == A.guess else self.declared
            graph.add((subject, A.trackedBy, A[ITEM]))
        self.root.add((A.conflict, Q.aboutWorkItem, A.other))
        self.root.add((A.ambiguous, A.trackedBy, A.other))
        update = (ROOT / "scripts/backfill_directive_tracking.ru").read_text()
        update = update.replace("{namespace}", memory.ns()).replace("{declared}", planes.plane_for("declared"))
        for _ in range(2):
            self.ds.update(update)
            self.assertEqual(list(self.declared.subject_objects(Q.aboutWorkItem)), [(A.good, A[ITEM])])
            self.assertEqual(list(self.root.subject_objects(Q.aboutWorkItem)), [(A.conflict, A.other)])
            self.assertFalse(list(inferred.subject_objects(Q.aboutWorkItem)))


class TrackedByResolver(StoreFixture):
    """--tracked-by accepts what the lapse judge accepts, and refuses the rest."""

    def setUp(self):
        super().setUp()
        self.enterContext(patch.dict("os.environ", {memory.ENV_INSTANCE_BASE: memory.ns()}))
        self.root.remove((A[ITEM], RDF.type, A.WorkItem))
        self.root.add((A.first, RDF.type, A.Policy))
        self.records = self.ds.graph(URIRef(planes.plane_for("observed")))
        self.board = self.ds.graph(URIRef(memory.DEFAULT_BOARD_GRAPHS))

    def judge(self, iri):
        import sys
        sys.path.insert(0, str(ROOT / "scripts"))
        import directive_edges as de

        def post(endpoint, body):
            graph = body.get("graph") or quipu.ROOT_GRAPH
            rows = self.ds.graph(URIRef(graph)).query(body["query"])
            return {"rows": [{k: str(v) for k, v in row.asdict().items()} for row in rows]}
        self.assertTrue(iri.startswith(de.bb.A), iri)
        return de.judge(post, iri[len(de.bb.A):])["verdict"]

    def test_item_typed_only_in_records_is_accepted_and_traced(self):
        self.records.add((A[ITEM], RDF.type, A.WorkItem))
        result = self.record("--traceability-due-at", DUE)
        subject = URIRef(result["iri"])
        self.assertEqual(self.declared.value(subject, A.trackedBy), A[ITEM])
        self.assertEqual(self.declared.value(subject, Q.aboutWorkItem), A[ITEM])
        self.assertEqual(self.judge(result["iri"]), "TRACED")

    def test_board_item_by_alias_or_seeds_iri_is_accepted_and_traced(self):
        seed = URIRef(memory.SEED_ITEM + ITEM)
        self.board.add((seed, RDF.type, URIRef(memory.SCHEMA_ACTION)))
        result = self.record("--traceability-due-at", DUE)
        self.assertEqual(self.declared.value(URIRef(result["iri"]), A.trackedBy), A[ITEM])
        self.assertEqual(self.judge(result["iri"]), "TRACED")
        self.assertEqual(memory.seed_iri(str(seed)), str(seed))
        self.assertIsNone(memory.seed_iri(str(A["Not_A_Seed"])))

    def test_nonexistent_or_inferred_only_item_is_refused(self):
        self.ds.graph(URIRef(planes.plane_for("inferred"))).add((A[ITEM], RDF.type, A.WorkItem))
        self.records.add((A["other-1"], RDF.type, A.WorkItem))
        self.record("--traceability-due-at", DUE, code=2)
        self.assertFalse(len(self.declared))

    def test_inferred_plane_as_board_is_refused(self):
        self.records.add((A[ITEM], RDF.type, A.WorkItem))
        with patch.dict("os.environ", {memory.BOARD_GRAPHS_ENV: planes.plane_for("inferred")}):
            self.record("--traceability-due-at", DUE, code=2)
        self.assertFalse(len(self.declared))

    def test_read_timeout_or_truncation_is_refused_as_unknown(self):
        self.records.add((A[ITEM], RDF.type, A.WorkItem))
        real = self.query
        for failure in (quipu.TimedOut("slow"), quipu.QuipuError("entity lookup incomplete")):
            def query(sparql, failure=failure, **kwargs):
                if kwargs.get("require_complete") and "WorkItem" in sparql:
                    raise failure
                return real(sparql, **kwargs)
            with patch.object(self, "query", query):
                args = ["record", "directive", "--rule", "Review integrations.", "--issued-by", "Stiwi",
                        "--applies-to", "crew", "--topic", "home-assistant-integration",
                        "--verbatim", "Review integrations.", "--tracked-by", ITEM, "--traceability-due-at", DUE, "--json"]
                with patch.object(quipu, "Client", return_value=self), \
                        patch.object(memory, "queue_length", return_value=0), \
                        redirect_stdout(io.StringIO()) as out:
                    self.assertEqual(cli.main(args), 2, out.getvalue())
                self.assertIn("UNKNOWN", out.getvalue())
        self.assertFalse(len(self.declared))
