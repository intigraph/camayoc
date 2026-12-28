# Changelog

## 0.1.22 — preparation

- **Trace command receipts back to the caller** (#478). Between the interface
  name and the verb, pass `--caller-reaction` and `--caller-event` together.
  To distinguish retries, optionally add `--caller-attempt` with a lowercase
  UUIDv4. The CLI validates these fields before lookup or execution. Asserted,
  no-op and rejected receipts carry valid attribution. It grants no authority
  and does not deduplicate calls.
- **GitHub ingress yields to incoming deliveries during cleanup** (#505).
  Spool cleanup deletes up to 50 rows per transaction, releases the lock
  between batches and budgets three seconds per pass. A busy or interrupted
  batch ends the pass. Logs show the row count, longest lock time and SQLite
  error names for failed inserts. Retention rules stay the same.
- **Offline checks** cover Gemini custom app and private ChatGPT connector
  setup, scoped calls and recall (#506, #507), plus token expiry and operator
  changes after initialization (#511). These tests do not establish live
  provider compatibility. The desktop startup test waits for the guard to
  exit before removing its lock directory (#508).

## 0.1.21 — preparation

**Approved pendant commands run.** A pendant can bring commands. Each one runs as
`cy <name> <command>` and as the MCP tool `<name>_<command>`, but only after
`cy commands approve <name>` in the store that uses it. See
[Commands from a pendant](docs/pendant-commands.md).

Before you upgrade:

- **Commands approved with an earlier version start to run after the upgrade.** There
  is no setting that keeps them off. Look at `cy commands list` first, and take back
  what you do not want with `cy commands revoke <name>`. This concerns you only if you
  ran `cy` from a source checkout: no earlier release has `cy commands`.
- **Approvals from the very first version of `cy commands` do not count. Give them
  again.** `cy commands list` names them. What that version revoked stays not
  approved.
- **You need a Quipu that contains commit `b181dc3a` (intigraph/quipu#1729).** Without
  it, `qp import promote --into` is refused and a pendant's commands cannot reach your
  store. No stable Quipu release up to 0.19.27 contains it; the nightly builds since
  2026-12-20 do.

More about commands:

- An approval counts only if `cy commands approve` wrote it in this store, for the
  approver it names.
- `cy commands revoke` takes back every approval of a command, whoever gave it. If
  it stops half way it says what is left, and running it again finishes the work. It
  also holds if the clock that dated the approval was ahead.

Also new since 0.1.20:

- `cy mcp` stops its local store when the client ends it, so the next session can
  start (#461). The Claude Desktop extension does the same (#468).
- Host-local interface declarations can come from several folders (#499).

## 0.1.20 — 2026-12-23

- The repository pendant no longer publishes `owl:sameAs` aliases, which receivers
  refuse (#390).

0.1.19 and 0.1.18 were prepared but never tagged.

## 0.1.17 — preparation

Supersedes 0.1.16, 0.1.15 and 0.1.14, which were prepared and merged but never
tagged; 0.1.17 adds no source change of its own and includes all of their
entries below, everything new since 0.1.13.

## 0.1.16 — prepared, never tagged

- GitHub ingress keeps unchanged repositories reference-only when a transport
  error forces a retry (#407).

## 0.1.15 — prepared, never tagged

- macOS desktop bundles are Developer ID signed with the hardened runtime,
  notarized and checked for valid tickets in release CI when signing credentials are
  configured. Without credentials they stay ad-hoc signed and the release notes
  say so. `SHA256SUMS` now lists the `.mcpb` bundles.
- Release publication is bound to the exact merged preparation on tag push and
  dispatch (#389). Annotated tags are refused, and
  `scripts/release_tag_provenance.py` reports stable tags with no producer
  journal record (#394).
- Exact-node PR state and the open-PR focus set, ordered by event instant
  (#384).
- GitHub edge-only deliveries require typed repository targets (#386), and
  repository metadata is checked at each batch write (#397).
- A public-scope test refuses personal interfaces in this repository (#387).
- Ingress drain passes stop on an indeterminate write (#391); only a failure
  before the connection is established counts as determinate (#393).
- Desire Path feedback ingress ships as a camayoc pack (#398).
- An OAuth resource-server front over the MCP dispatcher and an issuer probe
  for the connector sign-in (#401, #402).
- Deliveries are indexed on `received_at`, so the retention purge no longer
  scans the whole table (#399).
- Profile shapes name `sh:NodeShape`, so the receiver admits the jobs pendant
  (#403).
- Stream verification holds across a planned restart on a quiet board, with a
  bounded receipt-loop wait (#404, #405).
- Quipu release inventory is verified across a native mini merge (#395).

## 0.1.14 — prepared, never tagged

- Directive work-item links align with operator capture: `cy` writes
  `quechua:aboutWorkItem` alongside `aegis:trackedBy`, and the overdue
  traceability read accepts both (#369).
- Directive assignees are validated against asserted tracker evidence (#365).
- A refused write names the property of each refusing constraint and labels
  warnings as not the cause, so two violations that share a generic message
  are no longer collapsed behind an unrelated warning (aegis-5gh, #367).
- New memory IRIs are minted under `https://camayoc.local/mem/` by default (#377).
- `cy queries check|sync` reports stored-query drift (#383).
- Ingress: bounded explicit requeue batches, a full `--apply` flag to requeue,
  adaptive drain write size on batched timeouts, and a deployment-raisable
  receiver pending cap (#362, #370, #360, #382).
- Quipu reads declare bounded causes (#364); finished runs accept matching jobs
  pack AgentTypes (#379); release compatibility compares blank-node components
  (#381).

## 0.1.13

- GitHub ingress omits unchanged repository nodes while preserving repository
  edges, preventing per-delivery provenance growth (aegis-xxoa.5.1). Full
  edge shapes accept IRI references without an episode-local class stub, but
  the target must match a producer repository IRI form (`sh:pattern`). Full
  metadata is still sent on first sight, change, or retry after a failed write.

- Add private local memory provisioning, free-text recall and explicit truncation.
- Package native Claude Desktop bundles for macOS and Windows.
- Add governed Directive tracking links and signed gate attribution vocabulary.
- Batch ingress and verdict reads; preserve adoption custody and verify moved
  operations.
- Add isolated CycloneDX build provenance and per-item cost source coverage.
- Carry the offline jobs pack in trusted repository pendant artifacts.
