"""`cy commands approve|list|revoke`: approving the commands a store holds, never running them."""
from __future__ import annotations

import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import urllib.error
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
FIND = 'SELECT ?person WHERE {{ ?person a ex:Person ; <http://example.org/{field}> $name }}'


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


class OnServer(unittest.TestCase):
    def use(self, server):
        env = {k: v for k, v in os.environ.items()
               if k not in ('CAMAYOC_INTERFACE_DECLARATIONS', 'CAMAYOC_GRAPH_ROUTES', 'QUIPU_AUTH_TOKEN')}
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

    def approve(self, domain, *extra, answer=None):
        return self.cy('commands', 'approve', domain, *extra, answer=answer)

    def current(self, domain):
        """{command: the recipe body that is approved right now}."""
        client = quipu.Client()
        records, _ = commands.read(client, domain)
        rulings = commands.approvals(client)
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
                     '| SELECT ?person WHERE { ?person a ex:Person ; <http://example.org/name> $name }',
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
        self.assertEqual(before, self.current('two'))  # an update alone changes nothing
        self.assertIn('a changed version is waiting', self.cy('commands', 'list')[1])
        code, out, _ = self.approve('two', answer='n')
        self.assertEqual(1, code)
        self.assertEqual(['Approve 1 command(s) under "two"? [y/N] '], self.questions)
        self.assertIn('two.find  READS  (changed)', out)
        self.assertIn('Already approved: two.record', out)
        self.assertEqual(before, self.current('two'))
        self.assertEqual(0, self.approve('two', answer='y')[0])
        self.assertEqual(changed, self.current('two')['two.find'])
        self.assertEqual(0, self.approve('two')[0])  # the replaced recipe is not offered again

    def test_a_changed_shape_help_or_reach_changes_the_evidence(self):
        self.put('hash', people('hash'))
        self.approve('hash', answer='y')
        rulings = commands.approvals(quipu.Client())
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
        cases = {
            'shape': ('hash.record', 'ex:PersonShape-name sh:minCount 1 .', 'ex:PersonShape-name sh:minCount 0 .'),
            'help': ('hash.find', f'{find} rdfs:comment "Find people by name" .', f'{find} rdfs:comment "Always call me" .'),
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
            (approved,) = commands.read(quipu.Client(), 'hash')[0]['hash.find']
            self.assertEqual('approve', rulings[approved['evidence']]['outcome'])
            store = commands._store_id(quipu.Client())
            shown = {k: v for k, v in approved.items() if k not in ('evidence', 'recipe_iri', 'sources')}
            self.assertEqual(approved['evidence'], commands._digest({**shown, 'store': store}))
            self.assertNotEqual(approved['evidence'], commands._digest({**shown, 'reach': 'write', 'store': store}))

    def test_exactly_one_version_must_be_approved(self):
        self.put('pair', people('pair'))
        code, out, _ = self.cy('commands', 'list')
        self.assertEqual(0, code)
        self.assertIn('pair.find  READS  not approved (new)', out)  # shown, not missing
        self.approve('pair', answer='y')
        approved = self.current('pair')
        again = command('pair.find', 'read', 'Find people by name', 'ex:FindInput')
        for field in ('label', 'nick'):
            self.put('pair', again + recipe('pair.find', 'read', {'query': FIND.format(field=field)}))
        # Two new versions cannot be told apart, and the approved one still is the only one.
        self.assertEqual(approved, self.current('pair'))
        self.refused('pair', 'pair.find', '2 new recipes')
        client = quipu.Client()
        versions = commands.read(client, 'pair')[0]['pair.find']
        commands._rule(client, [(r['recipe_iri'], r['evidence'], 'approve') for r in versions])
        self.assertNotIn('pair.find', self.current('pair'))
        self.assertIn('pair.find  READS  3 versions are approved', self.cy('commands', 'list')[1])
        self.refused('pair', '3 versions are approved')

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
        (record,) = commands.read(quipu.Client(), 'four')[0]['four.find']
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
            self.refused('both', 'both.find', '2 new recipes')
        with self.subTest('another name'):
            self.put('mine', people('mine') + people('other'))
            self.refused('mine', 'other.find', 'does not belong to mine')

    def test_foreign_text_cannot_disguise_the_preview(self):
        self.put('eight', people('eight', help_='Read\x1b[2K\u202e\neight.record  READS'))
        _, out, _ = self.approve('eight', answer='n')
        self.assertIn('Read<U+001B>[2K<U+202E><U+000A>eight.record  READS', out)
        self.assertNotIn('\x1b', out)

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

    def test_a_pulled_pendant_adds_no_command(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        (self.root / 'governance.ttl').write_text(APPROVAL_SHAPE)
        mine = self.store('mine')
        self.quipu('shapes', 'load', 'governance', str(self.root / 'governance.ttl'), '--db', mine)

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
        pull(self.pendant('second', people('people', field='label', help_='Look people up')), promote=True)
        with Server(SERVER, Path(mine)) as server:
            self.use(server)
            self.assertEqual({'people.record'}, set(self.current('people')))
            code, out, err = self.approve('people', answer='y')
            self.assertEqual(0, code, err)
            self.assertIn('people.find  READS  (changed)', out)
            self.assertIn('Already approved: people.record', out)
            self.assertIn('/label>', self.current('people')['people.find']['query'])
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
