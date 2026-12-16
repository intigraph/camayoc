#!/usr/bin/env python3
"""Developer ID signing, notarization and Gatekeeper proof for macOS bundles.

Subcommands, in the order the desktop workflow runs them:

``mode``
    Decide from the environment whether this build signs. Every credential
    present means ``developer-id``; none present means ``ad-hoc``, unless
    ``REQUIRE_MACOS_NOTARIZATION=true``, which refuses. A partial set always
    refuses: a half-configured signer must not quietly ship ad-hoc code.
``sign``
    Sign every Mach-O file and framework under the given roots, innermost
    first, with the hardened runtime and a secure timestamp. Executables named
    with ``--executable`` are signed last and carry the entitlements.
``notarize``
    Submit a packed ``.mcpb`` (a zip archive) to the notary service, wait, and
    refuse anything but ``Accepted``. A bare binary cannot hold a stapled
    ticket, so Gatekeeper looks the ticket up online.
``verify``
    Unpack the ``.mcpb`` exactly as an installer would and prove each Mach-O
    still verifies strictly, is signed by Developer ID with the hardened runtime
    and a timestamp, and that Gatekeeper reports notarized Developer ID.
"""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

SIGNING_ENV = (
    'MACOS_DEVELOPER_ID_P12', 'MACOS_DEVELOPER_ID_P12_PASSWORD', 'MACOS_DEVELOPER_ID_IDENTITY',
    'APPLE_NOTARY_KEY', 'APPLE_NOTARY_KEY_ID', 'APPLE_NOTARY_ISSUER',
)
MACHO_MAGIC = {
    bytes.fromhex(m) for m in (
        'feedface', 'cefaedfe', 'feedfacf', 'cffaedfe',  # thin 32/64-bit, either endianness
        'cafebabe', 'bebafeca',  # universal
    )
}
GATEKEEPER_SOURCE = 'source=Notarized Developer ID'


def signing_mode(environ):
    present = [name for name in SIGNING_ENV if environ.get(name, '').strip()]
    required = environ.get('REQUIRE_MACOS_NOTARIZATION', '').strip().lower() == 'true'
    if len(present) == len(SIGNING_ENV):
        return 'developer-id'
    if present:
        missing = sorted(set(SIGNING_ENV) - set(present))
        raise ValueError('partial macOS signing configuration; missing ' + ', '.join(missing))
    if required:
        raise ValueError('REQUIRE_MACOS_NOTARIZATION is set but no signing credentials are configured')
    return 'ad-hoc'


def is_macho(path):
    if path.is_symlink() or not path.is_file():
        return False
    with path.open('rb') as handle:
        head = handle.read(8)
    if head[:4] not in MACHO_MAGIC:
        return False
    # Java class files share 0xcafebabe; a universal header counts architectures
    # (small), a class file stores its version there (45 and up).
    if head[:4] == bytes.fromhex('cafebabe'):
        return 0 < int.from_bytes(head[4:8], 'big') < 30
    return True


def signing_order(roots, executables=()):
    """Mach-O files, then frameworks, deepest first; named executables last."""
    executables = [Path(p) for p in executables]
    seen = {p.resolve() for p in executables}
    files, frameworks = [], []
    for root in roots:
        root = Path(root)
        candidates = [root] if root.is_file() else sorted(root.rglob('*'))
        for path in candidates:
            if path.resolve() in seen:
                continue
            if path.is_dir() and not path.is_symlink() and path.suffix == '.framework':
                seen.add(path.resolve())
                frameworks.append(path)
            elif is_macho(path):
                seen.add(path.resolve())
                files.append(path)
    depth = lambda p: (-len(p.parts), str(p))  # noqa: E731 - sort key
    return sorted(files, key=depth) + sorted(frameworks, key=depth) + executables


def codesign_command(path, identity, entitlements=None):
    command = ['codesign', '--force', '--sign', identity, '--options', 'runtime', '--timestamp']
    if entitlements:
        command += ['--entitlements', str(entitlements)]
    return command + [str(path)]


def sign(roots, executables, identity, entitlements, run=subprocess.run):
    executables = [Path(p) for p in executables]
    for path in signing_order(roots, executables):
        run(codesign_command(path, identity, entitlements if path in executables else None), check=True)


