"""Compare the checked-in memory proposal's explicit aliases with all ledger stages."""
from collections import Counter, defaultdict
import json
from pathlib import Path
import sys
import unittest

from rdflib import Graph, OWL, URIRef

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
from build_stable_namespaces import LEGACY_NAMESPACES, combined_ledger

PROPOSAL = ROOT / 'docs/design/proposals/agent-memory/01-ontology.json'
IDENTITY = (OWL.sameAs, OWL.equivalentClass, OWL.equivalentProperty)


class MemoryLedgerConsistency(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        proposal = json.loads(PROPOSAL.read_text())
        graph = Graph().parse(data=proposal['diff'], format='turtle')
        cls.edges = sorted((s, p, o) for s, p, o in graph
                           if p in IDENTITY and str(s).startswith(LEGACY_NAMESPACES))
        cls.ledger = combined_ledger(ROOT)

    def assert_consistent(self, pairs, edges):
        # Keep every row so a second destination cannot hide behind the first.
        targets = defaultdict(list)
        for row in pairs:
            targets[row['old']].append(row['new'])
        for old in self.ledger['retained_legacy']:
            self.assertNotIn(old, targets, f'retained term mapped: {old}')
        for old, predicate, new in edges:
            self.assertIsInstance(new, URIRef)
            self.assertEqual(targets.get(str(old), []), [str(new)], f'{old} {predicate}')

    def test_explicit_aliases_match_the_complete_ledger(self):
        self.assertEqual(Counter(p for _, p, _ in self.edges), {
            OWL.sameAs: 42, OWL.equivalentClass: 5, OWL.equivalentProperty: 37,
        })
        self.assert_consistent(self.ledger['pairs'], self.edges)

    def test_proposal_scope_crosses_ledger_stages(self):
        proposed = {str(s) for s, _, _ in self.edges}
        memory = set(self.ledger['agent_memory'])
        self.assertEqual(len(proposed & memory), 28)
        self.assertEqual(len(proposed - memory), 14)
        # Shape mappings, for example, need no identity edge in the ontology.
        self.assertIn(LEGACY_NAMESPACES[0] + 'MemoryDecisionShape', memory - proposed)

    def test_missing_wrong_and_multiple_targets_are_rejected(self):
        old, _, new = self.edges[0]
        rest = [row for row in self.ledger['pairs'] if row['old'] != str(old)]
        correct = {'old': str(old), 'new': str(new)}
        wrong = {'old': str(old), 'new': 'urn:test:wrong'}
        for rows in ([], [wrong], [wrong, correct], [correct, correct]):
            with self.subTest(rows=rows), self.assertRaisesRegex(AssertionError, str(old)):
                self.assert_consistent(rest + rows, self.edges)

    def test_conflicting_proposal_edge_is_rejected_for_each_predicate(self):
        for predicate in IDENTITY:
            old = next(s for s, p, _ in self.edges if p == predicate)
            conflict = (old, predicate, URIRef('urn:test:conflict'))
            with self.subTest(predicate=predicate), self.assertRaisesRegex(AssertionError, str(old)):
                self.assert_consistent(self.ledger['pairs'], [conflict] + self.edges)

    def test_retained_terms_cannot_acquire_a_mapping(self):
        for old in self.ledger['retained_legacy']:
            extra = {'old': old, 'new': 'urn:test:unexpected'}
            with self.subTest(old=old), self.assertRaisesRegex(AssertionError, 'retained term mapped'):
                self.assert_consistent(self.ledger['pairs'] + [extra], self.edges)
