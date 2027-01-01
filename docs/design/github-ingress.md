# GitHub ingress: one reader, typed facts, events

**Status: proposed (2026-10-28).** Shapes and the producer are source only.
Nothing is deployed, scheduled or registered with GitHub by these changes.

## 1. Problem

GitHub activity reaches the stack through four separate readers, and none of
them writes facts that another tool can query:

| reader | what it reads | where the result goes |
|---|---|---|
| `aegis/scripts/gh-ci-watch.sh` (cron) | `gh run list` per repo and workflow | Prometheus metrics, crew inbox, escalation items |
| `aegis/scripts/github-issues-patrol.sh` | `gh issue list` on one repo | tracker items |
| participation watch (aegis-2no) | GitHub notification mail over IMAP | `st inbox hammond` |
| `camayoc/emitters/github/changes.py` | GraphQL, PRs updated since a time | CDEvents for DORA lead time |

The shared REST quota ran out twice in one hour on 2026-10-21 (aegis-izs). On
that day 1,310 of 1,402 sampled `gh` processes came from cron, and
`gh-ci-watch.sh` alone made 27% of them. Pull request, review and merge work
cannot react to GitHub: no reader turns a review or a green check into
something chaski can route.

This design replaces those readers with ONE ingress. It writes each GitHub
activity into Quipu as typed facts. The write's own transaction emits the Quipu
events that chaski routes on.

```text
GitHub --webhook--> receiver --+
                               +--> spool (dedup by delivery) --> mapper --> Quipu /episode
GitHub <--poll (budgeted)-- poller --+                                      |
                                                    entity.added/updated, episode.ingested
                                                                            v
                                                     chaski (c01c.4 rules) --> st jobs (c01c.2)
```

## 2. Entities and natural keys

All terms are in the `aegis:` namespace, as for the delivery vocabulary.
Classes are prefixed `GitHub`. This avoids a clash with shuttle's
`aegis:WorkflowRun` and keeps the forge's meaning out of generic names. The
shapes are in `shapes/github.shapes.ttl`.

| class | GitHub object | natural key | node name |
|---|---|---|---|
| `GitHubRepository` (`rdfs:subClassOf schema:SoftwareSourceCode`) | repository | `node_id` | `github.<node_id>` |
| `GitHubPullRequest` | pull request | `node_id` | `github.<node_id>` |
| `GitHubIssue` | issue | `node_id` | `github.<node_id>` |
| `GitHubComment` | issue comment, review comment | `node_id` | `github.<node_id>` |
| `GitHubReview` | pull request review | `node_id` | `github.<node_id>` |
| `GitHubWorkflowRun` | Actions workflow run | `node_id` | `github.<node_id>` |
| `GitHubCheckRun` | check run | `node_id` | `github.<node_id>` |
| `GitHubRelease` | release | `node_id` | `github.<node_id>` |
| `GitHubBranch` | push or PR head/base | owning repository `node_id` + full ref | `github.branch.<digest>` |
| `GitHubLabel` | PR label with global id | label `node_id` | `github.<node_id>` |
| `GitHubLabel` | PR label without global id | repository `node_id` + case-folded label name | `github.label.<digest>` |
| `GitHubPush` | push (no node id) | repository `node_id` + ref + before + after | `github.push.<digest>` |
| `GitHubActivity` | one observed change to any of the above | activity key (below) | `github.activity.<digest>` |

For Chaski, prepend the configured ontology namespace to the node name.
For branches and fallback labels, join the two key fields with one NUL,
encode as UTF-8 and take the first 32 lowercase hex digits of SHA-256.
Use Unicode case folding for label names. Preserve branch case and slashes.
Prefix PR refs with `refs/heads/` to match branch pushes. Tags are excluded.
A fork head uses its own repository. A numeric repository ID matching
the base also identifies a same-repository head. Skip heads whose owner is
missing or ambiguous.

Load the GitHub shapes before enabling ingress. Quipu attaches episode
provenance to both classes. Both label actions link the activity to the
label via `githubLabel`. A labeled event also asserts that edge on the PR.
After writing an unlabeled episode the writer removes only the PR edge in
the same graph via `/update`. The two requests are separate and the spool
marks the delivery written only after both succeed. The update uses
`QUIPU_BASE_NS` or the GitHub shapes' `aegis:` prefix.

GitHub node ids are global, opaque and stable across renames and transfers.
Within one id format they are unique across object types. Older repositories
can return legacy base64 ids, which may contain `=`, `+` or `/`. Those ids are
hashed (`github.b<sha256[:32]>`) instead of being sanitized. Sanitizing could
merge two ids. The exact id is always kept in `aegis:githubNodeId`.

**Stable entity facts** include node id, database id,
number, full name at first sight, URL, author and creation time. Labels
retain observed names across renames. The PR membership edge above is a
projection of the recorded label actions in delivery order. **Changing
state goes on `GitHubActivity`**: PR open, closed or merged, head commit,
draft, review verdict, run status and conclusion, attempt. This follows the
rule that a fact must be true when written. A PR's state is "the state on its
latest activity", which is a stored query evaluated when read. Only immutable fields should have a single-value constraint.

Not modeled: comment and review bodies, check logs and commit messages. Only
identifiers, times, verdict words and `@` mentions are stored. Mentions are
extracted from the text, which is then discarded. The `changes.py` rule applies
here too.

### 2.1 GitHubActivity

One record per distinct change, never updated:

- `githubEventKind`: a closed set, `<event>.<action>` (for example
  `pull_request.closed` or `workflow_run.completed`), or `push`.
- `githubActivityKey`: sha256 of the activity key. `occurredAt` (RFC 3339)
  comes from the payload, never the time the record was received.
- `aboutGitHubEntity`: the entity it changes. `inGitHubRepository`: the
  repository.
- `githubActorLogin`: who acted. `commitSha` (reused): the head commit the
  activity concerns.
- State, where the kind has it: `githubState`, `githubMerged`,
  `githubMergeCommitSha`, `githubDraft`, `githubBaseRef`, `reviewState`
  (reused), `githubStatus`, `githubConclusion`, `githubRunAttempt`,
  `githubRunStartedAt`, `githubRunPullRequests`, `githubMentions`, and
  `githubPrerelease`. A workflow run also has `githubCreatedAt` here, because
  a run held for approval gets a new value when it starts. The earliest is the
  creation.
- `githubUrl` of a release only once it is published. A draft has a temporary
  address that changes on publishing, so a draft gets none.
- Run identity, on the check or workflow run itself: `githubAppId`,
  `githubWorkflowId` and `githubRunEvent`. The run ID is the
  `githubDatabaseId` of a workflow run and part of the `githubUrl` of an Actions
  job; a rerun keeps it. An absent value means unknown. `githubRunEvent` and
  `githubRunPullRequests` need a receiver that stores them.

Activity keys are built from payload fields that both transports carry. The
same change therefore gets the same key whether a webhook or the poller
reported it. Time is used only where an action can repeat:

