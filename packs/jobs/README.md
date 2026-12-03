# Jobs source pack

S2 pack built: an offline snapshot of the four ephemeral AgentTypes and ten
disabled reason bindings. This directory follows Tambo's `packs/` source layout;
`manifest.json` inventories inputs, queries and pinned upstream provenance.
It is not a certified pendant or an installation manifest for a released loader.
No release, live write, runtime activation or Tambo change is included.

The accepted Quechua recruitment profile supersedes the design's `iq:` proposals.
All vocabulary terms reuse `aegis:` and standard namespaces. Namespace IRIs are
identifiers, not service addresses. The vendored upstream shape bytes retain
upstream declarations verbatim (including domains); this pack adds no domains.
The upstream file's proposal comment is historical; acceptance is recorded in
Quechua #64/#66, as specified by the jobs-pack requirements.

Each disabled Reaction carries its trigger reason in `schema:identifier` and
links through `assignsWorkflow`, `hasStep` and `stepPerformer` to an AgentType.
These are descriptive bindings, not executable trigger conditions. No new
reason-binding predicate is needed. CI red permits task and triage; main-red
recruits task. Auto-merge is the merge AgentType, with its distinct
`review-satisfied` reason retained. `green-and-approved` retains legacy merge.

Shantytown's NAMES registry has dedicated task and review identities only
(plus code-change, outside this ephemeral-kind slice). Merge and triage use
pack-local descriptive workflow identities; the legacy resolver falls back to
task for them. These records do not assert admitted Shuttle state machines.
`job_run_compat.py` is the pinned source for that legacy lifecycle distinction.

Budgets are source defaults: 40 turns and 60 minutes, converted to 3600 seconds.
Per-job and repository deployment overrides are not captured as universal facts.
Codex is the requested harness profile; runtime harness selection remains a
deployment decision. The capability profile is descriptive and grants nothing.
All kinds share the seven legacy report verdict words. The report shape checks
an outcome; run envelopes and required delivery fields belong to the sibling run-ingress slice.

See [competency questions](../../competency/jobs.md). Bind `reason` or `kind`
using SPARQL initial bindings. For `auto-merge`, query the canonical kind `merge`.
The run-conclusion query is explicitly provisional until sibling run ingress
lands; an empty answer here provides no evidence about actual completed jobs.

Validation is offline, using the vendored recruitment shapes and their SHA-256
in the manifest. Source revisions and paths are pinned there. Updating a source
requires reviewing defaults, the full JOB_REASONS mapping and verdict words,
then updating the pin and tests together. Loading this data never enables a
Reaction; every binding has `enabled false`.
