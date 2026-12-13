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

from quipu_bin_guard import _guard

QUIPU_PROVENANCE = os.environ.get("QUIPU_PROVENANCE_BIN") or shutil.which("quipu")

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('build_provenance', ROOT / 'scripts/build_provenance.py')
bp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bp)
BASE = 'https://example.org/build/'
GRAPH = BASE + 'graph/ingress/build-provenance'
TIME = '2026-12-13T00:00:00Z'
BOM = {'bomFormat': 'CycloneDX', 'specVersion': '1.5', 'components': [
    {'name': 'library', 'version': '1.2', 'hashes': [{'alg': 'SHA-256', 'content': 'b' * 64}]}]}
ARGS = dict(name='example-artifact', version='2.0', sha256='a' * 64, base=BASE)


class Mapping(unittest.TestCase):
    def test_deterministic_duplicate_components(self):
        bom = copy.deepcopy(BOM)
        bom['components'] *= 2
        self.assertEqual(bp.render(BOM, **ARGS), bp.render(bom, **ARGS))
        self.assertEqual(len(bp.render(BOM, **ARGS)[1].splitlines()), 9)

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
    def test_queries_isolation_and_merge(self):
        fixture = ROOT / 'tests/fixtures/build-provenance'
        bom = json.loads((fixture / 'quipu-kg.cdx.json').read_text())
        artifact = dict(name='quipu-kg', version='0.19.23', base=BASE,
                        sha256='ec5608a98a740a696ee3a165d3fc9eec7757b441abf1d546a77d82ae94d8ada3')
        dependencies = {bp.component(c) for c in bom['components']}
        self.assertEqual(len(dependencies), 359)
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
            receipt = bp.ingest(bom, lane=lane, timestamp=TIME, executable=QUIPU_PROVENANCE, **artifact)
            self.assertEqual(receipt, {'graph': GRAPH, 'triples': 1799})

            def query(filename, **params):
                sparql = (ROOT / 'competency/build-provenance' / filename).read_text()
                for key, value in params.items():
                    sparql = sparql.replace(key, value)
                return sparql

            forward = query('built-against.rq', ARTIFACT_SHA256=artifact['sha256'])
            reverse = query('containing-artifacts.rq', DEPENDENCY_NAME='adler2',
                            DEPENDENCY_SHA256='320119579fcad9c21884f5c4861d16174d0e06250625266f50fe6898340abefa')

            def rows(question, store):
                # The CLI emits tab-separated bindings with an IRI in column one.
                output = run('read', question, '--db', store)
                return [tuple(json.loads(v) for v in line.split('\t')[1:])
                        for line in output.splitlines() if '\t"' in line]

            def answers(store):
                self.assertCountEqual(rows(forward, store), dependencies)
                self.assertEqual(rows(reverse, store), [
                    (artifact['name'], artifact['version'], artifact['sha256'])
                ])

            answers(lane)
            for question in (forward, reverse):
                self.assertEqual(rows(question, home), [])
            run('mini', 'merge', *mini_args, '--timestamp', TIME)
            answers(home)


if __name__ == '__main__':
    unittest.main()