| kind | key fields |
|---|---|
| `pull_request.opened` | PR node id |
| `pull_request.closed` | PR node id, `closed_at` |
| `pull_request.synchronize` | PR node id, new head sha |
| `pull_request.observed` | PR node id, head sha, state, merged, `updated_at` |
| `pull_request.labeled` / `.unlabeled` | PR node id, label node name, `updated_at` |
| other `pull_request.*` | PR node id, `updated_at` |
| `pull_request_review.submitted`, `.dismissed` | review node id |
| `*_comment.created` | comment node id |
| `*.edited` (comments, reviews) | node id, `updated_at` (`submitted_at` for reviews) |
| `issues.opened` / `.closed` / other | as for pull requests |
| `check_run.*` | check node id, status, conclusion |
| `workflow_run.*` | run node id, `run_attempt`, status, conclusion |
| `push` | repository node id, ref, before, after |
| `release.*` | release node id |

Every key also includes the kind.

## 3. Graph placement and events

The [repository graph design](github-repository-graphs.md) proposes a staged
split. The placement below describes the current producer.

Each activity is one `/episode` with `group_id: "github"`. All of them go to
ONE registered operational graph, `{PLANE_NS root}/operational/github` (by
default `https://camayoc.local/operational/github`). It is labelled like a
window graph (`operational`, `fresh`, `soleRecord`), but it has no month.

Monthly windows were rejected in review of the producer PR. Activities would
be placed by `occurredAt`, so one PR's life would be split across months. Each
window would also need its own copy of every entity. Chaski would have to
describe two exact graph names and restart at every rollover. Freezing can be
revisited when volume calls for it. Entity IRIs do not depend on the graph, so
a later split would not rename anything.

The episode name is `github:<digest>`. Its source is
`github:mapping=<sha16>:<kind>:<digest>`. Every byte of the body comes from the
delivery and the mapping, so re-sending one delivery sends an identical
episode. Quipu's content hash (hq-fhc) then makes the re-ingest a no-op: no new
transaction and no new events. This was measured with quipu 0.16.0: the second
ingest reported `0 facts (tx 0)`.

The two transports can describe one change with slightly different bytes. A
webhook's `pushed_at` and the Events API's `created_at` can differ by a
second, for example. So the spool records each written activity key, and the
first transport to write an activity wins. A later delivery with the same key
is marked `duplicate` and is not written. Without that, one activity node
could end up with two `occurredAt` values.

The write lands as facts on the change feed in the same transaction. With a
quipu that has registered named-graph events (`event-push.md` §4), the same
transaction also emits these events:

- `episode.ingested` for `github:<digest>`, group `github`
- `entity.added` for the new `GitHubActivity`, and for any entity seen for the
  first time
- `entity.updated` for entities that already exist

Chaski does not route on Quipu event names alone. Their payload carries only
the subject, so a rule would have to read the facts anyway. The routing
contract for c01c.4 is an incremental adapter (`trigger: changes`) subscribed
to `types: [aegis:GitHubActivity]` and to the one `github` graph. It routes
on `githubEventKind`. The kinds chaski needs
first:

| kind | rule it feeds (c01c.4) |
|---|---|
| `pull_request.opened`, `.synchronize`, `.ready_for_review` | review job when CI is green and no non-author review exists after N min |
| `pull_request_review.submitted` (`reviewState` approved) | merge job through the per-repo serialized merge lane |
| `workflow_run.completed` / `check_run.completed` on the default branch, `githubConclusion` failure | main-CI-red triage job |
| `release.published` | install / announce jobs |
| `issues.opened`, `issue_comment.created`, `pull_request_review_comment.created` with `githubMentions` containing the watched login, or on a thread the login participates in | participation notice to the administrator (aegis-2no) |
| `push` to the default branch | bobbin reindex for GitHub-sourced repositories (now pull-only) |

## 4. Transport

### 4.1 Webhook receiver (primary)

A small stdlib Python service, `scripts/github_ingress.py serve`. It follows
the pattern of bobbin's `webhook-index.py`:

- **Authentication.** The receiver reads `X-Hub-Signature-256`
  (`sha256=<hex>`, an HMAC-SHA256 of the exact body) and checks it with a
  constant-time compare before parsing any JSON. The secret comes from an
  owner-only file (`--secret-file`) supplied by the deployment. It
  is read once at startup. An empty or missing secret refuses every delivery,
  so the receiver fails closed. The secret never appears in logs, the spool
  or Quipu.
- **Limits.** Bodies over 5 MiB get 413. Repositories outside `--repo`
  (`owner/name`) are acknowledged and ignored, never written. `ping` is
  acknowledged.
- **Spool first.** The receiver writes `(delivery id, event name, redacted
  body)` to a SQLite spool (WAL, `synchronous=FULL`), then answers 202. GitHub expects an
  answer within 10 s, and nothing slow happens before the answer. A delivery
  id already in the spool gets 409 (a replay; see the hardening below). GitHub keeps
  `X-GitHub-Delivery` on manual and automatic redelivery, so this is the
  first idempotency layer. With more than 10,000 entries pending (a long Quipu
  outage, for example), the receiver answers 503 rather than fill the disk.
  GitHub then shows the delivery as failed. Each connection times out after
  10 s. An insert that fails before its commit, for example on a locked
  spool, stores nothing. It answers 503 and counts as `spool_error`, and the
  receiver drops that request's own claim on the body, so a redelivery is
  accepted. If the commit itself fails, the row may be stored: the answer is
  503, the verdict is `spool_uncertain`, and the body stays known. Both are
  counted even when the deadline has already cut the connection, and neither
  counts against the sender's rejection budget.
- **Privacy.** Before anything is written, the spool keeps only the fields
  the mapper reads:
  - ids, numbers, times, state, shas and refs
  - logins (author, sender and actor)
  - the issue's pull-request marker

  `commits`, `head_commit`, `pusher` and every email are dropped. A PR, issue,
  comment or review body is replaced by its `@`-mentions. Mention extraction
  gives the same result on the replacement, so a replay maps byte-identically.
  The spool file and its `-wal` and `-shm` files are created with mode 0600.
  Settled entries are kept for `--retain-days` (default and minimum 14),
  so a legacy shorter flag cannot purge quarantine evidence before investigation.
  Pending/hydrate rows and activity-key deduplication remain exempt from purge. The activity-key ledger holds keys only, and is
  kept.
- **Drain.** A worker thread maps each eligible pending entry and posts it with
  `planes._post("/episode")`. Before its first write it registers and labels
  the `github` graph, both or neither. An unlabel also requires the edge
  removal described in §2 before the entry can be marked `written`. A failed post
  stays pending with exponential backoff. When the outcome of a sent
  `/episode` request is uncertain, the spool retains the episode name and
  Quipu content hash in the retry reason. Before resending, the drain reads
  that episode in the GitHub operational graph. A `prov:generatedAtTime`
  and matching `aegis:contentHash` confirm the write, so the drain skips
  the POST and completes any outstanding label removal. An empty result
  permits a retry. A failed, incomplete or conflicting read leaves the
  delivery pending with an `UNKNOWN` reason. An unrecognized action on a
  mapped event is marked `quarantined` with its reason, never
  dropped. The receiver's metrics report it, and it never blocks the queue.

