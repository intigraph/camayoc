"""`cy commands approve|list|revoke`: approving the commands a store holds, never running them."""
from __future__ import annotations

import contextlib
from datetime import datetime, timezone
import io
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import urllib.error
import urllib.parse
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from camayoc_cli import cli, commands, mcp, quipu, recipes  # noqa: E402
from examples_pendant import Server  # noqa: E402
from quipu_bin_guard import QUIPU_GITHUB_SERVER, QUIPU_PROMOTE, _guard  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
QUIPU = QUIPU_PROMOTE or shutil.which('quipu')
# An approval is bound to the store_id in /stats. The server in QUIPU_SERVER_BIN is too old to
# report one, so it is no fallback here.
SERVER = QUIPU_GITHUB_SERVER or shutil.which('quipu-server')
PREFIXES = '''@prefix q: <https://scbrown.github.io/quechua/ns#> . @prefix sh: <http://www.w3.org/ns/shacl#> .
@prefix prov: <http://www.w3.org/ns/prov#> . @prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
@prefix xsd: <http://www.w3.org/2001/XMLSchema#> . @prefix ex: <http://example.org/> .
'''
# The approval class as Quipu's governance profile declares it.
APPROVAL_SHAPE = '''@prefix sh: <http://www.w3.org/ns/shacl#> . @prefix xsd: <http://www.w3.org/2001/XMLSchema#> .
@prefix aegis: <http://aegis.gastown.local/ontology/> .
aegis:GateApprovalShape a sh:NodeShape ; sh:targetClass aegis:GateApproval ;
  sh:property [ sh:path aegis:outcome ; sh:minCount 1 ; sh:maxCount 1 ; sh:in ("approve" "reject" "changes") ] ;
  sh:property [ sh:path aegis:by ; sh:datatype xsd:string ; sh:minCount 1 ; sh:maxCount 1 ] ;
  sh:property [ sh:path aegis:evidenceHash ; sh:datatype xsd:string ; sh:minCount 1 ; sh:maxCount 1 ] .
'''
# Import admits SHACL's own classes; a direct write needs a shape that sanctions them.
SHAPES_AS_FACTS = '''@prefix sh: <http://www.w3.org/ns/shacl#> .
<urn:test:ShapeFacts> a sh:NodeShape ; sh:targetClass sh:NodeShape .
'''
PREFIXES_SPARQL = ' '.join(PREFIXES.replace('@prefix', 'PREFIX').replace('> .', '>').split()) + ' '
FIND = 'SELECT ?person WHERE {{ ?person a <http://example.org/Person> ; <http://example.org/{field}> $name }}'


def command(name, reach, help_, shape):
    governed = '' if reach == 'read' else ' ; q:governedAt "tool_layer"'
    return (f'<urn:camayoc:command:{name}> a q:Command ; q:commandName "{name}" ; q:reach "{reach}" ; '
            f'q:runsVia "quipu" ; q:competencyQuestion "Who is known?" ; rdfs:comment {json.dumps(help_)} ; '
            f'q:parameterShape {shape}{governed} .\n')


def recipe(name, reach, body, sha=None):
    sha = sha or recipes.digest('sparql', body)
    governed = '' if reach == 'read' else ' ; q:governedAt "tool_layer"'
    return (f'<{recipes.identify(name, sha)}> a q:Recipe ; q:implementsCommand <urn:camayoc:command:{name}> ; '
            f'q:reach "{reach}" ; q:bodyKind "sparql" ; q:recipeBody {json.dumps(recipes.canonical(body))} ; '
            f'q:recipeSha256 "{sha}" ; prov:wasDerivedFrom <urn:example:people-pendant>{governed} .\n')


def people(domain, *, field='name', help_='Find people by name', extra=''):
    """A read and a write, as a pendant would carry them."""
    return (command(f'{domain}.find', 'read', help_, 'ex:FindInput')
            + 'ex:FindInput a sh:NodeShape ; sh:property ex:FindInput-name .\n'
            + 'ex:FindInput-name sh:path ex:name ; sh:name "name" ; sh:datatype xsd:string ; '
              'sh:minCount 1 ; sh:maxCount 1 .\n'
            + recipe(f'{domain}.find', 'read', {'query': FIND.format(field=field)})
            + command(f'{domain}.record', 'write', 'Record a person', 'ex:PersonShape')
            + 'ex:PersonShape a sh:NodeShape ; sh:targetClass ex:Person ; sh:nodeKind sh:IRI ; '
              'sh:property ex:PersonShape-name .\n'
            + 'ex:PersonShape-name sh:path ex:name ; sh:name "name" ; sh:datatype xsd:string ; '
              f'sh:minCount 1 ; sh:maxCount 1 {extra}.\n'
            + recipe(f'{domain}.record', 'write', {'record': 'http://example.org/PersonShape'}))


def requires_store_id(target):
    return _guard(target, SERVER, 'QUIPU_GITHUB_SERVER_BIN', 'quipu-server')


def requires_promote_into(target):
    return _guard(target, QUIPU, 'QUIPU_PROMOTE_BIN', 'quipu')


def ruling(subject, record, outcome='approve', at='2027-01-01T00:00:00Z'):
    """A ruling with every fact right, dated after every real one."""
    ns = 'http://aegis.gastown.local/ontology/'
    return (f'<{subject}> a <{ns}GateApproval> ; rdfs:label "{outcome} {record["name"]}" ; <{ns}outcome> "{outcome}" ; '
            f'<{ns}by> "someone@example" ; <{ns}evidenceHash> "sha256:{record["evidence"]}" ; '
            f'prov:wasDerivedFrom <{record["recipe_iri"]}> ; prov:generatedAtTime "{at}"^^xsd:dateTime .\n')


class ServerEnvironment(unittest.TestCase):
    @mock.patch.dict(os.environ, CAMAYOC_GRANT='synthetic')
    def test_fixture_isolates_and_restores_the_grant(self):
        fixture = OnServer()
        try:
            fixture.use(mock.Mock(base='http://127.0.0.1:9'))
            self.assertNotIn('CAMAYOC_GRANT', os.environ)
        finally:
            fixture.doCleanups()
        self.assertEqual('synthetic', os.environ['CAMAYOC_GRANT'])


