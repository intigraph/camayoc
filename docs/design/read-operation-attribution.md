# Adapter read operation attribution

**Status:** source proposal; consumer deployment and the matched-hour
AFTER measurement are pending. The Quipu counter is already served.

Blocked-work and review adapters declare `X-Quipu-Operation` at the HTTP boundary.
This makes the operation visible in Quipu's bounded
`quipu_http_operation_query_requests_total{client,operation}` and
`quipu_http_operation_query_seconds_total{client,operation}` counters. The client
identity remains `chaski-adapter`; this adds no client identities.

| Invocation | Declared operation |
|---|---|
| `--changes` discovery or full evaluation | `reconcile` |
| `--changes` routing or nonempty changed-subject input | `change-follow` |
| `--changes` tracked-item recheck without supplied changes | `poll` |
| Legacy population evaluation | `reconcile` |
| Legacy blocked-work `--item` lookup | `show` |

The label describes the requested operation. It does not independently prove
what caused a caller to invoke the adapter. An items-only deadline recheck is
distinct from a request carrying changed subjects. Discovery and full evaluation
take precedence, matching the adapter's evaluation protocol.

The shared `planes._post` helper accepts an optional `operation` keyword. Omission
leaves the header absent; unrelated callers retain their existing attribution.
Quipu owns the bounded allowlist and maps unknown values to `other`. Entity names,
cursor contents, task IDs and arbitrary request fields never become these adapter
labels. Bodies, graph scope, credentials, provenance, request caps and reported
request costs keep their existing contracts.

This is attribution work. It changes no polling interval, subscription,
discovery algorithm, retry or activation setting. Change-follow scheduling remains
the later, owner-controlled phase. The Chaski and Gold deployment holds still
apply; publishing source does not install an adapter.

After deployment, compare a common one-hour interval of the two operation
counters against the recorded BEFORE. Check that `unlabelled` shrinks without
moving traffic into `other`, and retain counts and query-seconds separately.
Scheduled work-item custody ticks, streamed-custody effect ticks, filesystem
collection checks and transcript deduplication reads declare `reconcile`. A
streamed intake does not prove that each effect tick followed a new change.
Central Chaski and harness/SDK calls still need explicit operation declarations
and deployment evidence.
