"""Running approved pendant commands: `cy <group> <command>` and the MCP tool are one function."""
from __future__ import annotations

import contextlib
import io
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_commands as base  # noqa: E402
from camayoc_cli import commands, interfaces, mcp, memory, pendant_commands, quipu  # noqa: E402
from test_commands import PREFIXES, ROOT, SERVER, Server, command, people, recipe, ruling  # noqa: E402

XSD = 'http://www.w3.org/2001/XMLSchema#'
# A store accepts a record only for a class that one of its shapes knows.
DATA_SHAPES = '''ex:Known a sh:NodeShape ; sh:targetClass ex:Person, ex:Thing, ex:Strict .
ex:StrictShape a sh:NodeShape ; sh:targetClass ex:Strict ; sh:property [ sh:path ex:never ; sh:minCount 1 ] .
'''
TYPES = {'string': 'text "quoted" \\ and\nmore', 'integer': '-7', 'decimal': '0.12345678901234567890',
         'boolean': 'true', 'date': '2026-01-31', 'dateTime': '2026-01-31T12:00:00.5+02:00', 'iri': 'http://example.org/ü'}


def shape(name, inputs, class_=None):
    """A parameterShape: {input: (type, required, more SHACL)}."""
    out = f'ex:{name} a sh:NodeShape' + (f' ; sh:targetClass {class_} ; sh:nodeKind sh:IRI' if class_ else '')
    out += ''.join(f' ; sh:property ex:{name}-{key}' for key in inputs) + ' .\n'
    for key, (type_, required, more) in inputs.items():
        kind = 'sh:nodeKind sh:IRI' if type_ == 'iri' else f'sh:datatype xsd:{type_}'
        out += (f'ex:{name}-{key} sh:path ex:{key} ; sh:name "{key}" ; {kind} ; '
                f'sh:minCount {int(required)} ; sh:maxCount 1 {more}.\n')
    return out


def read(name, query, inputs, help_='Look it up'):
    own = name.replace('.', '-')
    return command(name, 'read', help_, f'ex:{own}') + shape(own, inputs) + recipe(name, 'read', {'query': query})


def write(name, inputs, class_='ex:Person', help_='Record it'):
    own = name.replace('.', '-')
    return (command(name, 'write', help_, f'ex:{own}') + shape(own, inputs, class_)
            + recipe(name, 'write', {'record': f'http://example.org/{own}'}))


class Tokens(unittest.TestCase):
    """Where `$name` is an input and where it is only text."""

    def fill(self, query, **terms):
        return pendant_commands.fill(query, terms, dict.fromkeys(('name', *terms)))

    def test_only_variables_are_replaced(self):
        kept = ('"$name"', "'it\\'s $name'", '"""a "$name" b"""', "'''$name'''", '<http://example.org/$name>',
                '# $name\n', '$names', '?x', 'ex:a\\$name')
        for text in kept:
            with self.subTest(text):
                self.assertEqual(f'{text}  "N" ', self.fill(f'{text} $name', name='"N"'))
        self.assertEqual('FILTER(?a < "N"  && ?b> "N" )', self.fill('FILTER(?a <$name && ?b>$name)', name='"N"'))

    def test_a_value_is_never_read_as_a_template(self):
        self.assertEqual('SELECT  "$other"   "x" ', self.fill('SELECT $name $other', name='"$other"', other='"x"'))

    def test_an_input_that_is_only_text_or_has_two_spellings_is_refused(self):
        for query, why in (('SELECT ?x WHERE { ?x ?p "$name" }', 'does not use \\$name as a variable'),
                           ('SELECT ?name WHERE { ?x ?p $name }', 'uses \\?name')):
            with self.subTest(query), self.assertRaisesRegex(commands.Invalid, why):
                self.fill(query, name='"N"')

    def test_an_optional_input_stays_a_variable(self):
        self.assertEqual('{ ?x ?p $name }', self.fill('{ ?x ?p $name }'))


class Values(unittest.TestCase):
    def test_what_does_not_have_the_type_is_refused(self):
        bad = {'integer': ('1.5', 'x', '', '1 2', True, 1.5, '٣'), 'decimal': ('1e5', '.', 1.5, True),
               'boolean': ('yes', 1, 'True'), 'date': ('2026-02-30', '2026-1-1', '2026-01-01Z', 20260101),
               'dateTime': ('2026-01-31', '2026-01-31T25:00:00Z', '2026-01-31T12:00:00+15:00', 'now'),
               'iri': ('bob', 'ex:a b', 'http://a> <b', 'http://a"b', '_:b', '', 'http://a\nb',
                       *(f'http://a/{chr(c)}b' for c in (0x80, 0x85, 0x9b, 0x9f, 0x061c, 0x200e, 0x200f, *range(0x202a, 0x202f),
                                                         *range(0x2066, 0x206a)))),
               'string': (5, None, True, 'a\x00b', 'a\x1b[2K', '\ud800', {'a': 1}, ['a', 'b'])}
        for type_, values in bad.items():
            for value in values:
                with self.subTest(type_, value=value), self.assertRaises(commands.Refused):
                    pendant_commands._term('x', type_, value)

    def test_json_and_text_give_the_same_term(self):
        for type_, native, text in (('integer', 7, '7'), ('boolean', True, 'true'), ('decimal', 7, '7')):
            self.assertEqual(pendant_commands._term('x', type_, text), pendant_commands._term('x', type_, native))

    def test_one_number_has_one_spelling(self):
        for type_, spellings in (('integer', {'007': '7', '+7': '7', '+007': '7', '-07': '-7', '000': '0', '70': '70',
                                              '-0': '0', '+0': '0', '-00': '0'}),
                                 ('decimal', {'007': '7', '+7.50': '7.5', '-00.5': '-0.5', '.5': '0.5', '0.05': '0.05', '7.': '7',
                                              '7.0': '7', '-0': '0', '-.0': '0', '100': '100', '100.10': '100.1'})):
            for text, value in spellings.items():
                with self.subTest(type_, text=text):
                    self.assertEqual(f'"{value}"^^<{XSD}{type_}>', pendant_commands._term('x', type_, text))

    def test_one_value_has_a_longest_length(self):
        most = pendant_commands.MOST_TEXT
        self.assertEqual(most + 2, len(pendant_commands._term('x', 'string', 'a' * most)))
        for type_, value in (('string', 'a' * (most + 1)), ('iri', 'http://a/' + 'b' * most), ('integer', '1' * (most + 1))):
            with self.subTest(type_), self.assertRaisesRegex(commands.Refused, f'input x is longer than {most} characters'):
                pendant_commands._term('x', type_, value)


