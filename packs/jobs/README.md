# Jobs source pack

S2 pack built: an offline snapshot of the four ephemeral AgentTypes and their
capability and verdict contracts. This directory follows Tambo's `packs/` source layout;
`manifest.json` inventories inputs, queries and pinned upstream provenance.
The trusted repository-share release job now carries this pack in
`camayoc-<tag>-repository.pendant.tar.gz`. This source change does not publish a
release or activate recruitment. Real publication and scratch installation
remain release acceptance checks.

The accepted Quechua recruitment profile supersedes the design's `iq:` proposals.
All vocabulary terms reuse `aegis:` and standard namespaces. Namespace IRIs are
identifiers, not service addresses. The vendored upstream shape bytes retain
upstream declarations verbatim (including domains); this pack adds no domains.
The upstream file's proposal comment is historical; acceptance is recorded in
Quechua #64/#66, as specified by the jobs-pack requirements.

Reason-to-kind bindings are deferred: they need a Quechua term naming the
recruited AgentType on a Reaction and must load through the Chaski config
release. This pack contains no Reaction, WorkflowDefinition or Step records.

AgentTypes use Shantytown's existing `st:review` identity and the same `st:<kind>`
pattern for task, merge and triage. Review retains `st:review-kit` and
`st:review-verdict` from `shantytown/agent_types.py`. The verdict shape validates
a literal string with the seven legacy report words, not a report envelope.
The capability profile grants nothing; run envelopes belong to run ingress.

Lifecycle references are documented here only, by published Shuttle name and
version: review uses `st-ephemeral-review-v1` version `1`; task, merge and triage
use `st-ephemeral-task-v1` version `1`, as `job_definitions.py` resolves them.
Lifecycle definitions remain owned and published by Shuttle.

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

See [competency questions](../../competency/jobs.md). Bind `kind`
using SPARQL initial bindings. For `auto-merge`, query the canonical kind `merge`.
The run-conclusion query is explicitly provisional until sibling run ingress
lands; an empty answer here provides no evidence about actual completed jobs.

Validation is offline, using the vendored recruitment shapes and their SHA-256
in the manifest. Source revisions and paths are pinned there. Updating a source
requires reviewing defaults and verdict words,
then updating the pin and tests together. Loading this data performs no recruitment.

## Trusted release transport

The existing repository pendant carries jobs in native Quipu members:
`export.nt` (and its Turtle view) contains the AgentTypes, capability profiles
and complete verdict lists; `shapes.ttl` carries the vendored recruitment shapes;
`queries.ttl` carries `camayoc_jobs_by_kind` and
`camayoc_jobs_run_conclusion`. The latter remains provisional and returns no
runs until run ingress exists. AgentTypes and their profiles live in the named
graph `urn:camayoc:jobs-source`.
Consumers using `quipu.query` must scope their query to that graph, or use the
carried by-kind stored query. A default-scope read does not establish these facts.
Both queries have no required parameters; the
by-kind query enumerates kinds, and callers can filter its result.

The producer receipt pins the pack version and SHA-256 of `manifest.json`,
`jobs.ttl`, the vendored shapes and both query source files, plus every native
share member. Hosted verification compares that source inventory with the exact
release revision from Git and checks the member digests. Raw source files are
not extra archive members: Quipu's native archive reader rejects undeclared members.
This preserves its existing manifest, scrub, certification and import gates.
The producer also imports into a private receiver and checks all four kinds.

Using the existing share avoids another artifact, certification and installation
path. Only the managed trusted producer builds and publishes it with its live
identifier-policy projection. Hosted workflows verify the result; an ephemeral
job never supplies a replacement policy or publishes a real pendant.

Tambo already discovers `*.pendant.tar.gz` in a target repository's
`.quipu/packs/`, freezes and hashes those inputs, checks operator trust, and calls
Quipu composition with an independent shapes authority. Place the verified
Camayoc repository pendant there and use the existing `tambo packs sync` path;
jobs arrive with the other repository content. No Tambo source change or new
installer pin is needed. Tambo's Camayoc executable pin in `builtins/pins.toml`
is a separate source-install pin, not a jobs-pendant download mechanism.
An updated release artifact and operator trust/authority remain prerequisites;
this does not claim a live or scratch installation has occurred.
