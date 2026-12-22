# GitHub open PR index

**Implementation status (2026-12-21) — opt-in writer and packaged reader,
tested offline. Activation requires backfill, caller admission and store
qualification.** No deployment, owner migration or registry changes.

## Read contract

`camayoc_github_open_pr_states` takes the repository node IRI in `repo`
and the existing optional `githubGraph` IRI. It returns `pr number at kind
head draft` ordered by number, without a limit. Head and draft can be absent.
Both the legacy text lookup and the exact PR IRI lookup remain unchanged.

Require a complete successful response, the exact columns, a positive
integer number, PR IRI, instant and kind on each row, and unique PRs and
numbers. **Reject the whole response on number -1**, including a mixed
response. This is the first row in number order when a slot lacks required
fields. A missing ready marker or pending work yields only refusal rows.
A ready repository without open entries returns zero rows. A truncated
response never establishes absence. Do not issue a history query on failure.

Quipu SELECT has no verified way to raise a transport error for incomplete
data. Callers must implement this rejection before registration. An
unmodified caller that ignores invalid rows is unsafe. The reader cannot
detect an omitted slot, an uninstrumented writer or an upstream delivery
outage. Require exclusive writer routing, periodic independent parity,
healthy drain and poll coverage, and an external freshness deadline.
Suspend reads on unknown coverage, stale checkpoints, unresolved refusals
or excessive spool lag. Event time measures the event, not synchronization.

## Write protocol

Set `CAMAYOC_GITHUB_PR_INDEX=1` on **all** GitHub drains in the admitted
scope. Use one serialized writer per graph, including reconciliation.
Ship `scripts/github_pr_index.py` beside the producer. Reject mixed versions.
The graph and namespace come from the existing writer configuration.

1. The writer includes repository-to-activity pending edges in the same
   `/episode` as every PR activity, including merged batches. A versioned
   deterministic episode name avoids changing the content of an old
   episode under its old name. Activity IRIs and event keys are unchanged.
   Duplicate spool keys already acknowledged need no action.
2. One graph-local `/update` replaces the winners, open membership and
   copied display fields together for distinct slots. Each slot IRI uses a hash of the two full
   IRIs (repository, PR) separated by a zero byte. The winner is the maximum
   of the XSD instant and the activity IRI string, just as in the v2 lookup.
   Offset equivalents tie. A closed or merged winner leaves just its winner
   pointer to prevent stale reopening. A later reopen can win. Replacement
   clears optional fields absent from the new winner. No activity or PR
   facts are retracted.
3. A second conditional update checks each activity against its stored
   winner and removes its pending edge only if the winner is at least as
   recent. A short count requires confirming that all targeted pending
   edges are absent. Refusal, timeout or ambiguous acknowledgement leaves the
   delivery retryable. A lost episode reply goes through existing content
   hash reconciliation. Each confirmed member runs the same finish step.
   Replay after either update is safe. During interruption any remaining
   pending edge invalidates the repository, including earlier batch members.

There is no assumed transaction spanning HTTP requests and no proven
cross-owner compare-and-swap. Require atomic episode acceptance, atomic
single-graph DELETE/INSERT and snapshot reads on the same owner. If routed
updates, read-after-write consistency or serialized ownership are unavailable,
hold activation for store support. Do not write owner databases directly.

The read touches only readiness, pending edges, open membership and six
open-only predicates. Keep the individual pattern groups separate. On the
tested engine a combined basic graph pattern incurred history-sized cold
allocation even for projection predicates. Closed pointers and history
never occur in the SELECT. Sorting costs O(open log open). Account for
other open slots in a shared graph and outstanding pending edges when
sizing the owner. Each PR activity adds one pending edge. Each distinct
slot adds up to eight slot/membership assertions.

Group up to 50 PR activities per episode chunk. Split again if either
form exceeds 256 KiB and refuse an oversized singleton. Within a chunk,
compare zoned whole seconds, exact fractional digits and activity IRI to
select one candidate per slot. The store rechecks that candidate against
the existing pointer. Each UNION arm binds its own identifiers in the
episode graph. Closed winners leave the open subject unbound. The second
request checks all members, including superseded ones. A split or retry
can revisit the same slot safely. Receipt recovery can still finish
individual deliveries. There is no batch-wide atomicity across chunks.

## Backfill and private qualification

1. Require explicit release and authorization for a disposable copy.
   Keep original owners and sidecars untouched. Work on a fresh writable
   clone with private configuration, loopback only, no upstream, credentials,
   embedding or forwarding. Pin server, namespace, graph, manifest versions,
   repository list and source transaction. Stop writers and drain old receipts.
   Keep the reader disabled and remove readiness before rebuilding.
2. Enumerate the complete pinned graph export locally, including closed PRs.
   Require one PR number, repository, state, kind and valid zoned instant per
   PR event, and at most one head and draft. Check PR and activity repository
   agreement. Refuse incomplete pages, conflicting identities or missing
   evidence. For each `pull_request.*` activity call
   `github_pr_index.updates(ns, graph, repo, pr, activity, state)` with full
   IRIs. Submit the two returned strings in order as form `update` with
   authorized actor and source to the clone's `/update`. Replay in any order.
   Start from clean projection predicates on restore or corruption.
