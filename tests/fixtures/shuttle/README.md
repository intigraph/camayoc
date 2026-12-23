# Shuttle start export fixtures

Generated from intigraph/shuttle commit
`5bff0509b8f1cdf0929ba5867e3e49ba378598d7`. From the Camayoc root:

```bash
mkdir -p .scratch/shuttle
git -C "$SHUTTLE_CHECKOUT" archive 5bff0509 | tar -x -C .scratch/shuttle
PYTHONPATH=.scratch/shuttle .venv/bin/python tests/fixtures/shuttle/generate.py
```

The generator calls the real `export._knot_for` (including `start_turtle`,
`pinned_runs.start_turtle`, and window addressing). Only the external registry
lookup returns the local definition, following Shuttle's own
`test_pinned_history.py`; digest, parameters and state validation still run.
No network/store writes or signing keys are needed. The signature is fixture data.
These synthetic start records use a finished initial state so their shared
fields can also describe a finished job. The tests compare RDF triples, including
the pinned signature and payload, and verify retry and export unions.
The generator also copies `queries/observed-runs.rq` and
`docs/workflow-shapes/run.shapes.ttl` verbatim for scratch-store tests.
Set `SHUTTLE_CHECKOUT` to a local Shuttle repository containing that commit.
