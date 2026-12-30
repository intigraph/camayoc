"""A configured instance base moves new memory subjects off the legacy namespace
while every read still finds records minted before the change (aegis-m5s.4)."""
import os
import unittest
from unittest.mock import Mock, patch

from camayoc_cli import capture, memory, promote

LEGACY = 'http://aegis.gastown.local/ontology/'
BASE = 'https://camayoc.local/mem-base/'
DEFAULT = 'https://camayoc.local/mem/'
ARGS = dict(rule='Use the reviewed release path.', issuedBy='urn:test:operator',
            appliesTo='crew', topic='release-path')


class Writer:
    def __init__(self):
        self.writes = []

    def knot(self, turtle, graph, actor, source):
        self.writes.append(turtle)


def env(base):
    values = {k: v for k, v in os.environ.items() if k != memory.ENV_INSTANCE_BASE}
    if base is not None:
        values[memory.ENV_INSTANCE_BASE] = base
    return patch.dict(os.environ, values, clear=True)


class InstanceBase(unittest.TestCase):
    def record(self, versions=lambda key: []):
        client = Writer()
        seen = []

        def current(_client, _entity, key):
            seen.append(key)
            return versions(key)
        with patch.object(memory, 'entity_exists', return_value=True), \
             patch.object(memory, 'find_topic', return_value='https://t.example/mem/topic/release-path'), \
             patch.object(memory, 'repair', return_value=[]), \
             patch.object(memory, 'current_versions', side_effect=current):
            return memory.record('directive', ARGS, client=client), client.writes, seen

    def test_unconfigured_base_mints_off_the_legacy_namespace(self):
        with env(None):
            self.assertEqual(memory.instance_bases(), [DEFAULT, LEGACY])
            result, writes, seen = self.record()
        self.assertEqual(result.code, 0, result.lines)
        self.assertTrue(result.data['iri'].startswith(DEFAULT + 'mem/directive/crew/release-path/'))
        self.assertNotIn(LEGACY + 'mem/', writes[0])
        self.assertEqual(seen, [DEFAULT + 'mem/directive/crew/release-path',
                                LEGACY + 'mem/directive/crew/release-path'])

    def test_legacy_base_can_still_be_chosen_explicitly(self):
        with env(LEGACY):
            self.assertEqual(memory.instance_bases(), [LEGACY])
            result, _, _ = self.record()
        self.assertTrue(result.data['iri'].startswith(LEGACY + 'mem/directive/'))

    def test_configured_base_mints_no_legacy_subject_or_key(self):
        with env(BASE):
            result, writes, seen = self.record()
        self.assertEqual(result.code, 0, result.lines)
        self.assertTrue(result.data['iri'].startswith(BASE + 'mem/directive/crew/release-path/'))
        self.assertNotIn(LEGACY + 'mem/', writes[0])
        self.assertEqual(seen, [BASE + 'mem/directive/crew/release-path',
                                LEGACY + 'mem/directive/crew/release-path'])

    def test_configured_base_supersedes_a_legacy_record(self):
        old = {'iri': LEGACY + 'mem/directive/crew/release-path/20261113T163655Z',
               'hash': 'sha256:old', 'sourceKind': 'declared', 'issuer': 'urn:test:operator'}
        with env(BASE):
            result, writes, _ = self.record(lambda key: [old] if key.startswith(LEGACY) else [])
        self.assertEqual(result.code, 0, result.lines)
        self.assertEqual(result.data['supersedes'], old['iri'])
        self.assertIn(f"supersedes> <{old['iri']}>", writes[0])

    def test_guard_refuses_a_legacy_subject_when_another_base_is_configured(self):
        with env(BASE):
            self.assertTrue(memory.legacy_subject(LEGACY + 'mem/directive/crew/x/20261201T000000Z'))
            self.assertFalse(memory.legacy_subject(BASE + 'mem/directive/crew/x/20261201T000000Z'))
            self.assertFalse(memory.legacy_subject(LEGACY + 'Directive'))  # vocabulary is not a subject
        with env(None):
            self.assertTrue(memory.legacy_subject(LEGACY + 'mem/directive/crew/x/20261201T000000Z'))
        with env(LEGACY):
            self.assertFalse(memory.legacy_subject(LEGACY + 'mem/directive/crew/x/20261201T000000Z'))

    def test_invalid_base_refuses_before_any_write(self):
        for bad in ('not an iri', 'https://camayoc.local/no-terminator', 'https://x/<y>/'):
            with env(bad):
                result, writes, _ = self.record()
            self.assertEqual(result.code, 2, bad)
            self.assertFalse(writes, bad)

    def test_captures_follow_the_base_and_promote_recognises_both(self):
        entry = {'at': '2026-12-01T00:00:00Z', 'hash': 'sha256:' + 'a' * 64}
        with env(BASE):
            iri = capture.capture_iri(entry)
            self.assertTrue(iri.startswith(BASE + 'mem/capture/'))
            self.assertTrue(promote._is_capture(iri))
            self.assertTrue(promote._is_capture(LEGACY + 'mem/capture/20261113T000000Z-aaaaaaaaaaaa'))
            self.assertFalse(promote._is_capture('https://elsewhere/mem/capture/x'))

    def test_topic_registered_under_the_legacy_base_is_reused(self):
        legacy_topic = LEGACY + 'mem/topic/release-path'
        client = Writer()
        with env(BASE), patch.object(memory, 'find_topic', return_value=legacy_topic):
            result = memory.add_topic('release-path', [], client=client)
        self.assertEqual(result.data, {'iri': legacy_topic, 'status': 'unchanged'})
        with env(BASE), patch.object(memory, 'find_topic', return_value=None), \
             patch.object(memory, 'agent_name', return_value='test'):
            result = memory.add_topic('new-topic', [], client=client)
        self.assertEqual(result.data['iri'], BASE + 'mem/topic/new-topic')

    def test_history_recall_reads_every_base(self):
        asked = []

        def ask(_client, _query, values):
            asked.append(values['key'])
            if values['key'].startswith(LEGACY):
                return [{'iri': LEGACY + 'mem/decision/crew/release-path/1', 'recordedAt': '2026-11-13'}]
            return [{'iri': BASE + 'mem/decision/crew/release-path/2', 'recordedAt': '2026-12-01'}]
        with env(BASE), patch.object(memory, '_ask', side_effect=ask):
            result = memory.recall('decision', {}, history='crew/release-path', client=Writer())
        self.assertEqual(result.code, 0, result.lines)
        self.assertEqual(asked, [BASE + 'mem/decision/crew/release-path',
                                 LEGACY + 'mem/decision/crew/release-path'])
        self.assertEqual([r['iri'][-1] for r in result.data['rows']], ['2', '1'])

    def test_history_limit_applies_after_merging_unique_records(self):
        path = 'mem/decision/crew/release-path'
        current, legacy = BASE + path, LEGACY + path
        newest = {'iri': legacy + '/4', 'recordedAt': '2026-12-04T00:00:00Z'}
        shared = {'iri': current + '/3', 'recordedAt': '2026-12-03T00:00:00Z'}
        third = {'iri': legacy + '/2', 'recordedAt': '2026-12-02T00:00:00Z'}
        oldest = {'iri': current + '/1', 'recordedAt': '2026-12-01T00:00:00Z'}
        histories = {current: [shared, oldest], legacy: [newest, dict(shared), third]}

        for limit, expected, overflow in (
            (3, [newest, shared, third], True),
            (4, [newest, shared, third, oldest], False),
        ):
            with self.subTest(limit=limit), env(BASE):
                asked = []

                def query(sparql):
                    key, = [key for key in histories if f'<{key}>' in sparql]
                    asked.append(key)
                    return histories[key]

                client = Mock(spec=['query'])
                client.query.side_effect = query
                result = memory.recall('decision', {}, history='crew/release-path',
                                       limit=limit, client=client)
                self.assertEqual(result.code, 0, result.lines)
                self.assertCountEqual(asked, [current, legacy])
                self.assertEqual(result.data['rows'], expected)
                self.assertIs(result.data['overflow'], overflow)
                if overflow:
                    self.assertIn('at least 4 matches; showing 3', result.data['warning'])


if __name__ == '__main__':
    unittest.main()
