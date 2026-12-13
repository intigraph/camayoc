"""Served-vs-packaged drift of camayoc's stored queries, and the registration that clears it.

`cy init` registers every packaged query, but nothing re-registers them after an
upgrade, so a store keeps serving the definitions of whichever camayoc last ran
init. `check` compares each packaged query (resolved exactly as init resolves it)
with what the store serves: present, and the same template, params, dataset and
description. `sync` loads only the queries that are missing or different, then
checks again. Neither touches a stored query camayoc does not package.

`--source DIR` compares with (or registers) the `queries/*.json` of a camayoc
checkout instead of the installed package. Checking a checkout of main measures
drift from main itself: an installed camayoc that is behind main checks clean
against its own package, and that is the silent staleness this exists to show.

The gauge file says how many are missing and how many differ. A check that
could not read the store, or the source, writes success 0 and NO drift values:
that is UNKNOWN, never zero.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import json
import os
import sys
from pathlib import Path
import tempfile
import time

from . import planes, quipu, query_manifest

RESOURCES = Path(__file__).parent / 'data/init-resources.json'
FIELDS = ('template', 'params', 'dataset', 'description')


def packaged(resources: dict | None = None, plane_ns: str | None = None) -> dict[str, dict]:
    """Every packaged stored query, by name, resolved as `cy init` resolves it.

    `plane_ns` (default: the configured CAMAYOC_PLANE_NS) fixes the records-plane
    default of the cost queries. The registering sync and every check of the same
    store must use the same namespace, or the cost queries read as drift forever.
    """
    if resources is None:
        resources = json.loads(RESOURCES.read_text(encoding='utf-8'))
    out = {}
    for path, text in sorted(resources.items()):
        if path.startswith('queries/'):
            manifest = query_manifest.resolve(json.loads(text), plane_ns)
            out[manifest['name']] = manifest
    return out


class SourceError(quipu.QuipuError):
    """The checkout named as the source could not be read; drift is unknown."""


def source_resources(root) -> dict[str, str]:
    """`queries/*.json` of a camayoc checkout, keyed as init-resources keys them.

    Refuses a checkout with no query files, a file that is not a JSON query
    manifest, or two files naming the same query: comparing against a partial
    or ambiguous source would report a wrong drift count with confidence.
    """
    directory = Path(root) / 'queries'
    files = sorted(directory.glob('*.json')) if directory.is_dir() else []
    if not files:
        raise SourceError(f'{directory} holds no query manifests; drift unknown')
    out, names = {}, {}
    for path in files:
        try:
            text = path.read_text(encoding='utf-8')
            manifest = json.loads(text)
            name = manifest['name']
            if not isinstance(name, str) or not isinstance(manifest['template'], str):
                raise TypeError
        except (OSError, ValueError, KeyError, TypeError):
            raise SourceError(f'{path} is not a readable query manifest; drift unknown') from None
        if name in names:
            raise SourceError(f'{path.name} and {names[name]} both define {name}; drift unknown')
        names[name] = path.name
        out[f'queries/{path.name}'] = text
    return out


def _params(params) -> list[tuple]:
    """Params as the store reports them: kind under `type`, absent default as None."""
    return [(p['name'], p.get('type') or p.get('kind'), bool(p.get('required')),
             p.get('default'), p.get('description') or '') for p in params or []]


def _shape(entry: dict, template: str | None) -> dict:
    return {'template': template, 'params': _params(entry.get('params')),
            'dataset': entry.get('dataset'), 'description': entry.get('description') or ''}


@dataclass
class Report:
    checked: int = 0
    plane_ns: str = ''
    missing: list[str] = field(default_factory=list)
    differ: dict[str, list[str]] = field(default_factory=dict)
    source: str = 'packaged'

    @property
    def clean(self) -> bool:
        return not self.missing and not self.differ

    def as_json(self) -> dict:
        return {'checked': self.checked, 'plane_ns': self.plane_ns, 'source': self.source,
                'missing': self.missing, 'differ': self.differ}


def _served(client) -> dict[str, dict]:
    listed = client._request('/queries', {'action': 'list'})
    if not isinstance(listed, dict) or not isinstance(listed.get('queries'), list):
        raise quipu.QuipuError('/queries list returned no query list; drift unknown')
    served = {}
    for entry in listed['queries']:
        if not isinstance(entry, dict) or not isinstance(entry.get('name'), str):
            raise quipu.QuipuError('/queries list returned an entry without a name; drift unknown')
        served[entry['name']] = entry
    return served


class Unread(quipu.QuipuError):
    """The store's answer could not be read; drift is unknown."""


def _guarded(step):
    """Run one check/sync step; any malformed answer is an unread store, never drift."""
    try:
        return step()
    except quipu.QuipuError:
        raise
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise Unread(f'unreadable /queries answer ({type(exc).__name__}); drift unknown') from None


