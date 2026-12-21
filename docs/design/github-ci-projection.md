# GitHub CI evidence per commit

**Implementation status: offline prototype and contract tests.** Camayoc owns
the mapper, merge and example SQLite store in
`scripts/github_ci_projection.py`. No drain import, flag, scheduler, graph
write, query replacement or consumer change ships here.

## Record and merge

For an admitted, redacted workflow or check delivery, call `delivery` with the
source graph, configured entity namespace and the original poll time override
if present. It reuses `episode_for`, including its ignore and quarantine rules.
Map before any lossy supersession. Never treat a hydration request as evidence.
Pass only successful results to `apply_batch`. A failed mapping needs resolution
before a source checkpoint may cross it.

One versioned row per (exact graph, lowercase full repository name, lowercase
head SHA, entity type, exact name) in `ci_checks_v2` holds a canonical JSON array of CI observations. Each carries the
repository, entity and activity IRIs, kind, name, branch or tag spelling,
attempt, event time, update and completion times, status, conclusion and links.
Workflow completion uses the mapper's update time when no completion field is
available. Preserve missing optional values as null. The run node identifies a
run even on older inputs without workflow ID or app ID. Existing spool
redaction can omit app ID and details URL. Never infer them from a name.
A repository identity change on the same key refuses the batch. Transfers,
name reuse and namespace changes require a verified rebuild.

Merge old and incoming evidence before choosing winners. Duplicate rows
collapse by canonical bytes. Incoming order has no authority. Use activity IRI
for equal event times and canonical bytes for otherwise indistinguishable
variants. Keep the union required by the following independent readers.

- Chaski `github_routes.py` (`ci_state`, line 807) filters head and optional
  branch, then picks maximum attempt, epoch and activity IRI per entity.
  Across entities of the same type and name, only epoch and IRI decide.
  Keep entity winners per branch so both filtered and unfiltered reads work.
  Pass the selected observations through the existing rules for missing
  required names, red, pending, green time and detail links in brief and PR
  routing. Never persist a green decision.
- Default branch triage (line 1065) applies the same ranking across heads.
  Only required completed workflows with failure or timeout qualify. Read
  the entire repository snapshot before grouping by failing head.
- Release routing (line 1141) gets candidate SHAs from actual tag pushes.
  Keep the earliest terminal check with a conclusion per name and head.
  Chaski still owns release age, tag matching, backstop and routing.
- Chaski filters on lexical event time before selection. Descending lexical
  scan retains each new winner as the window widens. A row dominated at
  admission remains dominated in every wider window and after adding more
  rows. This also permits retry merges after compaction.
- For `camayoc_github_default_branch_ci`, use the unwindowed snapshot.
  Keep all maximum completion instant ties per branch and workflow on each
  head, even under a newer pending attempt. Reduce across heads, filter
  unbound conclusions after comparison, deduplicate and order by workflow.
  The test runs the repository query template against an in-memory RDF store.

## Atomicity and limits

Use a dedicated SQLite connection. Group before acquiring the writer lock,
then BEGIN IMMEDIATE before reading prior records. Concurrent writers serialize.
Use one upsert per changed type and name within each scoped head and one
commit for the whole batch. This bounds sparse rewrites to the affected
names, even when many heads recur across batches. Multiple runs with
the same name share a row and retain their separate entity identities.
Group pending and completed actions by entity type. Check repository identity
across names using the head prefix under the same lock. Recompact the union
per head on read to resolve renames and restore byte order before windowing.
This costs reader CPU and may retain extra witnesses across names.
Rebuild into a fresh database. There is no automatic conversion of v1. A failed
write rolls back all heads. After a crash or an uncertain commit, reopen and
verify state before replaying the same input. Never acknowledge partial success.
A single SELECT sees one snapshot. Head reads use the primary key, branch
reads scan the repository. Size grows with distinct entities, window winners
and ties. There is no constant byte bound per head.

SQLite proves local transaction semantics only. It cannot atomically advance
a remote history writer or establish source completeness. The example read
API assumes complete offline input. Empty results cannot certify freshness.
Keep append-only history and existing readers authoritative.

The regression suite interleaves 50 deliveries across 8, 15 and 21 heads,
then updates two checks and replays each window. It compares ordered reads
with whole-head compaction and counts SQLite row changes independently
of the writer counters. Head counts alone cannot predict bytes rewritten.

## Offline comparison

Run from the repository root with the reference commit available locally.
The same driver uses each checkout's mapper and fixtures.

```sh
just review-test -q -s tests/test_github_ci_projection.py
base=$(mktemp -d)
git archive ed981ee5 | tar -x -C "$base"
cp tests/benchmark_ci_projection.py "$base/tests/"
.venv/bin/python "$base/tests/benchmark_ci_projection.py"
.venv/bin/python tests/benchmark_ci_projection.py
```

Python 3.11.15, SQLite 3.53.1, 4096-byte pages, WAL, FULL synchronous,
automatic checkpointing disabled. Truncate WAL after setup and measure
its length before the final truncating checkpoint. DB sizes follow each
checkpoint. WAL includes header and frames, excludes checkpoint writes
and cannot measure device writes. Logical bytes count canonical observation
JSON in and changed array blobs out, excluding keys. Both amplification
ratios divide by encoded input bytes.

Dispersed uses the reference generator (215 on the first head then round
robin over 876 others). Clustered sorts the same 38,580 observations by
head. Both take 772 batches of up to 50. Hot splits 215 checks on one head
into four batches of 50 and one of 15. Burst uses one oversized transaction
for comparison only. Sparse changes one terminal result per transaction
across 50 heads seeded with 215 checks each. Retry seeds the changed state
and repeats all 50 updates twice. Setup is excluded.

