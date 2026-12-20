# Compare GitHub owner layouts offline

Use the JSON outputs of the [graph census](github-graph-census.md) and
[spool census](runbooks/github-spool-census.md) from the same authorized
repository set. Keep the files and output local. The comparison uses
Python 3.10+ and the standard library.

```sh
python3 -B scripts/github_owner_layouts.py graph.json spool.json scope.json
```

## Verify the scope independently

The reports alone cannot prove that repository identities, snapshots or
windows match. Check the provenance of both files. Match every repository
IRI to its unique GitHub node ID using authenticated repository records and
authorized watch history. A rename retains the node ID only after renewed
authorization. Never infer identity from a slug or IRI suffix. Resolve
aliases or conflicting bindings before comparison.

Check the snapshot's distinct quad count and the complete half-open UTC
date range against independent records. Supply the expected distinct first
webhook receipts per UTC day across all authorized nodes, excluding polls
and retries. Set `verified` to true only after these checks. Choose two
distinct dedicated node IDs explicitly. A synthetic scope follows.

```json
{
  "verified": true,
  "graph": "urn:github",
  "quads": 1000,
  "repositories": {"urn:old-name": "A", "urn:b": "B", "urn:c": "C", "urn:d": "D"},
  "hot": ["B", "A"],
  "start": "2025-01-01",
  "end": "2025-01-03",
  "first_receipts": {"2025-01-01": 100, "2025-01-02": 1}
}
```

Exit 2 refuses input without a comparison. This includes unresolved quads
or deliveries, unknown history, retention gaps, missing or duplicate
repository-days, mismatched totals and any day with no receipts to weight.
Individual nodes can have zero receipts. Require 3 to 1,000 repositories
so C has a nonempty remainder. Limits are 16 MiB per UTF-8 JSON file,
4,096 characters per IRI, 366 days, 100,000 repository-days and the spool
limit of 500,000 rows. The tool cannot authenticate attestations or detect
same-count substitutions.

## Reading the result

Exit 0 returns all three layouts, including those over budget. A shares one
file, B assigns one per node and C dedicates one to each selected node and
shares a third among the rest. Each owner lists its nodes, snapshot quads
and daily first receipts. Foreign references already count at source.
For each day the lower hourly bound uses the larger of the highest node
peak and the rounded-up hourly average. The upper bound assumes all peaks
coincide. The reports lack timestamps to establish concurrency.

Daily `receipt_weighted_quads` sums each file's quads times its fraction
of that day's receipts. This assumes linear scans. For 700, 200, 90 and
10 quads with 80, 10, 6 and 4 receipts respectively, C weights 700, 200
and 100 quads at 80%, 10% and 10%, yielding 590.

`within_caps` checks only the [pilot budget](design/github-repository-graphs.md#aggregate-pilot-budget).
Each file adds one potential read target, one writer with one connection,
two reader connections and 64 MiB of cache. Four files exceed every cap.
These figures establish neither measured memory headroom nor latency or
migration readiness. The tool makes no routing changes.
