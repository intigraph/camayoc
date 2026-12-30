"""Provision working memory; no successful readiness claim without a gate verdict."""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import sqlite3
import subprocess
import time
from urllib.parse import urlsplit

from . import memory, planes, quipu, query_manifest


def ensure_server(client, project, start=None):
    """Start a loopback store unless one answers. `start(argv, cwd, log)` replaces a detached server."""
    try:
        client.health(timeout=2)
        return
    except quipu.TimedOut:
        raise  # A timeout cannot establish that this endpoint is unowned.
    except quipu.Unreachable:
        pass
    endpoint = urlsplit(client.base)
    if (endpoint.scheme != 'http' or endpoint.hostname not in ('localhost', '127.0.0.1')
            or endpoint.username or endpoint.password or endpoint.path not in ('', '/')
            or endpoint.query or endpoint.fragment):
        raise quipu.QuipuError('Start the remote store separately; init starts only loopback stores.')
    if endpoint.port is None:
        raise quipu.QuipuError('Set an explicit port in QUIPU_SERVER before init starts a local store.')
    binary = os.environ.get('QUIPU_SERVER_BIN') or shutil.which('quipu-server')
    if not binary:
        raise quipu.QuipuError('Install quipu-server, then run cy init again.')
    config = project / '.bobbin/config.toml'
    state = project / '.quipu'
    if config.parent.is_symlink() or state.is_symlink() or config.is_symlink():
        raise quipu.QuipuError('Local configuration and state must not be symlinks.')
    port = endpoint.port
    with socket.socket() as listener:
        listener.bind(('127.0.0.1', port))
    if not config.exists():
        if state.exists():
            raise quipu.QuipuError('Existing local state has no configuration; preserve it and configure the server.')
        bearer = quipu.token()
        if not bearer:
            path = Path(os.environ.get('QUIPU_AUTH_TOKEN_FILE') or Path.home() / '.config/quipu/token')
            if os.environ.get('QUIPU_AUTH_TOKEN_FILE') or path.exists() or path.is_symlink():
                raise quipu.QuipuError('Configured credential is empty; repair it before init.')
            if any(p.is_symlink() for p in path.parents):
                raise quipu.QuipuError('Credential directories must not be symlinks.')
            path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
            bearer = secrets.token_urlsafe(32)
            with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o400), 'w') as out:
                out.write(bearer + '\n')
        ignore = project / '.gitignore'
        if ignore.is_symlink():
            raise quipu.QuipuError('Project gitignore must not be a symlink.')
        with ignore.open('a') as out:
            out.write('\n# Private governed memory\n/.bobbin/config.toml\n/.quipu/\n')
        config.parent.mkdir(parents=True, exist_ok=True)
        with os.fdopen(os.open(config, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'w') as out:
            out.write('[quipu]\nbase_ns = ' + json.dumps(memory.ns()) + '\n'
                      '[quipu.shacl]\nvalidate_on_write = true\n[quipu.server]\n'
                      'bind = ' + json.dumps(f'127.0.0.1:{port}') + '\n'
                      'auth_token = ' + json.dumps(bearer) + '\n')
    state.mkdir(exist_ok=True)
    command = [binary, '--db', str(state / 'store.db'), '--bind', f'127.0.0.1:{port}']
    if start:
        proc = start(command, project, state / 'server.log')
    else:
        with (state / 'server.log').open('ab') as log:
            proc = subprocess.Popen(command, cwd=project, stdin=subprocess.DEVNULL, stdout=log,
                                    stderr=subprocess.STDOUT, start_new_session=True)
    (state / 'server.pid').write_text(str(proc.pid) + '\n')
    for _ in range(50):
        if proc.poll() is not None:
            break
        try:
            client.health(timeout=0.5)
            return proc
        except quipu.Unreachable:
            time.sleep(0.1)
    if proc.poll() is None:
        proc.terminate()
        proc.wait(timeout=5)
    raise quipu.QuipuError('Local store did not start; inspect .quipu/server.log. State was preserved.')


def checked(client, path, body):
    result = client._request(path, body)
    if result.get('error') or result.get('conforms') is False:
        raise quipu.QuipuError(f'{path} refused setup; readiness unproved')
    return result


# The first quipu-server release whose /ontology load accepts
# "materialize": "deferred". Older servers ignore the field and derive inline,
# holding the writer lock for the whole derivation.
DEFERRED_SINCE = (0, 18, 0)
INLINE_ENV = 'CAMAYOC_ALLOW_INLINE_MATERIALIZE'


def allow_inline_from_env(env=None):
    return (os.environ if env is None else env).get(INLINE_ENV, '').strip() == '1'


def supports_deferred(client):
    """True or False from the server's advertised version; None when unknown."""
    try:
        version = client._request('/version').get('version')
    except quipu.QuipuError:
        return None
    match = re.match(r'(\d+)\.(\d+)\.(\d+)', version) if isinstance(version, str) else None
    if not match:
        return None
    return tuple(int(n) for n in match.groups()) >= DEFERRED_SINCE


VOCABULARIES = ('ontology/core.ttl', 'ontology/agent-memory.ttl')


def desktop_vocabulary_ready(project, resources):
    """Recognize a completed install before replacing either ontology.

    Quipu keeps ontology Turtle outside the fact graph. /ontology list only
    reports axiom counts, and reloading changes the registry even if derivation
    fails. Read the private store and its last job read-only under the desktop
    guard. An unfamiliar format must fall back to server-confirmed setup.
    """
    def open_readonly(path):
        return closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=1))

    def registry(db):
        identity = db.execute('SELECT store_id FROM store_identity WHERE id=1').fetchone()
        rows = db.execute('SELECT name, turtle, loaded_at FROM ontologies '
                          'WHERE valid_to IS NULL ORDER BY name')
        return identity[0] if identity else None, [list(row) for row in rows]

    try:
        with open_readonly(project / 'store.db') as db:
            identity, rows = registry(db)
        expected = {'camayoc-' + Path(path).stem: resources[path] for path in VOCABULARIES}
        if not isinstance(identity, str) or not identity or len(rows) != len(expected):
            return False
        if {n: t for n, t, _ in rows} != expected:
            return False
        key = hashlib.sha256(identity.encode()).hexdigest()
        directory = project / ('.owl-job-' + key)
        snapshot = directory / 'snapshot.sqlite'
        if directory.is_symlink() or snapshot.is_symlink():
            return False
        with open_readonly(snapshot) as db:
            generation, captured = registry(db)
            row = db.execute('SELECT state FROM owl_page_job WHERE id=1').fetchone()
        job = json.loads(row[0]) if row else None
        return (isinstance(job, dict) and job.get('phase') == 'COMPLETE'
                and job.get('failure') is None and job.get('identity') == identity
                and isinstance(generation, str) and generation and job.get('generation') == generation
                and job.get('ontologies') == captured == rows)
    except (sqlite3.Error, OSError, ValueError, TypeError):
        return False