| Case | Store | Input B | Upserts | Payload B | Payload × | WAL B | WAL × | DB before B | DB after B |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| dispersed | Head | 21,404,286 | 38,370 | 477,570,270 | 22.312 | 574,711,192 | 26.850 | 8,192 | 22,609,920 |
| dispersed | Name | 21,404,286 | 38,580 | 21,481,446 | 1.004 | 421,941,592 | 19.713 | 8,192 | 37,650,432 |
| clustered | Head | 21,404,286 | 1,644 | 30,988,365 | 1.448 | 43,222,952 | 2.019 | 8,192 | 22,159,360 |
| clustered | Name | 21,404,286 | 38,580 | 21,481,446 | 1.004 | 71,535,592 | 3.342 | 8,192 | 34,521,088 |
| hot | Head | 118,135 | 5 | 393,185 | 3.328 | 457,352 | 3.871 | 8,192 | 237,568 |
| hot | Name | 118,135 | 215 | 118,565 | 1.004 | 333,752 | 2.825 | 8,192 | 200,704 |
| burst | Head | 118,135 | 1 | 118,351 | 1.002 | 127,752 | 1.081 | 8,192 | 126,976 |
| burst | Name | 118,135 | 215 | 118,565 | 1.004 | 201,912 | 1.709 | 8,192 | 200,704 |
| sparse | Head | 27,530 | 50 | 5,962,330 | 216.576 | 6,707,392 | 243.639 | 5,971,968 | 6,107,136 |
| sparse | Name | 27,530 | 50 | 55,010 | 1.998 | 618,032 | 22.449 | 9,388,032 | 9,592,832 |
| retry | Head | 55,060 | 0 | 0 | 0.000 | 0 | 0.000 | 5,988,352 | 5,988,352 |
| retry | Name | 55,060 | 0 | 0 | 0.000 | 0 | 0.000 | 9,486,336 | 9,486,336 |

Three fresh runs per case and store produced identical counts within each
set. Pool batch wall times including grouping through commit for median,
nearest-rank p95 and aggregate throughput. Exclude generation, consumer
reads and explicit checkpoints. Small samples (three for burst) have noisy
tails. Simulate one 480-second interval per batch without sleeping.
Hourly rate equals 3600 times events divided by total seconds including
intervals. Only the oversized burst exceeds the 375/h full-batch ceiling.
Retry counts attempted events and advances no new state.

| Case | Store | Median ms | p95 ms | Events/s | Events/h |
| --- | --- | ---: | ---: | ---: | ---: |
| dispersed | Head | 20.51 | 30.78 | 2,514 | 374.790 |
| dispersed | Name | 7.78 | 10.39 | 6,435 | 374.800 |
| clustered | Head | 4.76 | 8.36 | 9,919 | 374.802 |
| clustered | Name | 4.98 | 8.59 | 9,477 | 374.802 |
| hot | Head | 6.18 | 10.26 | 6,909 | 322.496 |
| hot | Name | 4.89 | 11.40 | 7,617 | 322.496 |
| burst | Head | 10.15 | 12.04 | 22,199 | 1,612.467 |
| burst | Name | 13.98 | 14.81 | 16,969 | 1,612.457 |
| sparse | Head | 6.31 | 9.38 | 154 | 7.500 |
| sparse | Name | 3.51 | 7.15 | 268 | 7.500 |
| retry | Head | 90.29 | 90.83 | 555 | 374.930 |
| retry | Name | 2.16 | 3.98 | 19,492 | 374.998 |

Prefer per-name storage for dispersed and sparse updates. Whole-head
merges repeatedly serialize unchanged siblings as heads grow. Even one
additional check on each of 877 heads in the reference scale test rewrote
21,927,627 bytes for 483,007 input. Per-name updates cut dispersed payload
by 95.5% and WAL by 26.6%. Sparse payload fell 99.1% and WAL 90.8% while
retaining both earliest and latest results. Repeated keys cost space.
Dispersed DB size grew 66.5%, clustered WAL grew 65.5% and the single
burst was cheaper by head. Measure read cost, update locality, capacity
and checkpoint pressure before selecting a production store. Neither
layout solves the cadence limit or predicts remote throughput.

## Migration gates and rollback

1. Camayoc must obtain complete admitted history and a durable source cursor
   per graph. Replay into an empty generation, then catch up from that cursor.
   Refuse gaps, ambiguous identity, incomplete fields needed by a reader,
   conflicting source observations or unsupported timestamp precision.
   A pending spool alone cannot reconstruct completed workflows.
2. Quipu must provide a governed writer in the GitHub owner graph with
   transactional merge or version-checked replacement and durable checkpoint
   fencing. Require coherent reads of the generation and watermark, explicit
   size and truncation errors, and tested recovery after lost acknowledgements.
   No such integration is established here. Never emulate it with an
   unconditional remote read followed by replacement.
3. Chaski must adapt expanded CI rows at its reader boundary, preserve
   non-CI joins, window and completeness checks, and compare actual decisions
   and links in shadow. Camayoc must separately version and register a query
   adapter for the stored result contract. Validate against the loaded query
   and real consumer revisions before switching. Forge-direct notification
   and PR lifecycle paths remain independent.
4. Require verified coverage, freshness, shadow parity, resource budgets and
   an explicit rollout decision before any switch. Missing or stale coverage
   means unknown. On divergence explicitly switch readers back to the intact
   legacy path, stop projection writes and retain evidence for reconciliation.
   No automatic fallback, history removal or delivery acknowledgement change.
