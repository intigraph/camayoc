"""Generate the synthetic test-only `sample` interface into a temporary data dir.

The shipped package declares no local-graph domain; the adapter is exercised
through this fixture so that no personal domain needs to live in the repository.
"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / 'tests/fixtures/interfaces'
sys.path.insert(0, str(ROOT / 'scripts'))
import interface_tools  # noqa: E402


def generate(folder: Path) -> Path:
    """Write shipped plus fixture interface surfaces under folder; return the root."""
    root = Path(folder) / 'generated'
    shutil.copytree(ROOT / 'vendor', root / 'vendor')
    (root / 'interfaces').mkdir(parents=True)
    for path in (ROOT / 'interfaces').glob('*.toml'):
        shutil.copy(path, root / 'interfaces')
    shutil.copy(FIXTURES / 'sample.toml', root / 'interfaces')
    (root / 'camayoc_cli/data').mkdir(parents=True)
    for path, data in interface_tools.generate(root).items():
        path.write_text(data)
    return root
