# Design: pendant commands

**Status: accepted (2026-12-25), partly built.** The State column under
[Build order](#build-order) says which parts exist. Approval is built.
Execution is built and switched off: every run is refused with "running pendant
commands is not enabled in this build" until an approval that was forged for one
store counts for nothing.

A pendant can carry commands. Two steps in Quipu admit them to a store as facts,
and one step in `cy` approves them. An approved command becomes a `cy`
subcommand and an MCP tool of the same name, with no hand-written code. Pulling
a pendant is never enough.

## A command is facts

There is no command file format. A command uses the terms that
[interfaces](interfaces-v0.md) already generate, so the existing SHACL shapes
decide whether it is valid.

| Need | Term |
|---|---|
| The command | `q:Command` with `commandName` (`people.find`), `reach`, `runsVia "quipu"`, `competencyQuestion` and, for a write, `governedAt` |
| Help text | `rdfs:comment` |
| Inputs | `q:parameterShape`, a SHACL node shape: `sh:name`, `sh:datatype` or `sh:nodeKind`, `sh:minCount`, `sh:description` |
| What a read runs | `q:Recipe`, `bodyKind "sparql"`, body `{"query": "SELECT ..."}`, with inputs as `$name` |
| What a write records | The same, body `{"record": "<parameterShape IRI>"}`. The inputs are the record, so there is no template to break out of |
| Change detection | `q:recipeSha256` |
| Approval | `aegis:GateApproval` from Quipu's governance shapes: `by`, `outcome`, `evidenceHash` |

Limits of this version: one write records one node, each input takes one value,
and `cy` refuses a SHACL constraint it does not know. An input cannot be named
`id`, `limit` or `help`, which `cy` uses itself. Nothing is guessed.

## From a pendant to a command

```bash
qp import ./people-pendant
qp import promote <share-id> --into urn:camayoc:interfaces:people
cy commands approve people
```

`--into` needs a Quipu newer than 0.19.27.

1. `import` verifies the share and stages it. Staged commands are not on offer.
2. `promote --into` puts the facts in the graph for that name. An update replaces
   the facts of a command there. Promoting to ROOT would keep the old help text
   beside the new one.
3. `approve` shows each new or changed command: READS or WRITES, the query or the
   record it writes, its inputs, its source, its recipe hash and the recipe it
   replaces. Control characters are made visible. It asks once. Without a
   terminal it needs `--accept <digest>` with the digest the preview printed.
   A replaced recipe is then deleted from the graph.

`cy commands list` shows every command, with who approved it or that it is not
approved. It also names a command it skips, because `cy` already uses that name,
and an approval that is malformed. `cy commands revoke people` withdraws the approvals. None of the three
is an MCP tool.

## Why promotion is not the approval

It admits a whole share, so promoting data would arm its commands too. A command
written straight to the store never passes it. It records who and when as
transaction metadata, not as a fact about one recipe.

So the approval is its own fact:

- `evidenceHash` covers the command, its inputs, its recipe, its source and the
  ID of the store. The recipe hash alone would miss a write relabelled as a read.
- It counts only in the graph `urn:camayoc:approvals`. A pendant can carry an
  approval of its own. It was made for another store, so it matches nothing here,
  whichever graph it is promoted into. A forged one could name this store, so
  never promote a share into the approvals graph.
- Everything in the approvals graph is untrusted text. An approval that is not
  exactly of the form `cy` writes counts for nothing and is never written back.
- Only the recipe the pendant has now can count. An update leaves the old recipe
  beside the new one, and the store does not record a return to a recipe that is
  still there. So while a command has two recipes, neither can run. `approve`
  offers the one that came after the last ruling and deletes the other.
- The latest ruling wins. Approving a changed command rejects the version it
  replaces.
- It applies to everyone who uses the store.

## Running a command

```bash
cy people --help
cy people find --name Bob
cy people record --id http://example.org/bob --name Bob
```

The MCP tools are `people_find` and `people_record`. One function runs both
surfaces, so the same input gives the same text, refusals included. `cy` reads the
command, its approval and its hash from the store for every call.

**A read** sends the approved query to the default graph, unless the query names
another one. Each `$name` is replaced as a whole token by a typed, escaped RDF
term. A `$name` inside a string, an IRI or a comment is text and stays. An optional
input that is not given stays an unbound variable, so the query has to allow for
that. The query must be a SELECT or an ASK. A SELECT prints one JSON object per row
and shows 50 rows, like `cy recall`; `limit` raises that.

**A write** adds one node, named by `id`, to the default graph, in this order:

1. The types of the inputs are checked, and text that looks like a secret is
   refused.
2. The store checks the record against the approved input shape with `/validate`.
   Without a clear yes, nothing is written.
3. If the store already holds another value for one of the inputs of that node, the
   write is refused. A command records; it does not change. This check and the write
   are two calls, so only the store's own shapes stop two writers at the same moment.
4. The write itself. The store's own shapes apply. The transaction carries the
   recipe IRI as its source, so the record gets no fact that the preview did not
   show.
5. The record is read back.

| Exit code | Meaning |
|---|---|
| 0 | done, also when no row matches |
| 1 | more rows than shown, and no `limit` was given |
| 2 | refused |
| 3 | UNKNOWN: the store did not answer, or not completely. Never shown as empty |

## Several pendants at the same time

Each pendant has its own graph, `urn:camayoc:interfaces:<name>`, and its own
approvals. All of them are available together, and revoking one leaves the others
as they are.

- **Two graphs hold the same command.** It runs from neither, and `list`,
  `approve`, the command line and MCP name both graphs. The other commands of both
  pendants keep running. So a pendant that is promoted but not approved can stop a
  command of another one, but it can never take its place.
- **Two pendants are promoted into the same graph.** The command then has two
  recipes and does not run. The refusal names both sources.
- **`cy` already uses the name.** Its own command stays, and the pendant's commands
  are refused by name.

This replaces the single folder of
[host-local declarations](interfaces-v0.md#host-local-declarations) for commands
that run in Quipu: no folder, no generated file and no setting on each host. The
folder stays for what facts cannot express yet, which is commands that run a
program or use a private local store. A name in that folder counts as a name of
`cy` on that host. To move such a name to a pendant, remove it from the folder.

## Rules

- **A changed command asks again**, about that command only, and it stops until it
  is approved. That holds for its recipe, help text, inputs and source. Going back
  to an earlier recipe asks again too. If only the text, inputs or source changed
  and changed back before anyone approved, the approved version is in force again.
- **Two updates without an approval between them** leave recipes that cannot be
  told apart. `approve` refuses until the ones that the pendant no longer has are
  deleted. If a pendant goes back before its update was approved, `approve` still
  offers the update. Answer no, and delete that recipe.
- **The hash is checked by `cy`.** Quipu accepts a recipe whose hash belongs to
  another body.
- **No credential in a command.** Text that matches camayoc's secret rules is
  refused, without repeating it.
- **Writes are marked** in the CLI help and in the MCP tool annotations.
- **No unchecked write.** Before a write, the record is checked against the
  parameterShape. If the store cannot do that, the write is refused. The store's
  own shapes still apply.
- **An approval is a record, not a barrier.** Anyone who can write to the
  approvals graph can approve. Limiting what an agent may do is the job of
  grants.

## Quipu's own command terms

`qp share --competency` compiles `[[command]]` blocks into `quipu:Command` with a
`quipu:template`, a second vocabulary for the same thing. `cy` does not read it.
The plan is a versioned compiler output in the terms above, with the present
check kept for shares that already exist.

## Build order

| Part | What proves it | State |
|---|---|---|
| `cy commands approve`, `list`, `revoke` | A pulled pendant adds no command. The preview names query, writes and source. One changed recipe asks about that command only. A credential, a wrong hash and a pendant's own approval are refused | **built** |
| Execution, as a `cy` subcommand and an MCP tool | Both appear from the store with no other file edited, with the same text for answers and refusals. Writes are marked on both. Two pendants are live together, and a name clash runs from neither | **built, switched off** |
| The pendant connector lists commands by the same query; it runs approved reads and refuses writes, because it has no sign-in | Adding a command to a pendant changes the list with no connector edit | not built |
| A public example pendant and a parity test | Every answer and refusal has the same text on both surfaces | not built |
| A how-to page | A test runs the commands on the page | not built |

## Later: external commands

A command that runs an installed program already has a recipe kind, `argv`. What
is missing is a fact that says how to install the program in a given context.
Until then `cy commands approve` refuses commands that run outside Quipu.