def _check(client, expected: dict[str, dict], plane_ns: str) -> Report:
    served = _served(client)
    report = Report(checked=len(expected), plane_ns=plane_ns)
    for name, manifest in sorted(expected.items()):
        if name not in served:
            report.missing.append(name)
            continue
        got = client._request('/queries', {'action': 'get', 'name': name})
        if not isinstance(got, dict) or not isinstance(got.get('template'), str):
            raise Unread(f'/queries get {name} returned no template; drift unknown')
        want = _shape(manifest, manifest['template'])
        have = _shape(got.get('query') or served[name], got['template'])
        fields = [f for f in FIELDS if want[f] != have[f]]
        if fields:
            report.differ[name] = fields
    return report


def check(client, expected: dict[str, dict] | None = None, plane_ns: str | None = None) -> Report:
    """Compare the packaged queries with the served ones. Raises QuipuError on any unread answer."""
    plane_ns = plane_ns or planes.plane_ns()
    expected = packaged(plane_ns=plane_ns) if expected is None else expected
    return _guarded(lambda: _check(client, expected, plane_ns))


def sync(client, expected: dict[str, dict] | None = None,
         plane_ns: str | None = None) -> tuple[list[str], Report]:
    """Load the missing and differing queries, then check again. Returns (loaded, after)."""
    plane_ns = plane_ns or planes.plane_ns()
    expected = packaged(plane_ns=plane_ns) if expected is None else expected
    before = check(client, expected, plane_ns)
    loaded = []
    for name in [*before.missing, *before.differ]:
        result = _guarded(lambda name=name: client._request('/queries', expected[name]))
        if not isinstance(result, dict) or result.get('error') or result.get('loaded') != name:
            raise Unread(f'/queries load {name} was not confirmed; registration unproved')
        loaded.append(name)
    return sorted(loaded), check(client, expected, plane_ns)


def gauge_text(report: Report | None, now: float | None = None) -> str:
    now = time.time() if now is None else now
    lines = [
        '# HELP camayoc_stored_query_drift_check_success 1 if the last drift check read the store, else 0 (drift unknown).',
        '# TYPE camayoc_stored_query_drift_check_success gauge',
        f'camayoc_stored_query_drift_check_success {0 if report is None else 1}',
        '# HELP camayoc_stored_query_drift_check_timestamp_seconds When the last drift check ran.',
        '# TYPE camayoc_stored_query_drift_check_timestamp_seconds gauge',
        f'camayoc_stored_query_drift_check_timestamp_seconds {now:.0f}',
    ]
    if report is not None:
        lines += [
            '# HELP camayoc_stored_queries Packaged camayoc stored queries, by served state.',
            '# TYPE camayoc_stored_queries gauge',
            f'camayoc_stored_queries{{state="missing"}} {len(report.missing)}',
            f'camayoc_stored_queries{{state="differ"}} {len(report.differ)}',
            f'camayoc_stored_queries{{state="packaged"}} {report.checked}',
            '# HELP camayoc_stored_query_drift_plane_info Plane namespace the packaged queries were resolved for.',
            '# TYPE camayoc_stored_query_drift_plane_info gauge',
            f'camayoc_stored_query_drift_plane_info{{plane_ns="{report.plane_ns}"}} 1',
            '# HELP camayoc_stored_query_drift_source_info What the served queries were compared with: packaged or checkout.',
            '# TYPE camayoc_stored_query_drift_source_info gauge',
            f'camayoc_stored_query_drift_source_info{{source="{report.source}"}} 1',
        ]
    return '\n'.join(lines) + '\n'


def write_textfile(path: Path, text: str) -> None:
    """Atomically replace `path`, staging beside it so the collector never reads half a file."""
    path = Path(path)
    fd, staged = tempfile.mkstemp(dir=path.parent, prefix=f'.{path.name}.', suffix='.tmp')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as out:
            out.write(text)
        os.chmod(staged, 0o644)
        os.replace(staged, path)
    except BaseException:
        Path(staged).unlink(missing_ok=True)
        raise


def run(action: str, *, textfile: str | None = None, as_json: bool = False, client=None,
        plane_ns: str | None = None, source: str | None = None) -> int:
    """`cy queries check|sync`. Exit 0 clean, 1 drift remains, 3 store or source unread (unknown)."""
    loaded: list[str] = []
    try:
        plane_ns = plane_ns or planes.plane_ns()
        expected = None
        if source is not None:
            expected = packaged(source_resources(source), plane_ns)
        client = client or quipu.Client()
        if action == 'sync':
            loaded, report = sync(client, expected, plane_ns)
        else:
            report = check(client, expected, plane_ns)
        report.source = 'packaged' if source is None else 'checkout'
    except quipu.QuipuError as exc:
        if textfile:
            write_textfile(Path(textfile), gauge_text(None))
        print(f'camayoc: stored-query {action}: {exc}', file=sys.stderr)
        return 3
    if textfile:
        write_textfile(Path(textfile), gauge_text(report))
    if as_json:
        print(json.dumps({**report.as_json(), 'loaded': loaded}, indent=2, sort_keys=True))
    else:
        if loaded:
            print(f'loaded {len(loaded)}: {", ".join(loaded)}')
        print(f'{report.checked} {report.source} (plane {report.plane_ns}); '
              f'{len(report.missing)} missing, {len(report.differ)} differ')
        for name in report.missing:
            print(f'  missing  {name}')
        for name, fields in sorted(report.differ.items()):
            print(f'  differ   {name} ({", ".join(fields)})')
    return 0 if report.clean else 1
