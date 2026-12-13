# Shuttle start export fixtures

Generated from intigraph/shuttle tag `v0.12.0`, commit
`12d6ea1f0374d8de60b4d6e32e7fa44a9f52c138`. From the Camayoc root:

```bash
mkdir -p .scratch/shuttle
git fetch https://github.com/intigraph/shuttle.git tag v0.12.0
git archive v0.12.0 | tar -x -C .scratch/shuttle
PYTHONPATH=.scratch/shuttle .venv/bin/python tests/fixtures/shuttle-v0.12.0/generate.py
```

The generator calls the real `export._knot_for` (including `start_turtle`,
`pinned_runs.start_turtle`, and window addressing). Only the external registry
lookup returns the local definition, following Shuttle's own
`test_pinned_history.py`; digest, parameters and state validation still run.
No network/store writes or signing keys are needed. The signature is fixture data.
These synthetic start records use a finished initial state so their shared
fields can also describe a finished job. The tests compare RDF triples, including
absence of pinned `sourceKind`, and verify retry and export unions.
