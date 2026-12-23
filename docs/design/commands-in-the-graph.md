# Design: commands in the graph

**Status: proposed (2026-12-02).** Nothing on this page is built unless a State column says so, and nothing here is ruled on.

How Chaski's configuration and the programs Camayoc runs become governed facts in Quipu, and how lemmas, lambdas and lattices from the Holon group map onto what the stack already has.

hammond for Stiwi, 2026-12-02. Revises the Capability Layer Design of 2026-11-25 (epic aegis-ssx5). Read from camayoc origin/main 2096b26, a local chaski checkout at 83384e3 and the Quipu paper source. Nothing was measured on the crew host.

## In eight lines

1. **Camayoc executes, Chaski triggers, Quipu stores and gates.** Quipu runs nothing. This is Stiwi's ruling of 2026-12-02 and it keeps the dependency direction one way.
2. **A Chaski reaction calls a declared Camayoc command.** Today it runs a program named in a host file. After this change a reaction can name only a command that already exists, so editing a reaction in the graph cannot introduce new code.
3. **Chaski's rules, emitters and routing values become facts.** Two open seeds already cover scheduled jobs and job definitions. This note covers the rest and asks for one loader and one format across all three.
4. **The missing piece is the recipe.** A Camayoc command is declared in public, but what it runs lives in a private host file and no receipt says which version ran. A recipe entity with a content hash closes that.
5. **No shell, no justfile, no embedded runtime in version 0.** Recipes are structured argument lists or queries. Python is a spike, run by Camayoc, with a browser Quipu as the later target.
6. **Lemmas are cheap and close.** Camayoc has the questions and Quipu has the gate. The lemma is the link between them, with a level and a person's acceptance.
7. **The lattice is already in the paper.** Labels and authority fold by meet and intersection today. Extending the same rule to reach, warrants and step-to-step fit is new work.
8. **Verification starts small.** A Kani pilot on the label fold turns "property-tested" into "proved". Nothing found in the literature shows verifier-backed agents beat well-tested ones, so it is a pilot.

## What already exists

Most of this design is joining parts that shipped or were designed in the last three weeks. States are as I read them today; where I relied on a seed's status and did not check the code, the row says so.

| Part | What it gives | State |
|---|---|---|
| Camayoc interfaces v0<br>`docs/design/interfaces-v0.md` | A command declared once in `interfaces/NAME.toml` is generated as a CLI subcommand, an MCP tool and Command Turtle. Every command must carry a competency question or the generator refuses it. | **on main**: for `job` and `home`. Fin, print, pendant recipes and warrant binding are not done. |
| Command vocabulary<br>Quechua capability profile | Command, CommandCall, Receipt and Bind, with reach, `runsVia`, undo and the four rejection reasons. | **shipped**: and vendored in Camayoc. |
| Scope templates, the bind, warrants in observe mode<br>aegis-ssx5.3 | A job's grant is resolved from its seed and named in its briefing. | **seed closed**: I did not check what shipped. |
| Packs and one front door<br>`docs/design/packs.md` | A domain declared as one directory, released as a pendant, loaded by `cy pack load`. | **accepted, not built**: Its job-definitions section is still proposed. |
| Job definitions as shared data<br>aegis-8pg | Shantytown knows the job shape; Camayoc and Chaski own the definitions and triggers; Camayoc ships them as pendants. | **open**: Design slice merged as camayoc#320. |
| Scheduled jobs as one governed write<br>aegis-6vf.11 | Chaski discovers scheduled jobs from Quipu; file job configuration deprecated. | **open, queued**: at P2 behind the milestones. |
| Quipu policy, write gate and verdicts | A policy is a graph entity with a target type, a yes-or-no query over the pending state, and an effect. Every decision leaves a signed verdict. | **built**: The `transition` boundary is declared and not enforced. |
| Label lattice and authority intersection<br>Quipu paper, sections 3 to 5 | Composition never widens: freshness and trust fold by meet, obligations by join, authority intersects along the delegation chain. | **built**: Property-tested; 7 of 7 probes pass. |
| Quipu compiled to WebAssembly | The store runs in a browser with no server. | **landed**: All phases, per the design doc of 2026-08-13. |
| A script or WebAssembly runtime inside Quipu | Would let Quipu run a command body itself. | **none**: and none proposed here. |