**Internet-facing hardening (aegis-xxoa.5).** The public route has no source
filter, so the receiver narrows what it accepts itself:

- Only `POST` on the one path. Any other method on that path gets 405, and any
  other path gets 404. Every refusal is bare: no body, `Connection: close`.
- Source ranges (`serve --source-allowlist FILE`, optional). Behind Tailscale
  Funnel the TCP peer is always loopback. Funnel overwrites `X-Forwarded-For`
  with the real client address (measured: a forged value arrived replaced) and
  marks the request `Tailscale-Funnel-Request`. So the forwarded address is
  trusted only from a loopback peer on a Funnel-marked request, and only as one
  bare address. It must fall in GitHub's `hooks` ranges from
  `api.github.com/meta`. Anything else gets 403 (`source`) before the body is
  read. `meta-refresh --out FILE`, run on a timer, writes those ranges
  atomically. A failed fetch or an empty or invalid list leaves the old file in
  place. A missing, unreadable, empty or older-than-`--source-max-age` (default
  2 days) file refuses every request (`source_unknown`), so the check fails
  closed. This is a second layer: HMAC stays the gate.
- Order of checks: rejected-request rate limit, path, source ranges (when
  set), header count (at most 64,
  431), `Content-Length` (required, 411; at most `--max-body`, 413, unread),
  HMAC over the raw body (401), event and delivery header syntax (400),
  optional explicit event allowlist, `application/json` (415), then JSON.
  By default, signed unknown events for watched repositories enter the spool
  as pending. The receiver and drain share the ignored-action classifier.
  The receiver acknowledges matches with 202 before either inbox can fill,
  stores no delivery or recruitment row and increments
  `camayoc_github_ingress_events_total` with `event`, `action` and
  `outcome="ignored_at_receive"`. Only the in-memory body replay check remains
  for these deliveries.
- A validly signed delivery whose id is already in the spool is a replay. It
  gets 409 and is not spooled again. The same signed body under a fresh
  delivery id (a captured body) also gets 409 (`replay_body`), from a bounded,
  expiring in-memory digest set. The spool keeps ids for `--retain-days`.
  After that, the activity-key ledger still stops a second write.
- Each connection has one wall-clock budget, `--request-deadline` (default
  10 s), for headers, body and answer. The socket timeout bounds only each
  read, so without it a client trickling a byte per read held a slot forever.
  A connection past its deadline is shut, counted as rejected (`deadline`) and
  spools nothing.
- At most `--max-concurrent` (default 32) requests are in flight; extra
  connections are closed unanswered. A token bucket is spent only by rejected requests. While
  it is empty, every request gets 429 before its body is read, so a flood of
  forgeries costs one header parse each. A real delivery refused this way is
  recovered by the poller.
- One stderr line per request: verdict, status, event and delivery id, each
  only when well-formed. The request line, header values and the body are
  never logged. `--metrics-file` writes verdict counters and the last accepted
  time as a node_exporter textfile, for the reject-spike and no-delivery
  alerts.
- `serve --no-drain` holds no Quipu credential. A separate
  `drain --post --loop SECONDS` process, running as a different user, maps and
  writes. `--spool-group-shared` makes the spool files 0660, so the directory's
  group decides who may share them.

**Hosting and reachability.** The receiver accepts deliveries and the
drain writes facts into Quipu before Chaski queues reactions. Chaski's
`external_event.py` queues reactions without writing facts. The deployment
owner selects the host and approves public exposure and registration (§7).
Until the endpoint is reachable and verified, use the poller.

### 4.2 Budgeted poller (fallback, and the only path until §7)

`scripts/github_ingress.py poll` puts entries into the same spool as the
receiver, and the same mapper drains them. It calls the API only through `gh`,
which holds the credential. That way the aegis-izs `gh` shim attributes and
meters every call.

- **Sources per repository.** It reads `GET /repos/{r}/events`, which covers
  pushes, pull requests, reviews, review comments, issues, issue comments and
  releases. It also reads `GET /repos/{r}/actions/runs?per_page=20` for
  workflow runs. Check runs are not polled: one request per commit is too
  expensive, and `workflow_run` covers CI for Actions repositories.
- **Open pull requests (aegis-xxoa.5).** The Events API reaches only the last
  ~100 events, so an open PR that has been quiet longer than that never
  appears there. Each cycle also reads `GET /repos/{r}/pulls?state=open`, one
  page of 100 with an ETag, and spools every open PR as a
  `pull_request.observed` sighting. A sighting is not a GitHub event. It
  records the PR as GitHub reports it, at its `updated_at`, with no actor. Its
  key (above) is the same for an unchanged PR, so re-reading the list writes
  nothing new. The spool remembers which PRs the last complete list showed
  open. One that is missing from the next list is fetched once (the normal
  hydration path) and recorded as fetched: closed, merged or still open. That
  covers a close the Events window missed. A full page counts as truncated:
  it adds sightings, but an absence from it never counts, so a PR is never
  presumed closed. A failed or 304 list changes nothing. Measured 2026-11-12
  on `intigraph/quipu`: 17 of 17 open PRs observed in one dry-run cycle. The
  Events window alone had reached 19 recently active PRs, some of them closed,
  and missed quiet open ones such as #1078 and #1136.
- **Conditional requests.** Every read sends the stored ETag. A 304 costs no
  primary quota. On a quiet repository nearly every request is a 304.
- **Budget.** A local hourly token bucket, `--budget-per-hour` (default 300,
  6% of 5,000), counts every request except the free `/rate_limit` read.
  Before each cycle the poller reads `/rate_limit` and spends nothing below
  `--reserve` (default 1,000). The interactive crew keeps that reserve. When
  the budget runs out mid-cycle, the poller stops and says so in its receipt.
  It never sleeps inside a request.
- **403 and 429.** Either response ends the cycle at once. The poller then
  persists `backoff_until` in the spool and makes no call at all, not even
  `/rate_limit`, until that time passes. The time is the first of these that
  applies:
  1. `Retry-After`
  2. `x-ratelimit-reset`, when `x-ratelimit-remaining` is 0
  3. an exponential delay: 60 s doubling to at most 1 h, reset by the next
     clean cycle
- **Cadence.** It waits at least `X-Poll-Interval`, which GitHub sets (usually
  60 s), and never less than `--interval`.
