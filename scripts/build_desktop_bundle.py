#!/usr/bin/env python3
"""Stage a native PyInstaller cy directory and verified Quipu as an MCPB."""
import argparse
import json
from pathlib import Path
import shutil
import subprocess

ROOT = Path(__file__).resolve().parents[1]
MCPB = ['npx', '--yes', '--package', '@anthropic-ai/mcpb@2.1.2', 'mcpb']


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cy-dir', type=Path, required=True)
    parser.add_argument('--quipu-server', type=Path, required=True)
    parser.add_argument('--arch', choices=['arm64', 'x64'], required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    version = json.loads((ROOT / '.claude-plugin/plugin.json').read_text())['version']
    args.output.mkdir(parents=True, exist_ok=True)
    stage = args.output / ('desktop-' + args.arch)
    stage.mkdir()
    shutil.copytree(args.cy_dir, stage / 'server')
    shutil.copy2(args.quipu_server, stage / 'server/quipu-server')
    (stage / 'server/quipu-server').chmod(0o755)
    (stage / 'manifest.json').write_text(json.dumps({
        'manifest_version': '0.3', 'name': 'camayoc-memory', 'version': version,
        'display_name': 'Camayoc Memory',
        'description': 'Private local decision and agent memory for Claude Desktop.',
        'author': {'name': 'Intigraph'}, 'license': 'Apache-2.0',
        'compatibility': {'platforms': ['darwin']},
        'server': {'type': 'binary', 'entry_point': 'server/cy',
                   'mcp_config': {'command': '${__dirname}/server/cy', 'args': ['desktop-mcp']}},
        'tools': [{'name': t['name'], 'description': t['description']} for t in
                  json.loads((ROOT / 'camayoc_cli/data/mcp-tools.json').read_text())['tools']],
    }, indent=2) + '\n')
    shutil.copy2(ROOT / 'LICENSE', stage / 'LICENSE')
    shutil.copy2(args.quipu_server.parent / 'LICENSE', stage / 'QUIPU-LICENSE')
    subprocess.run([*MCPB, 'validate', str(stage / 'manifest.json')], check=True)
    artifact = args.output / f'camayoc-{version}-macos-{args.arch}.mcpb'
    subprocess.run([*MCPB, 'pack', str(stage), str(artifact)], check=True)
    print(artifact)


if __name__ == '__main__':
    main()
