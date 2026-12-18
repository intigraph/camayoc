"""A workitem that is not an absolute IRI is refused, never answered with no rows.

Quipu resolves a bare id such as `item-x` as a relative IRI against a base, so
it matches nothing and the query answered an empty result that reads as "no
data". Every stored query taking a `workitem` IRI declares a BASE whose scheme
is outside the accepted set, so any relative reference (a bare id, an absolute
path such as `/item-x`, `../item-x`, or a network-path `//host/item-x`) keeps
that scheme after resolution. A value that does not resolve to an absolute
http(s) or urn IRI returns exactly one row with only ?refused bound.
"""
import json
import unittest

from rdflib_guard import HAVE_RDFLIB, requires_rdflib
from test_competency_queries import FIXTURE, ROOT, run

if HAVE_RDFLIB:
    import rdflib

ITEM = 'http://camayoc.test/fixture/item-guard-fix'
BASE = 'camayoc-relative-iri://invalid/'
# Relative references of every RFC 3986 shape. A network-path reference keeps
# only the base scheme, so with an http base `//camayoc.test/...` would become
# a real http IRI and answer for an item nobody named.
REFUSED = ('item-guard-fix', 'fixture:item-guard-fix', 'urnish', '/item-guard-fix',
           '../item-guard-fix', '//camayoc.test/fixture/item-guard-fix')


def workitem_queries():
    out = []
    for path in sorted((ROOT / 'queries').glob('*.json')):
        manifest = json.loads(path.read_text())
        if any(p['name'] == 'workitem' and p['type'] == 'iri' for p in manifest.get('params', [])):
            out.append(manifest)
    return out


class WorkitemGuardShapeTest(unittest.TestCase):
    def test_every_workitem_query_declares_the_guard(self):
        queries = workitem_queries()
        self.assertGreaterEqual(len(queries), 4)
        for manifest in queries:
            with self.subTest(manifest['name']):
                template = manifest['template']
                self.assertTrue(template.startswith(f'BASE <{BASE}> '))
                self.assertIn('?refused', template.split(' WHERE ', 1)[0])
                self.assertIn('BIND("refused: workitem is not an absolute', template)
                self.assertIn('?refused bound', manifest['description'])


@requires_rdflib
class WorkitemRefusalTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.graph = rdflib.Graph().parse(FIXTURE)

    def test_a_bare_or_compact_id_is_refused_in_one_row(self):
        for manifest in workitem_queries():
            for value in REFUSED:
                with self.subTest(manifest['name'], value=value):
                    rows = run(self.graph, manifest['name'], workitem=value)
                    self.assertEqual(len(rows), 1, rows)
                    *cells, refused = rows[0]
                    self.assertTrue(refused.startswith('refused: workitem is not an absolute'), refused)
                    self.assertEqual(set(cells), {''})

    def test_a_network_path_reference_never_answers_for_the_named_host(self):
        rows = run(self.graph, 'camayoc_work_item_token_cost', workitem='//camayoc.test/fixture/item-guard-fix')
        self.assertEqual(len(rows), 1, rows)
        self.assertNotIn('50000', rows[0])
        self.assertNotIn(ITEM, rows[0])

    def test_an_absolute_iri_answers_as_before_with_nothing_refused(self):
        rows = run(self.graph, 'camayoc_work_item_token_cost', workitem=ITEM)
        self.assertEqual(rows, [(ITEM, '50000', '')])
        for manifest in workitem_queries():
            with self.subTest(manifest['name']):
                for value in (ITEM, 'urn:camayoc:test:unknown-item', 'https://camayoc.test/nothing'):
                    rows = run(self.graph, manifest['name'], workitem=value)
                    self.assertTrue(all(row[-1] == '' for row in rows), rows)

    def test_an_unknown_absolute_item_is_still_no_rows(self):
        for manifest in workitem_queries():
            with self.subTest(manifest['name']):
                self.assertEqual(run(self.graph, manifest['name'], workitem='https://camayoc.test/nothing'), [])


if __name__ == '__main__':
    unittest.main()