- **Hydration.** Events API payloads are smaller than webhook payloads. This
  was measured on `intigraph/camayoc` on 2026-10-28. A `PullRequestEvent`
  carries only `id`, `number`, `url`, `head` and `base`. It spells a merge as
  action `merged`, and a review as `created`. `PushEvent` has `head` instead
  of `after`. The `repo` object has no `node_id`.

  The poller handles each of these:
  - It fetches the repository object once and caches it in the spool.
  - It fetches a trimmed pull request once, by its API URL, and counts the
    request in the budget.
  - It keeps the event's own head, base and action, because the fetched
    object shows the PR as it is now, not as it was at the event. It drops
    `draft`.
  - It renames the actions through `mappings/github.json`.

  An event that needs a fetch is spooled in state `hydrate`, which the drain
  does not read. Its fetch runs in the same cycle, once per object. A fetch
  that fails because the budget ran out, a 5xx or a rate limit leaves the
  entry in `hydrate`. Its attempt count goes up, it waits with backoff, and a
  later cycle retries it. Only a real 404 or 410 releases the trimmed object
  to the drain, which then quarantines it with the missing field named. The
  events ETag can move on safely, because a deferred event is already in the
  spool.
- **Spool keys.** `poll:<events-api id>`,
  `poll:run:<run id>:<attempt>:<status>:<conclusion>`,
  `poll:pr-open:<node id>:<head sha>:<updated_at>` and
  `poll:pr-gone:<node id>:<last seen updated_at>`. These differ from
  webhook delivery ids, but the activity key is the same for the same change.
  The spool's activity ledger therefore writes it once (§3).

### 4.3 Threads outside watched repositories

