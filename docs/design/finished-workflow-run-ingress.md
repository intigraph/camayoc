# Finished workflow-run ingress

> Implementation status: CLI and library implemented; deployment and live
> store acceptance remain separate from source tests.

`cy record workflow-run` and `camayoc_cli.workflow_run.record` accept one
finished Shuttle run. They use the same `quipu.Client.knot` writer as memory
records, including provenance headers and the receiving store's SHACL gate.
A refusal is returned faithfully; an unreachable write remains unconfirmed.
This command does not create graphs or install vocabulary.

Both pinned and unpinned runs use `urn:shuttle:run:<id>` with type
`https://w3id.org/intigraph/quipu/ns#WorkflowRun` and `core:sourceKind "observed"`.
Unpinned runs use `urn:shuttle:workflow:<name>` for `core:runOf`. Pinned runs
use `urn:shuttle:definition:sha256:<digest>` and require both arguments below.

- `--definition-digest` takes 64 lowercase hexadecimal characters without a prefix.
- `--pinned-start` takes the original signed Shuttle start record as JSON
  (library key `pinned_start`, also a JSON string). Pass the record itself,
  including parameters and signature, for example `--pinned-start "$(cat start.json)"`.
  Camayoc checks the run ID, definition name, version, digest and start time,
  then writes the sorted JSON as `rdf:value` and the 128-character lowercase
  hex signature as `core:signature`. The start state stays in the payload.
  Camayoc checks signature format only. Shuttle owns signature verification.

Digest-only calls fail before writing. The workflow name and version remain
metadata. `SHUTTLE_ENTITY_NS` controls run and unpinned workflow identities
(default `urn:shuttle:`); pinned definition content addresses are fixed,
matching Shuttle's `definitions.content_address`. States and
steps of definitions are never copied. `--state` is the actual final run
state from Shuttle, independent of `--verdict`; the existing WorkflowRun
shape requires `currentState`. The definition must already be registered.

The ownership map is vendored from `intigraph/shuttle` tag `v0.12.0`, commit
`12d6ea1f0374d8de60b4d6e32e7fa44a9f52c138`, `shuttle/vocabulary.py`,
in `camayoc_cli/shuttle_vocabulary.py`. Its source crosswalk digest is
`a389be53b74259d0c515ff6db16d602474dc5fe38dc6cc47f0f54a2d1347d34e`.
The map is unchanged at Shuttle commit `5bff0509`. Both start forms use
`https://w3id.org/intigraph/camayoc/core/ns#` for shared predicates.
The recorder leaves historical Quechua WorkflowRun records untouched.
Class-based consumers needing those records must also select the old
`https://w3id.org/intigraph/quechua/ns#WorkflowRun` class without requiring
`sourceKind` on that branch.

`outcome`, `evidenceHash` and `recordedBy` have no owner in that pinned
Shuttle map, so they retain the existing memory namespace terms. This is
explicit compatibility for these additional fields, not an unknown-term
fallback for Shuttle's shared fields. No deployment namespace changes are made.
Generated fixtures and reproduction commands are in
`tests/fixtures/shuttle/README.md`.

The Quechua source `ns.ttl` declares `Verdict` and `outcome` (inspected
2026-12-03). This ingress reuses the existing `aegis:outcome` predicate,
already used by workflow window queries, for the finished verdict string.
It does not instantiate governance attestation Verdicts or mint a local type.

`dcterms:conformsTo` references the recruitment AgentType profile.
The jobs pack identifiers `st:task`, `st:review`, `st:merge` and `st:triage`
are accepted only for their matching job kind.
`dcterms:references` names the work item. Full item IRIs are preferred;
local item names use the existing memory namespace resolver. The repo uses
`schema:codeRepository`; the Shuttle digest uses `aegis:evidenceHash`.
Job kind, workflow name and version, head SHA, turns and duration in seconds use
stable `schema:PropertyValue` nodes through `schema:additionalProperty`.
Their `schema:propertyID` values are `job_kind`, `workflow`, `workflow_version`,
`head_sha`, `turns` and `duration`. Counts and durations are typed integers
and decimals. No new vocabulary terms are introduced.

The window is the literal month prefix of `--started-at`, never the time of
recording (matching Shuttle even for timestamps with non-UTC offsets):
`CAMAYOC_PLANE_NS` with `/plane/` replaced by `/window/`, then
`shuttle/runs/YYYY-MM`, matching `scripts/windows.py`. Windows must already
be registered and writable. A later export merges into the same subject.
Repeated identical inputs assert the same triples; there are no timestamped
memory versions. Changed input is additive history, so callers must replay
finished records faithfully rather than use this interface for corrections.

Example (all values come from the finished job and Shuttle):

```bash
cy record workflow-run \
  --run-id urn:shuttle:run:eph-example --job-kind task \
  --agent-type urn:example:agent-type:worker-v1 \
  --workflow eph-task --workflow-version 1 --state finished \
  --item urn:example:item:example --repo example/project \
  --head-sha aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa \
  --verdict done --turns 12 --duration 32.5 \
  --shuttle-digest sha256:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb \
  --started-at 2026-12-01T01:30:00Z --dry-run
```

Dry-run validates locally and prints triples and graph without store access.
The command is an operational ingress, separate from generated memory ruling
record/recall tools and their supersession/offline queue semantics.
