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
   record it writes, its inputs, its source, its recipe hash and the recipe it
   replaces. Control characters are made visible. It asks once. Without a
   terminal it needs `--accept <digest>` with the digest the preview printed.
   A replaced recipe is then deleted from the graph.

`cy commands list` shows every command, with who approved it or that it is not
approved. It also names a command it skips, because `cy` already uses that name,
and an approval that does not count, with the reason. `cy commands revoke people`
withdraws the approvals. None of the three is an MCP tool.

## Why promotion is not the approval

It admits a whole share, so promoting data would arm its commands too. A command
written straight to the store never passes it. It records who and when as
transaction metadata, not as a fact about one recipe.

So the approval is its own fact:

- `evidenceHash` covers the command, its inputs, its recipe, its source and the
  ID of the store. The recipe hash alone would miss a write relabelled as a read.
- It counts only in the graph `urn:camayoc:approvals`, and only if `cy commands`
  wrote it in this store. [How `cy` knows](#an-approval-that-came-with-a-pendant)
  is not something the approval can say about itself.
- Everything in the approvals graph is untrusted text. An approval that is not
  exactly of the form `cy` writes counts for nothing and is never written back.
- Only the recipe the pendant has now can count. An update leaves the old recipe
  beside the new one, and the store does not record a return to a recipe that is
  still there. So while a command has two recipes, neither can run. `approve`
  offers the one that came after the last ruling and deletes the other.
- The latest ruling wins. Approving a changed command rejects the version it
  replaces.
- It applies to everyone who uses the store.

## An approval that came with a pendant

It never counts, also when it was forged for exactly this store and promoted into
the approvals graph. Its facts can all be right, so `cy` does not ask them. It asks
Quipu which transaction wrote them (`/entity_history`). Two things there are not
under the control of a pendant:

| How the approval got into the graph | Transaction source | Declaration of the writing request |
|---|---|---|
| `cy commands approve` | `cy commands in <store ID>` | kept |
| `qp import promote --into`, on the command line | always `share-promotion:<share ID>...`; a claimed actor is only added at the end | none |
| The same over HTTP | the same | kept |
| `qp unpack` or `qp graph import` of a database | copied from that database, so it can be forged | none, also when the database has one |

So an approval counts only if one transaction wrote all of it, with the source in
the first row and a kept declaration, and nothing changed it since. If the history
cannot be read, it does not count. `cy commands list` says why, for example "came
with a pendant, does not count".

A promotion can also change or remove a rejection. So withdrawing an approval
retracts it, beside writing the rejection. The transaction log keeps both.

What this does not cover:

- A client with write access that sends the same source as `cy` is not told apart
  from it. See the last rule below.
- `qp restore` replaces the whole store, its transaction log included. Restore only
  your own backups.
- The approvals graph must be in the store that holds the commands. `approve` and
  `revoke` refuse if the graph routes send it elsewhere.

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
| `cy commands approve`, `list`, `revoke` | A pulled pendant adds no command. The preview names query, writes and source. One changed recipe asks about that command only. A credential, a wrong hash and a pendant's own approval are refused, also a forged one | **built** |
| Execution, as a `cy` subcommand and an MCP tool | Both appear from one query with no other file edited, and writes are marked on both | not built |
| The pendant connector lists commands by the same query; it runs approved reads and refuses writes, because it has no sign-in | Adding a command to a pendant changes the list with no connector edit | not built |
| A public example pendant and a parity test | Every answer and refusal has the same text on both surfaces | not built |
| A how-to page | A test runs the commands on the page | not built |

## Later: external commands

A command that runs an installed program already has a recipe kind, `argv`. What
is missing is a fact that says how to install the program in a given context.
Until then `cy commands approve` refuses commands that run outside Quipu.