def notarize(mcpb, key, key_id, issuer, run=subprocess.run):
    with tempfile.TemporaryDirectory(prefix='notarize-') as temp:
        archive = Path(temp) / (Path(mcpb).stem + '.zip')
        archive.write_bytes(Path(mcpb).read_bytes())
        result = run(['xcrun', 'notarytool', 'submit', str(archive), '--key', key, '--key-id', key_id,
                      '--issuer', issuer, '--wait', '--timeout', '30m', '--output-format', 'json'],
                     capture_output=True, text=True)
    try:
        outcome = json.loads(result.stdout)
    except ValueError:
        raise ValueError('notary service gave no readable result: ' + result.stderr.strip()) from None
    if outcome.get('status') != 'Accepted':
        if outcome.get('id'):
            log = run(['xcrun', 'notarytool', 'log', outcome['id'], '--key', key, '--key-id', key_id,
                       '--issuer', issuer], capture_output=True, text=True)
            print(log.stdout, file=sys.stderr)
        raise ValueError('notarization not accepted: ' + str(outcome.get('status')))
    return outcome['id']


def check_signature(path, run=subprocess.run):
    run(['codesign', '--verify', '--strict', '--verbose=2', str(path)], check=True)
    details = run(['codesign', '--display', '--verbose=4', str(path)],
                  capture_output=True, text=True, check=True).stderr
    lines = details.splitlines()
    problems = []
    if not any(line.startswith('Authority=Developer ID Application:') for line in lines):
        problems.append('no Developer ID Application authority')
    if not any(line.startswith('Timestamp=') for line in lines):
        problems.append('no secure timestamp')
    if not any(line.startswith('CodeDirectory') and '(runtime)' in line for line in lines):
        problems.append('hardened runtime not enabled')
    if problems:
        raise ValueError(f'{path}: ' + '; '.join(problems))


def check_gatekeeper(path, run=subprocess.run):
    result = run(['spctl', '--assess', '--type', 'execute',
                  '--verbose=2', str(path)], capture_output=True, text=True)
    report = (result.stdout + result.stderr).strip()
    if result.returncode != 0 or GATEKEEPER_SOURCE not in report.splitlines():
        raise ValueError(f'{path}: Gatekeeper did not accept as notarized Developer ID: {report}')
    return report


def verify(mcpb, run=subprocess.run):
    with tempfile.TemporaryDirectory(prefix='verify-mcpb-') as temp:
        # ditto keeps symlinks and extended attributes, as an installer does.
        run(['ditto', '-x', '-k', str(mcpb), temp], check=True)
        root = Path(temp)
        manifest = json.loads((root / 'manifest.json').read_text())
        entry = root / manifest['server']['entry_point']
        binaries = signing_order([root / 'server'])
        if entry != root / 'server/cy':
            raise ValueError('expected manifest entry point server/cy')
        executables = (entry, root / 'server/quipu-server')
        for path in executables:
            if path not in binaries:
                raise ValueError(f'{path.relative_to(root)} missing or not Mach-O')
        for path in binaries:
            check_signature(path, run)
        # Gatekeeper judges what is launched: the entry point and the store it starts.
        for path in executables:
            print(check_gatekeeper(path, run))
        return [str(p.relative_to(root)) for p in binaries]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest='command', required=True)
    commands.add_parser('mode')
    signer = commands.add_parser('sign')
    signer.add_argument('roots', nargs='+', type=Path)
    signer.add_argument('--executable', action='append', default=[], type=Path)
    signer.add_argument('--entitlements', type=Path)
    notary = commands.add_parser('notarize')
    notary.add_argument('mcpb', type=Path)
    notary.add_argument('--key', type=Path, required=True)
    verifier = commands.add_parser('verify')
    verifier.add_argument('mcpb', type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == 'mode':
            print(signing_mode(os.environ))
        elif args.command == 'sign':
            sign(args.roots, args.executable, os.environ['MACOS_DEVELOPER_ID_IDENTITY'], args.entitlements)
        elif args.command == 'notarize':
            print(notarize(args.mcpb, str(args.key), os.environ['APPLE_NOTARY_KEY_ID'],
                           os.environ['APPLE_NOTARY_ISSUER']))
        else:
            for name in verify(args.mcpb):
                print('verified', name)
    except (ValueError, KeyError) as error:
        print('refused: ' + str(error), file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
