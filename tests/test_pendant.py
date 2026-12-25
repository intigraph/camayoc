"""`cy pendant enable|list|disable`: approving a pendant's commands, never running them."""
from __future__ import annotations

import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from camayoc_cli import cli, mcp, pendant  # noqa: E402
from quipu_bin_guard import _guard  # noqa: E402

# A contract travels in a share since quipu 0.18; the integration job's QUIPU_BIN is older.
QUIPU = os.environ.get('QUIPU_PROVENANCE_BIN') or shutil.which('quipu')
STORE = 'http://127.0.0.1:9'  # nothing listens here: no action may need the store
LOCAL = ('--no-shapes', '--destination', 'internal')  # a scratch share is not a publication
PEOPLE = '''
[[question]]
id = "people"
ask = "Which people are recorded?"
query = "SELECT ?person WHERE { ?person a <http://example.org/Person> }"
returns = { person = "iri" }
justifies = ["http://example.org/PersonShape"]
'''
RECORD = '''
[[command]]
id = "record-person"
does = "Record a person's name"
inputs = { person = "iri", name = "string" }
template = '<{person}> a <http://example.org/Person> ; <http://example.org/name> "{name}" .'
satisfies = ["http://example.org/PersonShape"]
write_class = "people"
key = ["person"]
example = { person = "http://example.org/bob", name = "Bob" }
'''


def requires_contract_quipu(target):
    return _guard(target, QUIPU, 'QUIPU_PROVENANCE_BIN', 'quipu')