## One meaning per word

"Command" was carrying four meanings. These are the names this note uses, and the seeds use the same ones.

| Word | Means exactly | Owner |
|---|---|---|
| Command | An operation declared in a Camayoc interface that an agent or a reaction can call. Its reach says how far it goes: `read` and `write` stay in the graph; `act`, `outward` and `spend` change something outside it. | Camayoc |
| Recipe | What a command runs: an argument list, a list of steps, or a query. New in this note. | Camayoc, stored in Quipu |
| Program | An executable a recipe names, such as `catt` or a Python script. Never called a command. | The host |
| Reaction | A Chaski rule: a query whose result is the set of things it is firing for now, plus what to call when that set changes. | Chaski, stored in Quipu |
| Job definition | A kind of ephemeral agent job a reaction can recruit (aegis-8pg). | Camayoc and Chaski |
| Pendant | A slice of the graph. A task pendant is what one job knows; a released pendant is a pack. Either can carry command definitions as ordinary facts. Neither grants anything. | Quipu packs, Camayoc renders |
| Warrant | Which commands one job may call, with arguments fixed from its seed. | Yupana resolves, st mints |
| Lemma | One condition a question depends on, with a level and the shape that checks it. | Camayoc, terms in Quechua |

Against Patrick Audley's lambda, `f(state, input, context)` returning output, a proposed change and external effects, the stack already has every part but one.

| Audley's lambda | In the stack | State |
|---|---|---|
| Selected state | Task pendant | Designed |
| Input with a shape | Command parameters | Shipped in interfaces v0 |
| Context | Warrant and seed | Observe mode |
| Output and proposed change | The recorded fact, or a typed rejection | Shipped as CommandCall and Receipt |
| External effects | Reach | Shipped |
| Condition to satisfy | Competency question and policy | Shipped; the lemma link is missing |
| Versioned code body | Recipe | Missing. A host file today. |

## The loop

The top row is what happens on one firing. The bottom row is what each stage reads to decide, and all of it is facts in Quipu. The teal line is why this is a loop: an admitted write is a change like any other, so it can fire the next reaction.

![One firing, left to right. A committed change in Quipu matches a Chaski reaction. Chaski calls a declared Camayoc command with arguments bound from the event. Camayoc validates the parameters, resolves the recipe by its hash and runs it, reaching a program outside the graph only when the command's reach is act or beyond. The result returns as a proposed write to Quipu's gate, which admits or refuses it and signs a verdict. An admitted write is the next change. Below each stage is the governed fact it reads: reaction rule and emitter, command with its parameter shape and lemmas, recipe with its content hash, and policy with the label lattice.](../diagrams/commands-loop.svg)

**Figure 1. One firing, and what decides it.** The outlined box is the one part with no home in the graph today. The dashed program box is skipped for graph-only commands, which is why those can travel whole in a pendant.

Two properties fall out of the picture.

- **A graph write cannot add code.** A reaction names a command, and a command names a recipe by hash. Changing a reaction can only re-point it at something already declared and approved.
- **The loop can feed itself.** A command that writes facts its own reaction watches would fire forever. The design needs a re-entry guard and a depth limit, as the verdict writer already has for its own records.

## Moving Chaski's configuration into Quipu

Chaski's docs say rules are data, and they are, but the data sits in files handed to the process at start. This table is from the repository docs. The live values on the crew host are not inventoried, which is why the first seed is an inventory.

| Today, in a file | Becomes in Quipu | Covered by |
|---|---|---|
| Rules file<br>`--rules` | A ReactionRule fact per rule: the firing query, owner and severity. | This epic |
| Emitters<br>`emitters.yaml` | An Emitter fact: label, schedule, owner, event, and a command call in place of `command: [argv]`. | This epic |
| GitHub routing<br>`github-routing.yaml` | RoutingPolicy facts per repository: members, merge spacing, required checks, review delay, release jobs. | This epic |
| Sinks and the spawner | Sink facts. A command sink names a Camayoc command and a bind. | This epic |
| Scheduled job catalogue, per-job configuration | One ScheduledJob write. | aegis-6vf.11 |
| Job kinds hardcoded in Shantytown | JobDefinition facts, shipped as a pendant. | aegis-8pg |
| Quipu URL, credential file paths, ledger path | Stays a host file. This is bootstrap and must not travel. | Named in the inventory |