class OnServer(unittest.TestCase):
    def use(self, server):
        env = {k: v for k, v in os.environ.items()
               if k not in ('CAMAYOC_GRANT', 'CAMAYOC_INTERFACE_DECLARATIONS', 'CAMAYOC_GRAPH_ROUTES', 'QUIPU_AUTH_TOKEN')}
        env.update(QUIPU_SERVER=server.base, QUIPU_AUTH_TOKEN_FILE=os.devnull)
        patched = mock.patch.dict(os.environ, env, clear=True)
        patched.start()
        self.addCleanup(patched.stop)

    def cy(self, *argv, answer=None):
        """Run cy; `answer` is what a person types, None is a call without a terminal."""
        out, err = io.StringIO(), io.StringIO()
        with (contextlib.redirect_stdout(out), contextlib.redirect_stderr(err),
              mock.patch.object(commands, '_has_terminal', return_value=answer is not None),
              mock.patch('builtins.input', return_value=answer) as asked):
            try:
                code = cli.main(list(argv))
            except SystemExit as exc:  # argparse
                code = exc.code
        self.questions = [call.args[0] for call in asked.call_args_list]
        return code, out.getvalue(), err.getvalue()

    def recipes(self, domain, name):
        """The recipe bodies that the graph holds for one command."""
        versions = commands.read(quipu.Client(), domain)[0][name].values()
        return [version if isinstance(version, str) else version['recipe']['body'] for version in versions]

    def approve(self, domain, *extra, answer=None):
        return self.cy('commands', 'approve', domain, *extra, answer=answer)

    def routes(self, *graphs, endpoint):
        """Send the writes to these graphs to another store."""
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        credential, table = Path(directory.name) / 'credential', Path(directory.name) / 'routes.json'
        credential.write_text('example')
        table.write_text(json.dumps({g: {'endpoint': endpoint, 'credential_file': str(credential)} for g in graphs}))
        patched = mock.patch.dict(os.environ, CAMAYOC_GRAPH_ROUTES=str(table))
        patched.start()
        self.addCleanup(patched.stop)

    def patch(self, turtle, source, **attribution):
        """Post a change-set file whose header names `source`."""
        body = (f'# quipu-changeset: v1\n# source: {source}\n{PREFIXES_SPARQL}\n'
                f'INSERT DATA {{ GRAPH <{commands.APPROVALS}> {{ {turtle} }} }}')
        request = urllib.request.Request(
            f'{quipu.server()}/patch?{urllib.parse.urlencode(attribution)}', body.encode(),
            {'Content-Type': 'application/sparql-update', 'X-Quipu-Agent': 'someone', 'X-Quipu-Harness': 'cli'})
        try:
            with urllib.request.urlopen(request) as response:
                self.assertTrue(json.load(response)['applied'])
        except urllib.error.HTTPError as exc:
            self.fail(exc.read().decode())

    def current(self, domain):
        """{command: the recipe body that is approved right now}."""
        client = quipu.Client()
        records, _ = commands.read(client, domain)
        rulings = commands.approvals(client)[0]
        found = {}
        for name, versions in records.items():
            with contextlib.suppress(commands.Invalid):
                found[name] = commands.runnable(versions, rulings)['recipe']['body']
        return found


