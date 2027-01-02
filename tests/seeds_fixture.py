"""A local Git source for the Seeds profile, so that tests need no network.

The copied profile is committed to a temporary repository, and a temporary
contract pins that commit. The resolver in `scripts/seed_profile.py` then runs
unchanged, including its Git object and checksum verification.

Run `python tests/seeds_fixture.py <seeds-checkout>` (needs rdflib) to refresh
the copy after the pin in `shapes/aegis/seeds-profile.json` moves.
"""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT/'tests/fixtures/seeds-profile'
CONTRACT = ROOT/'shapes/aegis/seeds-profile.json'
HEADER = ('# Test copy of the public intigraph/seeds profile, upstream comments removed. '
          'See README.md.\n')
# Run the script in a child process against the temporary contract (argv[1]).
EXAMPLES_PENDANT = f'''
import sys
from pathlib import Path
sys.path.insert(0, {str(ROOT/'scripts')!r})
import seed_profile, examples_pendant
seed_profile.CONTRACT = Path(sys.argv[1])
raise SystemExit(examples_pendant.main(sys.argv[2:]))
'''


def checkout(directory):
    """Commit the copy under `directory`; return its contract and environment."""
    root = Path(directory)/'seeds'
    (root/'shapes').mkdir(parents=True)
    shutil.copy(FIXTURE/'seeds.shapes.ttl', root/'shapes/seeds.shapes.ttl')
    # The resolver verifies the admission profile but does not return it.
    (root/'shapes/quipu-gate.shapes.ttl').write_text('<urn:gate> <urn:p> <urn:o> .\n')
    env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}

    def git(*args):
        return subprocess.check_output(
            ['git', '-C', str(root), '-c', 'user.name=Example',
             '-c', 'user.email=tester@example.org', '-c', 'commit.gpgsign=false', *args],
            env=env, text=True).strip()

    git('init', '-q', '--object-format=sha1')
    git('add', 'shapes')
    git('commit', '-qm', 'fixture')
    contract = Path(directory)/'seeds-profile.json'
    contract.write_text(json.dumps({**json.loads(CONTRACT.read_text()),
                                    'commit': git('rev-parse', 'HEAD')}))
    return contract, {**env, 'CAMAYOC_SEEDS_SOURCE': str(root),
                      'CAMAYOC_SEEDS_GIT': str(root)}


def plugin_root(directory):
    """Build a plugin root whose contract pins the local copy; return it and its environment.

    `scripts` and `shapes` are real copies: the resolver finds its contract from
    its own resolved path, so a link would lead back to the public pin.
    """
    contract, env = checkout(directory)
    root = Path(directory)/'plugin'
    root.mkdir()
    copied = ('scripts', 'shapes')
    for name in copied:
        shutil.copytree(ROOT/name, root/name, ignore=shutil.ignore_patterns('__pycache__'))
    for entry in ROOT.iterdir():
        if entry.name not in copied and not entry.name.startswith('.'):
            (root/entry.name).symlink_to(entry)
    shutil.copy(contract, root/CONTRACT.relative_to(ROOT))
    return root, {**env, 'CLAUDE_PLUGIN_ROOT': str(root)}


def binding(commit, copy):
    """Tie the copy's bytes to the commit it came from, so neither moves alone."""
    return hashlib.sha256(commit.encode() + b'\n' + copy).hexdigest()


def refresh(seeds, fixture=FIXTURE, contract=CONTRACT):
    """Rewrite the copy and its binding from the pinned commit in a Seeds checkout."""
    from rdflib import Graph
    from rdflib.compare import isomorphic
    pin = json.loads(Path(contract).read_text())
    path = 'shapes/seeds.shapes.ttl'
    upstream = subprocess.check_output(
        ['git', '-C', str(seeds), 'show', f"{pin['commit']}:{path}"], text=True)
    kept = ''.join(line for line in upstream.splitlines(keepends=True)
                   if not line.lstrip().startswith('#'))
    copy = HEADER + re.sub(r'\n{3,}', '\n\n', kept).lstrip('\n')
    if not isomorphic(Graph().parse(data=upstream, format='turtle'),
                      Graph().parse(data=copy, format='turtle')):
        raise ValueError('removing comment lines changed the Seeds profile triples')
    (Path(fixture)/'seeds.shapes.ttl').write_text(copy)
    (Path(fixture)/'source.json').write_text(json.dumps({
        'repository': pin['repository'], 'commit': pin['commit'], 'path': path,
        'commit_and_copy_sha256': binding(pin['commit'], copy.encode())}, indent=2) + '\n')


def profiles():
    """Resolve the copy through the real, verifying resolver."""
    spec = importlib.util.spec_from_file_location('seed_profile', ROOT/'scripts/seed_profile.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    with tempfile.TemporaryDirectory() as directory:
        contract, env = checkout(directory)
        with patch.object(module, 'CONTRACT', contract), patch.dict(os.environ, env):
            return module.profiles(source=env['CAMAYOC_SEEDS_SOURCE'])


if __name__ == '__main__':
    refresh(sys.argv[1])
