# Finished workflow-run ingress

> Implementation status: CLI and library implemented; deployment and live
> store acceptance remain separate from source tests.

`cy record workflow-run` and `camayoc_cli.workflow_run.record` accept one
finished Shuttle run. They use the same `quipu.Client.knot` writer as memory
records, including provenance headers and the receiving store's SHACL gate.
A refusal is returned faithfully; an unreachable write remains unconfirmed.
This command does not create graphs or install vocabulary.

The run subject is exactly `urn:shuttle:run:<id>`, typed with the existing
vocabulary namespace's `WorkflowRun`. `runOf` uses Shuttle's
`urn:shuttle:workflow:<name>` identity for unpinned runs. For pinned runs,
pass `--definition-digest` (64 lowercase hexadecimal characters, without a
`sha256:` prefix): `runOf` then uses Shuttle's content address
`urn:shuttle:definition:sha256:<digest>`. The workflow name and version remain
metadata. `SHUTTLE_ENTITY_NS` controls run and unpinned workflow identities
(default `urn:shuttle:`); pinned definition content addresses are fixed,
matching Shuttle's `definitions.content_address`. States and
steps of definitions are never copied. `--state` is the actual final run
state from Shuttle, independent of `--verdict`; the existing WorkflowRun
shape requires `currentState`. The definition must already be registered.

The Quechua source `ns.ttl` declares `Verdict` and `outcome` (inspected
2026-12-03). This ingress reuses the existing `aegis:outcome` predicate,
already used by workflow window queries, for the finished verdict string.
It does not instantiate governance attestation Verdicts or mint a local type.

`dcterms:conformsTo` references the recruitment AgentType profile;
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