### What moving it buys

- Changing merge spacing for one repository is one write with an author and a transaction, not a file edit and a restart.
- "Which reactions fire on a red build" is a query.
- A second install loads the same reactions from a pendant.
- Every firing can name the exact definition it used, as of its transaction.

### What it must not lose

- Chaski's rule that delivery data cannot choose the program. Kept, because a reaction names a declared command only.
- A failed read is UNKNOWN. Chaski keeps the last good definitions and never falls back to none.
- The slot ledger and the no-second-run rule.
- Quipu stays generic. The shapes live in Quechua and nothing in Quipu knows what a reaction is.

Definitions become a governed type. One whose command reaches outside the graph needs an approval before it arms. A new or changed one is born advisory and shows a backtest over recorded history first, reusing `quipu policy backtest`.

## Recipes: where a command's program is defined

### How Camayoc configures this today

A command has two halves in two places.

- **The declaration is public and in the repository.** `interfaces/brief.toml` gives each command a name, a reach, `runsVia`, parameters with help text, an undo, and its competency questions. `just interface-tools` generates the CLI, the MCP tools and the Command Turtle from it and refuses drift.
- **What runs is private and on the host.** `~/.config/camayoc/interfaces/brief.toml` holds an argument list per command and secret file paths. No shell is involved, a placeholder must fill a whole argument, and all steps are validated before any runs.

```toml
# public: interfaces/brief.toml
[[commands]]
name = "brief.rikuy-pin"
reach = "act"
runsVia = "external-cli"
undoCommand = "brief.revert-pin"

# private: ~/.config/camayoc/interfaces/brief.toml
[commands.rikuy-pin]
argv = ["/path/to/pin-release", "{tag}"]
```

Two adapters exist: `local-graph` for commands that read and write a local store, and `external-cli` for ones that run a program. The gap is that the private half is not in the graph, so a pendant that carries a command cannot carry what it does, and a receipt cannot say which recipe ran.

### The proposal: a recipe is a fact, split from its host bindings

The part that describes behaviour travels and is hashed. The part that is specific to one machine stays a file.

| Travels in the graph | Stays on the host |
|---|---|
| Body kind and body: which program by logical name, which arguments in which order, which steps. | Where that program is installed: its absolute path. |
| Content hash, the command it implements, who approved it. | Secret file paths and tokens. |
| Time limit and declared effects. | Device allow and deny lists, local addresses. |

Stiwi asked whether these could be scripts, a justfile or Python. The recommendation by kind:

| Body kind | Verdict | Why |
|---|---|---|
| Argument list or steps | **first** | It is what Camayoc runs today, so this is a move, not a new feature. With no shell, a shape can check every argument. |
| Query | **first** | For graph-only commands. Policies and stored queries already work this way, and it runs wherever Quipu does, the browser included. |
| Python function | **spike** | Camayoc is Python, so it can run one today with no new engine. It has to be a pure function with an import allow list, or it is an arbitrary script. The browser target is Pyodide beside the Quipu store; I have not measured its size or start time, so that is the spike's job. Results: [Python as a command body](python-command-bodies.md). |
| Shell script or justfile | **refuse in v0** | A justfile is a file of shell recipes. Shell interpolation is what the external-cli adapter's no-shell rule exists to prevent, and a shape cannot check it. Keep `just` as a developer convenience that calls `cy`. |
| WebAssembly module | **later** | The right portable form, and what Audley's packages carry. Not needed until a body must run inside Quipu with no host around it. |

Every receipt then names the recipe hash and, where the recipe names a program, that program's version or file hash. That is the versioned code identity Audley's lambda has and a Camayoc command lacks today.

## Lemmas

In Kurt Cagle's sense a lemma is one true-or-false condition a question depends on, with a level and a source. "Which roles am I waiting to hear back on" silently assumes every role has a status and a received date. Audley is explicit that this is a requirement still to be established, not a proved result.

### What the stack has

- Competency questions on every command, enforced by the generator.
- 124 questions in Camayoc: 44 with a stored query, 33 that could have one, 47 that need vocabulary (packs design, measured 2026-11-28).
- The SHACL write gate and policy claims.

