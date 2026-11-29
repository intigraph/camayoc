#!/usr/bin/env python3
"""Bounded, default-off reader of existing observed WorkItem usage facts.

No publication, promotion, transcript parsing or pricing occurs here.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re

import planes
from ingest_session_usage import ONTOLOGY

CONSUMER = 'read_work_cost.py'
MAX_ROWS = 1000
MAX_BYTES = 256 * 1024
COUNTS = ('inputTokensUncached', 'outputTokens', 'cacheReadInputTokens',
          'cacheWriteInputTokens')


class Unknown(ValueError):
    """The requested spend cannot be established within the admitted bounds."""


def admission():
    if os.environ.get('CAMAYOC_WORK_COST_READER') != '1':
        raise Unknown('reader disabled')
    path = Path(os.environ.get('CAMAYOC_AUTHORITY',
                Path(__file__).resolve().parents[1] / 'config/plane-authority.json'))
    try:
        grants = json.loads(path.read_text()).get(CONSUMER)
    except (OSError, ValueError, AttributeError):
        raise Unknown('reader authority unavailable') from None
    if (not isinstance(grants, list) or
            any(not isinstance(v, str) for v in grants) or
            'read:crew:records' not in grants):
        raise Unknown('reader lacks read:crew:records')


def query(item):
    if not isinstance(item, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,127}', item):
        raise Unknown('invalid canonical item identifier')
    fields = ['usage', 'session', 'model', 'harness', 'observedAt', 'tokensConsumed', *COUNTS]
    predicates = {'model': 'usageModel', 'harness': 'usageHarness'}
    optional = ' '.join(f'OPTIONAL {{ ?usage <{ONTOLOGY}{predicates.get(p, p)}> ?{p} }}'
                        for p in fields[2:])
    # A variable type plus FILTER preserves the publisher's asserted-type test.
    return ('SELECT ?item ' + ' '.join('?' + p for p in fields) + ' WHERE { '
            f'VALUES ?item {{ <{ONTOLOGY}{item}> }} '
            f'?item a ?type . FILTER(?type = <{ONTOLOGY}WorkItem>) '
            'OPTIONAL { '
            f'?usage a ?usageType . FILTER(?usageType = <{ONTOLOGY}UsageRecord>) '
            f'?usage <{ONTOLOGY}sourceKind> "observed" . '
            f'?usage <{ONTOLOGY}attributedTo> ?item ; '
            f'<{ONTOLOGY}inSession> ?session . '
            + optional
            + ' } } ORDER BY ?usage LIMIT 1001')


def integer(value):
    if type(value) is int and value >= 0:
        return value
    if isinstance(value, str) and re.fullmatch(r'[0-9]{1,24}', value):
        return int(value)
    raise Unknown('invalid token count')


def project(item, response):
    if not isinstance(response, dict):
        raise Unknown('invalid query result')
    rows = response.get('rows') if isinstance(response, dict) else None
    if (response.get('error') or response.get('truncated') or response.get('partial') or
            not isinstance(rows, list) or not rows or len(rows) > MAX_ROWS):
        raise Unknown('missing, failed or overflowed item result')
    records = {}
    for row in rows:
        if not isinstance(row, dict) or row.get('item') not in (ONTOLOGY + item, 'aegis:' + item):
            raise Unknown('item identity mismatch')
        if not row.get('usage'):
            if len(rows) != 1:
                raise Unknown('ambiguous empty result')
            raise Unknown('no attributed usage observed')
        if not row.get('session'):
            raise Unknown('missing session identity')
        record = {k: row.get(k) for k in ('usage', 'session', 'model', 'harness', 'observedAt')}
        for key in ('tokensConsumed', *COUNTS):
            record[key] = integer(row[key]) if row.get(key) is not None else None
        previous = records.get(row['usage'])
        if previous is not None and previous != record:
            raise Unknown('conflicting usage identity')
        records[row['usage']] = record
    totals = {key: (sum(r[key] for r in records.values())
                    if all(r[key] is not None for r in records.values()) else None)
              for key in ('tokensConsumed', *COUNTS)}
    return {'schema_version': 1, 'status': 'PARTIAL', 'item': item,
            'scope': 'legacy whole-session facts in observed records; not lifetime spend',
            'publication_profile': 'legacy-whole-session',
            'generation_coverage': 'UNKNOWN; use the existing validated generation consumer',
            'coverage': 'UNKNOWN', 'unattributed_usage': 'UNKNOWN',
            'usd': None, 'usd_reason': 'pricing modifiers and account allocation not supplied',
            'requests': len(records), 'tokens': totals,
            'records': list(records.values())}


def read(item):
    statement = query(item)
    admission()  # Before network access; never borrow the publisher's identity.
    result = planes._post('/query', {'query': statement, 'graph': planes.plane_for('observed')},
                          client='camayoc-cost', response_limit=MAX_BYTES)
    return project(item, result)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('item')
    args = parser.parse_args()
    try:
        result = read(args.item)
    except Unknown as exc:
        result = {'schema_version': 1, 'status': 'UNKNOWN',
                  'reason': str(exc), 'tokens': None, 'usd': None}
    except (planes.PlaneError, ValueError, TypeError, KeyError):
        # Never echo server bodies, headers, credentials or transport exception text.
        result = {'schema_version': 1, 'status': 'UNKNOWN', 'reason': 'read failed',
                  'tokens': None, 'usd': None}
    print(json.dumps(result, sort_keys=True))
    return 2 if result['status'] == 'UNKNOWN' else 0


if __name__ == '__main__':
    raise SystemExit(main())
