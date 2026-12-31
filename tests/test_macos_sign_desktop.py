"""Developer ID signing decides honestly, signs inside-out and refuses weak proofs."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import yaml

from scripts import macos_sign_desktop as signer

ROOT = Path(__file__).resolve().parents[1]
FULL = {name: 'value' for name in signer.SIGNING_ENV}
THIN64 = bytes.fromhex('cffaedfe') + b'\0' * 28
GOOD_DISPLAY = '\n'.join([
    'Executable=/x/server/cy',
    'CodeDirectory v=20500 size=100 flags=0x10000(runtime) hashes=1+7 location=embedded',
    'Authority=Developer ID Application: Example (TEAM123456)',
    'Authority=Developer ID Certification Authority',
    'Authority=Apple Root CA',
    'Timestamp=Dec 16, 2026 at 05:00:00',
])


class Result:
    def __init__(self, stdout='', stderr='', returncode=0):
        self.stdout, self.stderr, self.returncode = stdout, stderr, returncode


class Mode(unittest.TestCase):
    def test_all_credentials_sign(self):
        self.assertEqual(signer.signing_mode(FULL), 'developer-id')
        self.assertEqual(signer.signing_mode({**FULL, 'REQUIRE_MACOS_NOTARIZATION': 'true'}), 'developer-id')

    def test_no_credentials_is_ad_hoc_unless_required(self):
        self.assertEqual(signer.signing_mode({}), 'ad-hoc')
        self.assertEqual(signer.signing_mode({name: ' ' for name in signer.SIGNING_ENV}), 'ad-hoc')
        with self.assertRaisesRegex(ValueError, 'REQUIRE_MACOS_NOTARIZATION'):
            signer.signing_mode({'REQUIRE_MACOS_NOTARIZATION': 'true'})

    def test_partial_credentials_refuse(self):
        for name in signer.SIGNING_ENV:
            partial = {k: v for k, v in FULL.items() if k != name}
            with self.subTest(missing=name), self.assertRaisesRegex(ValueError, name):
                signer.signing_mode(partial)

    def test_cli_exit_status(self):
        env = {k: v for k, v in os.environ.items() if k not in signer.SIGNING_ENV}
        script = str(ROOT / 'scripts/macos_sign_desktop.py')
        ok = subprocess.run(['python3', script, 'mode'], env=env, capture_output=True, text=True)
        self.assertEqual((ok.returncode, ok.stdout.strip()), (0, 'ad-hoc'))
        env['APPLE_NOTARY_KEY_ID'] = 'only-one'
        refused = subprocess.run(['python3', script, 'mode'], env=env, capture_output=True, text=True)
        self.assertEqual(refused.returncode, 1)
        self.assertIn('partial', refused.stderr)


class Order(unittest.TestCase):
    def layout(self, root):
        cy = root / 'cy'
        framework = cy / '_internal' / 'Python.framework'
        (framework / 'Versions' / '3.11').mkdir(parents=True)
        (framework / 'Versions' / '3.11' / 'Python').write_bytes(THIN64)
        (framework / 'Versions' / 'Current').symlink_to('3.11')
        (framework / 'Python').symlink_to('Versions/Current/Python')
        (cy / '_internal' / 'lib-dynload').mkdir()
        (cy / '_internal' / 'lib-dynload' / '_ssl.so').write_bytes(bytes.fromhex('cafebabe00000002') + b'\0' * 24)
        (cy / '_internal' / 'base_library.zip').write_bytes(b'PK\3\4')
        (cy / '_internal' / 'Thing.class').write_bytes(bytes.fromhex('cafebabe00000034'))
        (cy / 'cy').write_bytes(THIN64)
        store = root / 'quipu-server'
        store.write_bytes(THIN64)
        return cy, framework, store

    def test_inside_out_and_executables_last(self):
        with tempfile.TemporaryDirectory() as tmp:
            cy, framework, store = self.layout(Path(tmp))
            order = signer.signing_order([cy, store], [cy / 'cy'])
            names = [str(p.relative_to(tmp)) for p in order]
            self.assertEqual(names, [
                'cy/_internal/Python.framework/Versions/3.11/Python',
                'cy/_internal/lib-dynload/_ssl.so',
                'quipu-server',
                'cy/_internal/Python.framework',
                'cy/cy',
            ])

    def test_sign_passes_runtime_timestamp_and_entitlements_only_to_executables(self):
        with tempfile.TemporaryDirectory() as tmp:
            cy, framework, store = self.layout(Path(tmp))
            calls = []
            signer.sign([cy, store], [cy / 'cy'], 'Developer ID Application: X', Path('e.plist'),
                        run=lambda command, check: calls.append(command))
            self.assertEqual(len(calls), 5)
            for command in calls:
                self.assertEqual(command[:7], ['codesign', '--force', '--sign', 'Developer ID Application: X',
                                               '--options', 'runtime', '--timestamp'])
            self.assertEqual([c[-1] for c in calls if '--entitlements' in c], [str(cy / 'cy')])


class Notarize(unittest.TestCase):
    def run_with(self, outcome):
        calls = []

        def run(command, **_):
            calls.append(command)
            if command[2] == 'submit':
                self.assertTrue(command[3].endswith('.zip'))
                self.assertIn('--wait', command)
                return Result(stdout=outcome)
            return Result(stdout='log')
        with tempfile.TemporaryDirectory() as tmp:
            mcpb = Path(tmp) / 'camayoc-1-macos-arm64.mcpb'
            mcpb.write_bytes(b'PK')
            return signer.notarize(mcpb, 'k.p8', 'KEY', 'ISSUER', run=run), calls

    def test_accepted(self):
        identifier, calls = self.run_with(json.dumps({'id': 'abc', 'status': 'Accepted'}))
        self.assertEqual(identifier, 'abc')
        self.assertEqual(len(calls), 1)

    def test_rejections_refuse(self):
        for outcome in (json.dumps({'id': 'abc', 'status': 'Invalid'}), json.dumps({}), 'not json'):
            with self.subTest(outcome=outcome), self.assertRaises(ValueError):
                self.run_with(outcome)


class Verify(unittest.TestCase):
    def test_signature_requirements(self):
        def runner(display):
            return lambda command, **_: Result(stderr=display)
        signer.check_signature(Path('cy'), run=runner(GOOD_DISPLAY))
        for weak, reason in (
                (GOOD_DISPLAY.replace('Developer ID Application', 'Apple Development'), 'Developer ID'),
                (GOOD_DISPLAY.replace('Timestamp=', 'Signed Time='), 'timestamp'),
                (GOOD_DISPLAY.replace('flags=0x10000(runtime)', 'flags=0x2(adhoc)'), 'hardened runtime'),
                ('Signature=adhoc\nCodeDirectory v=20400 flags=0x20002(adhoc,linker-signed)', 'Developer ID')):
            with self.subTest(reason=reason), self.assertRaisesRegex(ValueError, reason):
                signer.check_signature(Path('cy'), run=runner(weak))

    def test_notarization_requires_ticket_even_if_spctl_accepts(self):
        def run(command, **options):
            if command[0] == 'spctl':
                return Result(stderr='cy: accepted\nsource=Notarized Developer ID\n')
            self.assertEqual(command, ['codesign', '--verify', '--strict', '--check-notarization',
                                       '-R=notarized', '--verbose=2', 'cy'])
            self.assertTrue(options['check'])
            raise subprocess.CalledProcessError(3, command, stderr='cy: test-requirement: failed')

        with patch('builtins.print'), self.assertRaises(subprocess.CalledProcessError):
            signer.check_notarization(Path('cy'), run=run)

    def test_verify_checks_unpacked_entry_point_and_store(self):
        def run(command, **_):
            if command[0] == 'ditto':
                root = Path(command[-1])
                (root / 'server' / '_internal').mkdir(parents=True)
                (root / 'server' / 'cy').write_bytes(THIN64)
                (root / 'server' / 'quipu-server').write_bytes(THIN64)
                (root / 'server' / '_internal' / 'lib.dylib').write_bytes(THIN64)
                (root / 'manifest.json').write_text(json.dumps({'server': {'entry_point': 'server/cy'}}))
                return Result()
            calls.append(command)
            if command[0] == 'spctl':
                self.assertEqual(command[:-1], ['spctl', '--assess', '--type', 'execute', '--verbose=2'])
                return Result(stderr='rejected (the code is valid but does not seem to be an app)',
                              returncode=3)
            return Result(stderr=GOOD_DISPLAY)
        calls = []
        with patch('builtins.print'):
            names = signer.verify(Path('x.mcpb'), run=run)
        self.assertEqual(sorted(names), ['server/_internal/lib.dylib', 'server/cy', 'server/quipu-server'])
        assessed = [Path(c[-1]).name for c in calls if c[0] == 'spctl']
        self.assertEqual(assessed, ['cy', 'quipu-server'])
        tickets = [Path(c[-1]).name for c in calls if '-R=notarized' in c and '--check-notarization' in c]
        self.assertEqual(tickets, assessed)
        self.assertEqual(sum(1 for c in calls if c[:2] == ['codesign', '--verify']), 5)


    def test_missing_executable_refuses_before_assessment(self):
        for missing in ('cy', 'quipu-server'):
            def unpack(command, **_):
                self.assertEqual(command[:3], ['ditto', '-x', '-k'])
                root = Path(command[-1])
                (root / 'server').mkdir()
                for name in ('cy', 'quipu-server'):
                    if name != missing:
                        (root / 'server' / name).write_bytes(THIN64)
                (root / 'manifest.json').write_text(json.dumps({'server': {'entry_point': 'server/cy'}}))

            with self.subTest(missing=missing), self.assertRaisesRegex(ValueError, f'server/{missing} missing'):
                signer.verify(Path('x.mcpb'), run=unpack)


class Workflows(unittest.TestCase):
    def test_release_lists_bundles_in_sha256sums_before_publishing(self):
        release = yaml.safe_load((ROOT / '.github/workflows/release.yml').read_text())['jobs']
        self.assertNotIn('secrets', release['desktop'])
        script = release['publish']['steps'][-1]['run']
        append = script.index('desktop-windows-x64.sha256 | tr -d')
        self.assertLess(append, script.rindex('sha256sum -c SHA256SUMS'))
        self.assertLess(script.rindex('sha256sum -c SHA256SUMS'), script.index('gh release create'))

    BUNDLES = {'desktop-arm64.sha256': 'a-macos-arm64.mcpb',
               'desktop-x64.sha256': 'a-macos-x64.mcpb',
               'desktop-windows-x64.sha256': 'a-windows-x64.mcpb'}

    def release_files(self, root):
        """Write a synthetic source archive, three bundles and their receipts."""
        def digest(name):
            return subprocess.run(['sha256sum', name], cwd=root, check=True,
                                  capture_output=True, text=True).stdout
        for receipt, name in self.BUNDLES.items():
            (root / name).write_bytes(name.encode())
            line = digest(name)
            (root / receipt).write_text(line.replace('\n', '\r\n') if 'windows' in receipt else line)
        (root / 'src.tar.gz').write_bytes(b'src')
        (root / 'SHA256SUMS').write_text(digest('src.tar.gz'))

    def merge_checksums(self, root):
        """Run only the publish job's local merge, check and count lines."""
        script = yaml.safe_load((ROOT / '.github/workflows/release.yml').read_text())['jobs']['publish']['steps'][-1]['run']
        lines = script.splitlines()
        start = next(i for i, line in enumerate(lines) if 'tr -d' in line)
        merge = 'set -euo pipefail\n' + '\n'.join(lines[start:start + 3])
        return subprocess.run(['bash', '-c', merge], cwd=root, capture_output=True, text=True,
                              env=dict(os.environ, LC_ALL='C'))

    def test_release_checksum_merge_offline(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.release_files(root)
            self.assertEqual(self.merge_checksums(root).returncode, 0)
            sums = (root / 'SHA256SUMS').read_text()
            self.assertNotIn('\r', sums)
            self.assertEqual(len(sums.splitlines()), 4)
            (root / 'a-macos-x64.mcpb').write_bytes(b'tampered')
            (root / 'SHA256SUMS').write_text('')
            self.assertNotEqual(self.merge_checksums(root).returncode, 0)

    def test_release_checksum_merge_refuses_a_missing_platform_receipt(self):
        for missing in self.BUNDLES:
            with self.subTest(missing=missing), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                self.release_files(root)
                source_sums = (root / 'SHA256SUMS').read_text()
                self.assertEqual(self.merge_checksums(root).returncode, 0)
                # Same intact bundles, one receipt fewer: only coverage is partial.
                (root / 'SHA256SUMS').write_text(source_sums)
                (root / missing).unlink()
                self.assertNotEqual(self.merge_checksums(root).returncode, 0)

    def test_release_checksum_merge_refuses_a_receipt_without_its_bundle(self):
        for missing in self.BUNDLES.values():
            with self.subTest(missing=missing), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                self.release_files(root)
                (root / missing).unlink()
                self.assertTrue(all((root / name).is_file() for name in self.BUNDLES))
                result = self.merge_checksums(root)
                self.assertNotEqual(result.returncode, 0)
                # The source archive and the other bundles still verify.
                self.assertEqual(
                    {line for line in result.stdout.splitlines() if line.endswith(': OK')},
                    {f'{name}: OK' for name in ('src.tar.gz', *self.BUNDLES.values()) if name != missing})
                # GNU also prints "FAILED open or read"; the macOS sha256sum reports
                # an absent file only as an open error on stderr.
                self.assertIn(f'{missing}: No such file or directory', result.stderr)

    def test_pull_request_skips_every_secret_even_with_full_credentials(self):
        workflow = yaml.safe_load((ROOT / '.github/workflows/desktop-bundle.yml').read_text())
        bundle = workflow['jobs']['bundle']
        self.assertEqual(bundle['environment'],
                         "${{ github.event_name == 'pull_request' && 'desktop-proof' || 'macos-release' }}")
        self.assertNotIn('secrets.', str(bundle.get('env', {})))
        self.assertEqual(signer.signing_mode(FULL), 'developer-id')
        guarded = set()
        for step in bundle['steps']:
            if 'secrets.' in str(step):
                guard = "github.event_name != 'pull_request'"
                self.assertIn(step.get('if'), (guard, guard + " && steps.signing.outputs.mode == 'developer-id'"))
                guarded.update(set(step['env']) & FULL.keys())
        self.assertEqual(guarded, set(FULL))
        receipt = next(s for s in bundle['steps'] if s.get('name') == 'Record checksum and signing state')
        self.assertEqual(receipt['env']['MODE'],
                         "${{ github.event_name == 'pull_request' && 'ad-hoc' || steps.signing.outputs.mode }}")

    def test_notary_failure_removes_decoded_key(self):
        workflow = yaml.safe_load((ROOT / '.github/workflows/desktop-bundle.yml').read_text())
        script = next(s['run'] for s in workflow['jobs']['bundle']['steps']
                      if 'notary.p8' in s.get('run', ''))
        with tempfile.TemporaryDirectory() as tmp:
            stub = 'python() { test -s "$RUNNER_TEMP/notary.p8" || exit 2; return 42; }\n'
            result = subprocess.run(['bash', '-c', stub + script], cwd=tmp,
                                    env=dict(os.environ, RUNNER_TEMP=tmp, APPLE_NOTARY_KEY='dGVzdA=='))
            self.assertEqual(result.returncode, 42)
            self.assertFalse((Path(tmp) / 'notary.p8').exists())

    def test_desktop_signs_before_pack_and_verifies_after(self):
        workflow = yaml.safe_load((ROOT / '.github/workflows/desktop-bundle.yml').read_text())
        self.assertNotIn('secrets', workflow[True]['workflow_call'])
        names = [step.get('name', '') for step in workflow['jobs']['bundle']['steps']]
        order = [names.index(n) for n in (
            'Decide Developer ID signing', 'Sign frozen cy and native store with Developer ID',
            'Validate, pack and prove manifest launch in clean HOME',
            'Notarize and verify both unpacked executables',
            'Record checksum and signing state')]
        self.assertEqual(order, sorted(order))


if __name__ == '__main__':
    unittest.main()