class Runs(base.OnServer):
    def setUp(self):
        self.use(self.server)

    @classmethod
    def serve(cls, config=None):
        directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        if config:
            (Path(directory.name) / '.bobbin').mkdir()
            (Path(directory.name) / '.bobbin/config.toml').write_text(config)
        cls.server = Server(SERVER, Path(directory.name) / 'store.db')
        cls.addClassCleanup(cls.server.close)
        for name, turtle in (('capability', (ROOT / 'vendor/quechua/capability.shapes.ttl').read_text()),
                             ('recipes', (ROOT / 'camayoc_cli/data/recipes.shapes.ttl').read_text()),
                             ('governance', base.APPROVAL_SHAPE), ('shape-facts', base.SHAPES_AS_FACTS),
                             ('data', PREFIXES + DATA_SHAPES)):
            cls.server.request('/shapes', {'action': 'load', 'name': name, 'turtle': turtle})

    def put(self, group, turtle, approve=True):
        self.data(turtle, self.graph(group))
        if approve:
            code, _, err = self.approve(group, answer='y')
            self.assertEqual(0, code, err)

    def graph(self, group):
        self.server.request('/graph/create', {'graph': commands.GRAPH + group})
        return commands.GRAPH + group

    def data(self, turtle, graph=None):
        result = self.server.request('/knot', {'turtle': PREFIXES + turtle, 'actor': 't', 'source': 't',
                                               **({'graph': graph} if graph else {})})
        self.assertIsNot(False, result.get('conforms'), result)

    def held(self, node):
        rows = quipu.Client().query(f'SELECT ?p ?o WHERE {{ <{node}> ?p ?o }}', require_complete=True)
        return {(quipu.value(r['p']).rpartition('/')[2].rpartition('#')[2], quipu.value(r['o'])) for r in rows}

    def tool(self, name, arguments):
        """(did it succeed, its text) over MCP."""
        reply = mcp.handle({'id': 1, 'method': 'tools/call', 'params': {'name': name, 'arguments': arguments}})['result']
        return not reply['isError'], reply['content'][0]['text']

    def tools(self):
        """({tool name: tool} beyond cy's own, what stderr says)."""
        own = {t['name'] for t in json.loads(mcp.TOOLS.read_text())['tools'] + interfaces.catalog()[1]}
        with contextlib.redirect_stderr(io.StringIO()) as err:
            listed = mcp.handle({'id': 1, 'method': 'tools/list'})['result']['tools']
        return {t['name']: t for t in listed if t['name'] not in own}, err.getvalue()

    def both(self, name, arguments):
        """Run one command on both surfaces and return (exit code, text), which must be the same."""
        group, _, verb = name.partition('.')
        argv = [f'--{key}={value}' for key, value in arguments.items()]
        code, out, err = self.cy(group, verb, *argv)
        text = (out + err).removesuffix('\n')
        ok, told = self.tool(name.replace('.', '_').replace('-', '_'), arguments)
        self.assertEqual((code == 0, text), (ok, told))
        return code, text


