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

AgentTypes use Shantytown's existing `st:review` identity and the same `st:<kind>`
pattern for task, merge and triage. Review retains `st:review-kit` and
`st:review-verdict` from `shantytown/agent_types.py`. The verdict shape validates
a literal string with the seven legacy report words, not a report envelope.
The capability profile grants nothing; run envelopes belong to run ingress.

Workflow references resolve by published `schema:identifier` and `schema:version`
(`1`): review uses `st-ephemeral-review-v1`; task, merge and triage use
`st-ephemeral-task-v1`, exactly as `job_definitions.py` resolves them today.
Kind-specific reference nodes retain the selected step performer so sharing a
published lifecycle does not introduce extra reason-to-kind pairs. These nodes
are references, not new published definitions or copies of their state machines.
Dedicated merge/triage workflows require updating these references when published.

Bootstrap defaults snapshot the effective global operator bounds reviewed on
2026-12-03:

| kind | harness | turns | lifetime (seconds) |
|---|---|---|---|
| task | codex | 40 | 5400 |
| review | codex | 40 | 3600 |
| merge (including auto-merge) | codex | 2 | 2400 |
| triage | codex | 40 | 3600 |

Shantytown's operator bounds win at launch, including per-kind and repository
overrides. The shape requires both bounds, so these are bootstrap defaults,
not universal ceilings or permission to override deployment policy. The class
fallbacks (`config.py:154-155`) are 40/3600; effective task and merge values above
include operator configuration, as confirmed in the upstream review linked in
the manifest. Repository-specific overrides are deliberately excluded.
Codex is the requested harness profile; runtime selection remains a deployment
decision.

See [competency questions](../../competency/jobs.md). Bind `reason` or `kind`
using SPARQL initial bindings. For `auto-merge`, query the canonical kind `merge`.
The run-conclusion query is explicitly provisional until sibling run ingress
lands; an empty answer here provides no evidence about actual completed jobs.

Validation is offline, using the vendored recruitment shapes and their SHA-256
in the manifest. Source revisions and paths are pinned there. Updating a source
requires reviewing defaults, the full JOB_REASONS mapping and verdict words,
then updating the pin and tests together. Loading this data never enables a
Reaction; every binding has `enabled false`.