### What a lemma adds

- The link: this question depends on this condition, checked by this shape.
- A level. MUST blocks, SHOULD warns, MAY informs.
- A status and an origin, so a model can propose and only a person's acceptance enforces.
- A report that says which questions are untrustworthy when a condition fails.

One thing to measure before relying on levels: whether Quipu's gate treats a SHACL warning as a warning or blocks on every result. I have not checked.

## Lattices

The primary paper already carries this math. Its fourth principle is that a composed view carries a label no stronger than the fold of its parts, and its third is that authority only narrows by intersection. Audley proposes the same construction for operation contracts: combine requirements by intersection, and admit only when what is guaranteed sits inside what is required.

| Where | Ordering | Rule | State |
|---|---|---|---|
| Partition labels | Freshness, trust, durability, policy | Trust and freshness by meet, obligations by join. Undeclared lowers coverage; it is not a value. | **built** |
| Authority | Sets of grants | Intersection along the chain. Empty refuses. | **built** |
| Reach | read, write, act, outward, spend, as a chain | A policy's ceiling is a meet. A job's effective reach is the least of command, warrant and policy. | **ceiling designed**: Treating it as one chain is my reading. |
| Warrants | Sets of permitted calls | A child only narrows its parent. | **designed** |
| Reaction to command, step to step | Shapes | What one side promises must fit what the next accepts. | **new** |
| Evidence | None, for, against, both | Keep conflicting reports; do not let the last one win. | **partly** |

- **Shape fit has a limit.** Deciding whether one SHACL shape is contained in another is not solvable in general. Version 0 should check a narrow case, the declared class and required properties, and report "cannot compare" as its own result. Audley says the same: a host may report an unresolved comparison.
- **Evidence is three of four.** Quipu already separates unknown from unsatisfied, and violation from incompleteness, and coverage has four values. What it does not keep is "both": two sources that disagree, held together. A fluent with the `set` policy may be the place for it.

## Verification

Stiwi asked whether formal verification helping models is backed by evidence. The short version of what I found, from abstracts and search summaries and mostly preprints:

- **Supported:** models now write proofs at useful rates on small problems (about 82% in Dafny, 44% in Verus for Rust on one 12,504-task benchmark), and they remove most of the setup labour. One study generated Kani harnesses for all 294 scenarios in 9 Rust codebases where Kani's own automation managed 41%, and found 6 real bugs.
- **Supported without models:** Kani finds bugs testing misses. Firecracker counted five in its rate limiter.
- **Not supported:** no study I found compares agents with a verifier against agents with good tests on the same tasks. A passing proof can prove something weaker than intended, and the Rust standard library effort verified about 12,000 generated harnesses and found no new memory bugs.

For this stack, which is almost entirely safe Rust, the payoff is not memory safety. It is functional laws on small pure functions where the property is one line a model cannot quietly weaken. The label fold and authority intersection are the best first target: fixed enumerations, laws already written in the paper, and a property test to compare against.

## Should the primary paper be revised?

My recommendation is a small second version later, and the larger idea somewhere else.

### Primary paper, arXiv 2608.16813

- Its claim is the six principles together, each with an evaluation. Contract lattices have no evaluation yet, and adding an unevaluated claim weakens it.
- A second version is worth it once the Kani pilot lands: "machine-checked by property test" becomes "proved", which is a stronger sentence in the section that carries the lattice.
- The same revision can add the Holon group and Audley to related work.

### The work-item bind paper, seeded 2026-11-28

- Reach ceilings, narrowing warrants and step-to-step fit are about commands and authority, which is that paper's subject.
- It already needs a clearer novelty claim after the Tenuo finding. "The same never-widens rule from data labels to operation contracts, with one audit" may be it.
- Observe-mode data for it is already being collected under aegis-ssx5.6.

This is Stiwi's call. Nothing has been changed in either paper.

## What to act on sooner than planned

The capability work is already ahead of the note's own build order: the vocabulary and the bind were planned for December and February and both seeds are closed. Three things are worth moving up.