A user may participate in upstream threads without permission to register
a webhook on the repository.
Phase 2 adds a third poller source:
`GET /notifications?participating=true` (ETag'd), which re-uses hydration to
fetch the subject thread. That replaces the Gmail IMAP path. It is not in the
first producer.

## 5. What happens to the existing readers

| reader | keeps | moves |
|---|---|---|
| `gh-ci-watch.sh` | Its transition state machine (BROKE / RECOVERED / TERMINAL-CANCELLED), metrics, and auto-deploy P1 promotion, until c01c.4 ships the main-CI-red rule. | Its `gh run list` polling moves to the ingress. The watcher reads the latest `workflow_run.completed` activity per (repository, workflow) from Quipu. This drops about 27% of the measured `gh` burn. Once chaski's triage rule is live, the script keeps only the Prometheus exporter, or retires. |
| aegis-2no participation watch | Discord half, unchanged (not GitHub). Its acceptance contract: one delivery per natural event, no duplicates on replay. | The GitHub half (IMAP of notification mail) moves to `GitHubActivity` plus a chaski participation rule. The "natural comment, review and mention samples" its acceptance waits on can then be counted in Quipu. |
| `github-issues-patrol.sh` | Nothing. | It becomes a chaski rule: `issues.opened`, then a tracker item. |
| `emitters/github/changes.py` | The CDEvents output contract for DORA. | Its GraphQL reads become a projection of GitHub activities, with no API calls (follow-up). |
| bobbin webhook (Forgejo) | Unchanged. | GitHub-sourced repositories gain push reindexing through chaski (`push` to the default branch). |
| `shantytown/pr_binding_check.py` | Unchanged (on-demand read). | Nothing. |

## 6. Idempotency and failure, end to end

1. **Same delivery twice.** The spool refuses it by delivery id and answers
   200.
2. **Same change from webhook and poller.** The activity key is the same, and
   the spool's activity ledger marks the second one `duplicate`. Where the
   two transports disagree on the timestamp a key uses (a reopen, an edit),
   both are written. Consumers treat activities as at-least-once.
3. **Lost Quipu response.** Resend. The body is byte-identical, so Quipu's
   content hash makes the second write a no-op.
4. **Mapping change.** The mapping sha in `source` changes, so a re-mapped
   activity is a NEW episode over the same activity node. It is replayable
   from the spool, which keeps redacted bodies for `--retain-days` (default
   and minimum 14 days).
5. **Unknown event or action.** An unknown event type remains pending until
   the mapping includes it. The drain skips these rows before applying the
   batch limit. An unknown action on a mapped event is quarantined and counted. It is never guessed or dropped. An action that is known but
   carries no modelled fact is listed under the event's `ignored` key in
   `mappings/github.json` and settles `ignored` with its reason (aegis-ov41:
   `pull_request` enqueued/dequeued/auto_merge_enabled/
   auto_merge_disabled, no merge-queue or auto-merge setting shape; `release.created`, whose fact is `published`).
6. **Receiver down.** GitHub marks the delivery failed and does not retry
   automatically. The poller's next cycle covers the gap from the Events API,
   which keeps 30 days and 300 events. A long outage can be replayed from the
   GitHub "recent deliveries" API (follow-up).

7. **Repository metadata, once per change (aegis-xxoa.5.1).** Quipu dedups
   facts per source, and every delivery is its own source. When each episode
   re-asserted the repository node, intigraph/quipu's node grew to 12,500
   sources x 8 rows (100,000 active rows; 7 values identical 12,500 times),
   which hit the post-state verify cap behind aegis-ov41. The drain now keeps
   the digest of the repository node it last saw WRITTEN (spool table
   `repo_assertions`) and omits the repository from `nodes` when its content
   matches that digest. Its `inGitHubRepository` edges retain the same local
   name, which Quipu resolves to the existing repository IRI. Even a minimal
   typed identity stub causes per-episode `prov:wasGeneratedBy` rows, so no
   repository stub is sent. A change to any repository value includes the full
   node again. The drain compares full nodes when grouping deliveries so a
   change back to an earlier value starts a separate write. Each write checks
   the current spool digest, including each half of a refused batch after a
   split. The seven edge constraints require the producer IRI pattern and
   `sh:class GitHubRepository`. Quipu resolves the class from the episode,
   its destination graph or ROOT. Install a Quipu build containing
   intigraph/quipu#1445 before loading these shapes. On older builds, restore
   the IRI and pattern checks alone to avoid repeated full-node retries.
   A failed write records nothing. If the store refuses an
   edge-only reference (for example after a store rebuild), the drain forgets
   the digest and retries with the full node; only a full body's refusal is
   quarantined as permanent. The refusal marker survives timeouts and
   restarts. Other retries check the current digest so a transport failure
   adds no repository provenance. A fresh spool or explicit digest reset causes
   a full assertion. Deployments retaining the spool retain `repo_assertions`.
   The disposable HTTP/SQLite regression checks that eight unchanged
   deliveries leave all eight initial repository rows unchanged, including
   provenance, while activity and subject edges resolve to the original IRI.

   **Deployment acceptance remains separate from source validation.** Harding
   owns the goldblum automation server's camayoc pin bump and normal install.
   After merge and install, record the serving source identity and compare
   exact repository-node active rows and distinct predicate/value counts in
   the operational graph across 30 minutes of naturally flowing deliveries.
   The unchanged repository's row count must stay flat. Roll back through the
   normal pin path if reference-only deliveries fail; do not replay deliveries
   or retract historical provenance as part of this change.

   **Retracting the existing duplicates is a separate, reviewed, one-way step.
   It is planned here and not run.**
   1. Measure each repository node: `COUNT(*)` of active rows against
      `COUNT(DISTINCT predicate, value)`, and record the numbers on the item.
   2. Keep exactly one source per repository: the newest episode that
      asserted the current values. Only sources whose ONLY facts on that
      node are the duplicated metadata are candidates. An episode's activity,
      subject and edge facts are never candidates, so episode-scoped
      retraction (`quipu_retract_episode`) is the wrong tool. It would close
      the activity too.
   3. Do a dry run through the governed retraction path. It must name the rows,
      show that the distinct (predicate, value) set on the node is unchanged,
      and show that `rdfs:label`/`rdf:type` stay.
   4. Get the plan reviewed (the store owner), run it in a maintenance window,
      and re-run the step 1 probe. Rows should fall to the distinct count and
      stay flat across N new deliveries.

## 7. Webhook registration contract

Obtain approval for the endpoint and repository scope before registration.
The registering principal needs permission to manage webhooks on the
selected repositories. Keep that authority separate from the receiver's
delivery verification and the drain's graph writes. If permissions or
reachability are missing, use the budgeted poller (§4.2).

Require HTTPS with certificate verification, the configured receiver path,
JSON payloads and a shared signing secret. Subscribe only to mapped events.
The deployment owns routing, secret provisioning and rotation. Keep secrets
out of command arguments, logs and stored facts.

Verify the contract with an allowed signed delivery and a replay. The first
must reach the spool and produce the expected activity exactly once. A ping
alone cannot prove this. Verify that a missing or invalid signature prevents
ingestion, an out-of-scope repository produces no facts and a duplicate
delivery cannot create another activity. Section 4.1 specifies the refusal
and acknowledgement behavior.

## 8. Stored queries (written with the producer)

All five queries read one named graph. Existing `/ask` calls use the default
`https://camayoc.local/operational/github`. For a custom plane namespace,
pass the writer’s `graph_iri()` as the optional IRI parameter
`params.githubGraph`. Every join, including the search for newer events,
stays in that graph. ROOT and other named graphs cannot supply missing facts.
Keep the existing required parameters and check `truncated` before treating
a response as complete.

`tests/test_github_queries.py` loads the manifests into a disposable
`quipu-server` and checks each completed `/ask` against a 512 KiB peak
allocation budget. This gives headroom above the roughly 280 KiB measured
with 64 additional PRs in the selected graph and 1,024 PR events spread
over 16 unrelated graphs. The budget applies to this fixture. Work still
depends on the selected graph’s contents and the size of the answer.
`tests/test_github_ingress.py` also checks recorded deliveries.

- `camayoc_github_pr_current_state` keeps the legacy text parameters
  `repo` (owner/name) and `number`. It also returns the PR IRI in `pr` and
  sorts by timestamp text. This can differ from instant ordering for offsets.
- `camayoc_github_pr_current_state_v2`: a PR's state, merged flag, head and draft
  flag, from its latest `pull_request.*` activity. It takes the exact PR node
  IRI (`aegis:github.<node_id>`, the `node_id` every pull_request payload
  carries). Pass it as `pr`. Never fall back to the legacy lookup, which
  can scan every PR and has timed out on a store with a few thousand PRs.
- `camayoc_github_open_pr_states`: the focus set for one repository (its node
  IRI): every PR whose latest `pull_request.*` activity leaves it open, with
  that activity's head and draft flag. This requires the
  [reconciled open PR index](github-open-pr-index.md). Reject the entire
  response on number -1 or incomplete coverage.
- The v2 and open PR queries order by GitHub event time as an instant (`occurredAt` cast to
  `xsd:dateTime`, so fractional seconds and UTC offsets order correctly), never
  by ingest order, and break a tie at one instant by the greater activity IRI.
  `LatestActivityOrderTests` ingests out of order to hold them to that.
- `camayoc_github_default_branch_ci`: the latest `workflow_run.completed` per
  workflow on a branch. gh-ci-watch reads this instead of polling.
- `camayoc_github_participating_threads`: threads where a login acted, or was
  @-mentioned, with the time of its latest activity. Participation is
  decided when read, never stored.

The query for "reviews on the current head by a non-author" (competency Q2,
Q3) belongs to chaski's review rule and lands with c01c.4.

## 9. Related

aegis-c01c (epic), c01c.4 (chaski rules), c01c.5 (tambo verify), aegis-2no,
aegis-izs, aegis-j09 (bobbin webhook), `docs/design/ingress.md`,
`scripts/ingest_cdevents.py`, quipu `docs/design/event-push.md`.

## Event-driven recruitment foundation

`check_suite.completed` is admitted alongside completed check runs. A suite is
its own `GitHubCheckSuite` entity, with its GitHub node ID and exact commit; it
is not a check run and does not have a run name. A successful suite is a wake,
not proof that every required PR check passed. Deploy the matching GitHub shape
profile before enabling this mapper revision on an installed ingress.

With explicit `serve --recruitment-inbox` (default off), verified webhook
acceptance atomically appends a redacted recruitment inbox
row with the ordinary delivery. Poller, replay and hydration paths cannot mark
rows as verified webhooks. The inbox is independent of episode-drain outcomes,
and is retained independently of normal delivery purging. This foundation does
not consume it or spawn jobs. The existing pending ceiling also bounds the
recruitment inbox when enabled; install the separate drain before enabling it.

`github_recruitment.py` provides the separate drain's attempt ledger, keyed by
repository, PR, exact head and job. Reservation commits before admission and
spawn. A refusal, unknown response or interrupted attempted row cannot replay
automatically, even under another delivery ID. Admission and spawn transports
remain explicit dependencies: authoritative required-check state, exact-head
verdicts, work-item binding, contributor scope, holds and governor checks are
required before the scoped spawn path can run. The receiver holds no admin
credential. Merge recruitment stays disabled until verdict signing is trusted.

### Separate recruitment consumer source

`github_recruitment_drain.py` consumes a bounded batch of verified inbox rows
independently of episode writing. Claims commit before authority callbacks;
SQLite uniqueness reserves the candidate key before admission or transport.
Receiver locks cover only short database operations, so authority reads cannot
block webhook acceptance. Concurrent consumers, process death and lost replies
retain terminal delivery/candidate reservations. No implicit retry exists.

The explicit allowlist, maximum batch (50), maximum redacted body (256 KiB),
and maximum event age (two days) are checked before a candidate attempt. A
reviewed `resolve_ready` adapter must return a candidate only after fresh
readiness and custody checks; returning no ready candidate spends no candidate
key. The separate admission adapter rechecks after reservation. The event head
constrains the result: old-head wakes cannot request a newer head. Event check
conclusions never authorize a job. Merge requests are refused even if a
resolver nominates one. Refusal free text is replaced by a fixed label.

`purge_terminal_bodies` clears old terminal payloads in bounded batches while
retaining delivery tombstones and candidate attempt keys. Pending/interrupted
claims retain evidence; retention never resets a claim or deletes a key. This
is logical payload retention, not forensic erasure or database compaction.
Tiny tombstones/attempt metadata remain durable; their eventual compaction
needs a separate reviewed policy that cannot silently reopen replay. Verified
redelivery remains a duplicate after ordinary graph delivery history is pruned.

This PR exposes no CLI, transport, service or scheduled loop. The resolver,
controller signature/handoff integration and adapter deadlines still need
source qualification before installation. The production inbox flag remains
off; enabling ingress or any live recruitment requires its separate approval.

## Discussion source coverage (za4f.7)

Source support adds `discussion.created`, `discussion.edited`,
`discussion_comment.created` and `discussion_comment.edited`. Discussion
threads have their own `GitHubDiscussion` type; their comments reuse
`GitHubComment` and `onGitHubThread`. Bodies remain redacted to mentions.
Other discussion actions remain quarantined until their occurrence identity
and timestamp semantics are qualified. This is explicit partial coverage,
not a claim to support every GitHub action.

The existing nine event mappings remain admitted. No Events API fallback is
added for discussions. Shapes activation, reviewed deployment pins and IaC
webhook subscription precede live delivery. This source change does not
install hooks, enable Discussions, notify a phone, or launch a draft job.

## Quarantine evidence monitoring

The integrated drain, standalone `drain`, and `poll` support
`--spool-metrics-file /path/to/separate-spool.prom`. The optional file publishes
`camayoc_github_ingress_quarantined_deliveries` and
`camayoc_github_ingress_spool_snapshot_timestamp_seconds`. This is the retained
quarantine population, not a lifetime refusal counter. Read failure preserves
the previous snapshot; use its timestamp to detect stale/unknown observations.
No delivery IDs, reasons, payloads or credentials appear in labels.

Use a different file from the receiver's `--metrics-file`; a receiver running
`--no-drain` cannot publish spool snapshots. Configure its separately running
drain instead. The textfile path and scrape/alert installation require the normal
deployment change; source support alone does not establish monitoring coverage.
The 14-day settled-row floor is independent of the two-day in-memory signed-body
replay cache. Longer operator retention remains effective. Historical purged
deliveries are not reconstructed, and deploying this source never replays rows.

### Bounded drain passes and pending-state coalescing (aegis-7ah)

`drain`, integrated `serve`, and `poll` accept `--batch-limit` (default 50,
range 1 through 10000). This bounds the due batch selected for writing.
Before selecting **any** writes, the drain indexes all due, unattempted
check and workflow runs, including rows beyond the first batch. Only these
two events participate. Pull requests, pushes and retries keep their place
in the ordered refill. Run one drain writer per spool.

The first drain seeds IDs and due times from the pending run index. SQLite
triggers track new deliveries, hydration, requeues, rescheduling, edits and
removal in the same transaction as the change. A mapping or repository
filter change rebuilds the derived index. Bump the scope version in
`select_due` when changing candidate semantics. The receiver does no mapping
unless `--merge-superseded` is set.

Each transaction validates up to 100 dirty deliveries or examines up to 100
groups and supersedes at most 100 rows. It holds the SQLite writer lock for
that page. The one-time seed scales with the pending CI count. A pass checks
its ten-second budget between transactions and reports `coalescing: 1` if
more work remains. It sends nothing in that case. The next pass resumes
committed work. No group is reduced while a due delivery is unindexed.
Each reduction reads the current winner and updates strictly older rows
under the same writer lock. The final completeness check and ordered batch
selection share a transaction. Arrivals after selection enter the next pass.

`drain --loop SECONDS` waits five seconds instead of SECONDS after a pass that
ended inside the index (`coalescing: 1`). Such a pass wrote nothing and called
no store. Every other pass keeps the full pause after it, so two writing passes
are never closer than SECONDS. Each burst of work still ends after ten seconds.
Within a burst the drain leaves the spool's writer lock free for a moment after
each second of work, so a receiver does not wait for the whole burst.

While the index is incomplete, the log line carries `index` with `step`, `read`
and `total`. The steps are `map` (due pending runs), `history` (every stored
delivery, in ID order) and `settle` (superseded states and proven passes). The
spool metrics file exports the same as
`camayoc_github_ingress_index_building`,
`camayoc_github_ingress_index_read_rows{step}` and
`camayoc_github_ingress_index_total_rows{step}`. The row gauges are absent once
the index is complete. No growth of `read` over several passes means the index
is stuck.

Progress is only a report. If it cannot be read, the log says `"index":
"unknown"`, the prior metrics snapshot stays, and the drain goes on. The pass
result alone decides the pause.

Only rows of one check run, or of one attempt of one workflow run, form a
group. The repository, head SHA, name, workflow ID and app ID must match too.
An equal name proves nothing: two workflows, two triggers or two jobs of one run
may share it. A completed row that did not end in `success` or `skipped` is
never superseded, so every failure is written. Workflow requests
use creation time and completions use update time. Checks use start or
creation time for creation and completion time for completion. Receipt and
poll times never break ties. Equal latest instants survive, including
equivalent offsets and fractions. The greatest delivery ID at that instant
is the audit reference for older rows. Invalid or ignored events, hydration
placeholders and foreign repositories cannot displace another delivery.

Rows an earlier release superseded by name stay superseded. This release does
not queue them again.

The reason names the replacement. Superseded rows retain their redacted
bodies indefinitely, so monitor disk usage. The separate recruitment inbox
is unchanged. Rolling back the drain leaves the additive tables and triggers
in place. It does not requeue superseded evidence.

To reproduce a cross-window comparison, use a trusted checkout of the
previous release as `BASE`. Run from this checkout with both commands.
The benchmark creates a disposable legacy SQLite spool, blocks socket
connections and counts local simulated posts. Its 21,000 check and workflow
pairs are separated by 21,000 rows. This measures a deliberately repetitive
case. The actual reduction depends on the distribution of names and heads.

```sh
PYTHONPATH="$BASE/scripts" python3 -m scripts.benchmark_github_backlog
python3 scripts/benchmark_github_backlog.py
```

To measure a consistent copy without changing it, run the following with the
same repository filters as the drain. The result counts pending rows and
those eligible for supersession across the snapshot.

```sh
python3 scripts/github_ingress.py drain --preview-coalescing --spool COPY.db --actor preview
```

### Passed Actions jobs settle without a write

Most deliveries are GitHub Actions jobs that passed. The run's
`workflow_run.completed` already records that outcome, so a passed job
(`success` or `skipped`) is settled as `skipped`, outside the
`--batch-limit` rows. It is never counted as `written` and records no activity
key. Every other conclusion is written, as are all workflow runs and all
checks from other apps.

A reader takes the newest run of a check name. If a failure was written and
its passing rerun was not, that check would stay red. A pass is therefore
skipped only when the spool can show that no such failure exists:

- `check_bad` remembers each check (repository node, head SHA, name) seen
  with another conclusion, whatever happened to that delivery. The key
  ignores the app and the workflow, so it can only keep too many passes. A
  `rerequested` check counts too: it would otherwise stay queued.
- `run_created` remembers when each workflow run was created, read from its
  first attempt: a later one can report a new time. A rerun keeps its run ID.
  A pass is written if its run is unknown, or was created before the spool's
  history is complete. An upgrade discards these times and reads them again.
- On first use, and when the mapping or repository filter changes, one paged
  scan reads the stored runs in every state. History counts as complete from
  the later of the first stored delivery and 14 days before the scan ended.

Both records are kept for 90 days. GitHub allows [reruns for 30 days][reruns]
after the first run. The rest covers run time, delivery and drain delay. No
request goes to Quipu or GitHub for any of this.

If a failure arrives after passes were skipped, all passes of that check
return to `pending` and every outcome is written. They count as `restored`.
Older ones return too, because a reader needs them to see two jobs that share a
name in one attempt. This works while the skipped row exists, at least 14 days after it
was received. A failure first delivered later than that is written without its
newer pass. A delivery GitHub never sent, or the receiver refused, is unknown
to the spool; if it is redelivered it is handled as a late failure.

After an upgrade nothing is written until the index, the groups and the scan
are complete, as for any mapping change. On a synthetic spool of 57,000 pending
rows, 36,000 of them passed jobs, that took 13 ten-second passes; the
previous version needed 9 to rebuild its index. Plan for that many drain
intervals. Rolling back the drain leaves the added tables unused and does not
requeue skipped rows. A later upgrade scans the stored rows again, once, even
when nothing else is due, and restores passes that a failure written in the
meantime made necessary.

[reruns]: https://docs.github.com/en/actions/how-tos/manage-workflow-runs/re-run-workflows-and-jobs

### Who reads what, and what the receiver may merge

**Status: source only (2026-12-31).** `serve --merge-superseded` is off by
default and no deployment sets it.

The receiver already ignores deliveries that no reader needs (§4.1). This is
the search behind the question of what else could go. It covered the main
branch of Camayoc `40b264da`, Chaski `28512fa0`, Shantytown `2825cff0`, Rikuy
`d75dc102`, Quipu `348d3db3` and Seeds `b318c3ec`. Bobbin, Yupana, Quechua,
Tambo, Shuttle and Desire Path were searched too and have no reader. The
private deployment repository has readers of pull request, workflow run and
check run activity, all of kinds listed here. The stored queries
registered in the live Quipu were compared by name and description only. The
templates were read in source, so a live template that differs from its source
is UNKNOWN. Quipu's built-in queries take any node, so a
person can still look at anything. They are not counted as readers.

| event and action | read by |
|---|---|
| every `pull_request.*` | Camayoc `queries/camayoc_github_pr_current_state.json`, `_v2` and `camayoc_github_participating_threads.json`, `scripts/github_pr_index.py:14` (feeds `camayoc_github_open_pr_states`). Chaski `github_routes.py:880` (latest state). Shantytown `shantytown/workflow_recruitment.py:76`. Seeds `src/waits.rs:570`. |
| `pull_request.opened`, `.reopened`, `.closed`, `.ready_for_review` | also Chaski `github_notify.py:60`, `github_watch.py:121`, `github_merge_notice.py:128` (`closed`) |
| `pull_request.labeled`, `.unlabeled` | also competency question 9 (`githubLabel`) |
| `pull_request_review.*` | Chaski `github_routes.py:904`, `github_notify.py:64` (`submitted`). Camayoc participating threads. |
| `pull_request_review_comment.*`, `issue_comment.*`, `discussion_comment.*` | Camayoc participating threads. Chaski `github_notify.py:64` (`created`). |
| `issues.*` | Camayoc participating threads. Chaski `github_notify.py:61`. |
| `discussion.created`, `.edited` | Chaski `github_notify.py:66` (`created`). Competency question 7 (both). |
| `workflow_run.requested` | Chaski `github_routes.py:845` (pending), `activity_copy.py:36`. Seeds `src/waits.rs:641`. |
| `workflow_run.completed` | the same, and Chaski `github_routes.py:1103` (red default branch), Camayoc `camayoc_github_default_branch_ci.json`, `scripts/github_ci_projection.py:21` |
| `check_run.created` (another app), `.completed`, `.rerequested` | Chaski `github_routes.py:845` and `:1178` (release trigger), `activity_copy.py:36`. Camayoc `scripts/github_ci_projection.py:21`. |
| `check_suite.completed` | No reader of the graph. The recruitment inbox reads it: Camayoc `scripts/github_recruitment_drain.py:21`, Shantytown `shantytown/recruit_adapter.py:135`. |
| `push` of a tag | Chaski `github_routes.py:1176` (`refs/tags/<tag>` to commit) |
| `push` of a branch | No query yet. Competency questions 5 (pushes to the default branch) and 8 (branch identity). |
| `release.published`, `.released` | Chaski `github_routes.py:1133` and `:1163`. Competency question 5. |
| `release.prereleased`, `.edited`, `.unpublished`, `.deleted` | No reader of the kind. The release node they carry (tag, address) is read by Camayoc `scripts/github_release_address_repair.py:82`. |
| any unmapped event | UNKNOWN. It stays pending until the mapping has it. |
| any event, by a query registered only in the live Quipu | UNKNOWN. The registered templates were not read. Every event is kept. |

`scripts/github_graph_census.py`, `github_pr_backfill.py` and
`github_delivery_plan.py` are offline tools over whole exports. They count or
copy every kind.

**No event or action may be dropped.** Each row has a reader or a question
that earns it, or is unknown. `check_suite.completed` comes closest, but the
recruitment inbox needs it.

**One kind of row may be merged.** The drain never writes a pending run state
if a newer passed state of the same run also waits (see "Bounded drain
passes"). No reader can see such a row, whatever it reads. This holds only
while the newer state waits: once the drain sends it, the store may still
refuse it. But the drain only finds this out when it selects rows. While it is
stopped, each such row keeps a place below `--max-pending`.

| candidate | verdict | share of accepted deliveries |
|---|---|---|
| a waiting state of one run or check, when a newer passed state of it arrives | merge | at most about 17%, one `workflow_run.requested` per run. The share of runs that pass while the request still waits is UNKNOWN. |
| the same state, when it arrives after the newer one | keep: the newer one may be in flight | part of the same 17%. How often GitHub delivers in this order is UNKNOWN. |
| a passed Actions job (`check_run.completed`) | keep: a late failure must bring it back, and the proof needs the drain's index | about 62% with all conclusions |
| `workflow_run.completed` | keep: read by every CI rule | about 17% |
| everything else | keep | about 5% together. The split is UNKNOWN. |

The shares are an estimate from one day of receiver counters, not from a
spool. GitHub sends one `check_run.created` per Actions job and one
`workflow_run.in_progress` per run attempt, and the receiver counts both when it
ignores them. Each stands for one `completed`, and each run also for one
`requested`. Runs cancelled before they start and repeated deliveries make
this inexact. One read-only count gives the real split:

```sql
SELECT event, json_extract(CAST(body AS TEXT), '$.action') AS action,
       json_extract(CAST(body AS TEXT), '$.' || event || '.conclusion') AS conclusion,
       COUNT(*) AS deliveries
FROM deliveries
WHERE received_at >= unixepoch('now', '-1 day')
GROUP BY 1, 2, 3 ORDER BY 4 DESC;
```

`drain --preview-coalescing` on a copy of the spool counts the rows the drain
would supersede now. The receiver merges at most that many of them, because it
leaves older states that arrive late to the drain.

In a synthetic replay of 1,500 runs that all pass, 1,500 of 3,000 rows wait when
each request arrives before its result. With all deliveries in random order,
2,238 wait. Without the option 3,000 wait in both cases.

#### The rule

With `serve --merge-superseded`, storing a `workflow_run` or `check_run`
delivery also supersedes the older waiting states of the same run, in the same
commit. This happens only if the delivery just stored passed and is itself the
newest known state of the run. It uses `run_candidate`, the identity rule of
the drain, so:

- Different runs, attempts, workflows, apps or jobs are never merged, even
  with equal names.
- A result other than `success` or `skipped` is never merged and replaces
  nothing.
- A missing or unclear identity or time keeps the row, and so do equal times.
- The time GitHub gives decides which state is newer. An older state that
  arrives after a newer one is not merged. It stays pending, as without the
  option.
- Nothing is merged into a row that may be in flight. The replacement is always
  the row stored in the same commit, which no drain can have selected yet.
- Only rows that were never tried are merged. If a newer state arrives while
  the drain is sending the older one, that write decides: a failed one is
  retried, a refused one is quarantined.
- GitHub gets the same answer, and a repeated delivery ID still gets 409.
- The recruitment inbox gets every delivery.

Nothing is deleted. The merged row becomes `superseded`, keeps its body, and
its reason reads `superseded at receive by delivery <id>`. Like the rows the
drain supersedes, it is kept without a time limit. The state that replaces it
is still waiting, so the drain would supersede the same row the next time it
selects. The table therefore does not grow faster. Each merge also logs one
line with rule, event and delivery ID, and counts in
`camayoc_github_ingress_merged_total{event}`, which has at most two series.

The rule frees places in the spool. It does not make the drain faster, because
the drain skips these rows today. At the limit the receiver still answers 503
before it stores anything, so a delivery that would free a place is refused as
well.

Turn it on only when the receiver and the drain run the same release. The
receiver judges by its own mapping, and an older drain does not retry a row
that was merged during its write. To turn it off, remove the option. Merged rows stay
merged, as with the drain.

`tests/test_github_ingress_receive_merge.py` plays the same histories with the
rule off and on: in order, shuffled, with repeated deliveries, failed writes
and a late failure. An older state also arrives before, during and after the
write of the newer one, and that write succeeds, is refused for good, or times
out and is repeated. Both write the same episodes in the same order, and every
delivery ends in the same state. So every reader above gets the same input. The
test also compares the answers of Camayoc's stored queries and of the CI rules.
It does not run the readers in the other repositories.

Anyone who adds a reader of `check_suite` or of a run state between two others
must update this table first.

### Write log

Each merged `/episode` write, including each half of a split batch, prints
one line to stderr:

```text
github-ingress write {"bytes": 48211, "nodes": 97, "result": "written", "rows": 50, "seconds": 4.812}
```

`result` is `written`, `refused`, `uncertain` (the store may have committed)
or `failed` (nothing was sent). `bytes` is measured before the writer trims
repeated repository metadata, and `seconds` includes the writer's own
follow-up requests. The line never contains names, IDs, payloads or error text.

### Local attempt history for offline diagnostics

Pass the same `AttemptTrace(capacity=1024)` as `trace=` to successive
`drain_once` calls on one serial drain. The default is off. Each
`trace.snapshot()` returns the most recent delivery rows in order. Capacity
is 1 to 10,000 rows. A large batch can evict part of its own history.
A fresh trace starts a new sequence and uses a new random HMAC key for
delivery tokens. Nothing exports these rows to logs, metrics or the spool.

Group rows by delivery token to follow retries. A writer call gets one
attempt number shared by its whole batch. A refused batch records `split`
for each member and each child call names that parent attempt. The result
describes the writer call and the disposition describes local handling.
Only `written` and `quarantined` dispositions end a write path. Reconciliation
and the stopped-pass guard have no writer attempt number. After three
consecutive stops at the head, the delivery remains pending for later retry.

A local receipt cannot establish remote acceptance. A writer can fail
before sending or after a remote change. Missing or evicted rows leave
history unknown. The trace is best effort and disappears on restart.

### Batched writes: measured throughput

Since #349 the `Writer` advertises `batch = True`, so one drain pass merges
up to `--batch-limit` compatible deliveries into one `/episode` write.
Settlement stays per delivery. A refused batch is split in half until the
refused delivery is isolated, and only that delivery is quarantined. After
an indeterminate write, each delivery retains the original batch identity
even if the next pass uses smaller batches. Deliveries in the same pass
share the result of a successful lookup for that batch. Deliveries with
conflicting node representations, or with the same activity key, go in
separate writes.

The deliveries per write adapt to the store. The Quipu client gives up
reading after 15 s, and that timeout is indeterminate, so a merged body slower
than 15 s used to retry the same oversized batch on every pass and the drain
made no progress. Now an indeterminate failure of a multi-delivery write
halves the write size, persisted as `drain_batch_size` in spool state. Each
pass without an indeterminate failure doubles it back toward `--batch-limit`.
Rows per pass stay bounded by `--batch-limit`; only the size of each write
shrinks.

Doubling returns to a size that timed out before when the store needs time per
node. `--write-node-limit N` closes a write before its merged body has more than
N nodes. It is off by default (0). Choose N so that N times the measured seconds
per node stays well below 15 s: at 0.5 s per node, 12 nodes take about 6 s. A
single delivery is never split, however many nodes it has.

Lab measurement (2026-12-07; `tests/benchmark_github_ingress.py`, 200
deliveries, quipu-server 0.19.14, SHACL validation on, embedding off,
read-back confirms 200 activities each run):

| batch limit | writes | seconds | writes/s | deliveries/h |
|---|---|---|---|---|
| 1 | 200 | 7.13 | 28.1 | 101,003 |
| 50 | 4 | 2.60 | 1.5 | 276,581 |

The lab store answers a write in about 35 ms. Production was measured at
about 5 s per write, which caps an unbatched drain near 700 deliveries/h,
below the 1,736/h peak inflow. In production the per-write cost dominates, so
a batch of 50 should cut writes by 50× and raise the ceiling to about 35,000
deliveries/h if each write stays near 5 s. That is a projection, not a
measurement; a larger body can make each write slower. These gains apply only
to a drain running source that includes #349. A drain pinned to an earlier
revision still writes one delivery per write.