def vocabulary_present(client, text):
    prefixes = dict(re.findall(r'^@prefix\s+([\w-]*):\s*<([^>]+)>\s*\.', text, re.M))
    terms = sorted({prefixes[p] + n for p, n in re.findall(r'^([\w-]+):([\w-]+)\s+a\s+', text, re.M)})
    values = ' '.join(memory.iri_ref(i) for i in terms)
    rows = client.query(f'SELECT (COUNT(DISTINCT ?s) AS ?n) WHERE {{ VALUES ?s {{ {values} }} ?s a ?t }}')
    if not rows:
        raise quipu.QuipuError('Vocabulary presence is unknown; no setup write attempted.')
    return int(quipu.value(rows[0]['n'])) == len(terms)


def load_vocabulary(client, text, source, allow_inline=False, *, desktop=False, can_retry=True):
    """Return True only when this load used the desktop's one retry."""
    if not desktop and vocabulary_present(client, text):
        return False
    body = {'action': 'load', 'name': 'camayoc-' + Path(source).stem, 'turtle': text}
    deferred = supports_deferred(client)
    if deferred is not True:
        if not allow_inline:
            state = 'does not support' if deferred is False else 'could not confirm support for'
            raise quipu.QuipuError(
                f'The store {state} deferred ontology materialization (quipu-server '
                f'{".".join(map(str, DEFERRED_SINCE))} or later); an inline load blocks every '
                f'writer while it derives. No setup write attempted. Upgrade the store, or '
                f'accept the inline load with --allow-inline-materialize or {INLINE_ENV}=1.')
        checked(client, '/ontology', body)
        return False
    result = checked(client, '/ontology', {**body, 'materialize': 'deferred'})
    progress = result.get('materialization')
    if result.get('materialize') != 'deferred' or not isinstance(progress, dict):
        raise quipu.QuipuError(f'{source}: the store did not confirm a deferred load; '
                               'materialization state unknown, readiness unproved.')
    if progress.get('complete') is True:
        return False
    if not desktop:
        detail = str(progress.get('error') or 'no detail')[:300]
        raise quipu.QuipuError(
            f'{source}: vocabulary loaded but materialization is incomplete ({detail}); '
            'run /ontology action=materialize on the store before relying on it. Readiness unproved.')
    if (not can_retry or progress.get('complete') is not False
            or progress.get('retry') != {'action': 'materialize'}):
        raise quipu.QuipuError('Desktop memory setup is incomplete. Readiness unproved.')
    try:
        # The synchronous action reports completion at the top level.
        state = client._request('/ontology', {'action': 'materialize'}, timeout=15)
    except quipu.QuipuError as exc:
        raise quipu.QuipuError('Desktop memory setup failed. Readiness unproved.') from exc
    if (not isinstance(state, dict) or state.get('action') != 'materialize'
            or state.get('complete') is not True or state.get('error')
            or state.get('conforms') is False):
        raise quipu.QuipuError('Desktop memory setup is incomplete. Readiness unproved.')
    return True