1. **Raise aegis-6vf.11 and aegis-8pg alongside the new epic.** They are the same move as the Chaski work and share its loader and format. Doing them apart means building the loader three times. The scheduled-jobs item is queued at P2.
2. **Code identity on receipts, now.** It is small, it does not wait for recipes in the graph, and every receipt written before it lands is one that cannot say what ran.
3. **Take the interface declaration and the lemma link to the Holon group in December.** The Capability Layer note found the group has no vocabulary for declaring the operations a holon offers. Audley's post of 1 December opens that exact discussion, and Camayoc has a shipped, tested answer. This goes outside the house, so it waits for Stiwi's word.

Domain kits were planned for April and May. The job-definition pendant in aegis-8pg is in effect the first one, so that is already pulled forward and needs no new decision.

## Seeds filed

All are assigned to sattler to rank against the three milestones. Due dates are my proposal.

| Seed | What | Priority |
|---|---|---|
| aegis-diwv | Epic: Chaski configuration lives in Quipu; reactions call Camayoc commands | P1 |
| aegis-diwv.1 | Inventory every Chaski file property and write the shapes | P1 |
| aegis-diwv.2 | Chaski loads rules, emitters and routing from Quipu at runtime | P1 |
| aegis-diwv.3 | A reaction calls a declared Camayoc command, not raw argv | P1 |
| aegis-diwv.4 | Govern the definitions: approval, born advisory, re-entry guard | P1 |
| aegis-diwv.5 | First migration: GitHub routing and one live emitter, with numbers | P2 |
| aegis-ssx5.7 | Command recipes as governed Quipu facts, hashed and named on receipts | P1 |
| aegis-ssx5.8 | Spike: Python as a second command body kind | P2 |
| aegis-00gg | Lemma vocabulary linking questions to the shapes that enforce them | P2 |
| aegis-2ets | Kani pilot on the label fold and authority intersection | P2 |

## Choices of mine to check

- **A reaction may name only a declared command.** The legacy argument-list sink stays for adapters not yet converted, marked legacy.
- **No shell or justfile recipes in version 0.** Stiwi raised both; I recommend against, for the reason in the table.
- **Recipes split into a travelling body and host bindings.** The alternative is to keep the whole recipe on the host and record only its hash, which is less work and makes a pendant unable to carry behaviour.
- **Reach as one chain** with spend above outward. It may need to be two axes.
- **Everything assigned to sattler**, including the lemma and Kani items that are not Chaski work, for sattler to route.
- **The paper split** between a small second version and the work-item bind paper.
- **Nothing has gone to the Holon group.**

## Sources

### The stack

- Capability Layer Design, 2026-11-25 (epic aegis-ssx5; kept in the private operations repository)
- Camayoc `docs/design/interfaces-v0.md`, `packs.md`; origin/main 2096b26 (the job and home interfaces it also cited have since been removed as personal usage)
- Chaski `docs/installation-reference.md`, `fixed-outcome-executor.md`, `scheduled-receiver.md`, `command_sink.py`, `github-routing.example.yaml`; local checkout 83384e3
- Quipu paper source, `docs/paper/sections` 03 to 05 and 08; `docs/book/src/concepts/governance.md`; `docs/design/wasm-support.md`
- Seeds aegis-ssx5, aegis-8pg, aegis-6vf and aegis-6vf.11, read 2026-12-02

### Holon group and verification

- Patrick Audley, [Lemmas, Lambdas and Lattices for Executable Holons](https://theholonicweb.substack.com/p/lemmas-lambdas-and-lattices-for-executable), 2026-12-01
- Kurt Cagle, [Competency Questions, Lemmas and Shapes](https://ontologist.substack.com/p/competency-questions-lemmas-and-shapes), 2026-11-22
- [A benchmark for vericoding](https://arxiv.org/pdf/2509.22908); [HarnessLLM](https://arxiv.org/abs/2607.22161); [KaPilot](https://arxiv.org/abs/2607.21957); [VeriAct](https://arxiv.org/html/2604.00280v1)
- [How open source projects are using Kani](https://aws.amazon.com/blogs/opensource/how-open-source-projects-are-using-kani-to-write-better-software-in-rust); [Rust standard library verification contest](https://rustfoundation.org/?p=120341)

Written in one session from repository docs on the Mac. The local Chaski checkout may be behind its main branch. Verification figures come from abstracts and search summaries, not full papers. No code, configuration or paper was changed by this note.