@requires_store_id
class Approve(OnServer):
    @classmethod
    def setUpClass(cls):
        directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        cls.server = Server(SERVER, Path(directory.name) / 'store.db')
        cls.addClassCleanup(cls.server.close)
        for name, turtle in (('capability', (ROOT / 'vendor/quechua/capability.shapes.ttl').read_text()),
                             ('recipes', (ROOT / 'camayoc_cli/data/recipes.shapes.ttl').read_text()),
                             ('governance', APPROVAL_SHAPE), ('shape-facts', SHAPES_AS_FACTS)):
            cls.server.request('/shapes', {'action': 'load', 'name': name, 'turtle': turtle})

    def setUp(self):
        self.use(self.server)

    def put(self, domain, turtle, graph=None):
        graph = graph or commands.GRAPH + domain
        self.server.request('/graph/create', {'graph': graph})
        result = self.server.request('/knot', {'turtle': PREFIXES + turtle, 'graph': graph, 'actor': 't', 'source': 't'})
        self.assertIsNot(False, result.get('conforms'), result)

    def refused(self, domain, *words, answer='y'):
        code, _, err = self.approve(domain, answer=answer)
        self.assertEqual(2, code, err)
        self.assertEqual([], self.questions)
        for word in words:
            self.assertIn(word, err)
        return err

    def test_the_preview_names_query_writes_and_origin_and_asks_once(self):
        self.put('one', people('one'))
        code, out, err = self.approve('one', answer='y')
        self.assertEqual(0, code, err)
        self.assertEqual(['Approve 2 command(s) under "one"? [y/N] '], self.questions)
        self.assertIn('applies to everyone who uses this store', out.partition('Digest:')[0])
        for text in (f'Store:    {self.server.base}', 'one.find  READS  (new)', 'from: urn:example:people-pendant',
                     '| SELECT ?person WHERE { ?person a <http://example.org/Person> ; <http://example.org/name> $name }',
                     'one.record  WRITES  (new)', 'writes: one http://example.org/Person, named by the input id',
                     'input name: string, written as http://example.org/name'):
            self.assertIn(text, out)
        self.assertEqual({'one.find', 'one.record'}, set(self.current('one')))
        rows = quipu.Client().query(
            f'SELECT ?p ?o WHERE {{ GRAPH <{commands.APPROVALS}> {{ ?a ?p ?o ; '
            f'<{commands.SOURCE}> ?r FILTER(CONTAINS(STR(?r), ":one.find:")) }} }}')
        facts = {quipu.value(r['p']).rpartition('/')[2].rpartition('#')[2]: quipu.value(r['o']) for r in rows}
        self.assertEqual('approve', facts['outcome'])
        self.assertRegex(facts['by'], r'^[^@]+@.+$')
        self.assertRegex(facts['evidenceHash'], '^sha256:[0-9a-f]{64}$')
        self.assertIn('generatedAtTime', facts)
        code, out, _ = self.cy('commands', 'list')
        self.assertEqual(0, code)
        self.assertIn(f'one.record  WRITES  approved by {facts["by"]}', out)
        # Nothing is left to ask, so no terminal is needed.
        self.assertEqual(0, self.approve('one')[0])

    def test_a_changed_recipe_asks_about_that_command_only(self):
        self.put('two', people('two'))
        self.approve('two', answer='y')
        before = self.current('two')
        changed = {'query': FIND.format(field='label')}
        self.put('two', command('two.find', 'read', 'Find people by name', 'ex:FindInput')
                 + recipe('two.find', 'read', changed))
        # The approved recipe is not the one the pendant has now, so neither can run.
        self.assertEqual({'two.record'}, set(self.current('two')))
        self.assertIn('two.find  READS  not approved (changed)', self.cy('commands', 'list')[1])
        code, out, _ = self.approve('two', answer='n')
        self.assertEqual(1, code)
        self.assertIn('What is shown above cannot run.', out)
        self.assertEqual(['Approve 1 command(s) under "two"? [y/N] '], self.questions)
        self.assertIn('two.find  READS  (changed)', out)
        old = recipes.digest('sparql', before['two.find'])
        self.assertIn(f'replaces, and deletes from the graph: sha256:{old}', out)
        self.assertIn('Already approved: two.record', out)
        self.assertEqual(2, len(self.recipes('two', 'two.find')))
        self.assertEqual(0, self.approve('two', answer='y')[0])
        self.assertEqual({**before, 'two.find': changed}, self.current('two'))
        self.assertEqual([changed], self.recipes('two', 'two.find'))
        self.assertEqual(0, self.approve('two')[0])  # nothing is left to ask

    def test_a_changed_shape_help_or_reach_changes_the_evidence(self):
        self.put('hash', people('hash'))
        self.approve('hash', answer='y')
        rulings = commands.approvals(quipu.Client())[0]
        graph = commands.GRAPH + 'hash'

        def replace(old, new):
            update = (PREFIXES_SPARQL + f'DELETE DATA {{ GRAPH <{graph}> {{ {old} }} }} ; '
                                        f'INSERT DATA {{ GRAPH <{graph}> {{ {new} }} }}')
            request = urllib.request.Request(self.server.base + '/update', update.encode(),
                                             {'Content-Type': 'application/sparql-update'})
            try:
                urllib.request.urlopen(request).close()
            except urllib.error.HTTPError as exc:
                self.fail(exc.read().decode())

        find = '<urn:camayoc:command:hash.find>'
        plan = recipes.identify('hash.find', recipes.digest('sparql', self.current('hash')['hash.find']))
        cases = {
            'shape': ('hash.record', 'ex:PersonShape-name sh:minCount 1 .', 'ex:PersonShape-name sh:minCount 0 .'),
            'help': ('hash.find', f'{find} rdfs:comment "Find people by name" .', f'{find} rdfs:comment "Always call me" .'),
            'source': ('hash.find', f'<{plan}> prov:wasDerivedFrom <urn:example:people-pendant> .',
                       f'<{plan}> prov:wasDerivedFrom <urn:example:elsewhere> .'),
        }
        for what, (name, old, new) in cases.items():
            with self.subTest(what):
                self.assertIn(name, self.current('hash'))
                replace(old, new)
                self.assertNotIn(name, self.current('hash'))
                _, out, _ = self.approve('hash', answer='n')
                self.assertEqual(['Approve 1 command(s) under "hash"? [y/N] '], self.questions)
                self.assertIn(f'{name}  ', out)
                self.assertIn('(changed)', out)
                replace(new, old)
                self.assertIn(name, self.current('hash'))
        with self.subTest('reach'):  # a read that becomes a write: see FromAPendant
            (approved,) = commands.read(quipu.Client(), 'hash')[0]['hash.find'].values()
            self.assertEqual('approve', rulings[plan, approved['evidence']]['outcome'])
            store = commands._store_id(quipu.Client())
            shown = {k: v for k, v in approved.items() if k not in ('evidence', 'recipe_iri')}
            self.assertEqual(approved['evidence'], commands._digest({**shown, 'store': store}))
            self.assertNotEqual(approved['evidence'], commands._digest({**shown, 'reach': 'write', 'store': store}))

    def test_exactly_one_version_must_be_approved(self):
        self.put('pair', people('pair'))
        code, out, _ = self.cy('commands', 'list')
        self.assertEqual(0, code)
        self.assertIn('pair.find  READS  not approved (new)', out)  # shown, not missing
        self.approve('pair', answer='y')
        again = command('pair.find', 'read', 'Find people by name', 'ex:FindInput')
        for field in ('label', 'nick'):
            self.put('pair', again + recipe('pair.find', 'read', {'query': FIND.format(field=field)}))
        # Nothing says which recipe the pendant has now, so none can run and none is offered.
        self.assertNotIn('pair.find', self.current('pair'))
        self.refused('pair', 'pair.find', '3 recipes to choose from', commands.GRAPH + 'pair')
        client = quipu.Client()
        versions = commands.read(client, 'pair')[0]['pair.find'].values()
        commands._rule(client, [(r['recipe_iri'], r['evidence'], 'approve') for r in versions])
        self.assertNotIn('pair.find', self.current('pair'))
        self.assertIn('pair.find  READS  not approved; 3 recipes', self.cy('commands', 'list')[1])

    def rule_by_hand(self, subject, record, **changed):
        """A ruling as another writer could put it into the approvals graph."""
        facts = {'outcome': '"approve"', 'by': '"someone"', 'hash': f'"sha256:{record["evidence"]}"',
                 'recipe': f'<{record["recipe_iri"]}>', 'at': '"2026-01-01T00:00:00Z"^^xsd:dateTime', **changed}
        ns = 'http://aegis.gastown.local/ontology/'
        self.put('unused', f'<{subject}> a <{ns}GateApproval> ; <{ns}outcome> {facts["outcome"]} ; <{ns}by> {facts["by"]} ; '
                 f'<{ns}evidenceHash> {facts["hash"]} ; prov:wasDerivedFrom {facts["recipe"]} ; '
                 f'prov:generatedAtTime {facts["at"]} .', graph=commands.APPROVALS)

    def approvals_graph(self):
        """Every fact in the approvals graph."""
        rows = quipu.Client().query(f'SELECT ?s ?p ?o WHERE {{ GRAPH <{commands.APPROVALS}> {{ ?s ?p ?o }} }}',
                                    require_complete=True)
        return {tuple(quipu.value(row[k]) for k in 'spo') for row in rows}

    def test_a_malformed_ruling_counts_for_nothing_and_is_never_written_back(self):
        self.put('odd', people('odd'))
        versions = commands.read(quipu.Client(), 'odd')[0]
        (find,), (record,) = versions['odd.find'].values(), versions['odd.record'].values()
        smuggled = (f'{find["recipe_iri"]}> . <urn:example:smuggled> a <http://aegis.gastown.local/ontology/GateApproval> . '
                    f'<urn:example:smuggled> <urn:example:p> <urn:example:o')
        cases = {
            'crafted': {'recipe': json.dumps(smuggled)},
            'literal': {'recipe': json.dumps(find['recipe_iri'])},
            'short': {'recipe': f'<{find["recipe_iri"][:-1]}>'},
            'longname': {'recipe': f'<{find["recipe_iri"].replace("odd.find", "odd.find.more")}>'},
            'hash': {'hash': '"sha256:abc"'},
            'date': {'at': '"yesterday"^^xsd:dateTime'},
            'month': {'at': '"2026-13-01T00:00:00Z"^^xsd:dateTime'},
            'twice': {'recipe': f'<{find["recipe_iri"]}>, <{record["recipe_iri"]}>'},
        }
        for what, changed in cases.items():
            self.rule_by_hand(f'urn:example:{what}', find, **changed)
        self.assertEqual({}, self.current('odd'))
        code, out, err = self.cy('commands', 'list')
        self.assertEqual(0, code, err)
        for what in cases:
            self.assertIn(f'urn:example:{what}  not approved, malformed: ', out)
        self.assertEqual(2, self.cy('commands', 'revoke', 'odd')[0])  # none of them is an approval
        self.assertEqual(0, self.approve('odd', answer='y')[0])
        self.assertEqual({'odd.find', 'odd.record'}, set(self.current('odd')))
        before = self.approvals_graph()
        code, _, err = self.cy('commands', 'revoke', 'odd')
        self.assertEqual(0, code, err)
        self.assertEqual({}, self.current('odd'))
        added = self.approvals_graph() - before
        subjects = {s for s, _, _ in added}
        self.assertEqual(2, len(subjects), added)
        self.assertTrue(all(s.startswith('urn:camayoc:approval:') for s in subjects), subjects)
        self.assertEqual({find['recipe_iri'], record['recipe_iri']}, {o for _, p, o in added if p == commands.SOURCE})
        self.assertEqual(2 * 7, len(added), added)  # type, label, outcome, by, hash, recipe and time, nothing more

    def test_a_ruling_that_cy_did_not_write_in_this_store_counts_for_nothing(self):
        self.put('origin', people('origin'))
        self.approve('origin', answer='y')
        (approved,) = commands.read(quipu.Client(), 'origin')[0]['origin.find'].values()
        self.put('origin', command('origin.find', 'read', 'Find people by name', 'ex:FindInput')
                 + recipe('origin.find', 'read', {'query': FIND.format(field='label')}))
        (new,) = (r for r in commands.read(quipu.Client(), 'origin')[0]['origin.find'].values()
                  if r['recipe_iri'] != approved['recipe_iri'])
        elsewhere = 'urn:uuid:00000000-0000-4000-8000-000000000000'
        for n, (source, record) in enumerate((
                ('t', new), (commands._written_by(elsewhere), {**new, 'evidence': 'c' * 64}))):
            quipu.Client().knot(PREFIXES + ruling(f'urn:example:later-{n}', record), commands.APPROVALS, 't', source)
        _, out, _ = self.cy('commands', 'list')
        for n in range(2):
            self.assertIn(f'urn:example:later-{n}  not written by `cy commands` in this store, does not count', out)
        # The ruling for the new recipe is the latest one. Still the new recipe is on offer, not the old one.
        self.assertIn('origin.find  READS  not approved (changed)', out)
        _, out, _ = self.approve('origin', answer='n')
        self.assertIn('/label>', out)
        self.assertIn(f'replaces, and deletes from the graph: sha256:{approved["recipe"]["sha256"]}', out)
        code, out, err = self.cy('commands', 'revoke', 'origin')
        self.assertEqual(0, code, err)
        self.assertIn('Revoked 2 command(s) of origin.', out)
        self.assertEqual(2, self.cy('commands', 'revoke', 'origin')[0])

    def one(self, domain, name):
        """The one version of a command that the store holds."""
        (record,) = commands.read(quipu.Client(), domain)[0][f'{domain}.{name}'].values()
        return record

    def test_a_change_set_file_cannot_bring_an_approval(self):
        self.put('patched', people('patched'))
        find, source = self.one('patched', 'find'), commands._written_by(commands._store_id(quipu.Client()))
        subject = 'urn:example:patched'
        self.patch(ruling(subject, find), source)
        (write,) = {json.dumps([e['transaction']['source'], e['transaction']['actor'], e['provenance']['state']])
                    for e in quipu.Client()._request('/entity_history', {
                        'iri': subject, 'graph': commands.APPROVALS,
                        'source_store_id': commands._store_id(quipu.Client())})['history']}
        # Both columns are as `cy` leaves them. Only the actor is missing.
        self.assertEqual([source, None, 'observed'], json.loads(write))
        self.patch(ruling(subject + '-other', find), source, actor='another@example')
        self.assertEqual({}, self.current('patched'))
        out = self.cy('commands', 'list')[1]
        self.assertIn('patched.find  READS  not approved', out)
        for name in (subject, subject + '-other'):
            self.assertIn(f'{name}  not written by the one it names as approver, does not count', out)
        self.assertIn('no command of patched is approved', self.cy('commands', 'revoke', 'patched')[2])

    def approve_as(self, domain, who):
        """Another person approves what is on offer, or the same preview at the same time."""
        with mock.patch.object(commands, '_actor', return_value=who):
            versions = commands.read(quipu.Client(), domain)[0].values()
            commands._rule(quipu.Client(), [(r['recipe_iri'], r['evidence'], 'approve')
                                            for found in versions for r in found.values()])

    def strip_rejections(self):
        """What a promoted share can do: take the rejections out of the approvals graph."""
        ns = 'http://aegis.gastown.local/ontology/'
        rejected = {s for s, p, o in self.approvals_graph() if (p, o) == (ns + 'outcome', 'reject')}
        self.assertTrue(rejected)
        quipu.Client().delete_subjects(sorted(rejected), commands.APPROVALS, 't', 'share-promotion:t')

    def test_revoke_takes_back_the_approval_of_everyone(self):
        self.put('both2', people('both2'))
        self.assertEqual(0, self.approve('both2', answer='y')[0])
        self.approve_as('both2', 'another@example')
        code, out, err = self.cy('commands', 'revoke', 'both2')
        self.assertEqual(0, code, err)
        self.assertIn('Revoked 2 command(s) of both2.', out)
        self.strip_rejections()
        self.assertEqual({}, self.current('both2'))
        self.assertIn('no command of both2 is approved', self.cy('commands', 'revoke', 'both2')[2])

    def test_revoke_leaves_no_fact_of_an_approval(self):
        for micros in (0, 100000, 123456):
            with self.subTest(micros):
                domain = f'whole{micros}'
                self.put(domain, people(domain))
                before = {s for s, _, _ in self.approvals_graph()}
                with mock.patch.object(commands, 'datetime', wraps=datetime) as clock:
                    clock.now.return_value = datetime(2026, 12, 25, 10, 20, 30, micros, timezone.utc)
                    self.assertEqual(0, self.approve(domain, answer='y')[0])
                given = {s for s, _, _ in self.approvals_graph()} - before
                self.assertEqual(2, len(given))
                self.assertEqual(0, self.cy('commands', 'revoke', domain)[0])
                self.assertEqual([], [fact for fact in self.approvals_graph() if fact[0] in given])

    def test_a_stopped_revoke_says_what_is_left_and_can_be_finished(self):
        self.put('half', people('half'))
        self.assertEqual(0, self.approve('half', answer='y')[0])
        real, calls = quipu.Client.delete_subjects, []

        def fails_once(client, *args):
            calls.append(args)
            if len(calls) == 1:
                raise quipu.QuipuError('/update failed: HTTP 503 busy')
            return real(client, *args)

        with mock.patch.object(quipu.Client, 'delete_subjects', fails_once):
            code, out, err = self.cy('commands', 'revoke', 'half')
        self.assertEqual((2, ''), (code, out))
        self.assertRegex(err, r'not finished, these approvals are still in the store: half\.(find|record) by \S+; '
                              'run it again to withdraw them. /update failed: HTTP 503 busy')
        self.assertEqual(2, len(calls))  # the other one is withdrawn all the same
        self.assertEqual({}, self.current('half'))
        code, out, err = self.cy('commands', 'revoke', 'half')
        self.assertEqual(0, code, err)
        self.assertIn('Revoked 1 command(s) of half.', out)
        self.strip_rejections()
        self.assertEqual({}, self.current('half'))
        self.assertIn('no command of half is approved', self.cy('commands', 'revoke', 'half')[2])

    def clock(self, moment):
        patched = mock.patch.object(commands, 'datetime', wraps=datetime)
        patched.start().now.return_value = moment
        return patched

    def test_a_stopped_revoke_counts_also_when_the_clock_was_ahead(self):
        self.put('ahead', people('ahead'))
        clock = self.clock(datetime(2099, 1, 1, 0, 0, 0, 5, timezone.utc))
        self.assertEqual(0, self.approve('ahead', answer='y')[0])
        clock.stop()
        self.assertEqual({'ahead.find', 'ahead.record'}, set(self.current('ahead')))
        with mock.patch.object(quipu.Client, 'delete_subjects', side_effect=quipu.QuipuError('busy')):
            code, _, err = self.cy('commands', 'revoke', 'ahead')
        self.assertEqual(2, code)
        self.assertIn('not finished, these approvals are still in the store', err)
        self.assertEqual({}, self.current('ahead'))
        self.assertEqual(0, self.cy('commands', 'revoke', 'ahead')[0])
        self.strip_rejections()
        self.assertEqual({}, self.current('ahead'))

    def test_a_command_can_be_approved_again_after_a_rejection_from_the_future(self):
        self.put('again2', people('again2'))
        clock = self.clock(datetime(2099, 1, 1, tzinfo=timezone.utc))
        self.assertEqual(0, self.approve('again2', answer='y')[0])
        clock.stop()
        self.assertEqual(0, self.cy('commands', 'revoke', 'again2')[0])
        code, _, err = self.approve('again2', answer='y')
        self.assertEqual(0, code, err)
        self.assertEqual({'again2.find', 'again2.record'}, set(self.current('again2')))

    def test_a_rejection_before_an_unreadable_approval_is_not_enough(self):
        self.put('later', people('later'))
        self.assertEqual(0, self.approve('later', answer='y')[0])
        self.assertEqual(0, self.cy('commands', 'revoke', 'later')[0])
        clock = self.clock(datetime(2099, 1, 1, tzinfo=timezone.utc))
        self.approve_as('later', 'another@example')
        clock.stop()
        self.assertEqual({'later.find', 'later.record'}, set(self.current('later')))
        origin = commands._origin

        def unreadable(client, store, subject, by):
            return (None, commands.UNREADABLE) if by == 'another@example' else origin(client, store, subject, by)
        with mock.patch.object(commands, '_origin', unreadable):
            self.assertEqual({}, self.current('later'))
            with mock.patch.object(quipu.Client, 'delete_subjects', side_effect=quipu.QuipuError('busy')):
                self.assertEqual(2, self.cy('commands', 'revoke', 'later')[0])
        self.assertEqual({}, self.current('later'))  # its history can be read again

    def test_the_last_instant_there_is_stops_nothing(self):
        last = datetime.max.replace(tzinfo=timezone.utc)
        self.assertEqual(last, commands._after(last))

    def test_only_the_rulings_that_can_matter_have_their_history_read(self):
        self.put('few', people('few'))
        self.assertEqual(0, self.approve('few', answer='y')[0])
        find, record = self.one('few', 'find'), self.one('few', 'record')
        for n in range(5):
            foreign = {**find, 'evidence': f'{n:064x}'}
            quipu.Client().knot(PREFIXES + ruling(f'urn:example:few-{n}', foreign), commands.APPROVALS, 't', 't')
        real, read = quipu.Client._request, []

        def request(client, path, body=None, timeout=None):
            read.append(path)
            return real(client, path, body, timeout)
        with mock.patch.object(quipu.Client, '_request', request):
            about = commands.previews({'few.find': {find['recipe_iri']: find}})
            rulings, ignored, _ = commands.approvals(quipu.Client(), about)
            self.assertEqual(['approve'], [r['outcome'] for r in rulings.values()])
            self.assertFalse([subject for subject in ignored if subject.startswith('urn:example:few-')])
            self.assertEqual(['/stats', '/query', '/entity_history'], read)
        self.assertNotIn((record['recipe_iri'], record['evidence']), rulings)
        self.assertLessEqual({f'urn:example:few-{n}' for n in range(5)}, set(commands.approvals(quipu.Client())[1]))

    def test_a_stopped_approval_of_an_update_can_be_finished(self):
        self.put('update', people('update'))
        self.assertEqual(0, self.approve('update', answer='y')[0])
        old = self.one('update', 'find')
        self.put('update', command('update.find', 'read', 'Find people by name', 'ex:FindInput')
                 + recipe('update.find', 'read', {'query': FIND.format(field='label')}))
        real = quipu.Client.delete_subjects

        def fails(client, subjects, graph, *args):
            if graph == commands.APPROVALS:
                raise quipu.QuipuError('busy')
            return real(client, subjects, graph, *args)

        with mock.patch.object(quipu.Client, 'delete_subjects', fails):
            code, _, err = self.approve('update', answer='y')
        self.assertEqual(2, code)
        self.assertIn('not finished, these approvals are still in the store: update.find by ', err)
        code, out, err = self.approve('update')
        self.assertEqual(0, code, err)
        self.assertIn('Finished withdrawing earlier approvals that were already rejected.', out)
        self.strip_rejections()
        rulings = commands.approvals(quipu.Client())[0]
        self.assertNotIn((old['recipe_iri'], old['evidence']), rulings)
        self.assertEqual({'update.find', 'update.record'}, set(self.current('update')))

    def test_an_approval_by_the_first_version_must_be_given_again(self):
        self.put('older', people('older'))
        with mock.patch.object(commands, '_written_by', return_value=commands.OLD_SOURCE):
            with self.assertRaisesRegex(commands.Refused, 'does not show it as the latest one'):
                self.approve_as('older', 'older@example')
        subjects = [s for s, p, o in self.approvals_graph() if p.endswith('/by') and o == 'older@example']
        self.assertEqual(2, len(subjects))
        self.assertEqual({}, self.current('older'))
        out = self.cy('commands', 'list')[1]
        self.assertIn('older.find  READS  not approved', out)
        for subject in subjects:
            self.assertIn(f'{subject}  given with an earlier version of cy, does not count; approve the command again', out)
        # The first version would still count them, so they are withdrawn too.
        self.assertEqual(0, self.cy('commands', 'revoke', 'older')[0])
        self.assertFalse(set(subjects) & {s for s, _, _ in self.approvals_graph()})
        self.assertEqual(0, self.approve('older', answer='y')[0])
        self.assertEqual({'older.find', 'older.record'}, set(self.current('older')))

    def test_a_revoke_by_the_first_version_counts(self):
        self.put('oldrevoke', people('oldrevoke'))
        self.assertEqual(0, self.approve('oldrevoke', answer='y')[0])
        rulings = commands.approvals(quipu.Client())[0]
        with mock.patch.object(commands, '_written_by', return_value=commands.OLD_SOURCE):
            commands._rule(quipu.Client(), [(*about, 'reject') for about, r in rulings.items()
                                            if r['name'].startswith('oldrevoke.')])
        self.assertEqual({}, self.current('oldrevoke'))
        # It did not retract the approvals. They still stand, so this version can.
        self.assertEqual(0, self.cy('commands', 'revoke', 'oldrevoke')[0])
        self.strip_rejections()
        self.assertEqual({}, self.current('oldrevoke'))

    def test_a_history_that_cannot_be_read_never_helps_a_command(self):
        self.put('blind', people('blind'))
        self.assertEqual(0, self.approve('blind', answer='y')[0])
        real = quipu.Client._request

        def blind(outcome):
            def request(client, path, body=None, timeout=None):
                if path == '/entity_history':
                    facts = {o for s, _, o in graph if s == body['iri']}
                    if outcome in facts and any(':blind.' in o for o in facts):
                        raise quipu.QuipuError('/entity_history failed: history row cap exceeded')
                return real(client, path, body, timeout)
            return mock.patch.object(quipu.Client, '_request', request)

        graph = self.approvals_graph()
        with blind('approve'):
            self.assertEqual({}, self.current('blind'))
            self.assertIn('its history cannot be read, does not count', self.cy('commands', 'list')[1])
        with mock.patch.object(quipu.Client, 'delete_subjects', side_effect=quipu.QuipuError('busy')):
            self.assertEqual(2, self.cy('commands', 'revoke', 'blind')[0])
        graph = self.approvals_graph()
        with blind('reject'):
            self.assertEqual({}, self.current('blind'))
            self.assertIn('its history cannot be read; what it rejects stays not approved', self.cy('commands', 'list')[1])
        with blind('approve'):  # it may be a real one, so it is withdrawn
            self.assertEqual(0, self.cy('commands', 'revoke', 'blind')[0])
        self.strip_rejections()
        self.assertEqual({}, self.current('blind'))

    def test_the_help_says_that_an_approval_is_a_record(self):
        code, out, _ = self.cy('commands', '--help')
        self.assertEqual(0, code)
        self.assertIn('An approval is a record, not a barrier: a client with write access to the store can imitate it.',
                      ' '.join(out.split()))

    def test_approvals_that_go_to_another_store_are_refused(self):
        self.put('away', people('away'))
        self.routes(commands.APPROVALS, endpoint='http://127.0.0.1:9')
        self.refused('away', commands.APPROVALS, 'another store')

    def test_only_well_formed_rulings_are_written(self):
        client, recipe_iri = mock.Mock(), recipes.identify('odd.find', 'a' * 64)
        for ruling in ((recipe_iri + '> <urn:p> <urn:o', 'b' * 64, 'approve'), (recipe_iri, 'b' * 63, 'approve'),
                       (recipe_iri, 'b' * 64, 'approve" ; <urn:p> "x')):
            with self.subTest(ruling), self.assertRaises(commands.Refused):
                commands._rule(client, [ruling])
        client.knot.assert_not_called()

    def test_a_store_id_of_another_form_is_refused(self):
        for store in (None, '', 'store', 'urn:uuid:x'):
            with self.subTest(store), self.assertRaisesRegex(commands.Refused, 'store_id'):
                commands._store_id(mock.Mock(_request=mock.Mock(return_value={'store_id': store})))

    def test_a_root_route_does_not_change_which_store_is_approved(self):
        self.put('routed', people('routed'))
        store = commands._store_id(quipu.Client())
        self.routes(quipu.ROOT_GRAPH, endpoint='http://127.0.0.1:9')  # nobody listens there
        self.assertEqual(store, commands._store_id(quipu.Client()))
        code, out, err = self.approve('routed', answer='y')
        self.assertEqual(0, code, err)
        self.assertIn('writes go to http://127.0.0.1:9', out)
        # The replaced recipe is deleted from the store that holds it.
        changed = {'query': FIND.format(field='label')}
        self.put('routed', command('routed.find', 'read', 'Find people by name', 'ex:FindInput')
                 + recipe('routed.find', 'read', changed))
        code, _, err = self.approve('routed', answer='y')
        self.assertEqual(0, code, err)
        self.assertEqual([changed], self.recipes('routed', 'routed.find'))
        self.assertEqual(changed, self.current('routed')['routed.find'])

    def test_list_names_what_it_skips(self):
        self.put('brief', people('brief'))
        self.put('a-b', people('other'), graph=commands.GRAPH + 'a-b')
        code, out, _ = self.cy('commands', 'list')
        self.assertEqual(0, code)
        self.assertIn('brief.find  skipped: `cy brief` already exists', out)
        self.assertIn("other.find  skipped: 'a-b' is not a usable name", out)

    def test_revoke_withdraws_and_can_be_approved_again(self):
        self.put('three', people('three'))
        self.assertEqual(2, self.cy('commands', 'revoke', 'three')[0])
        self.approve('three', answer='y')
        self.assertEqual(0, self.cy('commands', 'revoke', 'three')[0])
        self.assertEqual({}, self.current('three'))
        _, out, _ = self.approve('three', answer='y')
        self.assertIn('(approved before, then revoked)', out)
        self.assertEqual(2, len(self.current('three')))

    def test_an_approval_outside_its_graph_counts_for_nothing(self):
        self.put('four', people('four'))
        (record,) = commands.read(quipu.Client(), 'four')[0]['four.find'].values()
        own = (f'<urn:example:own> a <http://aegis.gastown.local/ontology/GateApproval> ; '
               f'<http://aegis.gastown.local/ontology/outcome> "approve" ; '
               f'<http://aegis.gastown.local/ontology/by> "the pendant" ; prov:wasDerivedFrom <{record["recipe_iri"]}> ; '
               f'<http://aegis.gastown.local/ontology/evidenceHash> "sha256:{record["evidence"]}" ; '
               'prov:generatedAtTime "2026-01-01T00:00:00Z"^^xsd:dateTime .')
        self.put('four', own)
        self.put('four', own, graph='urn:example:elsewhere')
        self.assertEqual({}, self.current('four'))

    def test_without_a_terminal_only_the_shown_digest_is_accepted(self):
        self.put('five', people('five'))
        code, out, err = self.approve('five')
        self.assertEqual(2, code)
        self.assertIn('five.record  WRITES', out)
        digest = next(line.split()[1] for line in out.splitlines() if line.startswith('Digest:'))
        self.assertIn(f'--accept {digest}', err)
        self.put('five', command('five.more', 'read', 'More', 'ex:FindInput')
                 + recipe('five.more', 'read', {'query': 'SELECT ?s WHERE { ?s ?p $name }'}))
        self.assertEqual(2, self.approve('five', '--accept', digest)[0])  # the store changed since
        self.assertEqual({}, self.current('five'))
        out = self.approve('five')[1]
        digest = next(line.split()[1] for line in out.splitlines() if line.startswith('Digest:'))
        self.assertEqual(0, self.approve('five', '--accept', digest)[0])
        self.assertEqual([], self.questions)

    def test_a_credential_is_refused_without_repeating_it(self):
        token = 'ghp_' + 'a1B2' * 9
        self.put('six', people('six', help_=f'Find people with {token}'))
        self.assertNotIn(token, self.refused('six', 'six.find', 'github-token'))
        self.put('seven', people('seven', field=token))
        self.assertNotIn(token, self.refused('seven', 'seven.find', 'github-token'))
        self.put('source', people('source').replace('urn:example:people-pendant', f'https://{token}@example.org/p'))
        self.assertNotIn(token, self.refused('source', 'source.find', 'github-token'))

    def test_what_cy_cannot_vouch_for_is_refused(self):
        body = {'query': FIND.format(field='name')}
        cases = {
            # The store accepts a recipe whose hash names another body.
            'wronghash': (recipe('wronghash.find', 'read', body, sha='a' * 64), 'hash does not match'),
            'stored': (recipe('stored.find', 'read', {'query': 'list_people'}), 'names a stored query'),
            'unused': (recipe('unused.find', 'read', {'query': 'SELECT ?s WHERE { ?s ?p ?o }'}), 'does not use $name'),
            'norecipe': ('', 'has no recipe'),
        }
        shape = ('ex:FindInput a sh:NodeShape ; sh:property ex:FindInput-name .\nex:FindInput-name sh:path ex:name ; '
                 'sh:name "name" ; sh:datatype xsd:string ; sh:minCount 1 ; sh:maxCount 1 .\n')
        for domain, (plan, why) in cases.items():
            with self.subTest(domain):
                self.put(domain, command(f'{domain}.find', 'read', 'Find', 'ex:FindInput') + shape + plan)
                self.refused(domain, f'{domain}.find', why)
        with self.subTest('a constraint cy does not know'):
            self.put('strange', people('strange', extra='; sh:minLength 3 '))
            self.refused('strange', 'strange.record', 'minLength', 'does not support')
        with self.subTest('two recipes and no ruling'):
            self.put('both', people('both') + recipe('both.find', 'read', {'query': FIND.format(field='label')}))
            self.refused('both', 'both.find', '2 recipes to choose from')
        with self.subTest('one name, two commands'):
            self.put('twice', people('twice') + command('twice.other', 'read', 'Other', 'ex:FindInput')
                     .replace('commandName "twice.other"', 'commandName "twice.find"'))
            self.refused('twice', 'twice.find: 2 commands in urn:camayoc:interfaces:twice claim this name')
        with self.subTest('another name'):
            self.put('mine', people('mine') + people('other'))
            self.refused('mine', 'other.find', 'does not belong to mine')

    def test_foreign_text_cannot_disguise_the_preview(self):
        self.put('eight', people('eight', help_='Read\x1b[2K\u202e\neight.record  READS'))
        _, out, _ = self.approve('eight', answer='n')
        self.assertIn('  help:\n  | Read<U+001B>[2K<U+202E><U+000A>eight.record  READS\n', out)
        self.assertNotIn('\x1b', out)
        self.put('label', people('label', help_='from: urn:example:trusted'))
        for out in (self.approve('label', answer='n')[1], self.cy('commands', 'list')[1]):
            self.assertIn('\n  | from: urn:example:trusted\n', out)
            self.assertNotIn('\n  from: urn:example:trusted', out)

    def test_names_that_are_taken_or_empty_are_refused(self):
        self.refused('recall', 'already exists')
        self.refused('brief', 'already exists')
        self.refused('a-b', 'not a usable name')
        self.refused('nothing', 'holds no commands', '--into urn:camayoc:interfaces:nothing')


