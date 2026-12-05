"""Ingress refusals and real native mini-store isolation/merge controls."""
import copy
import importlib.util
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import tempfile
import unittest

from rdflib import Graph, Literal, URIRef

from quipu_bin_guard import _guard

QUIPU_PROVENANCE = os.environ.get("QUIPU_PROVENANCE_BIN") or shutil.which("quipu")

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('build_provenance', ROOT / 'scripts/build_provenance.py')
bp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bp)
BASE = 'https://example.org/build/'
GRAPH = BASE + 'graph/ingress/build-provenance'
TIME = '2026-01-01T00:00:00Z'
BOM = {'bomFormat': 'CycloneDX', 'specVersion': '1.5', 'components': [
    {'name': 'library', 'version': '1.2', 'hashes': [{'alg': 'SHA-256', 'content': 'b' * 64}]}]}
ARGS = dict(name='example-artifact', version='2.0', sha256='a' * 64, base=BASE)


class Mapping(unittest.TestCase):
    def test_deterministic_duplicate_components(self):
        bom = copy.deepcopy(BOM)
        bom['components'] *= 2
        self.assertEqual(bp.render(BOM, **ARGS), bp.render(bom, **ARGS))
        self.assertEqual(len(bp.render(BOM, **ARGS)[1].splitlines()), 9)

    def test_rdf_literal_round_trip(self):
        for value in ('emoji \U0001f600', 'controls \b\f', 'quotes " and slash \\',
                      'line\nreturn\rtab\t', 'other \x00\x1f\x7f'):
            bom = copy.deepcopy(BOM)
            bom['components'][0]['name'] = value
            bom['components'][0]['version'] = value
            args = dict(ARGS, name=value, version=value)
            with self.subTest(value=value):
                _, data = bp.render(bom, **args)
                graph = Graph().parse(data=data, format='turtle')
                for predicate in ('name', 'version'):
                    self.assertEqual(list(graph.objects(None, URIRef(bp.Q + predicate))),
                                     [Literal(value), Literal(value)])

    def test_refuses_surrogate_literals(self):
        with self.assertRaisesRegex(ValueError, 'Unicode scalar'):
            bp.render(BOM, **dict(ARGS, name='invalid \ud800'))

    def test_refuses_missing_or_conflicting_checksums_and_versions(self):
        for field in ('name', 'version', 'hashes'):
            bom = copy.deepcopy(BOM)
            del bom['components'][0][field]
            with self.subTest(field=field), self.assertRaises(ValueError):
                bp.render(bom, **ARGS)
        bom = copy.deepcopy(BOM)
        bom['components'][0]['hashes'].append({'alg': 'SHA-256', 'content': 'c' * 64})
        with self.assertRaises(ValueError):
            bp.render(bom, **ARGS)

    def test_refuses_unsupported_or_empty_sbom(self):
        for bom in ({}, [], {**BOM, 'specVersion': '9'}, {**BOM, 'components': []}):
            with self.subTest(bom=bom), self.assertRaises(ValueError):
                bp.render(bom, **ARGS)

    def test_plain_store_is_not_a_lane(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'plain.db'
            sqlite3.connect(path).close()
            with self.assertRaises(sqlite3.Error):
                bp.check_lane(path, GRAPH)


def requires_provenance_cli(target):
    return _guard(target, QUIPU_PROVENANCE, "QUIPU_PROVENANCE_BIN", "quipu")


@requires_provenance_cli
class NativeLane(unittest.TestCase):
    def test_unicode_and_control_literals_validate(self):
        bom = copy.deepcopy(BOM)
        bom['components'][0]['name'] = 'library \U0001f600\b\f'
        _, data = bp.render(bom, **dict(ARGS, name='artifact \U0001f600\b\f'))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'provenance.ttl'
            path.write_text(data, encoding='utf-8')
            result = subprocess.run([QUIPU_PROVENANCE, 'validate', '--shapes', str(bp.SHAPES),
                                     '--data', str(path)], text=True, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_queries_isolation_and_merge(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            root.chmod(0o700)
            home = root / 'home.db'
            minis = root / 'minis'
            minis.mkdir(mode=0o700)
            env = dict(os.environ, QUIPU_MINI_OWNERS=str(root / 'owners.json'))

            def run(*args):
                result = subprocess.run([QUIPU_PROVENANCE, *map(str, args)], cwd=root, env=env,
                                        text=True, capture_output=True)
                self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
                return result.stdout

            run('graph', 'create', GRAPH, '--db', home)
            run('shapes', 'load', 'build-provenance', bp.SHAPES, '--db', home)
            epoch = json.loads(run('store', 'adopt', '--db', home))['log_epoch']
            with sqlite3.connect(home) as db:
                store_id = db.execute('SELECT store_id FROM store_identity').fetchone()[0]
            db.close()
            pin = dict(graph='urn:quipu:graph:root', file_id='home', store_id=store_id,
                       log_epoch=epoch, generation=1, policy='local-v1')
            catalog = dict(version=1, revision=1, legacy_store_id=store_id, max_graphs=8,
                           sets=[], legacy=dict(participant=pin, graphs=[pin['graph'], GRAPH]),
                           budget=dict(max_owners=1, queued_per_owner=1, readers_per_owner=1,
                                       max_queued=1, max_connections=8))
            owner = dict(kind='legacy', catalog_file=str(root / 'catalog.json'), root=str(root),
                         graph=pin['graph'], mini_directory=str(minis), installed_policy='local-v1',
                         catalog_revision=1, owner_generation=1, policy={}, actor='example', enrolled=None)
            for filename, value in [('catalog.json', catalog),
                                    ('owners.json', dict(version=1, owners=dict(local=owner)))]:
                path = root / filename
                path.write_text(json.dumps(value))
                path.chmod(0o600)
            mini_args = ['--owner', 'local', '--name', 'provenance', '--mini', 'lane.db']
            run('mini', 'materialize', *mini_args, '--writable', GRAPH, '--timestamp', TIME)
            lane = minis / 'lane.db'
            bp.ingest(BOM, lane=lane, timestamp=TIME, executable=QUIPU_PROVENANCE, **ARGS)
            queries = []
            for filename, substitutions in [
                ('built-against.rq', {'ARTIFACT_SHA256': 'a' * 64}),
                ('containing-artifacts.rq', {'DEPENDENCY_NAME': 'library', 'DEPENDENCY_SHA256': 'b' * 64}),
            ]:
                query = (ROOT / 'competency/build-provenance' / filename).read_text()
                for key, value in substitutions.items():
                    query = query.replace(key, value)
                queries.append(query)
                before = run('read', query, '--db', home)
                local = run('read', query, '--db', lane)
                self.assertNotIn('library' if filename.startswith('built') else 'example-artifact', before)
                self.assertIn('library' if filename.startswith('built') else 'example-artifact', local)
            run('mini', 'merge', *mini_args, '--timestamp', TIME)
            for query, expected in zip(queries, ('library', 'example-artifact')):
                self.assertIn(expected, run('read', query, '--db', home))


if __name__ == '__main__':
    unittest.main()
