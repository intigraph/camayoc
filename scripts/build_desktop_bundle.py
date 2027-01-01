#!/usr/bin/env python3
"""Stage a native PyInstaller cy directory and verified Quipu as an MCPB."""
import argparse
import hashlib
import re
import json
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
MCPB = ['npx', '--yes', '--package', '@anthropic-ai/mcpb@2.1.2', 'mcpb']


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cy-dir', type=Path, required=True)
    parser.add_argument('--quipu-server', type=Path, required=True)
    parser.add_argument('--quipu-version', help='Released store version (required for Windows)')
    parser.add_argument('--quipu-sha256', help='SHA256 of the verified store executable (required for Windows)')
    parser.add_argument('--arch', choices=['arm64', 'x64'], required=True)
    parser.add_argument('--platform', choices=['darwin', 'win32'], default='win32' if sys.platform == 'win32' else 'darwin')
    parser.add_argument('--signed-macos', action='store_true',
                        help='Preserve signed framework symlinks in the macOS ZIP archive')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    windows = args.platform == 'win32'
    if windows and args.signed_macos:
        parser.error('--signed-macos requires darwin')
    if windows and args.arch != 'x64':
        parser.error('Windows bundles require x64')
    executable = 'cy.exe' if windows else 'cy'
    server = 'quipu-server.exe' if windows else 'quipu-server'
    if not (args.cy_dir / executable).is_file() or not args.quipu_server.is_file():
        parser.error('native binaries are missing')
    if windows or args.quipu_version or args.quipu_sha256:
        if not args.quipu_version or not re.fullmatch(r'[0-9a-fA-F]{64}', args.quipu_sha256 or ''):
            parser.error('store version and a 64-digit SHA256 are required together')
        if hashlib.sha256(args.quipu_server.read_bytes()).hexdigest() != args.quipu_sha256.lower():
            parser.error('store executable SHA256 mismatch')
    version = json.loads((ROOT / '.claude-plugin/plugin.json').read_text())['version']
    args.output.mkdir(parents=True, exist_ok=True)
    stage = args.output / ('desktop-' + args.platform + '-' + args.arch)
    stage.mkdir()
    shutil.copytree(args.cy_dir, stage / 'server', symlinks=args.signed_macos)
    shutil.copy2(args.quipu_server, stage / 'server' / server)
    (stage / 'server' / server).chmod(0o755)
    (stage / 'manifest.json').write_text(json.dumps({
        'manifest_version': '0.3', 'name': 'camayoc-memory', 'version': version,
        'display_name': 'Camayoc Memory',
        'description': 'Private local decision and agent memory for Claude Desktop.',
        'author': {'name': 'Intigraph'}, 'license': 'Apache-2.0',
        'compatibility': {'platforms': [args.platform]},
        'server': {'type': 'binary', 'entry_point': 'server/' + executable,
                   'mcp_config': {'command': '${__dirname}/server/' + executable, 'args': ['desktop-mcp']}},
        'tools': [{'name': t['name'], 'description': t['description']} for t in
                  json.loads((ROOT / 'camayoc_cli/data/mcp-tools.json').read_text())['tools']],
    }, indent=2) + '\n')
    if args.quipu_version:
        (stage / 'quipu-source.json').write_text(json.dumps({
            'version': args.quipu_version, 'executable': 'server/' + server,
            'sha256': args.quipu_sha256.lower(),
        }, indent=2) + '\n')
    shutil.copy2(ROOT / 'LICENSE', stage / 'LICENSE')
    shutil.copy2(args.quipu_server.parent / 'LICENSE', stage / 'QUIPU-LICENSE')
    mcpb = [shutil.which('npx.cmd') or 'npx.cmd', *MCPB[1:]] if windows else MCPB
    subprocess.run([*mcpb, 'validate', str(stage / 'manifest.json')], check=True)
    artifact = args.output / f'camayoc-{version}-{"windows" if windows else "macos"}-{args.arch}.mcpb'
    if args.signed_macos:
        # Flattening Versions/Current changes the sealed framework layout.
        subprocess.run(['ditto', '-c', '-k', '--norsrc', str(stage), str(artifact)], check=True)
    else:
        subprocess.run([*mcpb, 'pack', str(stage), str(artifact)], check=True)
    # A legacy console encoding may lack characters of the path; the build is done.
    encoding = sys.stdout.encoding or 'utf-8'
    print(str(artifact).encode(encoding, 'backslashreplace').decode(encoding))


if __name__ == '__main__':
    main()
