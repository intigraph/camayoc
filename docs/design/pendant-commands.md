# Design: pendant commands

**Status: accepted (2026-12-25), partly built.** The State column under
[Build order](#build-order) says which parts exist. Approval is built;
execution is not.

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
and `cy` refuses a SHACL constraint it does not know. Nothing is guessed.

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
   record it writes, its inputs, its source and its recipe hash. Control
   characters are made visible. It asks once. Without a terminal it needs
   `--accept <digest>` with the digest the preview printed.

`cy commands list` shows every command, with who approved it or that it is not
approved. `cy commands revoke people` withdraws the approvals. None of the three
is an MCP tool.

## Why promotion is not the approval

It admits a whole share, so promoting data would arm its commands too. A command
written straight to the store never passes it. It records who and when as
transaction metadata, not as a fact about one recipe.

So the approval is its own fact:

- `evidenceHash` covers the command, its inputs, its recipe and the ID of the
  store. The recipe hash alone would miss a write relabelled as a read.
- It counts only in the graph `urn:camayoc:approvals`. A pendant can carry an
  approval of its own. It was made for another store, so it matches nothing here,
  whichever graph it is promoted into. A forged one could name this store, so
  never promote a share into the approvals graph.
- An update can leave the old recipe beside the new one. Exactly one version must
  be approved. With none or several, the command cannot run, and `list` says why.
- The latest ruling wins. Approving a changed command rejects the version it
  replaces.
- It applies to everyone who uses the store.

## Rules

- **A changed recipe asks again**, about that command only. Until it is approved,
  the earlier recipe stays in force. If an update changes the help text or the
  inputs, the earlier version is gone, so the command stops until it is approved.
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
| Execution, as a `cy` subcommand and an MCP tool | Both appear from one query with no other file edited, and writes are marked on both | not built |
| The pendant connector lists commands by the same query; it runs approved reads and refuses writes, because it has no sign-in | Adding a command to a pendant changes the list with no connector edit | not built |
| A public example pendant and a parity test | Every answer and refusal has the same text on both surfaces | not built |
| A how-to page | A test runs the commands on the page | not built |

## Later: external commands

A command that runs an installed program already has a recipe kind, `argv`. What
is missing is a fact that says how to install the program in a given context.
Until then `cy commands approve` refuses commands that run outside Quipu.
