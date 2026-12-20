# Repository graphs for GitHub ingress

**Implementation status (2026-12-20) — proposed, design only.** The
[current producer](github-ingress.md#3-graph-placement-and-events) targets
one operational graph. No routing, catalog or data changes are enabled here.

## Decision

Rehearse **A**, one member graph per repository in one dedicated GitHub
owner file. First require routed `/episode` support and a separately verified,
reversible move of the existing single graph to that file. A repository read
can then select one of 20 logical scopes while all writes still use one
owner. This gives a stable boundary for later placement changes. It gives
no guaranteed reduction in resolution time. Quipu builds a store-wide label
index and scans vectors for new identities.

Keep **C** conditional on measured gains. Reject **B** at the observed
cardinality. In a 24-hour sample ingress accounted for 74.1% of writer hold
time, yet overall writer utilization was only 5.6%. Mean episode time was
2.05 s, including about 1.09 s of reader preparation, 0.71 s holding the
writer and 0.009 s waiting for it. Additional writers address little of that
mean directly.

## Write contract

Camayoc owns the watched repository registry, mapping, shapes and stored
queries. Derive the member IRI in `scripts/github_ingress.py` as

```text
graph_iri() + "/repo/" + base64url_unpadded(UTF8(repository.node_id))
```

Use the exact opaque node ID from the authenticated, authorized watch
binding. Never route by full name or a caller-supplied graph. A rename or
transfer requires renewed watch authorization and retains the same member
if identity is unchanged. Quarantine missing, ambiguous or changed identities.
Preserve existing entity, branch, label, activity and episode identifiers.
Only the graph coordinate changes.

One delivery mutates one member. A fork PR belongs to its base repository.
Where the current mapper describes the head repository and branch, emit
only the local relationship to the foreign IRI. The other owner alone
asserts or retracts its description. HTTP refuses mutations spanning owner
files. Use the same rule even within one file. Validate against ROOT policy
shapes with the target post-state and explicitly admitted reference graphs.
Defer or refuse if required foreign types cannot be proven. Never invent a
stub to pass validation.

Partition batches before eliding unchanged repository assertions. Include
repository identity, member IRI and mapping generation in assertion cache
and replay receipt keys alongside existing keys. Test replay after a
generation change against migrated receipts so a retry cannot duplicate
events or suppress a required first assertion.

## Selecting all GitHub graphs

Camayoc publishes a versioned named dataset from authorized watched
repository data joined to active Quipu `GraphSetCatalog` entries. Each
member must map to exactly one owner. Watch changes produce a new manifest,
never a source list. Pin generation, members and a vector of store ID,
epoch and transaction per owner for each read. Require explicit dataset
selection, including for variable `GRAPH ?g` queries. ROOT is no fallback.

Quipu owns generic routing and dataset execution. Group members by owner,
preserve named graph bindings and evaluate joins, ordering, aggregates and
limits over the complete selected dataset. For example, join a base PR to
its fork branch before applying a global limit. Refuse incomplete authority,
missing members, stale generations, unavailable snapshots or unsupported
cross-owner operations. Never return partial dashboard totals.

## Sizing evidence and limits

The 2026-12-20 census grouped distinct `inGitHubRepository` edges by
repository object in the explicit ingress graph. The second measure counts
distinct linked subjects per repository with `occurredAt` in the UTC day
starting 2026-12-18 01:30 inclusive. Ranks are anonymous and local to this
sample. Neither column measures deliveries.

| Rank | Membership facts | Event-time subjects |
|---|---:|---:|
| 01 | 265118 | 4665 |
| 02 | 133946 | 2989 |
| 03 | 24466 | 763 |
| 04 | 18220 | 311 |
| 05 | 16867 | 0 |
| 06 | 15817 | 210 |
| 07 | 15692 | 229 |
| 08 | 9191 | 499 |
| 09 | 5524 | 110 |
| 10 | 2044 | 30 |
| 11 | 1388 | 34 |
| 12 | 1005 | 6 |
| 13 | 935 | 0 |
| 14 | 692 | 0 |
| 15 | 18 | 0 |
| 16 | 18 | 0 |
| 17 | 14 | 0 |
| 18 | 4 | 0 |
| 19 | 2 | 0 |
| 20 | 2 | 0 |
| Total | 510963 | 9846 |

The top two account for 78.1% of links and 77.7% of event-time subjects.
The latest event was at 2026-12-19 01:29:47 UTC. The empty day ending
2026-12-20 07:30 UTC therefore cannot establish zero arrivals.

Two measurements remain mandatory before splitting.

- **Owned quads per repository** remain unknown. Expansion across predicates
  exceeded the million-row join bound. On an offline snapshot assign each
  quad once by producing repository, retaining provenance and counting
  foreign references at source. Reconcile assigned plus unresolved counts
  to the source total. Set aside ambiguous and unassigned rows for review
  and block migration until resolved.
- **Received deliveries per repository per day** remain unknown. For a
  complete retained spool interval, group webhook IDs by authorized
  repository, deduplicate retries by delivery ID and count first
  `deliveries.received_at` in each half-open UTC day. Report poll records,
  unmapped receipts and retention gaps separately. Include peak hourly
  counts for capacity testing.

## Aggregate pilot budget

Per GitHub owner allow one writer worker with one connection, two pooled
reader connections and 64 MiB total page cache. Count attached reads
against the same aggregate ceilings. The pilot allows at most three GitHub
owners, nine connections, three writer workers and 192 MiB cache combined.

| Layout | Files / maximum read fanout | Connections | Writers | Cache MiB | Links per file | Weighted links |
|---|---:|---:|---:|---:|---|---:|
| A shared | 1 | 3 | 1 | 64 | 510963 | 510963 |
| B per repository | 20 | 60 | 20 | 1280 | 2 to 265118 | 169988 |
| C two dedicated plus remainder | 3 | 9 | 3 | 192 | 265118, 133946, 111899 | 191187 |

Weighted links sum each file's link count times its share of event-time
subjects, assuming linear scans. This proxy estimates neither bytes nor
latency. A keeps rollback local. B minimizes individual domains but exceeds
every cap. C requires distributed reads even with only two hot repositories.
Bound queues and reader concurrency. Measure peak RSS, heap, file-backed
memory and remaining process headroom with other owners active. Refuse
expansion if memory headroom or fanout cannot be demonstrated.

## Episode cost and promotion criteria

Quipu's `src/episode/github_hot_repo_bench_tests.rs` paired the same target
and payload in one versus three repositories with 32 members each. These
are milliseconds per create from one unoptimized sample per case, recorded
in Quipu's `docs/development/episode-phase-metrics.md`. Resolution sums
reader matching, label indexing and vector matching. Post-state validation
is part of writer SHACL. Do not add overlapping phases.

| Identity and scope | Facts | Resolution | Post-state SHACL | Writer SHACL | Writer hold | Wall |
|---|---:|---:|---:|---:|---:|---:|
| New isolated | 143 | 0.972 | 9.625 | 9.632 | 65.809 | 108.958 |
| New shared | 273 | 2.384 | 5.018 | 5.025 | 48.545 | 58.910 |
| Known isolated | 172 | 0.106 | 4.270 | 4.275 | 52.490 | 58.438 |
| Known shared | 302 | 0.112 | 4.587 | 4.593 | 40.970 | 47.530 |

All four pairs including invalid controls agreed on verdicts, response
identities and target triples. Refusals left the target unchanged. New
identity resolution took less time in isolation, but both isolated creates
took longer overall. Neither the process peak of 84,200 KiB nor these
timings establish a per-owner budget or a speedup at census scale.

Repeat matched release runs against full shared and candidate partitions
sized from attributed quads and receipt rates. Hold shapes, payloads,
target state and hardware constant. Separate cold and warm runs, new and
known identities and refusal controls. Record phase distributions, writer
hold, wall time and peak RSS. Promote C only if resolution p95 falls at
least 20% versus A, p95 of per-episode resolution plus post-state SHACL
also falls, identities and verdicts remain identical and aggregate limits
hold. Otherwise retain A.

## Rehearsal and reversal

1. Verify executing revisions and disabled routing configuration. Inventory
   explicit, default and variable-graph readers. Exercise Camayoc stored
   queries, Chaski lifecycle and deadline rules, workflow recruitment,
   tracker joins and dashboards against the pinned dataset. Unresolved
   variable selectors or unknown dashboard coverage block cutover.
2. Freeze draining at a durable spool cursor, retain arrivals and fence the
   old writer. Use reversible migration tooling with a recorded source to
   member mapping. Check canonical quad hashes after graph substitution,
   per-graph counts, provenance, membership retractions, replay and
   cross-repository query parity.
3. Switch catalog, producer generation and readers together under the
   fence. Resume only after parity checks. Never dual-write.
4. To roll back, fence new writes, capture the last committed cursor and
   reverse the mapping including commits since cutover. Verify parity,
   restore prior catalog, receipts and readers, then resume from that
   cursor. Keep the fence on any mismatch.
