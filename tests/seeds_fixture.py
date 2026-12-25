"""A local Git source for the Seeds profile, so that tests need no network.

The copied profile is committed to a temporary repository, and a temporary
contract pins that commit. The resolver in `scripts/seed_profile.py` then runs
unchanged, including its Git object and checksum verification.
"""
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT/'tests/fixtures/seeds-profile'
CONTRACT = ROOT/'shapes/aegis/seeds-profile.json'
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


def profiles():
    """Resolve the copy through the real, verifying resolver."""
    spec = importlib.util.spec_from_file_location('seed_profile', ROOT/'scripts/seed_profile.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    with tempfile.TemporaryDirectory() as directory:
        contract, env = checkout(directory)
        with patch.object(module, 'CONTRACT', contract), patch.dict(os.environ, env):
            return module.profiles(source=env['CAMAYOC_SEEDS_SOURCE'])
