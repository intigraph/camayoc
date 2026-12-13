"""Camayoc ships general agentic usage of the Quipu stack, not personal domains.

Personal, family and deployment-specific interfaces were removed from this
repository (see docs/public-scope-review.md). This test keeps them out: it
refuses an interface declaration, generated surface, device helper or fixture
directory for a domain on an explicit list of personal domains, and an
interface TOML that declares one of those domains under another file name.

The list is deliberately narrow. It names domains, not words, so general
features with similar vocabulary (agent jobs in packs/jobs, a generic
external CLI) are unaffected. Personal domains belong in a private extension
repository that declares its own interfaces; they never return here.
"""
from __future__ import annotations

import re
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# Domains that are personal by definition. Add to this list; never remove a
# name to admit a personal interface.
PERSONAL_DOMAINS = (
    'home', 'job', 'jobsearch', 'family', 'household', 'kids', 'christmas',
    'plex', 'media', 'fin', 'finance', 'print', 'resume', 'lifegraph',
)
_D = '|'.join(PERSONAL_DOMAINS)
PERSONAL_PATHS = tuple(re.compile(p) for p in (
    rf'^interfaces/({_D})\.(toml|commands\.ttl)$',
    rf'^camayoc_cli/data/({_D})\.shapes\.ttl$',
    rf'^camayoc_cli/({_D})_device\.py$',
    rf'^tests/fixtures/({_D})/',
))
SCANNED = ('interfaces', 'camayoc_cli', 'tests/fixtures')
WHY = ('personal interfaces live in a private extension repository, not in Camayoc '
       '(see docs/public-scope-review.md)')


def violations(paths, read=None):
    """Return a refusal per personal path, and per interface TOML naming a personal domain."""
    found = []
    for path in sorted(paths):
        if any(p.search(path) for p in PERSONAL_PATHS):
            found.append(f'{path}: {WHY}')
        elif read is not None and re.fullmatch(r'interfaces/[^/]+\.toml', path):
            name = tomllib.loads(read(path)).get('name')
            if name in PERSONAL_DOMAINS:
                found.append(f'{path}: declares personal domain {name!r}; {WHY}')
    return found


def tree_paths():
    for top in SCANNED:
        base = ROOT / top
        if base.is_dir():
            for path in base.rglob('*'):
                if path.is_file() and '__pycache__' not in path.parts:
                    yield path.relative_to(ROOT).as_posix()


class PublicScopeTests(unittest.TestCase):
    def test_the_repository_ships_no_personal_interface(self):
        found = violations(tree_paths(), read=lambda p: (ROOT / p).read_text())
        self.assertEqual([], found, '\n'.join(found))

    def test_each_removed_personal_surface_is_refused(self):
        for path in ('interfaces/home.toml', 'interfaces/home.commands.ttl',
                     'camayoc_cli/data/home.shapes.ttl', 'camayoc_cli/home_device.py',
                     'tests/fixtures/home/fake_device.py', 'interfaces/job.toml',
                     'interfaces/job.commands.ttl', 'camayoc_cli/data/job.shapes.ttl',
                     'interfaces/christmas.toml', 'interfaces/finance.toml'):
            with self.subTest(path=path):
                found = violations([path])
                self.assertEqual(1, len(found))
                self.assertIn('private extension', found[0])

    def test_a_personal_domain_under_another_file_name_is_refused(self):
        found = violations(['interfaces/gifts.toml'], read=lambda p: 'name = "family"\n')
        self.assertEqual(1, len(found))
        self.assertIn("declares personal domain 'family'", found[0])

    def test_general_paths_and_domains_pass(self):
        general = {
            'interfaces/brief.toml': 'name = "brief"\n',
            'interfaces/catalog.toml': 'name = "catalog"\nprivate = false\n',
            'interfaces/brief.commands.ttl': None,
            'packs/jobs/jobs.ttl': None,
            'scripts/repository_jobs.py': None,
            'tests/fixtures/interfaces/sample.toml': None,
            'camayoc_cli/data/agent-memory.shapes.ttl': None,
            'interfaces/homepage.toml': 'name = "homepage"\n',
            'camayoc_cli/routing.py': None,
        }
        self.assertEqual([], violations(general, read=lambda p: general[p]))


if __name__ == '__main__':
    unittest.main()
