"""The Python recipe probe: the contract holds, and each layer refuses alone."""
import json
from pathlib import Path
import platform
import subprocess
import sys
import unittest

PROBE = Path(__file__).resolve().parent.parent / 'docs/probes/python-recipe'
sys.path.insert(0, str(PROBE))
try:
    import host
    import sandbox
finally:
    sys.path.remove(str(PROBE))

CONFINED = sys.platform == 'linux' and platform.machine() in ('x86_64', 'aarch64')
WRITE = {'reach': 'write', 'effects': []}


def body(statement, before=''):
    return f'{before}\ndef recipe(params, pendant):\n    {statement}\n'


class CheckTests(unittest.TestCase):
    def test_known_escapes_are_refused(self):
        for source in (
                'import os', 'import json', 'from os import system', 'from json import codecs',
                'from . import x', 'from re import *', 'class A: pass',
                body('return ().__class__.__base__.__subclasses__()'),
                body('return (x for x in ()).gi_frame'),
                body('return "{0.__class__}".format(params)'),
                body('return __builtins__'), body('yield 1'), body('global x'),
                body('return recipe.__globals__'),
                body('match params:\n        case dict(__class__=c): return c'),
                body('with params: pass'), body('pass', '@abs'),
                'def recipe(params, pendant, extra=1): pass',
                'def recipe(params): pass', 'async def recipe(params, pendant): pass',
                'print(1)\n' + body('pass'), '(' * 5000, 'x' * (sandbox.MAX_SOURCE + 1)):
            with self.subTest(source=source[:60]), self.assertRaises(sandbox.Refused):
                sandbox.check(source)

    def test_result_stays_inside_the_declaration(self):
        iri = '<https://example.org/a>'
        effect = {'command': 'example.notify', 'arguments': {}}
        good = {'propose': [(iri, iri, '"x"@en')], 'effects': [effect]}
        allowed = {'reach': 'act', 'effects': ['example.notify']}
        self.assertEqual(sandbox.checked_result(good, allowed)['effects'], [effect])
        for value, declaration in (
                (good, WRITE), (good, {'reach': 'read', 'effects': ['example.notify']}),
                (None, allowed), ({'propose': []}, allowed),
                ({'propose': [(iri, iri, '_:b')], 'effects': []}, allowed),
                ({'propose': [(iri, iri, '"a" . <x:y> <x:y> "b"')], 'effects': []}, allowed),
                ({'propose': [(iri, iri)], 'effects': []}, allowed),
                ({'propose': [], 'effects': [{'command': 'rm -rf', 'arguments': {}}]}, allowed)):
            with self.subTest(value=value), self.assertRaises(sandbox.Refused):
                sandbox.checked_result(value, declaration)


@unittest.skipUnless(CONFINED, 'the child confines itself on 64-bit Linux only')
class SubprocessTests(unittest.TestCase):
    def run_body(self, source, **limits):
        return host.run(source, {}, [['<x:a>', '<x:b>', '"c"']], WRITE, **limits)

    def test_example(self):
        case = json.loads((PROBE / 'case.json').read_text())
        outcome = host.run((PROBE / 'link_commits.py').read_text(), **case, timeout=20)
        self.assertEqual(outcome['status'], 'ok')
        self.assertEqual([f[2] for f in outcome['propose']],
                         ['<https://example.org/item/1>', '<https://example.org/item/2>'])
        self.assertEqual([e['arguments']['commit'] for e in outcome['effects']],
                         ['<https://example.org/commit/03>', '<https://example.org/commit/04>'])

    def test_every_allowed_import_loads_when_confined(self):
        lines = [f'from {m} import {n}' for m, names in sandbox.IMPORTS.items() for n in names]
        outcome = self.run_body(body("return {'propose': [], 'effects': []}", '\n'.join(lines)), timeout=20)
        self.assertEqual(outcome['status'], 'ok', outcome)

    def test_limits(self):
        self.assertEqual(self.run_body(body('while True: pass'))['status'], 'timeout')
        outcome = self.run_body(body("return 'x' * 10 ** 10"), timeout=20)
        self.assertEqual(outcome, {'status': 'failed', 'reason': 'MemoryError'})
        outcome = self.run_body(body('pendant[0] = 1'), timeout=20)
        self.assertEqual(outcome, {'status': 'failed', 'reason': 'TypeError'})

    def test_kernel_layer_holds_without_the_source_check(self):
        # Arbitrary Python after confine(), as if every rule in check() had failed.
        for attempt in ("open('/etc/hostname')", "open('/tmp/x', 'w')", 'socket.socket()',
                        'os.fork()', "os.execv('/bin/true', ['true'])", 'os.kill(os.getppid(), 0)'):
            code = f'import child, os, socket; child.confine(); {attempt}; os._exit(0)'
            done = subprocess.run([sys.executable, '-c', code], cwd=PROBE, capture_output=True, timeout=20)
            with self.subTest(attempt=attempt):
                self.assertEqual(done.returncode, -31, done.stderr)  # SIGSYS
        code = 'import child, os; child.confine(); os.write(1, b"ok"); os._exit(0)'
        done = subprocess.run([sys.executable, '-c', code], cwd=PROBE, capture_output=True, timeout=20)
        self.assertEqual((done.returncode, done.stdout), (0, b'ok'))


if __name__ == '__main__':
    unittest.main()
