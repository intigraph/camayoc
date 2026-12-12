"""Offline competency cases for every home command and its refusal policy."""
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from rdflib import Graph, Namespace, RDF, URIRef
from pyshacl import validate
from camayoc_cli import cli, interfaces, mcp, home_device
from camayoc_cli import external_cli

ROOT = Path(__file__).resolve().parents[1]
Q = Namespace(external_cli.Q)


class HomeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.env = patch.dict(os.environ, {'HOME':str(self.home)})
        self.env.start()
        self.addCleanup(self.env.stop)
        folder = self.home/'.config/camayoc/interfaces'
        folder.mkdir(parents=True)
        self.config = folder/'home.toml'
        self.receipts = folder/'home.receipts.nt'
        self.token = self.home/'token'
        self.token.write_text('synthetic-secret-value')
        self.token.chmod(0o600)
        self.commands = interfaces.definitions()['home']['commands']
        self.write_config()

    def write_config(self, extra='', allow=('living-room TV','denied TV')):
        text = 'allow_devices = '+json.dumps(allow)+'\ndeny_devices = ["denied TV"]\ntimeout = 5\nplex_url = "http://example.invalid"\n'+extra
        text += '\n[secret_files]\nTEST_TOKEN = '+json.dumps(str(self.token))+'\n'
        for command in self.commands:
            specs = command.get('parameters', {})
            vector = [sys.executable, str(ROOT/'tests/fixtures/home/fake_device.py')]+['{'+p+'}' for p in specs if p!='confirm']
            text += '\n[commands.'+command['name'].split('.')[1]+']\nargv = '+json.dumps(vector)+'\n'
        self.config.write_text(text)

    def args(self, command):
        return {p: True if p=='confirm' else 'living-room TV' if p in ('device','tv') else 'synthetic value; $(not-a-shell)'
                for p in command.get('parameters', {})}

    def check_receipt(self, arguments, outcome, reason=None):
        graph = Graph().parse(self.receipts, format='nt')
        calls = list(graph.subjects(RDF.type, Q.CommandCall))
        receipts = list(graph.subjects(RDF.type, Q.Receipt))
        self.assertEqual(1, len(calls))
        self.assertEqual(1, len(receipts))
        self.assertEqual(outcome, str(graph.value(receipts[0], Q.callOutcome)))
        self.assertEqual(reason, None if reason is None else str(graph.value(receipts[0], Q.callRejectionReason)))
        digest = hashlib.sha256(json.dumps(arguments, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
        self.assertEqual(URIRef('urn:sha256:'+digest), graph.value(calls[0], Q.callPayload))
        # Include declarations for profile class references and Command constraints.
        graph.parse(ROOT/'interfaces/home.commands.ttl')
        conforms, _, report = validate(graph, shacl_graph=Graph().parse(ROOT/'vendor/quechua/capability.shapes.ttl'))
        self.assertTrue(conforms, report)
        text = self.receipts.read_text()
        self.assertNotIn('synthetic-secret-value', text)
        self.assertNotIn('living-room TV', text)
        self.assertEqual(0o600, self.receipts.stat().st_mode & 0o777)

    def test_declared_competency_cases(self):
        for command in self.commands:
            for question in command['questions']:
                if question['kind']=='discovery':
                    # Named results for every domain are required by
                    # test_interface_discovery; never silently omit these.
                    continue
                with self.subTest(command=command['name'], question=question['question']):
                    self.receipts.unlink(missing_ok=True)
                    args = self.args(command)
                    case = question.get('case')
                    key = 'tv' if 'tv' in args else 'device'
                    if case=='unknown device': args[key] = 'unknown'
                    if case=='denied device': args[key] = 'denied TV'
                    if case=='missing confirm': args.pop('confirm')
                    # Observe real subprocess argv while preventing network-capable programs.
                    original = subprocess.run
                    with patch.object(external_cli.subprocess, 'run', wraps=original) as run:
                        result = interfaces.call(command['name'], args)
                    if case:
                        self.assertEqual(2, result.code, result.lines)
                        run.assert_not_called()
                        self.check_receipt(args, 'rejected', 'precondition' if case=='unknown device' else 'authorisation')
                        expected = {'unknown device':'not allowed', 'denied device':'denied', 'missing confirm':'needs an explicit request from a person; see the device rules'}[case]
                        self.assertIn(expected, '\n'.join(result.lines))
                    else:
                        self.assertEqual(0, result.code, result.lines)
                        observed = json.loads(result.lines[0])
                        self.assertEqual([str(v) for k,v in args.items() if k!='confirm'], observed['argv'])
                        self.assertIn('TEST_TOKEN', observed['env_names'])
                        self.check_receipt(args, 'asserted')

    def test_cli_mcp_parity_and_help(self):
        with patch('sys.stdout', new_callable=io.StringIO) as out:
            code = cli.main(['home','status','living-room TV'])
        result = mcp.call('home_status', {'device':'living-room TV'})
        self.assertEqual(0, code)
        self.assertEqual(out.getvalue().strip(), '\n'.join(result.lines))
        tools = {t['name']:t for t in mcp.tools()}
        for command in self.commands:
            name = command['name'].replace('.','_').replace('-','_')
            tool = tools[name]
            self.assertTrue(tool['annotations']['openWorldHint'])
            self.assertEqual(command['tested'], tool['_meta']['tested'])
            with contextlib.redirect_stdout(io.StringIO()) as output:
                with self.assertRaises(SystemExit):
                    cli.build_parser().parse_args(['home',command['name'].split('.')[1],'--help'])
            marker = '(not yet tested on this device)'
            self.assertEqual(not command['tested'], marker in tool['description'])
            self.assertEqual(not command['tested'], marker in ' '.join(output.getvalue().split()))

    def test_invalid_config_and_args_never_execute(self):
        command = next(c for c in self.commands if c['name']=='home.play')
        cases = [({'what':'{device}'}, ''), ({'confirm':'true'}, ''), ({'surprise':'x'}, ''), ({}, 'other_url = "https://example.invalid"\n')]
        for updates, extra in cases:
            with self.subTest(updates=updates, extra=extra):
                self.receipts.unlink(missing_ok=True)
                self.write_config(extra)
                args = dict(self.args(command), **updates)
                with patch.object(external_cli.subprocess,'run') as run:
                    result = interfaces.call(command['name'],args)
                self.assertEqual(2,result.code)
                run.assert_not_called()
                self.check_receipt(args,'rejected','validation')

    def test_secret_mode_timeout_failure_and_redaction(self):
        self.token.chmod(0o644)
        with patch.object(external_cli.subprocess,'run') as run:
            self.assertEqual(2, interfaces.call('home.status',{'device':'living-room TV'}).code)
            run.assert_not_called()
        self.token.chmod(0o600)
        for result in (subprocess.CompletedProcess([],1,'',''), subprocess.TimeoutExpired(['secret'],1), subprocess.CompletedProcess([],0,'synthetic-secret-value','')):
            with self.subTest(result=type(result).__name__):
                self.receipts.unlink(missing_ok=True)
                with patch.object(external_cli.subprocess,'run') as run:
                    if isinstance(result,Exception):run.side_effect=result
                    else:run.return_value=result
                    out = interfaces.call('home.status',{'device':'living-room TV'})
                self.assertNotIn('synthetic-secret-value','\n'.join(out.lines))
                self.assertNotIn('secret', '\n'.join(out.lines))
                self.check_receipt({'device':'living-room TV'},'asserted' if out.code==0 else 'rejected',None if out.code==0 else 'precondition')

    def test_templates_are_prevalidated_and_no_environment_inheritance(self):
        self.config.write_text(self.config.read_text().replace('argv =', 'steps =',1).replace('[commands.play]\nsteps = ', '[commands.play]\nsteps = [',1).replace('\n[commands.tv-input]', ', ["/fake", "{missing}"]]\n[commands.tv-input]',1))
        args = self.args(self.commands[0])
        with patch.object(external_cli.subprocess,'run') as run:
            self.assertEqual(2, interfaces.call('home.play',args).code)
            run.assert_not_called()
        with self.assertRaises(ValueError): external_cli.argv(['/fake','{device.__class__}'], {'device':'x'})

    def test_helper_sessions_and_speech_sequence_offline(self):
        with patch.dict(os.environ, {'PLEX_URL':'http://example.invalid','PLEX_TOKEN':'synthetic'}), patch.object(home_device,'request',return_value={'sessions':[]}) as request:
            with contextlib.redirect_stdout(io.StringIO()):
                home_device.sessions()
            self.assertEqual('http://example.invalid/status/sessions',request.call_args.args[0])
            self.assertEqual('synthetic',request.call_args.args[1]['X-Plex-Token'])
        with patch.object(home_device.subprocess,'run') as run, patch.object(home_device.http.server,'ThreadingHTTPServer') as server, patch.object(home_device.threading,'Thread') as thread, patch.object(home_device.threading,'Event') as event:
            server.return_value.server_port=12345
            home_device.speak('synthetic words','living-room TV','example.invalid','/catt','/say','/afconvert')
            self.assertEqual('/say',run.call_args_list[0].args[0][0])
            self.assertEqual('/afconvert',run.call_args_list[1].args[0][0])
            self.assertEqual(['/catt','-d','living-room TV','cast','http://example.invalid:12345/speech.m4a'],run.call_args_list[2].args[0])
            event.return_value.wait.assert_called_once_with(45)
            server.return_value.shutdown.assert_called_once()
            server.return_value.server_close.assert_called_once()

    def test_missing_config_and_bad_recipe_leave_rejected_receipts(self):
        self.config.unlink()
        with patch.object(external_cli.subprocess,'run') as run:
            out=interfaces.call('home.status',{'device':'living-room TV'})
            self.assertEqual(2,out.code)
            run.assert_not_called()
        self.check_receipt({'device':'living-room TV'},'rejected','precondition')
        self.receipts.unlink()
        self.write_config()
        self.config.write_text(self.config.read_text().replace('timeout = 5','timeout = 181'))
        with patch.object(external_cli.subprocess,'run') as run:
            self.assertEqual(2,interfaces.call('home.status',{'device':'living-room TV'}).code)
            run.assert_not_called()
        self.check_receipt({'device':'living-room TV'},'rejected','validation')

    def test_smartcast_reads_before_put_and_returns_previous_input(self):
        with patch.dict(os.environ, {'TV_TOKEN':'synthetic'}), patch.object(home_device,'request') as request:
            request.side_effect=[{'ITEMS':[{'VALUE':'old','HASHVAL':7}]},{'STATUS':{'RESULT':'SUCCESS'}}]
            with contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertEqual('old',home_device.tv_input('example.invalid:7345','new'))
            self.assertEqual({'previous_input':'old'},json.loads(output.getvalue()))
            self.assertEqual({'REQUEST':'MODIFY','VALUE':'new','HASHVAL':7},request.call_args_list[1].args[2])
            self.assertEqual(2,request.call_count)

if __name__ == '__main__':
    unittest.main()
