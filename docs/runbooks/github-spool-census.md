# Count GitHub webhook receipts offline

Use only authorized, static SQLite backups of the same ingress spool.
Keep live spools, secrets and receiver configuration out of this workflow.
Supply standalone consistent copies without WAL, shared memory or journal
sidecars. A bare main file copied during WAL writes can silently omit data.
The tool cannot detect a discarded WAL or authenticate a backup.

For a UTC day, run the following from the repository root.

```sh
python3 -B scripts/github_spool_census.py --manifest watches.json \
  --start 2025-01-02 --end 2025-01-03 snapshot.sqlite
```

Append earlier or overlapping copies as additional positional arguments.
The start day is inclusive and the end day exclusive. Use a local JSON
manifest of exact authorized full names and opaque repository node IDs.
Include old names only when separately authorized for the same ID.
Split the analysis if a name has been reassigned.

```json
{
  "watches": {"org/a": "A", "org/old": "A", "org/b": "B"},
  "coverage": {
    "sha256": ["<lowercase SHA-256 of snapshot.sqlite>"],
    "history_complete": true,
    "intervals": [["2025-01-01", "2025-01-03"]]
  }
}
```

Only supply coverage from independent backup and retention records.
List file hashes in argument order and sorted, disjoint half-open UTC
intervals of uninterrupted retention across the copies. Set
`history_complete` only if the copies include first receipts for all
possible retries in the window, including earlier history. Old pending
rows can survive a purge. Neither row extrema nor configured retention
prove coverage. The tool checks file binding and intervals and relies on
the operator for the truth of the attestation.

- Exit 0 means COMPLETE retention for the window. Inspect exclusions
  before using counts for capacity planning.
- Exit 1 means UNKNOWN. Omit the coverage object when evidence is absent.
  Missing evidence yields null gaps. Otherwise gaps list uncovered days.
  Observations can both miss arrivals and misdate retries.
- Exit 2 rejects malformed or oversized input without emitting a census.

Each observed day includes every authorized node, including zeros.
The peak is the largest count in a UTC clock hour that day. Webhooks
use the earliest retained `deliveries.received_at` per exact delivery ID
across all copies, regardless of event time or queue state. A changed
node or watch mismatch excludes the ID as conflicting. Any missing or
unwatched binding otherwise excludes it as unmapped. Both counters use
the same first-receipt window. Poll records count raw in-window
`poll:` rows, including overlap. The spool cannot measure rejected
requests or distinguish replays with webhook-shaped IDs.

Limits are 32 copies, 8 GiB and 500,000 rows combined, the current
deliveries schema, 5 MiB per body, 64 KiB of manifest, 1,000 watch
names, 366 days and 100,000 repository-days. The scan retains one
identity and timestamp per distinct webhook ID in memory.