@base.requires_store_id
class OnBothSurfaces(Runs):
    @classmethod
    def setUpClass(cls):
        cls.serve()

    def test_answers_and_refusals_are_the_same(self):
        self.put('one', people('one'))
        bob = 'http://example.org/one-bob'
        self.assertEqual((0, 'no rows match'), self.both('one.find', {'name': 'One Bob'}))
        self.assertEqual((0, f'Recorded <{bob}> as <http://example.org/Person>.'),
                         self.both('one.record', {'id': bob, 'name': 'One Bob'}))
        self.assertEqual({('type', 'http://example.org/Person'), ('name', 'One Bob')}, self.held(bob))
        self.assertEqual((0, json.dumps({'person': bob})), self.both('one.find', {'name': 'One Bob'}))
        refusals = {
            'missing': ('one.find', {}, 'one.find needs the input name'),
            'missing both': ('one.record', {}, 'one.record needs the input id, name'),
            'no IRI': ('one.record', {'id': 'bob', 'name': 'Bob'}, 'input id must be a full IRI'),
            'control': ('one.find', {'name': 'a\x1b[2K'}, 'input name holds a control character'),
            'limit': ('one.find', {'name': 'a', 'limit': '0'}, 'limit must be a whole number'),
            'conflict': ('one.record', {'id': bob, 'name': 'Robert'}, 'already has another value for http://example.org/name'),
            'secret': ('one.record', {'id': bob + '2', 'name': 'ghp_' + 'a1B2' * 9}, 'looks like it holds a secret'),
        }
        for what, (name, arguments, why) in refusals.items():
            with self.subTest(what):
                code, text = self.both(name, arguments)
                self.assertEqual(2, code)
                self.assertTrue(text.startswith('REFUSED: '), text)
                self.assertIn(why, text)
        self.assertEqual({('type', 'http://example.org/Person'), ('name', 'One Bob')}, self.held(bob))
        self.assertEqual(set(), self.held(bob + '2'))
        # Only MCP can send these; the command line refuses an unknown option by itself.
        self.assertEqual((False, 'REFUSED: one.find has no input nick'), self.tool('one_find', {'name': 'a', 'nick': 'b'}))
        self.assertEqual(2, self.cy('one', 'find', '--nick', 'b')[0])
        code, _, err = self.cy('one', 'find', '--name', 'a', '--name', 'b')
        self.assertEqual((2, 'REFUSED: input name takes one value\n'), (code, err))

    def test_a_value_cannot_leave_its_place(self):
        self.put('two', people('two'))
        self.data('ex:two-eve a ex:Person ; ex:name "Two Eve" .')
        crafted = ('x" . <http://example.org/two-eve> <http://example.org/name> "y',
                   'x" } #', '" || true || "', "'''", '$name', '\\', '\\" . ?a ?b ?c . #', '\\u0022 . ?a ?b ?c')
        for n, value in enumerate(crafted):
            with self.subTest(value):
                self.assertEqual((0, 'no rows match'), self.both('two.find', {'name': value}))
                node = f'http://example.org/two-{n}'
                self.assertEqual(0, self.both('two.record', {'id': node, 'name': value})[0])
                self.assertEqual({('type', 'http://example.org/Person'), ('name', value)}, self.held(node))
                self.assertEqual((0, json.dumps({'person': node})), self.both('two.find', {'name': value}))
        for node in ('http://example.org/a> <http://example.org/p> <http://example.org/b', '_:b'):
            self.assertEqual(2, self.both('two.record', {'id': node, 'name': 'x'})[0])
        self.assertEqual({('type', 'http://example.org/Person'), ('name', 'Two Eve')}, self.held('http://example.org/two-eve'))

    def test_every_type_goes_in_and_out(self):
        inputs = {type_: (type_, False, '') for type_ in TYPES}
        reads = ''.join(read(f'types.by-{type_.lower()}', f'SELECT ?thing WHERE {{ ?thing <http://example.org/{type_}> ${type_} }}',
                             {type_: (type_, True, '')}) for type_ in TYPES)
        self.put('types', write('types.record', inputs, 'ex:Thing') + reads)
        thing = 'http://example.org/thing'
        self.assertEqual(0, self.both('types.record', {'id': thing, **TYPES})[0])
        self.assertEqual(len(TYPES) + 1, len(self.held(thing)))
        for type_, value in TYPES.items():
            with self.subTest(type_):
                self.assertEqual((0, json.dumps({'thing': thing})), self.both(f'types.by-{type_.lower()}', {type_: value}))
                properties = self.tools()[0][f'types_by_{type_.lower()}']['inputSchema']
                self.assertEqual([type_], properties['required'])
                self.assertEqual({type_, 'limit'}, set(properties['properties']))
        self.assertEqual((True, json.dumps({'thing': thing})), self.tool('types_by_integer', {'integer': -7}))
        self.assertEqual((True, json.dumps({'thing': thing})), self.tool('types_by_boolean', {'boolean': True}))

    def test_an_input_may_have_any_other_name(self):
        self.put('names', read('names.find', 'SELECT ?x WHERE { ?x $verb $group }',
                               {'verb': ('iri', True, ''), 'group': ('string', True, '')}))
        self.assertEqual((0, 'no rows match'), self.both('names.find', {'verb': 'http://example.org/p', 'group': 'g'}))
        for name in ('id', 'limit', 'help'):
            self.data(read(f'taken{name}.find', f'SELECT ?x WHERE {{ ?x ?p ${name} }}', {name: ('string', True, '')}),
                      self.graph(f'taken{name}'))
            code, _, err = self.approve(f'taken{name}', answer='y')
            self.assertEqual(2, code)
            self.assertIn(f"'{name}' is not a usable input name", err)

    def test_a_query_that_can_never_run_is_not_offered(self):
        self.data(read('never.find', 'SELECT ?x WHERE { ?x ?p "$name" }', {'name': ('string', True, '')}), self.graph('never'))
        code, _, err = self.approve('never', answer='y')
        self.assertEqual(2, code)
        self.assertIn('its query does not use $name as a variable', err)

    def test_an_optional_input_an_ask_and_a_construct(self):
        self.data('ex:opt-a a ex:Thing ; ex:tag "a" . ex:opt-b a ex:Thing ; ex:tag "b" .')
        tag = {'tag': ('string', False, '')}
        where = '{ ?thing <http://example.org/tag> $tag }'
        self.put('opt', read('opt.list', f'SELECT ?thing WHERE {where} ORDER BY ?thing', tag)
                 + read('opt.any', f'ASK {where}', tag) + read('opt.graph', f'CONSTRUCT {where} WHERE {where}', tag))
        self.assertEqual((0, '{"thing": "http://example.org/opt-b"}'), self.both('opt.list', {'tag': 'b'}))
        self.assertEqual((0, '{"thing": "http://example.org/opt-a"}\n{"thing": "http://example.org/opt-b"}'), self.both('opt.list', {}))
        self.assertEqual((0, 'true'), self.both('opt.any', {'tag': 'a'}))
        self.assertEqual((0, 'false'), self.both('opt.any', {'tag': 'c'}))
        self.assertEqual((2, 'REFUSED: opt.graph is neither a SELECT nor an ASK query'), self.both('opt.graph', {'tag': 'a'}))

    def test_a_pattern_is_checked_by_the_store_before_a_read_and_a_write(self):
        code = {'code': ('string', True, '; sh:pattern "^[A-Z]{3}$" ')}
        self.put('pat', write('pat.record', code) + read('pat.find', 'SELECT ?p WHERE { ?p <http://example.org/code> $code }', code))
        node = 'http://example.org/pat'
        for name, arguments, nothing in (('pat.record', {'id': node, 'code': 'abc'}, 'nothing was written'),
                                         ('pat.find', {'code': 'abc'}, 'nothing was read')):
            code_, text = self.both(name, arguments)
            self.assertEqual(2, code_)
            self.assertIn(f'the inputs do not fit {name}, so {nothing}', text)
            self.assertIn('http://example.org/code', text)
        self.assertEqual(set(), self.held(node))
        self.assertEqual(0, self.both('pat.record', {'id': node, 'code': 'ABC'})[0])
        self.assertEqual((0, json.dumps({'p': node})), self.both('pat.find', {'code': 'ABC'}))
        self.assertIn('Must match ^[A-Z]{3}$', self.tools()[0]['pat_find']['inputSchema']['properties']['code']['description'])

    def test_no_write_without_a_check(self):
        self.put('check', people('check'))
        node, request = 'http://example.org/check', quipu.Client._request
        answers = {'cannot': quipu.QuipuError('/validate failed: HTTP 404'), 'unclear': {}, 'no': {'conforms': False}}
        for what, answer in answers.items():
            sent = []

            def answered(client, path, body=None, timeout=None):
                sent.append(path)
                if path != '/validate':
                    return request(client, path, body, timeout)
                if isinstance(answer, Exception):
                    raise answer
                return answer
            with self.subTest(what), mock.patch.object(quipu.Client, '_request', answered):
                code, text = self.both('check.record', {'id': node, 'name': 'C'})
                self.assertEqual(2, code)
                self.assertIn('nothing was written', text)
                self.assertNotIn('/knot', sent)
        self.assertEqual(set(), self.held(node))

    def test_the_shapes_of_the_store_still_apply(self):
        self.put('strict', write('strict.record', {'name': ('string', True, '')}, 'ex:Strict'))
        code, text = self.both('strict.record', {'id': 'http://example.org/strict', 'name': 'S'})
        self.assertEqual(2, code)
        self.assertIn('the store refused the record, so nothing was written', text)
        self.assertEqual(set(), self.held('http://example.org/strict'))

    def test_the_transaction_names_the_recipe(self):
        self.put('prov', people('prov'))
        sent, knot = [], quipu.Client.knot
        with mock.patch.object(quipu.Client, 'knot', lambda client, *args: sent.append(args) or knot(client, *args)):
            self.assertEqual(0, self.cy('prov', 'record', '--id', 'http://example.org/prov', '--name', 'P')[0])
        (_, graph, actor, source), = sent
        self.assertIsNone(graph)  # the graph that a query reads by default
        self.assertRegex(actor, '^[^@]+@.+$')
        self.assertRegex(source, '^urn:camayoc:recipe:prov.record:[0-9a-f]{64}$')

    def test_an_answer_that_did_not_arrive_is_unknown(self):
        self.put('gone', people('gone'))
        request = quipu.Client._request
        for answer in ({'rows': [], 'truncated': True}, {}, {'rows': None}, {'rows': [], 'count': 3},
                       quipu.TimedOut('no answer in time')):
            def answered(client, path, body=None, timeout=None):
                if path != '/query' or 'example.org/name' not in body['query'] or 'recipeBody' in body['query']:
                    return request(client, path, body, timeout)
                if isinstance(answer, Exception):
                    raise answer
                return answer
            with self.subTest(answer), mock.patch.object(quipu.Client, '_request', answered):
                code, text = self.both('gone.find', {'name': 'x'})
                self.assertEqual(3, code)
                self.assertTrue(text.startswith('UNKNOWN: gone.find has no reliable result: '), text)

    def test_a_malformed_answer_takes_nothing_else_down(self):
        self.put('broken', people('broken'))
        own = {t['name'] for t in json.loads(mcp.TOOLS.read_text())['tools']}
        with mock.patch.object(quipu.Client, 'query', return_value=[{'unexpected': 1}]):
            with contextlib.redirect_stderr(io.StringIO()) as err:
                listed = mcp.handle({'id': 1, 'method': 'tools/list'})['result']['tools']
            self.assertLessEqual(own, {t['name'] for t in listed})
            self.assertIn('is UNKNOWN: unexpected KeyError', err.getvalue())
            self.assertIn('unexpected KeyError', self.tool('broken_find', {'name': 'x'})[1])
            self.assertIn('unexpected KeyError', self.cy('broken', 'find', '--name', 'x')[2])

    def test_a_write_whose_answer_is_lost_is_unknown(self):
        self.put('lost', people('lost'))
        with mock.patch.object(quipu.Client, 'knot', side_effect=quipu.TimedOut('no answer in time')):
            code, text = self.both('lost.record', {'id': 'http://example.org/lost', 'name': 'L'})
        self.assertEqual(3, code)
        self.assertIn('Look for <http://example.org/lost> before you repeat the command', text)

    def test_an_unknown_word_waits_two_seconds_at_most(self):
        """A store that takes the call and says nothing, one that answers in drips, and none at all."""
        self.assertEqual(2, pendant_commands.ASK_SECONDS)
        listener = socket.create_server(('127.0.0.1', 0))
        self.addCleanup(listener.close)

        def drip():
            with contextlib.suppress(OSError):
                while True:
                    threading.Thread(target=answer, args=(listener.accept()[0],), daemon=True).start()

        def answer(connection):
            with contextlib.suppress(OSError), connection:
                connection.sendall(b'HTTP/1.1 200 OK\r\nX: ')
                for _ in range(20):
                    time.sleep(0.5)
                    connection.sendall(b'a')
        silent = socket.create_server(('127.0.0.1', 0))
        self.addCleanup(silent.close)
        threading.Thread(target=drip, daemon=True).start()
        for what, port in (('silent', silent.getsockname()[1]), ('drips', listener.getsockname()[1]), ('gone', 9)):
            with self.subTest(what), mock.patch.dict(os.environ, QUIPU_SERVER=f'http://127.0.0.1:{port}'):
                start = time.monotonic()
                code, out, err = self.cy('peple', 'find', '--name', 'x')
                between = time.monotonic()
                ok, text = self.tool('peple_find', {'name': 'x'})
                end = time.monotonic()
                self.assertEqual((2, '', False), (code, out, ok))
                self.assertIn("invalid choice: 'peple'", err)
                self.assertTrue(err.splitlines()[-1].startswith('The store did not answer, so a pendant command peple '), err)
                first, second = text.split('\n')
                self.assertEqual('unknown tool peple_find', first)
                self.assertTrue(second.startswith('The store did not answer, so a pendant command peple.find '), text)
                for took in (between - start, end - between):
                    self.assertLess(took, 3.5)  # two seconds, and time for a busy machine

    def test_a_known_command_without_an_answer_is_unknown(self):
        self.put('away', people('away'))
        self.assertIn('away_find', self.tools()[0])  # this MCP server has offered it
        declared = pendant_commands.declared(quipu.Client())
        with mock.patch.dict(os.environ, QUIPU_SERVER='http://127.0.0.1:9'):
            with mock.patch.object(pendant_commands, 'declared', return_value=declared):
                code, text = self.both('away.find', {'name': 'x'})
                self.assertEqual(3, code)
                self.assertTrue(text.startswith('UNKNOWN: away.find has no reliable result'), text)
            self.assertIn('UNKNOWN: away.find has no reliable result', self.tool('away_find', {'name': 'x'})[1])
            tools, err = self.tools()
            self.assertEqual({}, tools)
            self.assertIn('which pendant commands are approved is UNKNOWN', err)

    def test_an_id_that_is_another_kind_of_node_is_refused(self):
        self.put('kind', people('kind'))
        node = 'http://example.org/kind'
        for held in ('a ex:Thing', 'a ex:Thing, ex:Person'):
            self.data(f'<{node}> {held} .')
            before = self.held(node)
            code, text = self.both('kind.record', {'id': node, 'name': 'K'})
            self.assertEqual((2, f'REFUSED: <{node}> is already another kind of node than <http://example.org/Person>; '
                                 'nothing was written'), (code, text))
            self.assertEqual(before, self.held(node))

    def test_the_same_record_twice_is_no_conflict(self):
        self.put('twice', people('twice'))
        for _ in range(2):
            self.assertEqual(0, self.both('twice.record', {'id': 'http://example.org/twice', 'name': 'T'})[0])

    def between(self, do):
        """Run `do` in the gap after the checks of a write and before its approval is read again."""
        real, done = pendant_commands._values, []

        def values(*args):
            found = real(*args)
            if not done:
                done.append(True)
                do()
            return found
        return mock.patch.object(pendant_commands, '_values', values)

    def test_what_changes_in_the_gap_before_a_write_stops_it(self):
        def revoke(group):
            self.assertEqual(0, self.cy('commands', 'revoke', group)[0])

        def change(group):
            self.data(command(f'{group}.record', 'write', 'Record a person', 'ex:PersonShape')
                      + recipe(f'{group}.record', 'write', {'record': 'http://example.org/Other'}), commands.GRAPH + group)
        cases = (('gapa', revoke, 'cy', 'not approved'), ('gapb', revoke, 'mcp', 'not approved'),
                 ('gapc', change, 'cy', 'the store holds 2 recipes for it'),
                 ('gapd', change, 'mcp', 'the store holds 2 recipes for it'))
        for group, step, surface, why in cases:
            self.put(group, people(group))
            node = f'http://example.org/{group}'
            with self.subTest(group), self.between(lambda: step(group)):
                if surface == 'mcp':
                    ok, text = self.tool(f'{group}_record', {'id': node, 'name': 'G'})
                    self.assertFalse(ok)
                else:
                    code, _, text = self.cy(group, 'record', '--id', node, '--name', 'G')
                    self.assertEqual(2, code)
                self.assertIn(why, text)
                self.assertIn('Nothing was written', text)
                self.assertEqual(set(), self.held(node))

    def test_other_text_or_an_unreadable_approval_before_a_write_stops_it(self):
        self.put('again', people('again'))
        node, real = 'http://example.org/again', pendant_commands._open
        for second, why in ((lambda *a: {**real(*a), 'evidence': 'x'}, 'changed since it was checked, so nothing was written'),
                            (mock.Mock(side_effect=quipu.TimedOut('late')), 'could not be read again, so nothing was written')):
            answers = [real, second]
            with self.subTest(why), mock.patch.object(pendant_commands, '_open', lambda *a: answers.pop(0)(*a)):
                code, _, err = self.cy('again', 'record', '--id', node, '--name', 'A')
                self.assertEqual(2, code)
                self.assertIn(why, err)
                self.assertEqual(set(), self.held(node))

    def test_two_writers_at_the_same_moment_are_told(self):
        self.put('race', people('race'))
        for n, (held, path) in enumerate((('a ex:Person ; ex:name "Other"', 'http://example.org/name'),
                                          ('a ex:Thing', commands.TYPE))):
            node = f'http://example.org/race-{n}'
            with self.subTest(held), self.between(lambda: self.data(f'<{node}> {held} .')):
                code, out, err = self.cy('race', 'record', '--id', node, '--name', 'Mine')
                self.assertEqual((4, ''), (code, out))
                self.assertTrue(err.startswith(f'CONFLICT: <{node}> was recorded, but it now has more than one value '
                                               f'for {path}: '), err)
                self.assertIn(('name', 'Mine'), self.held(node))
                self.assertEqual(3, len(self.held(node)))  # nothing was deleted

    def test_long_values_and_numbers_go_in_and_out(self):
        inputs = {'text': ('string', False, ''), 'count': ('integer', False, '')}
        self.put('long', write('long.record', inputs, 'ex:Thing')
                 + read('long.by-text', 'SELECT ?x WHERE { ?x <http://example.org/text> $text }', {'text': ('string', True, '')})
                 + read('long.by-count', 'SELECT ?x WHERE { ?x <http://example.org/count> $count }', {'count': ('integer', True, '')}))
        node, text = 'http://example.org/long', 'ü"\\ ' * (pendant_commands.MOST_TEXT // 4)
        self.assertEqual(pendant_commands.MOST_TEXT, len(text))
        self.assertEqual(0, self.both('long.record', {'id': node, 'text': text, 'count': '007'})[0])
        self.assertEqual({('type', 'http://example.org/Thing'), ('text', text), ('count', '7')}, self.held(node))
        found = (0, json.dumps({'x': node}))
        self.assertEqual(found, self.both('long.by-text', {'text': text}))
        for number in ('7', '+7', '007'):
            self.assertEqual(found, self.both('long.by-count', {'count': number}))
            self.assertEqual(0, self.both('long.record', {'id': node, 'count': number})[0])
        code, told = self.both('long.by-text', {'text': text + 'x'})
        self.assertEqual((2, 'REFUSED: input text is longer than 10000 characters'), (code, told))
        self.assertEqual(pendant_commands.MOST_TEXT,
                         self.tools()[0]['long_by_text']['inputSchema']['properties']['text']['maxLength'])

    def test_a_number_in_another_spelling_is_never_a_silent_miss(self):
        inputs = {'price': ('decimal', False, ''), 'count': ('integer', False, '')}
        self.put('num', write('num.record', inputs, 'ex:Thing')
                 + ''.join(read(f'num.by-{key}', f'SELECT ?x WHERE {{ ?x <http://example.org/{key}> ${key} }}',
                                {key: (type_, True, '')}) for key, (type_, _, _) in inputs.items()))
        node = 'http://example.org/num'
        for price, count in (('7.50', '-0'), ('7.5', '0'), ('+07.500', '00')):
            self.assertEqual(0, self.both('num.record', {'id': node, 'price': price, 'count': count})[0])
            self.assertEqual({('type', 'http://example.org/Thing'), ('price', '7.5'), ('count', '0')}, self.held(node))
            self.assertEqual((0, json.dumps({'x': node})), self.both('num.by-price', {'price': price}))
            self.assertEqual((0, json.dumps({'x': node})), self.both('num.by-count', {'count': count}))
        # Something else than cy wrote these.
        other = 'http://example.org/num-other'
        self.data(f'<{other}> a ex:Thing ; ex:price "8.50"^^xsd:decimal ; ex:count "007"^^xsd:integer .')
        held = self.held(other)
        for key, value, looked in (('price', '8.50', '8.5'), ('count', '007', '7')):
            self.assertEqual((0, 'no rows match; the store may compare numbers and times by their spelling, and this looked for '
                                 f'{key} as {looked}'), self.both(f'num.by-{key}', {key: value}))
            code, text = self.both('num.record', {'id': other, key: value})
            self.assertEqual((2, f'REFUSED: <{other}> already has the same value for http://example.org/{key} as {value}, '
                                 'which the store would keep as a second value. Nothing was written'), (code, text))
        code, text = self.both('num.record', {'id': other, 'price': '9'})
        self.assertIn('already has another value for http://example.org/price', text)
        self.assertEqual(held, self.held(other))

    def test_a_time_in_another_spelling_is_never_a_silent_miss(self):
        self.put('when', write('when.record', {'at': ('dateTime', True, '')}, 'ex:Thing')
                 + read('when.by-at', 'SELECT ?x WHERE { ?x <http://example.org/at> $at }', {'at': ('dateTime', True, '')})
                 + read('when.by-day', 'SELECT ?x WHERE { ?x <http://example.org/day> $day }', {'day': ('date', True, '')}))
        node, zulu, offset = 'http://example.org/when', '2026-01-31T12:00:00Z', '2026-01-31T14:00:00+02:00'
        self.data(f'<{node}> a ex:Thing ; ex:at "{offset}"^^xsd:dateTime .')
        self.assertEqual((0, json.dumps({'x': node})), self.both('when.by-at', {'at': offset}))
        self.assertEqual((0, 'no rows match; the store may compare numbers and times by their spelling, and this looked for '
                             f'at as {zulu}'), self.both('when.by-at', {'at': zulu}))
        self.assertEqual((0, 'no rows match'), self.both('when.by-day', {'day': '2026-01-31'}))  # a date has one spelling
        code, text = self.both('when.record', {'id': node, 'at': zulu})
        self.assertEqual(2, code)
        self.assertIn(f'already has the same value for http://example.org/at as {offset}', text)

    def test_a_slow_store_does_not_hold_up_the_other_tools(self):
        """Every single answer is in time. All of them together are not."""
        self.assertEqual(5, pendant_commands.TOOLS_SECONDS)
        self.put('slow', people('slow'))
        real, sent = quipu.Client._request_once, []

        def slow(client, path, body=None, timeout=None):
            sent.append(path)
            time.sleep(0.4)
            return real(client, path, body, timeout)
        own = {t['name'] for t in json.loads(mcp.TOOLS.read_text())['tools']}
        with (mock.patch.object(pendant_commands, 'TOOLS_SECONDS', 1.0), mock.patch.object(quipu.Client, '_request_once', slow),
              contextlib.redirect_stderr(io.StringIO()) as err):
            start = time.monotonic()
            listed = {t['name'] for t in mcp.tools()}
            took = time.monotonic() - start
            self.assertLess(took, 2)
            self.assertGreater(len(sent), 1)
            time.sleep(1)  # what was left running stops at the same deadline
            before = len(sent)
            time.sleep(1)
            self.assertEqual(before, len(sent))
        self.assertLessEqual(own, listed)
        self.assertNotIn('slow_find', listed)
        self.assertIn('which pendant commands are approved is UNKNOWN', err.getvalue())
        self.assertIn('slow_find', self.tools()[0])

    def test_text_of_the_store_in_an_error_is_made_visible(self):
        self.put('esc', people('esc'))
        with mock.patch.object(quipu.Client, 'knot', side_effect=quipu.QuipuError('bad \x1b[2K\u202e\x9b')):
            code, text = self.both('esc.record', {'id': 'http://example.org/esc', 'name': 'E'})
            self.assertEqual(3, code)
            self.assertIn('bad <U+001B>[2K<U+202E><U+009B>', text)
            for error, start in ((commands.Refused, 'REFUSED: '), (quipu.QuipuError, 'UNKNOWN: ')):
                line, = pendant_commands._outcome('esc.record', mock.Mock(side_effect=error('\x1b\u202e'))).lines
                self.assertTrue(line.startswith(start) and line.endswith('<U+001B><U+202E>'), line)
            code, _, err = self.cy('commands', 'revoke', 'esc')
            self.assertEqual((3, 'camayoc: bad <U+001B>[2K<U+202E><U+009B>\n'), (code, err))

    def test_a_name_that_no_pendant_has_stays_a_usage_error(self):
        code, _, err = self.cy('nosuch', 'find')
        self.assertEqual(2, code)
        self.assertIn("invalid choice: 'nosuch'", err)
        self.assertEqual((False, 'unknown tool nosuch_find'), self.tool('nosuch_find', {}))

    def test_a_command_that_its_pendant_lacks_is_refused_alike(self):
        self.put('lacks', people('lacks'))
        for name in ('lacks.fnd', 'lacks.find-all'):
            self.assertEqual((2, f'REFUSED: {name} is not in the store; lacks has: lacks.find, lacks.record'),
                             self.both(name, {}))
        for tool in ('lacks', 'lacks_', 'lacks_Find', 'lacks-find', 'Lacks_find', 'lacks_find '):  # no tool has such a name
            self.assertEqual((False, f'unknown tool {tool}'), self.tool(tool, {}))

    def test_only_what_is_approved_now_runs_and_is_listed(self):
        self.put('now', people('now'), approve=False)
        for state in ('new', 'approved', 'changed', 'revoked'):
            if state == 'approved':
                self.assertEqual(0, self.approve('now', answer='y')[0])
            if state == 'changed':
                self.data(command('now.find', 'read', 'Find people by name', 'ex:FindInput')
                          + recipe('now.find', 'read', {'query': base.FIND.format(field='label')}), commands.GRAPH + 'now')
            if state == 'revoked':
                self.assertEqual(0, self.cy('commands', 'revoke', 'now')[0])
            with self.subTest(state):
                code, text = self.both('now.find', {'name': 'x'})
                tools, err = self.tools()
                self.assertEqual(state == 'approved', 'now_find' in tools)
                self.assertEqual(state in ('approved', 'changed'), 'now_record' in tools)
                if state == 'approved':
                    self.assertEqual((0, 'no rows match'), (code, text))
                else:
                    self.assertEqual(2, code)
                    self.assertIn('now.find: not approved', text)
                    self.assertIn('no tool for now.find: not approved', err)

    def not_approved(self, group):
        """Neither surface runs or offers a command of `group`."""
        node = f'http://example.org/{group}'
        for name, arguments in (('find', {'name': 'x'}), ('record', {'id': node, 'name': 'x'})):
            code, text = self.both(f'{group}.{name}', arguments)
            self.assertEqual((2, f'REFUSED: {group}.{name}: not approved; `cy commands approve {group}` shows it'), (code, text))
        self.assertEqual(set(), self.held(node))
        self.assertFalse([tool for tool in self.tools()[0] if tool.startswith(group)])

    def test_a_rejection_beside_an_approval_stops_a_run(self):
        """What a stopped revoke leaves. A run reads only the rulings about its own command, rejections included."""
        self.put('beside', people('beside'))
        self.assertEqual(0, self.both('beside.find', {'name': 'x'})[0])
        with mock.patch.object(quipu.Client, 'delete_subjects', side_effect=quipu.QuipuError('busy')):
            self.assertEqual(2, self.cy('commands', 'revoke', 'beside')[0])
        self.assertEqual(2, len(commands.approvals(quipu.Client())[2].keys()
                                & commands.previews(commands.read(quipu.Client(), 'beside')[0])))  # the approvals are still there
        self.not_approved('beside')

    def test_a_rejection_wins_at_the_same_instant(self):
        for group, outcomes in (('tiea', ('approve', 'reject')), ('tieb', ('reject', 'approve'))):
            with self.subTest(outcomes):
                self.put(group, people(group), approve=False)
                about = commands.previews(commands.read(quipu.Client(), group)[0])
                # One call dates all its rulings alike. The store cannot show both as the latest, which it reports.
                with self.assertRaisesRegex(commands.Refused, 'does not show it as the latest one'):
                    commands._rule(quipu.Client(), [(*one, outcome) for outcome in outcomes for one in about])
                rows = quipu.Client().query(f'SELECT ?o ?at WHERE {{ GRAPH <{commands.APPROVALS}> {{ ?s <{memory.ns()}outcome> ?o ; '
                                            f'<{commands.AT}> ?at ; <{commands.SOURCE}> ?r }} '
                                            f'FILTER(CONTAINS(STR(?r), ":{group}.find:")) }}', require_complete=True)
                self.assertEqual({'approve', 'reject'}, {quipu.value(row['o']) for row in rows})
                self.assertEqual(1, len({quipu.value(row['at']) for row in rows}))
                self.not_approved(group)

    def test_reads_and_writes_are_marked_on_both(self):
        self.put('mark', people('mark', help_='Find 100% of %(prog)s and %s'))
        code, out, _ = self.cy('mark', '--help')
        self.assertEqual(0, code)
        self.assertIn('READS. Find 100% of %(prog)s and %s', ' '.join(out.split()))
        self.assertIn('WRITES one http://example.org/Person. Record a person', ' '.join(out.split()))
        self.assertIn('WRITES one http://example.org/Person.', self.cy('mark', 'record', '--help')[1])
        self.assertIn('READS. Find 100%', self.cy('mark', 'find', '--help')[1])
        tools, _ = self.tools()
        self.assertEqual((True, False), tuple(tools[f'mark_{v}']['annotations']['readOnlyHint'] for v in ('find', 'record')))
        self.assertTrue(tools['mark_record']['description'].startswith('WRITES one http://example.org/Person. '))
        self.assertTrue(tools['mark_find']['description'].startswith('READS. '))
        self.assertEqual(['id', 'name'], tools['mark_record']['inputSchema']['required'])

    def test_more_rows_than_the_cap_need_a_limit(self):
        self.data(' '.join(f'ex:many-{n:02} a ex:Thing ; ex:many "yes" .' for n in range(60)))
        self.put('many', read('many.list', 'SELECT ?t WHERE { ?t <http://example.org/many> $many } ORDER BY ?t',
                              {'many': ('string', True, '')}))
        code, text = self.both('many.list', {'many': 'yes'})
        self.assertEqual(1, code)
        self.assertEqual(51, len(text.split('\n')))
        self.assertIn('Truncated: 60 rows match; showing 50.', text)
        code, text = self.both('many.list', {'many': 'yes', 'limit': '10'})
        self.assertEqual((0, 11), (code, len(text.split('\n'))))
        code, text = self.both('many.list', {'many': 'yes', 'limit': '60'})
        self.assertEqual((0, 60), (code, len(text.split('\n'))))
        self.assertNotIn('Truncated', text)

    def test_foreign_text_in_a_row_cannot_move_the_cursor(self):
        self.data('ex:odd a ex:Thing ; ex:odd "Zoë\\u001b[2K\\u202e\\nnext" .')
        self.put('odd', read('odd.list', 'SELECT ?o WHERE { $odd <http://example.org/odd> ?o }', {'odd': ('iri', True, '')}))
        _, text = self.both('odd.list', {'odd': 'http://example.org/odd'})
        self.assertEqual('{"o": "Zoë\\u001b[2K\\u202e\\nnext"}', text)
        self.assertEqual('Zoë\x1b[2K\u202e\nnext', json.loads(text)['o'])


@base.requires_store_id
class SeveralPendants(Runs):
    @classmethod
    def setUpClass(cls):
        cls.serve()

    def test_two_are_live_together(self):
        self.put('pod', people('pod').replace('people-pendant', 'pod-pendant'))
        self.put('plan', people('plan').replace('people-pendant', 'plan-pendant'))
        self.assertLessEqual({'pod_find', 'pod_record', 'plan_find', 'plan_record'}, set(self.tools()[0]))
        for group in ('pod', 'plan'):
            node = f'http://example.org/{group}-1'
            self.assertEqual(0, self.both(f'{group}.record', {'id': node, 'name': group})[0])
            self.assertEqual((0, json.dumps({'person': node})), self.both(f'{group}.find', {'name': group}))
        self.assertEqual(0, self.cy('commands', 'revoke', 'plan')[0])
        self.assertEqual(0, self.both('pod.find', {'name': 'pod'})[0])
        self.assertEqual(2, self.both('plan.find', {'name': 'plan'})[0])

    def test_a_graph_that_claims_a_foreign_name_blocks_only_itself(self):
        # Promoted and not approved. It holds the name before its owner does.
        self.put('claim', people('claim').replace('claim.record', 'owner.find'), approve=False)
        self.put('owner', people('owner'))  # approves
        self.assertEqual((0, 'no rows match'), self.both('owner.find', {'name': 'x'}))
        self.assertEqual(0, self.cy('commands', 'revoke', 'owner')[0])
        self.assertEqual(0, self.approve('owner', answer='y')[0])
        self.assertEqual((0, 'no rows match'), self.both('owner.find', {'name': 'x'}))
        why = 'owner.find: it does not belong to claim, and a name counts only in its own graph'
        code, _, err = self.approve('claim', answer='y')
        self.assertEqual((2, f'REFUSED: {why}\n'), (code, err))
        tools, err = self.tools()
        self.assertLessEqual({'owner_find', 'owner_record'}, set(tools))
        self.assertIn(f'no tool for {why}', err)
        listed = self.cy('commands', 'list')[1]
        self.assertEqual(1, listed.count('owner.find  READS  approved by '))
        self.assertEqual(1, listed.count('owner.find  cannot be used: it does not belong to claim'))

    def test_a_name_claimed_twice_in_one_graph_is_offered_nowhere(self):
        self.put('dup', people('dup'))
        self.assertEqual(0, self.both('dup.find', {'name': 'x'})[0])
        self.data(command('dup.other', 'read', 'Other', 'ex:FindInput').replace('commandName "dup.other"', 'commandName "dup.find"'),
                  commands.GRAPH + 'dup')
        why = '2 commands in urn:camayoc:interfaces:dup claim this name, so none of them counts'
        self.assertEqual((2, f'REFUSED: dup.find cannot be used: {why}'), self.both('dup.find', {'name': 'x'}))
        tools, err = self.tools()
        self.assertNotIn('dup_find', tools)
        self.assertIn('dup_record', tools)
        self.assertIn(f'no tool for dup.find: {why}', err)
        code, out, _ = self.cy('dup', '--help')
        self.assertEqual(0, code)
        self.assertNotIn('READS.', out)
        self.assertIn('WRITES one http://example.org/Person.', ' '.join(out.split()))
        self.assertIn(f'dup.find cannot run: {why}', out)
        listed = self.cy('commands', 'list')[1]
        self.assertIn(f'dup.find  cannot be used: {why}', listed)
        self.assertNotIn('dup.find  READS', listed)

    def test_two_pendants_under_one_name_run_neither(self):
        self.put('same', people('same'))
        other = {'query': base.FIND.format(field='label')}
        self.data(command('same.find', 'read', 'Find people by name', 'ex:FindInput')
                  + recipe('same.find', 'read', other).replace('people-pendant', 'other-pendant'), commands.GRAPH + 'same')
        code, text = self.both('same.find', {'name': 'x'})
        self.assertEqual(2, code)
        self.assertIn('the store holds 2 recipes for it (from urn:example:other-pendant, urn:example:people-pendant)', text)

    def test_a_command_of_cy_keeps_its_name(self):
        self.put('brief', people('brief'), approve=False)
        code, _, err = self.approve('brief', answer='y')
        self.assertEqual(2, code)
        self.assertIn('`cy brief` already exists', err)
        tools, err = self.tools()
        self.assertNotIn('brief_find', tools)
        self.assertIn('no tools for brief: `cy brief` already exists', err)
        ok, text = self.tool('brief_find', {'name': 'x'})
        self.assertFalse(ok)
        self.assertIn('REFUSED: brief.find: `cy brief` already exists', text)

    def test_a_declaration_on_this_host_keeps_its_name(self):
        self.put('geo', people('geo'))
        self.assertEqual(0, self.both('geo.find', {'name': 'x'})[0])
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        (Path(directory.name) / 'interfaces.json').write_text(json.dumps({'geo': {'name': 'geo', 'commands': []}}))
        (Path(directory.name) / 'interface-mcp-tools.json').write_text('{"tools": []}')
        with mock.patch.dict(os.environ, CAMAYOC_INTERFACE_DECLARATIONS=directory.name):
            self.assertIn('no tools for geo: `cy geo` already exists', self.tools()[1])
            self.assertIn('geo.find: `cy geo` already exists', self.tool('geo_find', {'name': 'x'})[1])
            self.assertIn('geo.find  skipped: `cy geo` already exists', self.cy('commands', 'list')[1])
            self.assertEqual(2, self.cy('geo', 'find', '--name', 'x')[0])


@base.requires_store_id
class WritesGoToAnotherStore(Runs):
    """Graph routes send the default graph elsewhere. The command and its approval stay at home."""
    @classmethod
    def setUpClass(cls):
        cls.serve()
        cls.home = cls.server
        cls.serve()
        cls.away, cls.server = cls.server, cls.home

    def test_the_conflict_check_and_the_read_back_ask_the_store_that_was_written_to(self):
        self.put('routed', people('routed'))
        node, other = 'http://example.org/routed', 'http://example.org/routed-other'
        with mock.patch.dict(os.environ, QUIPU_SERVER=self.away.base):
            self.away.request('/knot', {'turtle': PREFIXES + f'<{other}> a ex:Person ; ex:name "Away" .', 'actor': 't', 'source': 't'})
        self.data(f'<{node}> a ex:Person ; ex:name "Home" .')  # no conflict: nothing is written here
        self.routes(quipu.ROOT_GRAPH, endpoint=self.away.base)
        asked, once = [], quipu.Client._request_once
        with mock.patch.object(quipu.Client, '_request_once', lambda c, *a: asked.append((c.written, a[0])) or once(c, *a)):
            self.assertEqual((0, f'Recorded <{node}> as <http://example.org/Person>.\n', ''),
                             self.cy('routed', 'record', '--id', node, '--name', 'Mine'))
        self.assertEqual(2, asked.count((quipu.ROOT_GRAPH, '/query')))  # before and after
        code, _, err = self.cy('routed', 'record', '--id', other, '--name', 'Mine')
        self.assertEqual(2, code)
        self.assertIn('already has another value for http://example.org/name', err)
        self.assertEqual({('type', 'http://example.org/Person'), ('name', 'Home')}, self.held(node))
        self.assertEqual(set(), self.held(other))
        with mock.patch.dict(os.environ, QUIPU_SERVER=self.away.base):
            self.assertEqual({('type', 'http://example.org/Person'), ('name', 'Mine')}, self.held(node))
            self.assertEqual({('type', 'http://example.org/Person'), ('name', 'Away')}, self.held(other))

    def test_a_second_value_that_arrives_there_is_a_conflict(self):
        self.put('race2', people('race2'))
        node = 'http://example.org/race2'
        self.routes(quipu.ROOT_GRAPH, endpoint=self.away.base)
        real, seen = pendant_commands._values, []

        def values(*args):
            found = real(*args)
            if not seen:
                self.away.request('/knot', {'turtle': PREFIXES + f'<{node}> a ex:Person ; ex:name "Other" .', 'actor': 't', 'source': 't'})
            seen.append(found)
            return found
        with mock.patch.object(pendant_commands, '_values', values):
            code, _, err = self.cy('race2', 'record', '--id', node, '--name', 'Mine')
        self.assertEqual(4, code, err)
        self.assertIn('more than one value for http://example.org/name', err)

    def test_the_route_lends_its_own_credential(self):
        self.routes(quipu.ROOT_GRAPH, endpoint=self.away.base)
        sent = []

        def urlopen(request, timeout):
            sent.append((request.full_url, request.get_header('Authorization')))
            return contextlib.nullcontext(io.BytesIO(b'{"rows": []}'))
        with mock.patch.dict(os.environ, QUIPU_AUTH_TOKEN='home'), mock.patch('urllib.request.urlopen', urlopen):
            quipu.Client().query('SELECT ?s WHERE { ?s ?p ?o }')
            quipu.Client(written=quipu.ROOT_GRAPH).query('SELECT ?s WHERE { ?s ?p ?o }')
        self.assertEqual([(self.home.base + '/query', 'Bearer home'), (self.away.base + '/query', 'Bearer example')], sent)


@base.requires_store_id
class AStoreWithFewRows(Runs):
    @classmethod
    def setUpClass(cls):
        cls.serve('[quipu.search]\nmax_sparql_rows = 40\n')

    def test_a_truncated_answer_is_unknown(self):
        self.data(' '.join(f'ex:t-{n} a ex:Thing ; ex:t "yes" .' for n in range(41)))
        self.put('cut', read('cut.list', 'SELECT ?x WHERE { ?x <http://example.org/t> $t }', {'t': ('string', True, '')}))
        self.assertTrue(quipu.Client()._request('/query', {'query': 'SELECT ?t WHERE { ?t <http://example.org/t> ?o }'})['truncated'])
        code, text = self.both('cut.list', {'t': 'yes', 'limit': '100'})
        self.assertEqual((3, 'UNKNOWN: cut.list has no reliable result: the store did not return the whole answer; '
                             'narrow the inputs'), (code, text))

    def test_rulings_that_did_not_all_arrive_approve_nothing(self):
        """The one that is missing may be the rejection."""
        self.put('ruled', people('ruled'))
        self.assertEqual(0, self.both('ruled.find', {'name': 'x'})[0])
        (find,) = commands.read(quipu.Client(), 'ruled')[0]['ruled.find'].values()
        self.data(''.join(ruling(f'urn:example:other-{n:02}', {**find, 'evidence': f'{n:064x}'}) for n in range(41)),
                  commands.APPROVALS)
        node = 'http://example.org/ruled'
        for name, arguments in (('ruled.find', {'name': 'x'}), ('ruled.record', {'id': node, 'name': 'x'})):
            code, text = self.both(name, arguments)
            self.assertEqual(3, code, text)
            self.assertTrue(text.startswith(f'UNKNOWN: {name} has no reliable result: '), text)
        self.assertEqual(set(), self.held(node))
        tools, err = self.tools()
        self.assertEqual({}, tools)
        self.assertIn('which pendant commands are approved is UNKNOWN', err)


@base.requires_store_id
@base.requires_promote_into
class FromTwoPendants(base.FromAPendant):
    """Shared, imported and promoted by quipu; approved and run by cy."""
    test_a_pulled_pendant_adds_no_command = None  # only its helpers are wanted here

    def test_both_run_after_one_approval_each(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        (self.root / 'governance.ttl').write_text(base.APPROVAL_SHAPE)
        (self.root / 'data.ttl').write_text(PREFIXES + DATA_SHAPES)
        mine = self.store('mine')
        for shapes in ('governance', 'data'):
            self.quipu('shapes', 'load', shapes, str(self.root / f'{shapes}.ttl'), '--db', mine)
        for group in ('pod', 'plan'):
            share = self.pendant(group, people(group).replace('people-pendant', f'{group}-pendant'))
            self.quipu('import', str(share), '--db', mine)
            share_id = json.loads((share / 'manifest.json').read_text())['share_id']
            self.quipu('import', 'promote', share_id, '--into', commands.GRAPH + group, '--db', mine)
        with Server(SERVER, Path(mine)) as server:
            self.use(server)
            self.assertEqual(2, self.cy('pod', 'find', '--name', 'x')[0])  # promoted, not approved
            for group in ('pod', 'plan'):
                self.assertEqual(0, self.approve(group, answer='y')[0])
            for group in ('pod', 'plan'):
                node = f'http://example.org/{group}'
                self.assertEqual(0, self.cy(group, 'record', '--id', node, '--name', group)[0])
                code, out, err = self.cy(group, 'find', '--name', group)
                self.assertEqual((0, json.dumps({'person': node}) + '\n'), (code, out), err)
                self.assertEqual(memory.Outcome(0, [json.dumps({'person': node})]), mcp.call(f'{group}_find', {'name': group}))


@base.requires_store_id
@base.requires_promote_into
class RealProcesses(base.FromAPendant):
    """`cy` and one long `cy mcp` as processes of their own, against a store that asks for a token."""
    test_an_approval_forged_for_this_store_never_counts = None  # only the helpers are wanted here
    test_a_pendant_cannot_undo_a_revocation = None
    test_a_pulled_pendant_adds_no_command = None
    BOB = 'http://example.org/bob'

    def run_cy(self, *argv):
        done = subprocess.run([sys.executable, '-m', 'camayoc_cli', *argv], cwd=self.root, env=self.env, text=True,
                              capture_output=True, stdin=subprocess.DEVNULL, timeout=60)
        return done.returncode, (done.stdout + done.stderr).strip()

    def ask_mcp(self, method, **params):
        self.mcp.stdin.write(json.dumps({'jsonrpc': '2.0', 'id': 1, 'method': method, 'params': params}) + '\n')
        self.mcp.stdin.flush()
        return json.loads(self.mcp.stdout.readline())['result']

    def offered(self):
        return {tool['name'] for tool in self.ask_mcp('tools/list')['tools'] if tool['name'].startswith('people_')}

    def on_both(self, verb, **arguments):
        code, text = self.run_cy('people', verb, *(f'--{key}={value}' for key, value in arguments.items()))
        reply = self.ask_mcp('tools/call', name=f'people_{verb}', arguments=arguments)
        self.assertEqual((code != 0, text), (reply['isError'], reply['content'][0]['text']))
        return code, text

    def people_in_store(self):
        rows = quipu.Client().query('SELECT ?s WHERE { ?s a <http://example.org/Person> }', require_complete=True)
        return [quipu.value(row['s']) for row in rows]

    def nothing_runs(self):
        for verb, arguments in (('find', {'name': 'Bob'}), ('record', {'id': self.BOB + '2', 'name': 'Bob'})):
            self.assertEqual((2, f'REFUSED: people.{verb}: not approved; `cy commands approve people` shows it'),
                             self.on_both(verb, **arguments))
        self.assertEqual(set(), self.offered())
        self.assertNotIn(self.BOB + '2', self.people_in_store())

    def serve(self, db):
        """The store, and what a process needs to reach it."""
        server = Server(SERVER, Path(db))
        self.addCleanup(server.close)
        self.use(server)
        token = mock.patch.dict(os.environ, QUIPU_AUTH_TOKEN='dummy')
        token.start()
        self.addCleanup(token.stop)
        self.env = {**os.environ, 'HOME': str(self.root), 'PYTHONPATH': str(ROOT)}
        return server

    def test_only_the_approval_in_the_store_decides(self):
        mine = self.receiver()
        (self.root / 'data.ttl').write_text(PREFIXES + DATA_SHAPES)
        self.quipu('shapes', 'load', 'data', str(self.root / 'data.ttl'), '--db', mine)
        (self.root / '.bobbin').mkdir()
        (self.root / '.bobbin/config.toml').write_text('[quipu.server]\nauth_token = "dummy"\n')
        share = self.pendant('people', people('people'))
        self.quipu('import', str(share), '--db', mine)
        self.quipu('import', 'promote', json.loads((share / 'manifest.json').read_text())['share_id'],
                   '--into', commands.GRAPH + 'people', '--db', mine)
        server = self.serve(mine)
        with mock.patch.dict(os.environ, QUIPU_AUTH_TOKEN='wrong'), self.assertRaises(quipu.QuipuError):
            quipu.Client().knot(f'<{self.BOB}> a <http://example.org/Person> .', None, 't', 't')
        records = [r for versions in commands.read(quipu.Client(), 'people')[0].values() for r in versions.values()]
        claim = commands._written_by(commands._store_id(quipu.Client()))
        server.close()
        # Every fact of both approvals is right, and still they came with a pendant.
        self.promote('forged', ''.join(ruling(f'urn:example:forged-{n}', r) for n, r in enumerate(records)), mine,
                     '--actor', claim)
        self.serve(mine)
        self.mcp = subprocess.Popen([sys.executable, '-m', 'camayoc_cli', 'mcp'], cwd=self.root, env=self.env, text=True,
                                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        self.addCleanup(self.mcp.communicate, timeout=30)  # closes its input, which ends it
        self.assertEqual(2, len(commands.approvals(quipu.Client())[1]))
        self.nothing_runs()

        code, preview = self.run_cy('commands', 'approve', 'people')
        self.assertEqual(2, code)
        self.nothing_runs()
        digest = re.search('^Digest: +(sha256:[0-9a-f]{64})$', preview, re.M)[1]
        code, text = self.run_cy('commands', 'approve', 'people', '--accept', digest)
        self.assertEqual(0, code, text)
        self.assertIn('`cy people --help` shows how to run them', text)
        self.assertEqual({'people_find', 'people_record'}, self.offered())
        self.assertEqual((0, f'Recorded <{self.BOB}> as <http://example.org/Person>.'),
                         self.on_both('record', id=self.BOB, name='Bob'))
        self.assertEqual((0, json.dumps({'person': self.BOB})), self.on_both('find', name='Bob'))
        self.assertEqual((2, 'REFUSED: people.fnd is not in the store; people has: people.find, people.record'),
                         self.on_both('fnd'))

        self.assertEqual(0, self.run_cy('commands', 'revoke', 'people')[0])
        self.nothing_runs()
        self.assertEqual([self.BOB], self.people_in_store())


if __name__ == '__main__':
    unittest.main()
