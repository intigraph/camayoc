# Check GitHub graph substitution offline

Use two complete synthetic N-Quads documents and the independently pinned
[dataset manifest](github-dataset-manifest.md). For the example watch,
prepare a minimal pair in an empty scratch directory and run from the
checkout with the cached review environment.

```sh
: "${scratch:?Set scratch to the directory containing manifest.json}"
export CAMAYOC_PLANE_NS=https://example.org/plane/
fixtures=tests/fixtures/github/dataset
graph=https://example.org/operational/github
row='<urn:s> <urn:inGitHubRepository> <urn:github.R_1>'
printf '%s <%s> .\n' "$row" "$graph" > "$scratch/source.nq"
printf '%s <%s> .\n' "$row" "$graph/repo/Ul8x" > "$scratch/members.nq"
uv run --offline --frozen --python 3.11 --group review \
  python scripts/github_graph_parity.py "$fixtures/watch.json" \
  "$fixtures/catalog.json" "$fixtures/pins.json" "$scratch/manifest.json" \
  "$scratch/source.nq" "$scratch/members.nq" --namespace urn: --expected 1
```

Set `scratch` to the directory containing the example manifest before
running. Supply the shared vocabulary and entity namespace with its
delimiter and an independent positive count of distinct source quads.
Each UTF-8 snapshot must be a regular file of at most 8 MiB. Only the
ingress graph is allowed in the source and only pinned members in the
proposal. Authorized members can be empty. Blank nodes and quoted triples
are unsupported across documents.

The [census](github-graph-census.md) assigns each source subject to one
repository. Its manifest entity selects the expected member. Forward
comparison changes only the graph term. Reverse comparison restores the
ingress graph and checks for collisions. Order, escape spelling and
duplicate records do not affect RDF sets. Typed lexical forms matter.

Exit 0 means both sets match in both directions. Exit 1 reports mismatch.
Both return aggregate JSON with missing and extra quad counts, including
missing expected membership edges as `membership_retractions`. SHA-256
covers the canonical manifest and each sorted set of four RDF term strings
encoded as compact JSON using the manifest serializer. Exit 2 refuses
invalid evidence or unresolved ownership without reporting data.

Verify fixture origin and completeness independently. Matching snapshots
cannot reveal coordinated omissions or rollback. This check performs no
migration, replay, query evaluation or service access.