class Home(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        (self.root / 'home').mkdir()
        env = {k: v for k, v in os.environ.items()
               if k not in ('CAMAYOC_INTERFACE_DECLARATIONS', 'CAMAYOC_GRAPH_ROUTES')}
        env.update(HOME=str(self.root / 'home'), QUIPU_SERVER=STORE, QUIPU_BIN=str(QUIPU))
        patched = mock.patch.dict(os.environ, env, clear=True)
        patched.start()
        self.addCleanup(patched.stop)
        self.approval = self.root / 'home/.config/camayoc/pendants/people.json'

    def cy(self, *argv, answer=None):
        """Run cy; `answer` is what a person types, None is a call without a terminal."""
        out, err = io.StringIO(), io.StringIO()
        with (contextlib.redirect_stdout(out), contextlib.redirect_stderr(err),
              mock.patch.object(pendant, '_has_terminal', return_value=answer is not None),
              mock.patch('builtins.input', return_value=answer) as asked):
            try:
                code = cli.main(list(argv))
            except SystemExit as exc:  # argparse
                code = exc.code
        self.questions = [call.args[0] for call in asked.call_args_list]
        return code, out.getvalue(), err.getvalue()


@requires_contract_quipu
class Enable(Home):
    def share(self, name, *blocks):
        """A pendant written by quipu itself, from one producer store."""
        contract = self.root / f'{name}.toml'
        contract.write_text('schema = "quipu-competency/1"\n' + ''.join(blocks))
        db = self.root / 'producer.db'
        if not db.exists():
            data = self.root / 'data.ttl'
            data.write_text('<http://example.org/alice> <http://example.org/name> "Alice" .')
            self.quipu('knot', str(data), '--db', str(db))
        out = self.root / name
        self.quipu('share', '--output', str(out), '--competency', str(contract), *LOCAL, '--db', str(db))
        return out

    def quipu(self, *args):
        done = subprocess.run([QUIPU, *args], cwd=self.root, capture_output=True, text=True)
        self.assertEqual(0, done.returncode, done.stderr)

    def enable(self, share, *extra, answer=None):
        return self.cy('pendant', 'enable', str(share), '--as', 'people', *extra, answer=answer)

    def refused(self, share, *words, answer='y'):
        code, _, err = self.enable(share, answer=answer)
        self.assertEqual(2, code)
        self.assertEqual([], self.questions)
        self.assertFalse(self.approval.exists())
        for word in words:
            self.assertIn(word, err)
        return err

    def test_a_pulled_pendant_adds_no_command(self):
        def surfaces():
            sub = next(a for a in cli.build_parser()._actions if a.dest == 'command')
            return sorted(sub.choices), [t['name'] for t in mcp.tools()]
        before = surfaces()
        share = self.share('pulled', PEOPLE, RECORD)
        self.quipu('import', str(share), '--db', str(self.root / 'mine.db'))
        self.assertEqual(before, surfaces())
        code, _, _ = self.cy('people', 'record-person')
        self.assertEqual(2, code)
        code, out, _ = self.cy('pendant', 'list')
        self.assertEqual((0, 'No pendant is enabled.\n'), (code, out))
        self.assertFalse([t for t in mcp.tools() if 'pendant' in t['name']])

    def test_the_preview_names_query_writes_and_origin_and_asks_once(self):
        share = self.share('one', PEOPLE, RECORD)
        code, out, _ = self.enable(share, answer='y')
        self.assertEqual(0, code)
        self.assertEqual(1, len(self.questions))
        share_id = json.loads((share / 'manifest.json').read_text())['share_id']
        for text in (str(share), share_id, 'Origin:   transport', f'store {STORE}, graph urn:quipu:graph:root',
                     'people  READS  (new)', '| SELECT ?person WHERE { ?person a <http://example.org/Person> }',
                     'record-person  WRITES  (new)', 'writes classes: <http://example.org/Person>',
                     'writes predicates: <http://example.org/name>', 'write class: people',
                     '| <{person}> a <http://example.org/Person> ; <http://example.org/name> "{name}" .'):
            self.assertIn(text, out)
        saved = json.loads(self.approval.read_text())
        self.assertEqual(share_id, saved['pendant']['share_id'])
        self.assertEqual({'store': STORE, 'graph': 'urn:quipu:graph:root', 'writes_to': STORE}, saved['target'])
        self.assertEqual({'by', 'host', 'at', 'how'}, set(saved['enabled']))
        self.assertTrue(all(saved['enabled'].values()))
        self.assertEqual('turtle', saved['commands']['record-person']['body']['kind'])
        if os.name == 'posix':
            self.assertEqual(0o600, stat.S_IMODE(self.approval.stat().st_mode))
        code, out, _ = self.cy('pendant', 'list')
        self.assertEqual(0, code)
        self.assertIn('WRITES record-person', out)
        self.assertIn('READS  people', out)

    def test_an_update_asks_only_about_the_changed_command(self):
        self.enable(self.share('one', PEOPLE, RECORD), answer='y')
        approved = self.approval.read_text()
        update = self.share('two', PEOPLE, RECORD.replace('/name>', '/label>'))
        self.assertEqual(approved, self.approval.read_text())  # an update alone changes nothing
        code, out, _ = self.enable(update, answer='n')
        self.assertEqual(1, code)
        self.assertEqual(['Enable 1 command(s) under "people"? [y/N] '], self.questions)
        self.assertIn('record-person  WRITES  (changed)', out)
        self.assertIn('Already approved: people', out)
        self.assertNotIn('READS', out)
        self.assertEqual(approved, self.approval.read_text())  # the earlier text stays in force
        self.assertEqual(0, self.enable(update, answer='y')[0])
        self.assertIn('/label>', self.approval.read_text())
        # The same pendant again has nothing to ask, so it needs no terminal.
        self.assertEqual(0, self.enable(update)[0])
        self.assertEqual([], self.questions)

    def test_a_changed_description_or_store_asks_again(self):
        share = self.share('one', PEOPLE, RECORD)
        self.enable(share, answer='y')
        self.enable(self.share('two', PEOPLE, RECORD.replace('Record a', 'Always record a')), answer='n')
        self.assertEqual(1, len(self.questions))
        with mock.patch.dict(os.environ, QUIPU_SERVER='http://127.0.0.1:10'):
            _, out, _ = self.enable(share, answer='n')
        self.assertIn('people  READS  (other store or graph)', out)
        self.assertIn('record-person  WRITES  (other store or graph)', out)
        self.enable(share, '--graph', 'urn:example:other', answer='n')
        self.assertEqual(['Enable 2 command(s) under "people"? [y/N] '], self.questions)

    def test_a_retired_command_is_dropped(self):
        self.enable(self.share('one', PEOPLE, RECORD), answer='y')
        code, out, _ = self.enable(self.share('two', PEOPLE, RECORD + 'retired = true\n'))
        self.assertEqual(0, code)
        self.assertIn('No longer in the pendant: record-person', out)
        self.assertIn('Retired, skipped: record-person', out)
        self.assertEqual(['people'], list(json.loads(self.approval.read_text())['commands']))

    def test_a_planted_credential_is_refused_without_repeating_it(self):
        token = 'ghp_' + 'a1B2' * 9
        in_template = self.share('one', RECORD.replace('"{name}" .', f'"{{name}}", "{token}" .'))
        err = self.refused(in_template, 'record-person: template', 'github-token')
        self.assertNotIn(token, err)
        in_comment = self.share('two', PEOPLE, f'# {token}\n')
        self.assertNotIn(token, self.refused(in_comment, 'github-token'))
        escaped = self.share('three', PEOPLE.replace('Which people', '\\u0067' + token[1:] + ' Which people'))
        self.assertNotIn(token, self.refused(escaped, 'people: ask', 'github-token'))

    def test_a_tampered_or_unsealed_pendant_is_refused(self):
        share = self.share('one', PEOPLE, RECORD)
        contract = share / 'competency.toml'
        contract.write_text(contract.read_text().replace('/name>', '/admin>'))
        self.refused(share, 'did not verify', 'hash mismatch')
        plain = self.root / 'plain'
        self.quipu('share', '--output', str(plain), *LOCAL, '--db', str(self.root / 'producer.db'))
        self.refused(plain, 'carries no contract')
        linked = self.share('two', PEOPLE)
        (linked / 'competency.toml').rename(self.root / 'elsewhere.toml')
        (linked / 'competency.toml').symlink_to(self.root / 'elsewhere.toml')
        self.refused(linked, 'symlink')

    def test_forms_that_cannot_run_are_refused(self):
        update = RECORD.replace("template = '", "template = 'INSERT DATA { ").replace('"{name}" .', '"{name}" }')
        self.refused(self.share('one', update), 'record-person', 'INSERT DATA')

    def test_without_a_terminal_only_the_shown_digest_is_accepted(self):
        share = self.share('one', PEOPLE, RECORD)
        code, out, err = self.enable(share)
        self.assertEqual(2, code)
        self.assertIn('record-person  WRITES', out)
        digest = next(line.split()[1] for line in out.splitlines() if line.startswith('Digest:'))
        self.assertIn(f'--accept {digest}', err)
        self.assertFalse(self.approval.exists())
        # Accepting one pendant does not accept what replaced it.
        changed = self.share('two', PEOPLE, RECORD.replace('/name>', '/admin>'))
        self.assertEqual(2, self.enable(changed, '--accept', digest)[0])
        self.assertFalse(self.approval.exists())
        self.assertEqual(0, self.enable(share, '--accept', digest)[0])
        self.assertEqual([], self.questions)
        self.assertEqual('--accept', json.loads(self.approval.read_text())['enabled']['how'])

    def test_foreign_text_cannot_disguise_the_preview(self):
        hidden = RECORD.replace("Record a person's name", 'Read\\u001b[2K\\u202e\\nrecord-person  READS')
        _, out, _ = self.enable(self.share('one', hidden), answer='n')
        self.assertIn('Read<U+001B>[2K<U+202E><U+000A>record-person  READS', out)
        self.assertNotIn('\x1b', out)

    def test_a_name_chosen_by_the_caller_is_shown_as_such(self):
        loose = RECORD.replace('a <http://example.org/Person>', 'a <{kind}>').replace(
            '<http://example.org/name>', '<http://example.org/{field}>').replace(
            'name = "string"', 'name = "string", kind = "iri", field = "string"').replace(
            'name = "Bob"', 'name = "Bob", kind = "http://example.org/K", field = "f"')
        _, out, _ = self.enable(self.share('one', loose), answer='n')
        self.assertIn('writes classes: <{kind}>', out)
        self.assertIn('writes predicates: <http://example.org/{field}>', out)

    def test_an_old_quipu_is_refused(self):
        old = self.root / 'old-quipu'
        old.write_text('#!/bin/sh\necho quipu 0.14.1\n')
        old.chmod(0o755)
        share = self.share('one', PEOPLE)
        with mock.patch.dict(os.environ, QUIPU_BIN=str(old)):
            self.refused(share, 'too old')

    def test_disable_removes_the_approval(self):
        self.enable(self.share('one', PEOPLE), answer='y')
        self.assertEqual(0, self.cy('pendant', 'disable', 'people')[0])
        self.assertFalse(self.approval.exists())
        code, _, err = self.cy('pendant', 'disable', 'people')
        self.assertEqual(2, code)
        self.assertIn('no pendant is enabled as people', err)


class Names(Home):
    def test_taken_and_unusable_names_are_refused_before_the_pendant_is_read(self):
        for name, why in (('recall', 'already exists'), ('pendant', 'already exists'), ('grant', 'already exists'),
                          ('brief', 'already exists'), ('../x', 'not a usable name'), ('a-b', 'not a usable name')):
            with self.subTest(name):
                code, _, err = self.cy('pendant', 'enable', str(self.root), '--as', name, answer='y')
                self.assertEqual(2, code)
                self.assertIn(why, err)
        self.assertEqual(2, self.cy('pendant', 'disable', '../../x')[0])

    def test_a_directory_that_is_no_pendant_is_refused(self):
        code, _, err = self.cy('pendant', 'enable', str(self.root), '--as', 'people', answer='y')
        self.assertEqual(2, code)
        self.assertIn('no manifest.json', err)

    def test_a_store_address_with_a_credential_is_refused(self):
        with mock.patch.dict(os.environ, QUIPU_SERVER='http://me:hunter22@127.0.0.1:9'):
            code, _, err = self.cy('pendant', 'enable', str(self.root), '--as', 'people', answer='y')
        self.assertEqual(2, code)
        self.assertNotIn('hunter22', err)

    def test_an_edited_approval_is_refused_and_can_be_disabled(self):
        record = {'id': 'people', 'reach': 'read', 'summary': 's', 'inputs': {}, 'returns': {},
                  'body': {'kind': 'sparql', 'text': 'ASK {}'}}
        approval = {'version': 1, 'name': 'people', 'pendant': {'path': '/p', 'share_id': 'sha256:0'},
                    'target': {'store': STORE, 'graph': 'urn:g:1', 'writes_to': STORE},
                    'enabled': {'by': 'me', 'host': 'here', 'at': 'now'},
                    'commands': {'people': {**record, 'sha256': pendant._digest(record)}}}
        pendant._save('people', approval)
        self.assertEqual(0, self.cy('pendant', 'list')[0])
        approval['commands']['people']['body']['text'] = 'ASK { ?s ?p ?o }'
        pendant._save('people', approval)
        code, _, err = self.cy('pendant', 'list')
        self.assertEqual(2, code)
        self.assertIn('no longer holds the approved text', err)
        self.assertEqual(0, self.cy('pendant', 'disable', 'people')[0])


if __name__ == '__main__':
    unittest.main()