def register_queries(client, resources, plane_ns=None):
    """Load every packaged stored query, resolved for the plane namespace."""
    for path, text in resources.items():
        if path.startswith('queries/'):
            checked(client, '/queries', query_manifest.resolve(json.loads(text), plane_ns))


def run(person, agent, project=None, allow_inline=None):
    # Validate all names before starting or writing anything.
    identities = [(memory.to_iri(person), 'Person', person),
                  (memory.to_iri(agent), 'Principal', agent)]
    if identities[0][0] == identities[1][0]:
        raise quipu.QuipuError('Choose distinct person and agent identities.')
    if allow_inline is None:
        allow_inline = allow_inline_from_env()
    resources = json.loads((Path(__file__).parent / 'data/init-resources.json').read_text())
    client = quipu.Client()
    ensure_server(client, Path(project or Path.cwd()).resolve())
    if not quipu.has_token():
        raise quipu.QuipuError('Configure an accepted Quipu credential before loading memory.')
    # Only the bundled connector supplies its private project and explicitly
    # accepts inline work. A CLI opt-in alone never enables desktop recovery.
    desktop = (project is not None and allow_inline and agent == 'claude-desktop'
               and os.environ.get('QUIPU_AGENT') == agent
               and urlsplit(client.base).hostname == '127.0.0.1')
    if not desktop or not desktop_vocabulary_ready(Path(project).resolve(), resources):
        can_retry = True
        for path in VOCABULARIES:
            if load_vocabulary(client, resources[path], path, allow_inline,
                               desktop=desktop, can_retry=can_retry):
                can_retry = False
    for path in ('shapes/core.shapes.ttl', 'shapes/agent-memory.shapes.ttl',
                 'shapes/observation-debt.shapes.ttl', 'shapes/desire-path.shapes.ttl'):
        checked(client, '/shapes', {'action': 'load', 'name': {'core.shapes.ttl': 'camayoc-core',
                                             'agent-memory.shapes.ttl': 'agent-memory',
                                             'desire-path.shapes.ttl': 'camayoc-desire-path',
                                             'observation-debt.shapes.ttl': 'camayoc-observation-debt'}[Path(path).name],
                                    'turtle': resources[path]})
    # Reuse the existing owner types, also making them admissible in a fresh store.
    a = memory.ns()
    identity_shapes = ''.join(
        f'<{a}Init{kind}Shape> a <http://www.w3.org/ns/shacl#NodeShape> ; '
        f'<http://www.w3.org/ns/shacl#targetClass> <{a}{kind}> .\n'
        for kind in ('Person', 'Principal'))
    checked(client, '/shapes', {'action': 'load', 'name': 'camayoc-init-identities', 'turtle': identity_shapes})
    now = datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z')
    for kind, rank, trust in (('observed', 20, 'high'), ('declared', 30, 'human-root'), ('inferred', 0, 'low')):
        graph = planes.plane_for(kind)
        checked(client, '/graph/create', {'graph': graph})
        checked(client, '/graph/label', {'graph': graph, 'timestamp': now, 'actor': 'camayoc-init',
            'kind': 'knowledge', 'trust': {'iri': planes.plane_ns() + 'trust/' + trust,
            'chain': planes.plane_ns() + 'chain/provenance', 'rank': rank}})
    register_queries(client, resources)
    for iri, kind, label in identities:
        client.knot(f'{memory.iri_ref(iri)} a <{a}{kind}> ; '
                    f'<http://www.w3.org/2000/01/rdf-schema#label> {memory.lit(label)} ; '
                    f'<{a}sourceKind> "declared" .', planes.plane_for('declared'), 'camayoc-init', 'cy init')
        if not client.query(f'SELECT ?s FROM <{planes.plane_for("declared")}> WHERE {{ '
                            f'BIND({memory.iri_ref(iri)} AS ?s) ?s a <{a}{kind}> }} LIMIT 1'):
            raise quipu.QuipuError('Identity read-back failed; readiness unproved.')
    prove_gate(client)
    return memory.Outcome(0, ['camayoc: working memory ready; gate proved (missing sourceKind refused).',
                              f'Person: {identities[0][0]}', f'Agent: {identities[1][0]}'])


def prove_gate(client):
    a = memory.ns()
    # Structured SHACL refusal only: transport/auth/vocabulary errors never prove the gate.
    probe = client._request('/knot', {'turtle': f'<urn:camayoc:init:gate> a <{a}Decision> .',
        'graph': planes.plane_for('declared'), 'actor': 'camayoc-init', 'source': 'cy init gate'})
    issues = probe.get('issues') or []
    if probe.get('conforms') is not False or not any('sourceKind' in str(i.get('path', '')) for i in issues):
        raise quipu.QuipuError('Gate unproved: store must refuse the probe for missing sourceKind; setup may be partial.')
