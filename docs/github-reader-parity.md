# Rehearse GitHub readers offline

From the checkout with the locked review dependencies cached, run

```bash
CAMAYOC_PLANE_NS=https://example.org/plane/ \
  uv run --offline --frozen --python 3.11 --group review python scripts/github_reader_parity.py
uv run --offline --frozen --python 3.11 --group review python -m unittest discover \
  -s tests -p test_github_reader_parity.py
```

Each line gives the reader, original and member row counts, and whether
the ordered RDF bindings match. Empty baselines, differences and invalid
evidence exit nonzero. The [manifest fixtures](github-dataset-manifest.md)
supply two owners with one active example repository each and one empty
member. The harness rebuilds the complete manifest before reading. It
checks graph presence even for the empty member. Pins are synthetic
evidence and cannot authenticate the contents of an external snapshot.

The four readers exercised here exclude the legacy repo and number lookup.
The harness requires exactly these four with their pinned parameter names
and types. It refuses a legacy fallback, a missing PR IRI, a graph literal
in a template or a `githubGraph` default that differs between readers. A PR
IRI absent from the data gives two empty answers, which count as a failure.
So does number -1, the open PR reader's answer without a complete index.
All four templates take one `githubGraph` IRI. The baseline binds
the configured ingress graph. To simulate a future split, the offline
harness replaces each graph placeholder with an independent variable and
restricts the query dataset to the verified members in one evaluation. The
in-memory PyOxigraph store also holds the original ingress graph and a
ROOT decoy. Neither belongs to the member selection.

- `default_branch_ci` keeps the latest workflow conclusion.
- `participating_threads` joins a comment to a PR across owners before
  grouping and sorting by latest participation.
- `pr_current_state_v2` applies one global limit even with candidate events
  on different owners.
- `open_pr_states` matches when PR and activity facts stay together.
  The split-event test shows a stale head when they separate. Its first
  and final graph blocks require co-location. Preserve that invariant or
  adapt those joins before allowing such a split.

This exercises synthetic reader behavior only. It does not establish
live routing, migration correctness or Quipu execution parity.