3. Independently reduce the export by instant then IRI per PR. Compare all
   winner pointers including closed PRs, all six open bindings, optional
   absence and membership counts. Require zero pending edges. Only then
   assert `<repo> aegis:githubPRIndexReady true` in that graph via governed
   update. Load the exact packaged manifest on the clone and compare actual
   ordered `/ask` output with the independent result. Verify default and
   explicit graphs, empty sets, over 101 rows, stale replay and interrupted
   batches. Check all five served parameter contracts against the package.
4. Record cold after write and repeated warm latency, request peak allocation,
   count and truncation at fixed open size as history grows. Measure episode
   and finish time separately. Keep data and request logs private. Apply the
   agreed read and drain budgets before rollout. A timeout is a failed sample.
5. Repeat the qualified sequence under separate deployment authorization.
   Resume only instrumented writers, verify catch-up and admit compatible
   readers last. To roll back, disable readers, withdraw readiness, finish
   pending receipts, then revert writer configuration. Preserve history and
   require fresh reconciliation before reactivation.

For a synthetic reproduction with a local compatible `quipu-server` on PATH,
run from the repository root. The harness creates its own temporary database
and refuses an unavailable explicitly configured binary.

```bash
CAMAYOC_INDEX_SCALE=1 uv run --frozen --python 3.11 --group review \
  python -m pytest -q -s tests/test_github_pr_index.py tests/test_github_queries.py
```

For write cost, run the following test on each revision with the same
test file and server binary. Each sample uses a fresh loopback store with
GitHub shapes loaded. Compare the unmarked episode with marked episode
plus finish, counting requests before the parity read. Mixed episodes
alternate PRs and pushes starting with a PR. Repeated updates use distinct
heads on one PR. Local timings exclude spool handling, contention, routing,
retries and drain sleep. They cannot establish production capacity.

```bash
CAMAYOC_INDEX_COST=1 python3 -m unittest discover -s tests -p test_github_index_cost.py
```

## Disposable export rehearsal

Run from the repository root on Linux in an isolated workspace. Use an
independently approved, complete single-transaction N-Triples export of
one GitHub graph, with no paging or continuation. Keep the files private.
Supply the SHA-256 of the exact JSON pin file from a trusted source separate
from the export. Computing a replacement pin from an incomplete download
invalidates the completeness check.

```bash
uv run --frozen --python 3.11 --group review python scripts/github_pr_backfill.py \
  "$PIN_FILE" "$APPROVED_PIN_SHA256" "$EXPORT_NT" "$SERVER_BINARY"
```

The JSON object has exactly these keys. All hashes are lowercase SHA-256
hex of file bytes.

- `namespace` and `graph` match the packaged reader prefix and default graph.
  `repositories` lists every repository node IRI exactly once, including
  empty repositories.
- `transaction` is a nonempty snapshot identifier string. `complete` is
  boolean true. `export_sha256` binds the entire file to this attestation.
- `triples` counts parsed statements. `prs` and `activities` count distinct
  typed PRs and GitHub activities. `pr_events` counts distinct activities
  with a `pull_request.` kind, including closed history.
- `server_sha256` pins a trusted standalone Linux server executable.
  `manifests` maps each of the five packaged GitHub query names to the
  hash of its JSON file.

The exporter must attest graph scope and completeness at the pinned
transaction. A local file cannot prove the exporter saw every source page.
Repository and PR node IDs must resolve to their subject IRIs. Every PR
needs history and a unique positive number within its repository. PR
events need matching activity keys, repository and entity edges, a state,
a kind and a zoned string timestamp. Include available merged, draft and
head values. The reducer checks cardinality before ranking events.

The harness reconstructs only the facts needed for index updates plus
one pending edge per event. It ignores old projection data. It accepts
no endpoint, owner path or credentials. The child uses a private temporary
directory, an isolated environment and a single loopback connection whose
accepted socket must belong to the child according to Linux procfs.
Run only in a private environment with no other clients or upstream access.
The entire export must fit in memory and each predicate scan must fit in
one complete response. A refusal, truncation or ambiguous write fails the
run. Discard the temporary store and start fresh after any failure.

Only exact projection parity permits local readiness. The script then
compares ordered default and explicit graph results and prints aggregate
timings and server allocation peaks. The cold sample is the first read
for that repository after readiness. These measurements exclude source
export, episode acceptance and production contention. No readiness or
configuration survives teardown. This does not qualify owner routing,
atomicity, production capacity, delivery coverage or reader activation.

For a synthetic rehearsal including interrupted replay and history growth
with a compatible server on PATH, run the following command.

```bash
CAMAYOC_INDEX_SCALE=1 uv run --frozen --python 3.11 --group review \
  python -m pytest -q -s tests/test_github_pr_backfill.py \
  tests/test_github_pr_index.py tests/test_github_queries.py
```
