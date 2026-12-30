"""A desktop upgrade must preserve records written before decision doors."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import types
import unittest

from quipu_bin_guard import QUIPU_SERVER, requires_quipu_server

from camayoc_cli import desktop, initialize, memory, planes, quipu

ROOT = Path(__file__).resolve().parents[1]


def seed_legacy_store(*args, **kwargs):
    """Minimal v0.1.13 fixture. Subjects used the vocabulary base and decisions
    had no door. Write those facts directly so today's writer cannot modernize them.
    """
    client = quipu.Client()
    graph = planes.plane_for('declared')
    initialize.checked(client, '/graph/create', {'graph': graph})
    prefixes = f"""
        @prefix m: <{memory.ns()}> .
        @prefix sh: <http://www.w3.org/ns/shacl#> .
        @prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
        @prefix xsd: <http://www.w3.org/2001/XMLSchema#> .
    """
    initialize.checked(client, '/shapes', {
        'action': 'load', 'name': 'agent-memory', 'turtle': prefixes + """
        m:MemoryDecisionShape a sh:NodeShape ; sh:targetClass m:Decision ;
            sh:property [ sh:path m:chose ; sh:minCount 1 ] .
        m:MemoryPreferenceShape a sh:NodeShape ; sh:targetClass m:Preference ;
            sh:property [ sh:path m:prefers ; sh:minCount 1 ] .
        m:MemoryTopicShape a sh:NodeShape ; sh:targetClass m:MemoryTopic .
    """})
    for kind, topic, body, fields in (
        ('Decision', 'notes', 'Keep notes here.', 'm:decidedBy m:owner ; m:about m:owner ; m:chose'),
        ('Preference', 'tea', 'Green tea please.', 'm:person m:owner ; m:context "chat" ; m:prefers'),
    ):
        key = f'{memory.ns()}mem/{kind.lower()}/owner/{topic}'
        subject = f'{memory.ns()}mem/topic/{topic}'
        client.knot(prefixes + f"""
            <{subject}> a m:MemoryTopic ; rdfs:label "{topic}" .
            <{key}/20250101T000000Z> a m:{kind} ; m:naturalKey <{key}> ;
                m:topic <{subject}> ; rdfs:label "{kind}: {body}" ;
                m:sourceKind "declared" ; m:recordedBy "claude-desktop" ;
                m:recordedAt "2025-01-01T00:00:00Z"^^xsd:dateTime ;
                {fields} "{body}" .
        """, graph, 'claude-desktop', 'desktop upgrade fixture')


def call(name, **arguments):
    return {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
            'params': {'name': name, 'arguments': arguments}}


@requires_quipu_server
class DesktopUpgrade(unittest.TestCase):
    def launch(self, home, mode, *requests):
        return subprocess.run(
            [sys.executable, __file__, mode], cwd=home,
            env={'HOME': str(home), 'PATH': os.environ['PATH'], 'PYTHONPATH': str(ROOT)},
            input=''.join(json.dumps(r) + '\n' for r in requests),
            text=True, capture_output=True, timeout=90,
        )

    def session(self, home, mode, *requests):
        proc = self.launch(home, mode, *requests)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        replies = proc.stdout.splitlines()
        self.assertEqual(len(replies), len(requests), proc.stderr)
        for line in replies:
            reply = json.loads(line)
            self.assertIn('result', reply, reply)
            self.assertFalse(reply['result'].get('isError'), reply)
            yield reply['result']['structuredContent']

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = home = Path(directory.name).resolve()
        (home / 'quipu-server').symlink_to(Path(QUIPU_SERVER).resolve())
        old = [call('recall_decision', topic='notes'), call('recall_preference', person='owner')]
        decision, preference = self.session(home, 'legacy', *old)
        for result, kind, topic, body in (
            (decision, 'decision', 'notes', 'Keep notes here.'),
            (preference, 'preference', 'tea', 'Green tea please.'),
        ):
            [row] = result['rows']
            self.assertEqual(row['iri'], f'{memory.ns()}mem/{kind}/owner/{topic}/20250101T000000Z')
            self.assertEqual(row['body'], body)

        self.write = call('record_decision', by='owner', about='owner', topic='fruit',
                          door='two-way', chose='Choose apricots.')
        self.old = old
        self.original = decision['rows'], preference['rows']

    def test_interrupted_upgrade_and_restart(self):
        failed = self.launch(self.home, 'interrupt', self.write)
        self.assertEqual(failed.returncode, 3, failed.stderr)
        self.assertIn('local memory unavailable: interrupted query registration', failed.stderr)
        self.assertEqual(failed.stdout, '')

        for attempt in ('retry', 'restart'):
            with self.subTest(attempt=attempt):
                # Both decisions concern the owner, even if the new topic never existed.
                decision, preference = self.session(
                    self.home, 'current', call('recall_decision', about='owner'),
                    call('recall_preference', person='owner'))
                self.assertEqual((decision['rows'], preference['rows']), self.original)

    def test_upgrade_and_restart(self):
        first, second, saved = self.session(self.home, 'current', *self.old, self.write)
        self.assertEqual((first['rows'], second['rows']), self.original)
        self.assertEqual(saved['status'], 'recorded')

        first, second, new = self.session(
            self.home, 'current', *self.old, call('recall_decision', topic='fruit'))
        self.assertEqual((first['rows'], second['rows']), self.original)
        [row] = new['rows']
        self.assertEqual(row['iri'], saved['iri'])
        self.assertEqual(row['body'], 'Choose apricots.')


if __name__ == '__main__':
    desktop.sys = types.SimpleNamespace(executable=str(Path.cwd() / 'cy'), platform='darwin',
                                        stdin=sys.stdin, stderr=sys.stderr)
    if sys.argv[1] == 'legacy':
        initialize.run = seed_legacy_store
    elif sys.argv[1] == 'interrupt':
        # Fail after the real initializer has loaded shapes and labeled the graphs.
        def interrupt_registration(client, resources):
            raise quipu.QuipuError('interrupted query registration')

        initialize.register_queries = interrupt_registration
    sys.exit(desktop.main())
