"""Run with PYTHONPATH pointing to the unmodified Shuttle checkout specified in README.md."""
import json
from pathlib import Path
from unittest.mock import patch
from shuttle import export, pinned_runs, definition_record as dr

ROOT = Path(__file__).parent
SOURCE = Path(export.__file__).resolve().parents[1]
for path in ("queries/observed-runs.rq", "docs/workflow-shapes/run.shapes.ttl"):
    (ROOT / Path(path).name).write_bytes((SOURCE / path).read_bytes())
raw = dict(name='eph-task', version='1', initial='finished', terminal=['archived'],
           transitions=[dict(step='archive', **{'from': 'finished', 'to': 'archived'})])
base = dict(type='start', run='eph-demo', definition='eph-task', state='finished',
            at='2026-11-30T23:30:00-02:00', agent='tester', signature='a'*128)
for kind in ('unpinned', 'pinned'):
    rec = dict(base)
    if kind == 'pinned':
        rec.update(dr.pin(raw, dr.digest(raw), {}))
    # Only the external registry lookup is substituted, as in Shuttle's own
    # test_pinned_history. checked() still validates the real digest and state.
    with patch.object(pinned_runs.definitions, 'resolve', return_value=raw):
        body = export._knot_for(rec, 0)
    (ROOT / (kind + '.json')).write_text(json.dumps(dict(record=rec, export=body), indent=2)+'\n')
