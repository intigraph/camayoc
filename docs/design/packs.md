# Design: packs and one front door

**Status: phase 0 shipped (checked 2026-12-12); S2 pack built (2026-12-03);
phases 1 to 5 remain as proposed below.** See
[Phase 0, checked](#phase-0-checked) for what was measured. The offline
[jobs source pack](../../packs/jobs/README.md) contains AgentTypes,
capability and verdict contracts, competency queries and pinned recruitment validation.
Run/verdict ingress, certification, installation and runtime activation remain
separate work; no live rollout is claimed.

Camayoc promises a memory that is checked on the way in. That holds on a store
someone has prepared by hand, and it does not hold for a person starting
fresh. The pieces that keep the promise are spread over one CLI, two MCP
servers and about 115 scripts. This design makes Camayoc one product: a domain
is declared once as a **pack**, and `cy` is the one way to check it, load it
and use it.

<p align="center"><img src="../diagrams/pack-lifecycle.svg" width="900" alt="A pack, from declaration to feedback. An author declares one directory that holds a domain's terms, shapes, queries, questions and commands. Camayoc checks that every question has a query and every command has a test. Quipu loads the pack after a dry run and records the version it holds. Camayoc generates the same commands as a CLI, as MCP tools and as agent guidance. Each call is checked and leaves a receipt. Desire Path groups refusals and missing commands into proposals, and an accepted proposal changes the declaration."/></p>

The commands half of this, where an agent is handed exactly the commands its
work item calls for, is designed in the Capability Layer Design of 2026-11-25
and tracked as epic aegis-ssx5. This page does not repeat it. It covers what
that design stands on, and how both meet the
[Shuttle orchestrator](https://intigraph.github.io/shuttle/design/orchestrator.html).

## What this has to do

| # | requirement | today |
|---|---|---|
| 1 | A new user gets working memory from one command | `scripts/bootstrap.sh` loads the core vocabulary and proves the gate. It does not load the agent-memory shapes, so on that store `cy topic add` and `cy record` are refused. `cy record` also refuses any person or system that is not already in the store, and no `cy` command adds one. |
| 2 | A store holds what the tools that read it expect | Nothing records which Camayoc version a store holds. The live store lacks the stored queries `mem_handoff` and `mem_directives_for`, so the session-start memory anchor fails. On this Mac it failed in all 23 sessions that showed one between 2026-11-04 and 2026-11-28. |
| 3 | Knowledge enters one way, with checks before it is admitted | Each source has its own script. The admission and governance tools run offline only. No path asks Quipu for a dry-run validation before it writes. |
| 4 | Meaning is declared once and every surface is generated from it | True for the five memory entities: one shape and one tool file generate the CLI, the MCP tools, the skill text and the man page. Everything else is hand-written scripts. |
| 5 | Agents get purpose-built commands | Not built. The vocabulary for commands, calls, binds and receipts shipped in Quechua 0.14.0. |
| 6 | Every declaration carries its own test | Of 124 competency questions, 44 have a stored query, 33 could have one and do not, and 47 need vocabulary that is not admitted. Jev's 94% question-mapping score was measured on the earlier 91-question suite. |
| 7 | One vocabulary namespace | Every authored term uses the legacy namespace. The `w3id.org/intigraph` names exist only in unpublished mapping ledgers. |
| 8 | Refusals and misses feed back into the declarations | Desire Path records failed tool calls per host. Nothing carries them into Quipu. |
| 9 | Camayoc fits the rest of the stack | See [Fit with the stack](#fit-with-the-stack). |

Rows 1 and 2 were measured on 2026-11-28: the first on a fresh local store,
the second on the live one. Phase 0 closed both; the table keeps the 2026-11-28
measurements as the baseline the plan was written against.

## The model

| thing | what it is |
|---|---|
| **Pack** | One directory that declares a domain: its terms, shapes, stored queries, competency questions, memory entities and commands, with a manifest that names its version. |
| **Pendant** | The released form of a pack: the [certified share bundle](certified-knowledge-packs.md) Camayoc already publishes, named by its content hash. |
| **Installed pack** | A fact in the store: which pack, which version, which content hash, loaded when and by whom. |
| **Surface** | What an agent touches: a `cy` subcommand, an MCP tool, a skill. Each is generated from a pack. |
| **Receipt** | The record of one call: the command, the caller, the outcome and, for a refusal, the reason. |
| **Verdict** | The result of one competency question on one store: passes, fails or cannot tell. |

A pack is source and a pendant is what ships. Camayoc keeps one distribution
artifact: releasing a pack builds and certifies a pendant, and `cy pack load`
loads either the source directory or a verified pendant. The content hash in
the installed-pack fact is the pendant's hash, so `cy pack status` compares a
store with a release by one value.

## A pack, start to finish

1. **Declare.** An author writes or edits a pack. A pack is plain files in a
   repository, so a change is reviewed like code.
2. **Check.** `cy pack check` runs without a store. It refuses a pack whose
   shapes do not parse, whose questions have no query, whose queries name
   terms the pack does not declare, or whose commands have no test.
3. **Load.** `cy pack load` asks Quipu for a dry run, then loads the pack and
   writes the installed-pack fact. An additive change loads directly. A change
   that tightens or removes something goes to a person as a schema proposal.
4. **Generate.** `cy` reads the installed packs and offers their commands as a
   CLI and as MCP tools, with the guidance text an agent reads.
5. **Use.** Each call is checked against the pack's shapes and leaves a
   receipt, whether it was admitted or refused.
6. **Learn.** Refused calls and calls to commands that do not exist reach
   Quipu through Desire Path, grouped by pattern. A repeated pattern becomes a
   proposal against one pack.

`cy pack status` compares a store with the packs it should hold and reports
each difference: a missing query, an older shape, a pack that was never
loaded. Chaski raises that as an alarm. The missing memory queries in
requirement 2 are the kind of gap it reports.

## One front door

`cy` becomes the way to do everything Camayoc does. Scripts stay as the
implementation.

| command | does | replaces |
|---|---|---|
| `cy init` | Finds or starts a store, loads the core and memory packs, registers the planes, adds the first person and agent, and proves the gate. | `scripts/bootstrap.sh`, `scripts/planes.py ensure` |
| `cy entity add NAME --type Person` | Adds a person, a system or an agent. It refuses a name that is close to one that exists and shows the match. | no command today |
| `cy pack check`, `load`, `status` | The pack steps above. | `memory_tools.py --check`, `memory_schema_proposal.py`, the load steps in the bootstrap |
| `cy admit` | One way in for an event or a document: map it, tag it, validate it as a dry run, then write it or quarantine it with the reason. Sources plug in as adapters. | `ingest_cdevents.py`, `github_ingress.py`, `alertmanager_ingress.py` and the other producers |
| `cy ask "QUESTION"` | Maps the question to a stored query, runs it and answers with how each fact was learned. It says so when no query answers the question. | `scripts/competency.py`, the `map_question` tool on its own |
| `cy record`, `cy recall` | Unchanged. | |

Three rules of today's memory tool change with this work:

- **Replacing a record is one write.** Today the new record and the mark on
  the old one are two writes, and a failure between them leaves two current
  records.
- **A preference's key includes its context,** so a chat preference and an
  email preference on one topic do not replace each other.
- **`cy` installs from a tagged release,** not from the head of `main`.

## Questions are the tests

A pack does not load without its questions, and a question is a test.

- An **answer** question has a stored query and a fixture, and its verdict is
  checked in CI.
- A **discovery** question checks that an agent with a need finds the right
  command or query. Jev maps it and must reach the 0.75 floor.
- A **refusal** question names something that must be refused.

A pack's release is blocked when a verdict gets worse. The 33 questions that
could have a query get one, and Jev's score is measured again on all 124.

## How this meets the Shuttle orchestrator

The orchestrator design gives each step a performer, inputs and an output
contract. A pack supplies all three.

| in a Shuttle step | comes from a pack as |
|---|---|
| A code step's performer | A command the pack declares, with its reach and its undo. |
| An output contract of kind `shape` or `ask` | A shape or a stored query the pack ships. |
| An agent step's task pendant | The grant resolved for the step: the pack's commands the agent may call. |
| A step's output | The receipt of the call that produced it. |
| The workflow definition | A file in the same pack as the commands and agent types it uses. |

A deployment then installs a workflow, its commands, its checks and its
vocabulary as one reviewed bundle.

## Job definitions as shared data

**Status: S2 pack built (2026-12-03); broader runtime design remains proposed.**
The [jobs source pack](../../packs/jobs/README.md) uses canonical Shantytown
AgentTypes, effective bootstrap bounds and published workflow name/version
references. The historical proposal below does not describe runtime activation.

Stiwi, 2026-11-30 (verbatim): "we need to be thoughtful about where these
boundaries are, especially I feel like these specific job definitions, like
shantytown should have an awareness of a high-level shape and about shapes
affecting event triggers, but the rest kind of belong in this intersection
between Kamayak and Chosky. Whereas Kamayak, I think, could hold the specifics
around this event ingress, and then should probably be the home of these
pendant ideas that you mentioned so that others can reuse these ideas via
shantytown or whatever if they want." (Kamayak is Camayoc, Chosky is Chaski.)

An ephemeral job is a pack's content like any other. Its definition, the event
that recruits it and the questions that test it ship in one pack, and an
orchestrator loads the pack instead of carrying the job in its code.

### Today

| what | where it lives today |
|---|---|
| The job kinds (task, review, merge, triage) | Hardcoded in Shantytown: the briefing text, the inputs each kind takes, the harness and the verdict words. |
| A job's lifecycle | Shantytown's `job_definitions.py` resolves `st-ephemeral-task-v1`, `st-ephemeral-review-v1` and `st-code-change-v1` through `shuttle definition NAME --version 1`. It checks the digest and the state machine (`initial`, `terminal`, `transitions`). This runs only when `SHANTY_JOB_DEFINITIONS=quipu`, and the default is `local`. |
| Bounds | Shantytown configuration: `[ephemeral.limits.<job>]` and `[ephemeral.repo_limits."owner/name".<job>]`. |
| What recruits a job | A person or a lead running `st agent spawn`. No Chaski reaction recruits a job yet. aegis-vpr (revert on red) is the first one planned. |
| What a run concluded | About 2,150 JSON run records on one host, plus item comments and PR comments. Quipu holds no fact about a run. |

### Who owns what

| part | owner | what it holds | what it never holds |
|---|---|---|---|
| The JobDefinition **shape** and the trigger-binding **shape** | Shantytown, as a reader: it validates against them | What any job definition must say, and how a reaction names the definition it recruits. | Any specific job. |
| Launch, supervision, teardown | Shantytown | Panes, worktrees, the ledger that refuses a second job on one item, the governor and the bounds an operator sets. | Which event recruits which job. |
| Specific definitions and their triggers | Camayoc and Chaski together | Camayoc governs each definition and reaction record. Chaski evaluates the condition and fires. | Launch mechanics. |
| Event ingress | Camayoc | The GitHub, Forgejo and work-item adapters (`cy admit`) that turn outside events into the facts a condition reads. | The decision to recruit. |
| The **pack** that carries jobs | Camayoc | Definitions, reactions, shapes and competency questions, released as a pendant. | Run data. |
| Storage | Quipu | Every record above, generically. | Any knowledge of Shantytown or Chaski (Stiwi, 2026-11-20: no client coupling). |

### The records, in Quechua terms

Terms are written with `iq:` for `https://w3id.org/intigraph/quechua/ns#`,
the stable twin of each legacy `quechua:` term. Every class below already
exists in Quechua 0.16.0, so a job reuses them.

| record | class | why this class |
|---|---|---|
| JobDefinition | `iq:WorkflowDefinition` (a `prov:Plan`) | It is already what `job_definitions.py` resolves through Shuttle. A job is a definition with one agent step. |
| Trigger binding | `iq:Reaction` (a `prov:Plan`) | Chaski already writes Reaction and ReactionFiring, with `iq:condition`, `iq:action`, `iq:owner`, `iq:schedule` and `iq:severity`. |
| One firing | `iq:ReactionFiring` (a `prov:Activity`) | Chaski's graph sink already emits it. |
| Parameter binding | `iq:Bind` | The capability profile's Bind names one `iq:boundParameter` and one `iq:bindFrom`. |
| JobRun | `iq:WorkflowRun` (a `prov:Activity`) | A run of one definition, with `iq:runOf`. |
| A run's conclusion | `iq:Verdict` and `iq:Receipt` | The same records a command call leaves. |
| The released pack | `iq:CertifiedShareBundle` | The pendant Camayoc already certifies. |

**JobDefinition** (`iq:WorkflowDefinition`):

| property | count | meaning |
|---|---|---|
| `schema:identifier` | 1 | The definition name, for example `st-ephemeral-review-v1`. The kind is the definition: a review and a task are two definitions, not one definition with a kind flag. |
| `schema:version` | 1 | The definition version. |
| `iq:contentHash` | 1 | SHA-256 of the canonical definition. The resolver refuses on mismatch, as `job_definitions.py` does today. |
| the Shuttle state machine | 1 | `initial`, `terminal` and `transitions`, exactly as the resolver checks today. |
| `iq:parameterShape` | 1 | A SHACL shape for the job's inputs (item, repository, PR, SHA). A launch that does not conform is refused before a pane starts. |
| `iq:reach` | 1 | `read` for review and triage, `act` for task and merge. |
| `iq:bindsCommand` | 0..n | The pack commands the job's grant offers (aegis-ssx5). |
| `iq:competencyQuestion` | 1..n | At least one answer question, as for any pack content. |
| `iq:owner` | 1 | Who answers for the definition. |
| NEW `iq:harness` | 0..n | Allowed harnesses (`codex`, `claude`). None means the deployment's default. |
| NEW `iq:turnBudget` | 0..1 | The default turn bound. |
| NEW `iq:lifetimeSeconds` | 0..1 | The default lifetime bound. |
| NEW `iq:verdictShape` | 1 | The shape of the job's report: its verdict words (for example DONE, BLOCKED, APPROVE, REQUEST-CHANGES) and required fields. |

A deployment may tighten the default bounds and never loosen them. The
`repo_limits` table stays operator configuration and overrides a definition
only downward.

**Trigger binding** (`iq:Reaction`):

| property | count | meaning |
|---|---|---|
| `iq:condition` | 1 | A SPARQL ASK over the facts ingress wrote. Chaski evaluates it. |
| `iq:eventTypes` | 1..n | The event types that wake the evaluation, so nothing polls. |
| `iq:assignsWorkflow` | 1 | The JobDefinition the reaction recruits. |
| NEW `iq:hasBind` | 1..n | One `iq:Bind` per input in the definition's `parameterShape`. Each Bind's `boundParameter` names the input, and its `bindFrom` is an `event.` path or a `const:`. |
| `iq:owner`, `iq:severity`, `iq:enabled` | 1 each | As Chaski writes them today. `enabled` is false when a pack loads. |

A JobRun (`iq:WorkflowRun`) has `iq:runOf` (the definition), the definition's
`iq:contentHash` at launch, `iq:firedBy` (the ReactionFiring, when a reaction
recruited it), `iq:trackedBy` (the work item), `iq:repoRef`, `iq:prRef`,
`iq:outcome`, `iq:tokensConsumed` and one `iq:Verdict`. Shantytown emits the
observed launch/end envelope and cost through Camayoc ingress. Camayoc owns validation and persistence semantics. Missing or failed
run delivery stays durable for retry and UNKNOWN; it never manufactures a
completed verdict.

**Vocabulary update (2026-12-03):** The accepted Quechua recruitment profile
(quechua #64/#66, v0.17.x) supersedes the `iq:` proposals in this historical
section. The jobs pack uses `aegis:AgentType` (a `prov:Plan`), `harness`,
`turnBudget`, `lifetimeSeconds`, `capabilityProfile` and `verdictShape`,
with no Reaction, WorkflowDefinition or Step records in this slice.
Reason-to-kind bindings are deferred: they need a Quechua term naming the
recruited AgentType on a Reaction and load through the Chaski config release.
Lifecycle references live in documentation only, by published Shuttle name and
version: task, merge and triage use `st-ephemeral-task-v1` version `1`; review
uses `st-ephemeral-review-v1` version `1`.
No Camayoc vocabulary is minted. The following proposal tables remain design
history, not instructions to introduce properties.

### What Quechua needs

- **Five new properties:** `harness`, `turnBudget`, `lifetimeSeconds`,
  `verdictShape` and `hasBind`. They go to Quechua as a proposal. This note
  does not mint them.
- **Two Bind shape changes,** both additive:
  - The capability profile's Bind shape allows `bindFrom` values that start
    with `seed.`, `pendant.`, `warrant.` or `const:`. A trigger also needs
    `event.`.
  - A Bind today names exactly one `bindsCommand`. A Bind that a Reaction
    reaches through `hasBind` fills in a definition's input instead, so it
    has no `bindsCommand`.
- **One shape constraint:** when a Reaction has `assignsWorkflow`, its target
  is a `WorkflowDefinition` with a `parameterShape`, and every required input
  in that shape has exactly one Bind.

### What stays in Shantytown as the bootstrap

- Legacy definition **identities** (`NAMES` in `job_definitions.py`) only as
  compatibility/fallback references for existing callers, never as the
  long-term registry or a fixed kind allowlist. Generic resolution takes an
  explicitly admitted identity, version and content hash from binding/pack
  data, validates its shape and deployment bounds, and refuses unknown or
  unadmitted definitions. A new pack can supply a new identity without a
  Shantytown code change.
- The two **shapes**, as reader-side checks, refreshed from the Camayoc pack
  rather than written by hand.
- **One built-in fallback** per existing kind, used only when the resolver is
  off (`SHANTY_JOB_DEFINITIONS=local`). The fallback is the definition the
  pack ships, vendored with its digest. The fallback never fires a trigger.
- **Launch mechanics:** panes, worktrees, the one-job-per-item ledger, the
  governor, harness accounts and operator bounds.

### Slices

| slice | owner | ships | done when |
|---|---|---|---|
| **S1** | Shantytown | Extends the #894 resolver to read admitted identity/version/hash from binding/pack data through the shapes above. Live resolver activation is a separately admitted rollout, not part of loading definitions. | A review job's briefing, inputs and verdict words come from the resolved definition, and changing the definition in the pack changes the next job with no Shantytown code change. Unknown/unadmitted identities and digest mismatches are refused before launch. |
| **S2** | Camayoc | A `jobs` pack: the four current kinds plus revert on red (aegis-vpr) as governed definitions and one disabled Reaction. Each finished run writes one JobRun with its Verdict, cost and definition hash. | `cy pack check` passes, the pack loads after a dry run, and one finished job leaves a JobRun that the question "what did job X conclude on item Y?" answers. |
| **S3** | Camayoc | The `jobs` pack released as a pendant with its competency questions, for example "which jobs react to CI red?" and "what did job X conclude on item Y?". Tambo can install it. | A second install loads the pendant and runs a review job with no Shantytown code change. A second pack then supplies a new definition identity, absent from legacy `NAMES`, and an explicitly admitted test launch resolves and runs it with no Shantytown code change; an unadmitted identity is refused. |

S0 and pack installation leave runtime selection and reactions unchanged.
Loading definitions does not admit a live rollout. Activating
`SHANTY_JOB_DEFINITIONS=quipu` requires a separate rollout admission naming the
exact pack hash, definition identities/versions/hashes, executing reader
identity and revision, a smoke launch and its expected resolved definition and
verdict, and rollback to the prior local selection (unset the variable when
previously unset). Record the observed smoke result before claiming activation
accepted. Enabling any reaction remains a separate operator decision after S2;
loading the pack never turns one on.

### Review decisions

Dearing's S0 review (2026-11-30) resolves the initial questions:

1. Reuse `WorkflowDefinition`. Add a subclass only if a demonstrated query or
   constraint needs it.
2. Shantytown emits the observed launch/end envelope and cost through Camayoc
   ingress; Camayoc owns validation and persistence semantics. Missing/failed
   run delivery stays durable and UNKNOWN, without a completed verdict.

These design decisions grant no runtime enablement.

## Fit with the stack

| tool | today | next |
|---|---|---|
| **Quipu** | Loads what the bootstrap or an operator posts. Does not know which Camayoc version it holds. Camayoc calls none of dry-run validation, overlays or policy check. | Holds an installed-pack fact for each pack. `cy pack load` and `cy admit` validate as a dry run before they write. The domain shapes that sit in Quipu move into packs. |
| **Quechua** | Declares shared terms under its own older namespace. Shapes for Decision, Verification and WorkItem exist in more than one repository. | Owns the reusable terms. A pack owns the constraints for its domain, and each class has one shape that says what it means. |
| **Shuttle** | Uses Camayoc's core terms and its monthly graph scheme. | Workflow definitions, commands and output contracts ship in packs. |
| **Yupana** | Reads the crew records graph and loads one Camayoc policy shape in its tests. | Resolves a grant from a work item and names the pack commands it allows. |
| **Shantytown** | Uses Jev for stop decisions, board ranking and duplicate checks, and Camayoc for cost. Its session start does not call `cy`. | Provisions `cy` and the generated MCP tools from the installed packs. A job's briefing lists the commands its grant allows. |
| **Bobbin** | Renders the session-start memory anchor from two stored queries that the live store lacks. | Reads the anchor through `cy`, so one tool owns how memory is read. |
| **Chaski** | Runs Camayoc's directive adapters as scheduled jobs and routes on its GitHub records. | Alarms on pack drift. Its reactions ship in packs. |
| **Seeds** | Validates work items against a copy of Camayoc's work-item shape. | Takes that shape from the work pack. |
| **Rikuy** | Reads Camayoc's deployment, release and change graphs. | Shows pack status and question verdicts on the brief. |
| **Desire Path** | No connection. | Carries refusals and missing commands into Quipu, grouped by pattern. |
| **Tambo** | Installs a pinned release and runs the bootstrap against a scratch store. | Runs `cy init`, then records and recalls a decision as its proof. |

## Plan

Each phase ships on its own.

| phase | what ships | tracked work it serves |
|---|---|---|
| **0. Keep today's promise** | `cy init` and `cy entity add`. The memory queries loaded on the live store. `cy` released as a tagged wheel. The tests that run `cy` against a real Quipu block a merge. The book's broken links and stale counts fixed. | aegis-r4f0, aegis-9uq |
| **1. Packs** | The manifest and `cy pack check`, `load` and `status`. Core, memory, delivery and GitHub become the first four packs. The drift alarm. Names move to `w3id.org/intigraph` when a pack loads. | aegis-kru9, aegis-m5s.3, aegis-55ya |
| **2. One way in** | `cy admit` with dry-run validation and quarantine. The existing producers become adapters. | aegis-ov41, aegis-okdh |
| **3. Questions as tests** | `cy ask`. Verdicts gate a pack's release. The 33 unwritten queries. Jev measured on 124 questions. | |
| **4. Commands** | Commands declared in packs and generated as CLI and MCP, receipts, grants in observe mode, and Desire Path as the feedback path. | aegis-ssx5 and its five children |
| **5. Workflows in packs** | Shuttle definitions ship in packs, and pack commands perform code steps. | aegis-77y |
| **6. Jobs in packs** | Ephemeral job definitions and the reactions that recruit them ship in a `jobs` pack. See [Job definitions as shared data](#job-definitions-as-shared-data). | aegis-8pg, aegis-vpr |

### Phase 0, checked

Each phase 0 deliverable was checked on 2026-12-12 against `main` at
`db26ae0d`. The left column is the 2026-11-28 measurement.

| was broken | now | evidence |
|---|---|---|
| No `cy` command set up memory on a fresh store, and `cy record` refused unknown people and systems with no way to add them | `cy init` loads the memory shapes and queries and adds the first person and agent; `cy entity add NAME --type Person\|System\|Agent` adds more and refuses near-duplicates | #307; `cy entity add --help`; `camayoc_cli/data/init-resources.json` carries all seven `mem_*` queries |
| The live store answered `unknown named query 'mem_handoff'`, and `mem_directives_for` was absent | Both are registered on the live store | A read of each by name now asks for its `declared` parameter instead of refusing the name |
| `cy` installed from the head of `main` | `cy` ships as a wheel on tagged releases, from v0.1.12 on | [v0.1.12](../releases.md#v0112--published-2026-11-29) wheel, source receipt and `SHA256SUMS` |
| Tests that run `cy` against a real Quipu did not block a merge | The CI `test` job fails unless the live-store `integration` job and the macOS job both succeed | `.github/workflows/ci.yml`, step "Require live-store and macOS gates" |
| The book had 7 broken internal links, and the release notes stopped at v0.1.8 | No broken relative link under `docs/`; release notes run to v0.1.13 | A relative-link scan of `docs/**/*.md`; [releases](../releases.md) |

What phase 0 does not do: record which pack version a store holds, or raise
an alarm when a store drifts. Those are phase 1 (`cy pack status` and the
drift alarm).

## Decisions (ruled 2026-11-28)

| # | decision | ruling |
|---|---|---|
| 1 | Whether the pack is the unit and `cy` the only front door | Yes. Everything Camayoc owns moves into packs, and every user-facing script becomes a `cy` subcommand. It extends the generator that already produces the memory commands. |
| 2 | How a first person or system gets into a store | `cy init` adds the first person and agent, and `cy entity add` adds more and refuses near-duplicates. `cy record` never creates a name it does not know, because that would fill the store with misspelled duplicates. |
| 3 | What loads without a person | An additive change loads after its dry run passes: a new query, a new optional property, a new class under a governed parent. A change that tightens or removes goes to a person. This follows the 2026-11-06 ruling that Camayoc should make adding shapes easier and not wait on one person. |
| 4 | What goes first | Phase 0 now, as small items under aegis-a1sn, because it repairs things that are broken today. Phases 1 to 3 queue behind the three milestones. Phase 4 keeps the rank epic aegis-ssx5 already has. |

## What stays the same

- `cy record` and `cy recall` keep their flags and their refusals.
- Every record still says whether it was observed, declared or inferred, and
  inferred never overrides declared.
- The gate proof stays. `cy init` reports a store ready only after the store
  has refused a record that does not say how it was learned.