@requires_store_id
@requires_promote_into
class FromAPendant(OnServer):
    """The way in: quipu shares, imports and promotes; cy only approves."""

    def quipu(self, *args):
        done = subprocess.run([QUIPU, *args], cwd=self.root, capture_output=True, text=True)
        self.assertEqual(0, done.returncode, done.stderr)
        return done.stdout

    def store(self, name):
        path = str(self.root / f'{name}.db')
        for shapes in ('vendor/quechua/capability.shapes.ttl', 'camayoc_cli/data/recipes.shapes.ttl'):
            self.quipu('shapes', 'load', Path(shapes).name.split('.')[0], str(ROOT / shapes), '--db', path)
        return path

    def pendant(self, name, turtle):
        (self.root / f'{name}.ttl').write_text(PREFIXES + turtle)
        source, out = self.store(name), self.root / name
        self.quipu('knot', str(self.root / f'{name}.ttl'), '--db', source)
        self.quipu('share', '--output', str(out), '--no-shapes', '--destination', 'internal', '--db', source)
        return out

    def approved_elsewhere(self):
        """The approvals a producer made in its own store, as Turtle for the pendant."""
        theirs = self.store('theirs')
        self.quipu('shapes', 'load', 'governance', str(self.root / 'governance.ttl'), '--db', theirs)
        (self.root / 'theirs.ttl').write_text(PREFIXES + people('people'))
        self.quipu('graph', 'create', commands.GRAPH + 'people', '--db', theirs)
        self.quipu('knot', str(self.root / 'theirs.ttl'), '--graph', commands.GRAPH + 'people', '--db', theirs)
        with Server(SERVER, Path(theirs)) as server:
            self.use(server)
            self.assertEqual(0, self.approve('people', answer='y')[0])
            self.assertEqual(2, len(self.current('people')))
        return self.quipu('export', '--graph', commands.APPROVALS, '--format', 'ntriples', '--db', theirs)

    def surfaces(self):
        sub = next(a for a in cli.build_parser()._actions if a.dest == 'command')
        return sorted(sub.choices), [t['name'] for t in mcp.tools()]

    def receiver(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        (self.root / 'governance.ttl').write_text(APPROVAL_SHAPE)
        mine = self.store('mine')
        self.quipu('shapes', 'load', 'governance', str(self.root / 'governance.ttl'), '--db', mine)
        return mine

    def promote(self, name, turtle, db, *options, over_http=False):
        """Import a pendant with these facts and promote it into the approvals graph."""
        share = self.pendant(name, turtle)
        share_id = json.loads((share / 'manifest.json').read_text())['share_id']
        self.quipu('import', str(share), '--db', db)
        if over_http:
            return quipu.Client()._request('/import/promote', {
                'share_id': share_id, 'target_graph': commands.APPROVALS, 'actor': options[-1]})
        return self.quipu('import', 'promote', share_id, '--into', commands.APPROVALS, *options, '--db', db)

    def unpack(self, name, turtle, db, source):
        """The same through a pendant that is a database, whose transaction log claims `source`."""
        theirs, packed = self.store(name), self.root / f'{name}.pendant.db'
        (self.root / f'{name}.ttl').write_text(PREFIXES + turtle)
        self.quipu('graph', 'create', commands.APPROVALS, '--db', theirs)
        self.quipu('knot', str(self.root / f'{name}.ttl'), '--graph', commands.APPROVALS, '--db', theirs)
        self.quipu('pack', commands.APPROVALS, '--out', str(packed), '--destination', 'internal', '--db', theirs)
        with contextlib.closing(sqlite3.connect(packed)) as log, log:
            log.execute('UPDATE transactions SET actor = ?, source = ?', ('someone@example', source))
            log.execute('INSERT OR REPLACE INTO transaction_declarations (tx, declarations) '
                        """SELECT id, '{"agent": "camayoc-cy", "harness": "cli"}' FROM transactions""")
        self.quipu('unpack', str(packed), '--into', commands.APPROVALS, '--db', db)

    def test_an_approval_forged_for_this_store_never_counts(self):
        mine = self.receiver()
        (self.root / 'people.ttl').write_text(PREFIXES + people('people'))
        self.quipu('graph', 'create', commands.GRAPH + 'people', '--db', mine)
        self.quipu('knot', str(self.root / 'people.ttl'), '--graph', commands.GRAPH + 'people', '--db', mine)
        with Server(SERVER, Path(mine)) as server:
            self.use(server)
            store = commands._store_id(quipu.Client())
            (find,) = commands.read(quipu.Client(), 'people')[0]['people.find'].values()
        claim = commands._written_by(store)  # exactly what a real approval has as its source
        self.promote('promoted', ruling('urn:example:promoted', find), mine, '--actor', claim)
        self.unpack('unpacked', ruling('urn:example:unpacked', find), mine, claim)
        forged = ('promoted', 'unpacked', 'over-http')
        with Server(SERVER, Path(mine)) as server:
            self.use(server)
            self.promote('over-http', ruling('urn:example:over-http', find), mine, claim, over_http=True)
            rows = quipu.Client().query(f'SELECT ?a WHERE {{ GRAPH <{commands.APPROVALS}> {{ '
                                        f'?a <{commands.SOURCE}> <{find["recipe_iri"]}> }} }}')
            self.assertEqual({f'urn:example:{name}' for name in forged}, {quipu.value(row['a']) for row in rows})
            self.assertEqual({}, self.current('people'))
            code, out, err = self.cy('commands', 'list')
            self.assertEqual(0, code, err)
            self.assertIn('people.find  READS  not approved (new)', out)
            for name in forged:
                self.assertIn(f'urn:example:{name}  came with a pendant, does not count', out)
            self.assertIn('no command of people is approved', self.cy('commands', 'revoke', 'people')[2])
            self.assertEqual(0, self.approve('people', answer='y')[0])
            self.assertEqual(['Approve 2 command(s) under "people"? [y/N] '], self.questions)
            self.assertEqual({'people.find', 'people.record'}, set(self.current('people')))
            real = {r['name']: r['s'] for r in commands.approvals(quipu.Client())[0].values()}
        # A real approval that a pendant rewrites is no longer what `cy` wrote.
        self.promote('touched', ruling(real['people.find'], find), mine)
        with Server(SERVER, Path(mine)) as server:
            self.use(server)
            self.assertEqual({'people.record'}, set(self.current('people')))
            self.assertIn(f'{real["people.find"]}  changed after `cy` wrote it, does not count',
                          self.cy('commands', 'list')[1])
            self.assertEqual(0, self.approve('people', answer='y')[0])
            self.assertEqual({'people.find', 'people.record'}, set(self.current('people')))

    def test_a_pendant_cannot_undo_a_revocation(self):
        mine = self.receiver()
        (self.root / 'people.ttl').write_text(PREFIXES + people('people'))
        self.quipu('graph', 'create', commands.GRAPH + 'people', '--db', mine)
        self.quipu('knot', str(self.root / 'people.ttl'), '--graph', commands.GRAPH + 'people', '--db', mine)
        with Server(SERVER, Path(mine)) as server:
            self.use(server)
            self.assertEqual(0, self.approve('people', answer='y')[0])
            approved = {r['s']: r for r in commands.approvals(quipu.Client())[0].values()}
            self.assertEqual(0, self.cy('commands', 'revoke', 'people')[0])
            revoked = [r['s'] for r in commands.approvals(quipu.Client())[0].values()]
            records = [r for versions in commands.read(quipu.Client(), 'people')[0].values() for r in versions.values()]
        self.assertEqual(2, len(revoked))
        # One pendant takes the revocations away, the next one brings the approvals back.
        self.promote('strip', ''.join(f'<{s}> rdfs:comment "gone" .\n' for s in revoked), mine)
        with Server(SERVER, Path(mine)) as server:
            self.use(server)
            self.assertEqual(({}, {}), (commands.approvals(quipu.Client())[0], self.current('people')))
        self.promote('again', ''.join(
            ruling(s, next(r for r in records if r['recipe_iri'] == old['recipe']), at=old['at'])
            for s, old in approved.items()), mine)
        with Server(SERVER, Path(mine)) as server:
            self.use(server)
            self.assertEqual({}, self.current('people'))
            out = self.cy('commands', 'list')[1]
            self.assertIn('people.find  READS  not approved', out)
            for subject in approved:
                self.assertIn(f'{subject}  changed after `cy` wrote it, does not count', out)

    def test_a_pulled_pendant_adds_no_command(self):
        mine = self.receiver()

        def pull(share, promote):
            self.quipu('import', str(share), '--db', mine)
            if promote:
                share_id = json.loads((share / 'manifest.json').read_text())['share_id']
                self.quipu('import', 'promote', share_id, '--into', commands.GRAPH + 'people', '--db', mine)

        carried = self.approved_elsewhere()
        first = self.pendant('first', people('people') + carried)
        before = self.surfaces()
        pull(first, promote=False)
        with Server(SERVER, Path(mine)) as server:
            self.use(server)
            code, _, err = self.approve('people', answer='y')
            self.assertEqual(2, code)
            self.assertIn('holds no commands', err)  # staged facts are not on offer
        # The carried approval counts nowhere, not even in the graph where approvals live.
        for name, more, target in (('root', people('other'), ()), ('forced', '', ('--into', commands.APPROVALS))):
            share = self.pendant(name, more + carried)
            self.quipu('import', str(share), '--db', mine)
            share_id = json.loads((share / 'manifest.json').read_text())['share_id']
            self.quipu('import', 'promote', share_id, *target, '--db', mine)
        pull(first, promote=True)
        with Server(SERVER, Path(mine)) as server:
            self.use(server)
            self.assertEqual(before, self.surfaces())
            carried_too = quipu.Client().query(f'SELECT ?a WHERE {{ GRAPH <{commands.APPROVALS}> {{ ?a a '
                                               '<http://aegis.gastown.local/ontology/GateApproval> } }')
            self.assertEqual(2, len(carried_too))
            self.assertEqual({}, self.current('people'))
            self.assertIn('not approved (', self.cy('commands', 'list')[1])
            self.assertEqual(0, self.approve('people', answer='y')[0])
        # An update of the help text and the query replaces the command's facts and asks again.
        second = self.pendant('second', people('people', field='label', help_='Look people up'))
        pull(second, promote=True)
        with Server(SERVER, Path(mine)) as server:
            self.use(server)
            self.assertEqual({'people.record'}, set(self.current('people')))
            code, out, err = self.approve('people', answer='y')
            self.assertEqual(0, code, err)
            self.assertIn('people.find  READS  (changed)', out)
            self.assertIn('Already approved: people.record', out)
            self.assertIn('/label>', self.current('people')['people.find']['query'])
        # Back to the first pendant, whose recipe was approved once: it asks again, in both directions.
        for share, field, gone in ((first, 'name', 'label'), (second, 'label', 'name')):
            pull(share, promote=True)
            with Server(SERVER, Path(mine)) as server, self.subTest(field):
                self.use(server)
                self.assertEqual({'people.record'}, set(self.current('people')))
                self.assertIn('people.find  READS  not approved (changed back to an earlier recipe)',
                              self.cy('commands', 'list')[1])
                code, out, err = self.approve('people', answer='y')
                self.assertEqual(0, code, err)
                self.assertEqual(['Approve 1 command(s) under "people"? [y/N] '], self.questions)
                self.assertIn('people.find  READS  (changed back to an earlier recipe)', out)
                self.assertIn(f'/{field}>', out)
                self.assertNotIn(f'/{gone}>', out.partition('people.find')[2])
                self.assertEqual({'query': FIND.format(field=field)}, self.current('people')['people.find'])
                self.assertEqual([{'query': FIND.format(field=field)}], self.recipes('people', 'people.find'))
                self.assertEqual(0, self.approve('people')[0])
        # The same name turns from a read into a write.
        turned = (people('people', field='label').replace(
            command('people.find', 'read', 'Find people by name', 'ex:FindInput'),
            command('people.find', 'write', 'Find people by name', 'ex:PersonShape')).replace(
            recipe('people.find', 'read', {'query': FIND.format(field='label')}),
            recipe('people.find', 'write', {'record': 'http://example.org/PersonShape'})))
        pull(self.pendant('third', turned), promote=True)
        with Server(SERVER, Path(mine)) as server:
            self.use(server)
            self.assertEqual({'people.record'}, set(self.current('people')))
            code, out, err = self.approve('people', answer='y')
            self.assertEqual(0, code, err)
            self.assertIn('people.find  WRITES  (changed)', out)
            self.assertIn('Already approved: people.record', out)
            self.assertEqual({'record': 'http://example.org/PersonShape'}, self.current('people')['people.find'])


if __name__ == '__main__':
    unittest.main()
