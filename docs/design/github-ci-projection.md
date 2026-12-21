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
head SHA) holds a canonical JSON array of CI observations. Each carries the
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
One upsert per changed head at most, one commit for the whole batch. A failed
write rolls back all heads. After a crash or an uncertain commit, reopen and
verify state before replaying the same input. Never acknowledge partial success.
A single SELECT sees one snapshot. Head reads use the primary key, branch
reads scan the repository. Size grows with distinct entities, window winners
and ties. There is no constant byte bound per head.

SQLite proves local transaction semantics only. It cannot atomically advance
a remote history writer or establish source completeness. The example read
API assumes complete offline input. Empty results cannot certify freshness.
Keep append-only history and existing readers authoritative.

## Measurement

Run `just review-test -q -s tests/test_github_ci_projection.py` in an isolated
checkout with the locked review dependencies. All databases are temporary.
The synthetic test uses both kinds, distinct jobs and a largest head of 215.
The first batch is a grouping experiment above the drain's batch limit.

| Batch | Events | Head upserts | Encoded input bytes | Rewritten payload bytes |
| --- | ---: | ---: | ---: | ---: |
| Initial | 38,580 | 877 | 21,404,286 | 21,443,743 |
| One more check per head | 877 | 877 | 483,007 | 21,927,627 |

The first SQLite WAL file measured 22,301,592 bytes before closing. File
length depends on page and checkpoint settings. Payload counts exclude keys,
journaling and indexes. Neither measurement predicts Quipu requests, physical
device writes or latency. Smaller batches can revisit every head and erase
the logical reduction. Benchmark actual batch boundaries, byte limits and
rewrite cost before considering adoption.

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
