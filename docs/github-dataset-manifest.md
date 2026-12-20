# Pin a GitHub repository dataset offline

Run the synthetic example from the checkout with Python 3.10 or later.
Use a fresh output file and check the exit status before consuming it.

```bash
export CAMAYOC_PLANE_NS=https://example.org/plane/
fixtures=tests/fixtures/github/dataset
python3 scripts/github_dataset_manifest.py "$fixtures/watch.json" \
  "$fixtures/catalog.json" "$fixtures/pins.json" > manifest.json
python3 scripts/github_dataset_manifest.py "$fixtures/watch.json" \
  "$fixtures/catalog.json" "$fixtures/pins.json" --check manifest.json
```

Generation writes one JSON document. Verification compares the entire
parsed document with a fresh generation and succeeds silently. Refusal
exits 2 with diagnostics on stderr and no manifest. Object key order
and input row order are immaterial. Output owners and their members are
sorted by graph IRI. The example has three repositories, two owners and
transactions 19 and 20.

## Evidence contract

Supply independently trusted, current fixture files. The tool checks
consistency only. It cannot authenticate a watch, discover revocations,
detect a coordinated rollback of all inputs, or prove a store is available.
Each input must be a regular UTF-8 JSON file up to 64 KiB, with unique
keys and exactly the fields shown. Lists have 1 to 1024 entries. The
manifest check accepts up to 512 KiB.

- [Watch fixture](../tests/fixtures/github/dataset/watch.json) declares
  complete coverage and pins the active catalog revision. Every repository
  requires an affirmative authorization matching its exact node ID, full
  name and watch generation. On any change advance the watch generation
  and renew the bindings. Remove revoked repositories from all evidence.
  An empty selection refuses. A rename keeps the opaque node ID, ingress
  entity name and graph. The [design](design/github-repository-graphs.md)
  specifies the graph suffix. Configure the same HTTP(S) plane namespace
  as ingress.
- [Active catalog](../tests/fixtures/github/dataset/catalog.json) uses
  Quipu GraphSetFile version 1 restricted to GitHub routed sets and a
  ROOT-only legacy participant. The graph budget includes ROOT. No legacy
  graph enters the dataset. Every routed graph must match a watch exactly
  once. Each owner graph must belong to its set. File and store identities
  must be unique.
- [Snapshot fixture](../tests/fixtures/github/dataset/pins.json) supplies
  the same catalog revision and one available snapshot per routed owner.
  Copy the entire owner route and explicit graph list from the independent
  snapshot evidence. Pin the unsigned transaction number in `tx`. The
  route includes store ID, log epoch, policy and owner generation.
  Owner generations are independent of watch generation and catalog
  revision.

The version 1 `github-repositories` manifest groups member bindings under
each pinned route with its transaction. It describes a read selection only.
No credentials, store access, query execution, producer changes, routing
or activation are involved.
