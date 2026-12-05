#!/usr/bin/env python3
"""Deterministic CycloneDX build provenance, confined to a materialized mini store."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import subprocess
import tempfile
from urllib.parse import urlsplit

Q = 'https://w3id.org/intigraph/quechua/ns#'
PROV = 'http://www.w3.org/ns/prov#'
RDF = 'http://www.w3.org/1999/02/22-rdf-syntax-ns#'
SHA256 = re.compile(r'[0-9a-fA-F]{64}\Z')
SHAPES = Path(__file__).resolve().parents[1] / 'shapes/build-provenance.shapes.ttl'


def text(value, field):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f'{field} must be a nonempty string')
    return value


def digest(value):
    if not isinstance(value, str) or not SHA256.fullmatch(value):
        raise ValueError('checksum must be 64 hexadecimal SHA-256 digits')
    return value.lower()


def iri(value):
    if (not isinstance(value, str) or not urlsplit(value).scheme
            or any(ord(c) <= 32 or c in '<>"{}|^`\\' for c in value)):
        raise ValueError('base must be an absolute IRI without unsafe characters')
    return value


def component(value):
    if not isinstance(value, dict):
        raise ValueError('component must be an object')
    name, version = text(value.get('name'), 'name'), text(value.get('version'), 'version')
    hashes = value.get('hashes', [])
    if not isinstance(hashes, list) or any(not isinstance(h, dict) for h in hashes):
        raise ValueError('hashes must be an array of objects')
    hashes = {digest(h.get('content')) for h in hashes if h.get('alg') == 'SHA-256'}
    if len(hashes) != 1:
        raise ValueError('component needs exactly one unambiguous SHA-256 checksum')
    return name, version, hashes.pop()


def rdf_literal(value):
    """Serialize a short RDF string literal using Turtle UCHAR escapes."""
    escaped = []
    for char in value:
        code = ord(char)
        if 0xD800 <= code <= 0xDFFF:
            raise ValueError('RDF literals require Unicode scalar values')
        if char in ('"', '\\'):
            escaped.append('\\' + char)
        elif code < 0x20 or code == 0x7F:
            escaped.append(f'\\u{code:04X}')
        else:
            escaped.append(char)
    return '"' + ''.join(escaped) + '"'


def render(sbom, *, name, version, sha256, base):
    """Map all listed components (including nested ones); never infer missing hashes."""
    base = iri(base).rstrip('/') + '/'
    artifact = (text(name, 'artifact name'), text(version, 'artifact version'), digest(sha256))
    if not isinstance(sbom, dict) or sbom.get('bomFormat') != 'CycloneDX':
        raise ValueError('input must be a CycloneDX JSON SBOM')
    if sbom.get('specVersion') not in {'1.4', '1.5', '1.6'}:
        raise ValueError('supported CycloneDX versions: 1.4, 1.5, 1.6')
    values = set()

    def walk(components):
        if not isinstance(components, list):
            raise ValueError('components must be an array')
        for item in components:
            values.add(component(item))
            walk(item.get('components', []))

    walk(sbom.get('components'))
    if not values:
        raise ValueError('SBOM contains no dependencies')
    # Identity includes name and version as well as checksum: two packages with
    # identical bytes remain distinguishable to the reverse competency query.
    def node(kind, value):
        key = hashlib.sha256(json.dumps(value, ensure_ascii=True, separators=(',', ':')).encode()).hexdigest()
        return base + kind + '/' + key

    lines = set()
    def triple(s, p, o, literal=False):
        obj = rdf_literal(o) if literal else f'<{o}>'
        lines.add(f'<{s}> <{p}> {obj} .')

    def describe(subject, value, cls):
        triple(subject, RDF + 'type', cls)
        for pred, obj in zip(('name', 'version', 'contentSha256'), value):
            triple(subject, Q + pred, obj, True)

    subject = node('artifact', artifact)
    describe(subject, artifact, Q + 'Artifact')
    for value in sorted(values):
        dependency = node('dependency', value)
        describe(dependency, value, Q + 'SoftwareVersion')
        triple(subject, PROV + 'wasDerivedFrom', dependency)
    return base + 'graph/ingress/build-provenance', '\n'.join(sorted(lines)) + '\n'


def check_lane(path, graph):
    """Read native identity only; never create, configure or repair a store."""
    path = Path(path).resolve(strict=True)
    with sqlite3.connect(path.as_uri() + '?mode=ro', uri=True) as db:
        row = db.execute('SELECT entry FROM mini_quipu_identity WHERE id = 1').fetchone()
    db.close()
    if row is None or json.loads(row[0]).get('writable') != [graph]:
        raise ValueError('lane must be a native mini store with only this writable graph')
    return path


def ingest(sbom, *, lane, timestamp, name, version, sha256, base, executable='quipu'):
    graph, data = render(sbom, name=name, version=version, sha256=sha256, base=base)
    lane = check_lane(lane, graph)
    with tempfile.TemporaryDirectory(prefix='build-provenance-') as tmp:
        data_file = Path(tmp) / 'provenance.ttl'
        data_file.write_text(data, encoding='utf-8')
        subprocess.run([executable, 'validate', '--shapes', str(SHAPES), '--data', str(data_file)], check=True)
        # No shape replacement in a mini: the home-pinned shape contract is
        # independently enforced by the ordinary Quipu write pipeline.
        subprocess.run([executable, 'knot', str(data_file), '--graph', graph,
                        '--timestamp', timestamp, '--db', str(lane)], check=True)
    return {'graph': graph, 'triples': len(data.splitlines())}


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('sbom', type=Path)
    for option in ('name', 'version', 'sha256', 'base', 'lane', 'timestamp'):
        ap.add_argument('--' + option, required=True)
    args = vars(ap.parse_args())
    try:
        sbom = json.loads(args.pop('sbom').read_text(encoding='utf-8'))
        print(json.dumps(ingest(sbom, **args), sort_keys=True))
        return 0
    except (ValueError, OSError, sqlite3.Error, subprocess.CalledProcessError) as exc:
        print(json.dumps({'outcome': 'not-confirmed', 'error': str(exc)}))
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
