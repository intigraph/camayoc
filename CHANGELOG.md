# Changelog

## 0.1.22 — preparation

**The chat-app connector does not start without the new setting
`CONNECTOR_CLIENTS`, the list of OAuth client IDs that may call it (#573).**
**All 29 names in the stack inventory changed (#560), and the new version does not
read records under the old names: each old name is listed here with its new name.**

| Old name | New name |
| --- | --- |
| `aegis:StackRequirement` | `q:SoftwareRequirement` |
| `aegis:StackRequirementShape` | `q:SoftwareRequirementShape` |
| `aegis:StackInstallation` | `q:HostProgramPair` |
| `aegis:StackInstallationShape` | `q:HostProgramPairShape` |
| `aegis:StackInstallStateFluent` | `q:InstallStateFluent` |
| `aegis:memberProgram` | `q:executableName` |
| `aegis:installedVersion` | `schema:softwareVersion` |
| `aegis:` before each of the 22 names below | `q:` before the same name |

The 22 names that change only their prefix, for example `aegis:stackRole` to
`q:stackRole`:

- Classes and shapes: `StackMember`, `StackMemberShape`, `StackRoleShape`,
  `InstallState`, `InstallStateShape`, `InstalledCopy`, `InstalledCopyShape`.
- Requirements and roles: `requirementFor`, `releasedVersion`, `reviewedPin`,
  `requiredFrom`, `requiredOnRole`, `sourcedAt`, `sourceKind`, `stackRole`.
- Installed state: `installHost`, `installMember`, `installState`, `copiesFound`,
  `installedCopy`, `installedPath`, `pathOrder`.

Two names are only added, and both are required: `q:searchedPath` on each install
state and `q:onSearchedPath` on each copy (#543). No name was removed without a
replacement. Here `q:` is `https://w3id.org/intigraph/quechua/ns#` and `schema:` is
`https://schema.org/`. The full addresses are in the
[name table](vendor/quechua/installed-software/iri-map.json). Other records that use
`aegis:sourceKind` keep it.

Before you upgrade:

- **The chat-app connector has two more new settings.** `quipu_ask` is off until
  `CONNECTOR_QUESTIONS` names the stored questions it may run (#561).
  `record_handoff` is offered only for the agents in `CONNECTOR_HANDOFF_AGENTS`
  (#559). The connector's Quipu credential must allow updates of the memory planes.
  See the [connector guide](connector/core/README.md).
- **If you keep a stack inventory, write its records again under the new names**,
  including the role of each host. Until you do, the new `stack_install_gap`
  reports `nothing_to_compare`.
- **Run `cy queries sync` against your store after the upgrade.** It loads the
  repaired stored questions. Until then the store keeps the old ones.
- **On Windows, close Claude Desktop and back up the whole `%APPDATA%\Camayoc`
  folder first.** The bundled store changes version. Going back to 0.1.21 with a
  store that the new version has opened was tested on Linux only.

`cy` and stored questions:

- **Repaired stored questions** (#561). In 22 of them a text value could end its
  string and change the query, for example to read another graph. Every text value
  now stays inside its string.
- **Recall shows one record per line** (#561). Line breaks, control characters and
  invisible characters in stored text appear as escapes such as `\n`. A complete
  recall no longer warns that it was cut (#525, #561).
- **The Quipu credential does not follow a redirect** (#561). An answer that is cut
  off or is not JSON is an error with a clear message (#575).
- **Trace command receipts back to the caller** (#478). Between the interface
  name and the verb, pass `--caller-reaction` and `--caller-event` together.
  To distinguish retries, optionally add `--caller-attempt` with a lowercase
  UUIDv4. The CLI validates these fields before lookup or execution. Asserted,
  no-op and rejected receipts carry valid attribution. It grants no authority
  and does not deduplicate calls.
- **The stack inventory uses Quechua's installed-software vocabulary** (#560).
  Its shapes replace `shapes/stack-inventory.shapes.ttl`. The name changes are at
  the top of these notes. A program that is installed outside the searched PATH now
  reads `off_path` instead of `missing` (#543). Nothing in this release loads the
  shapes.
- **The blocker check needs fewer rounds of reads** (#517). When it runs over all
  items, it asks for the independent blockers of an item together, not one after
  the other. The verdicts stay the same.
- **Work-item delivery can count new and changed titles and bodies** (#493), with
  `--eligibility-state DIR`. It is off by default. It stores numbers and digests,
  never text, makes no model call and cannot change a delivery. See the
  [counter table](docs/native-change-stream.md#eligibility-counts-off-by-default).

Claude Desktop extension:

- **The Windows bundle carries Quipu 0.19.27** instead of 0.19.13 (#579). At the
  first start the connector restarts the store once. It renames the old derivation
  folder to `.previous-owl-job-…` and keeps it. The macOS bundles stay on 0.14.1.
- **Memory setup finishes after a change of the store version** (#551). It
  recognizes a vocabulary that is already installed.
- **The server log has a limit** (#580). At startup, a `server.log` above 5 MiB
  becomes `server.previous.log` and replaces the one before. One long session can
  still go past the limit.
- Invalid tool names and `initialize` parameters get a clear error (#552).
- The guides cover [recovery after a failed upgrade](docs/desktop-extension.md)
  (#550) and [checking the Windows download](docs/windows-desktop.md) (#554). If
  Windows or your antivirus warns you, stop. Do not bypass the warning.

Chat-app connector:

- **A declared record is replaced only when the call names it** (#559). The first
  call writes nothing and shows the current record. The plain `cy` command still
  replaces a record by the same issuer at once.
- **Tokens are checked more strictly** (#573). Only listed clients may call. When
  the issuer cannot be reached, the answer is 503 and a retry, not a new
  sign-in (#556).
- **Requests, waiting places and answers have limits** (#557, #558, #573, #574).
  Places stay free for the operator when others send made-up tokens. A cut answer
  says so. This does not replace a protected front.
- **Searches show text from the allowed graphs only**, and a write with an unclear
  end is reported as `UNKNOWN` (#575). The connector reaches Quipu without a proxy
  or redirects (#561).
- A card without a final answer reads `expired` from its deadline (#510).
- An optional private listener lets a curator receive proposals over mutual TLS
  (#555, #578). Nothing starts it, and proposals stay off by default.

GitHub ingress and bootstrap:

- **GitHub ingress yields to incoming deliveries during cleanup** (#505, #513).
  Spool cleanup deletes at most 50 rows per transaction, including the rows that
  triggers delete. It releases the lock between batches and budgets three seconds
  per pass. A busy or interrupted batch ends the pass. Logs show the row count,
  longest lock time and SQLite error names for failed inserts. Retention rules
  stay the same.
- **Drain errors show only a fixed category or an HTTP status** (#514). The text
  from the server is no longer stored. A `requeue --reason-like` filter on such a
  text finds only older rows.
- **Superseded run states can be merged on receipt** (#576), with
  `serve --merge-superseded`. It is off by default. Turn it on only when the
  receiver and the drain run the same release.
- **Redelivery metrics show open losses by event** (#516), their age and the
  busiest hour. Only complete passes write them.
- **Bootstrap retries have limits** (#515). Profile downloads and pin fetches get
  four attempts, only after HTTP 429 or 5xx. They follow `Retry-After` up to two
  minutes.
- **Write attempts can be matched with the outcome of each delivery** (#509). Code
  that calls the drain can pass an `AttemptTrace`. It is off by default and has no
  command-line option. It keeps a limited number of rows in memory and loses them on
  restart. A local result does not prove that the server accepted the write.
- The offline graph census can attribute each delivery of a batch with
  `--deliveries` (#489).

The other changes since 0.1.21 are tests, checks and guides. The offline connector
tests do not establish compatibility with the live chat apps.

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
