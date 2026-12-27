# Design: pendant commands

**Status: accepted (2026-12-25), partly built.** The State column under
[Build order](#build-order) says which parts exist. Approval and execution are
built. Only the approval in the store decides whether a command runs: no setting
turns running on or off.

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
Quipu which transaction wrote them (`/entity_history`). An approval counts only if

- the transaction's source is `cy commands in <store ID>`,
- its actor is there and is the approver that the approval names,
- Quipu kept the declaration of the writing request, and
- that one transaction wrote all of it, and nothing changed it since.

If the history cannot be read, or is too long to be read whole, the approval does
not count. A rejection with such a history does count. `cy commands list` says why
an approval does not count, for example "came with a pendant, does not count".

### Every way to write

This is every route that Quipu 0.19.28 lists as a write, and its command line.
"Named by the client" means that the caller of the route chooses the value itself.
The MCP tools of Quipu call the same routes.

| How facts get into the approvals graph | Source | Actor | Declaration | Counts without `cy` |
|---|---|---|---|---|
| `/knot`, `/update` | named by the client | named by the client | kept | only if the client imitates `cy` |
| `/patch` of a change-set file | the file can name it | only the client can name it, else none | kept | only if the client imitates `cy` |
| `/owner/knot`, off by default | named by the client | named by the client | kept | only if the client imitates `cy` |
| `/knot/stage`, then `/knot/promote` | always `snapshot:...` | named by the client | kept | no |
| `/import`, then `/import/promote`, or `qp import promote --into` | always `share-promotion:...`; a claimed actor is only added at the end | none, or who signed in | kept over HTTP only | no |
| `/merge/apply` of shares, forks and decision files | always `share-merge:...`, `fork-promote:...` or the like | named by the client | kept | no |
| `/mini/promote` | always `client-changeset:...` | the signer | kept | no |
| `/episode`, `/episodes/complete` | always `episode:...` | named by the client | kept | no |
| `PUT` and `POST /rdf-graph-store` | always `graph-store-...` | none, or who signed in | none | no |
| `/entity_ref` | named by the client | none | kept | no |
| `/attest/commit`, off by default | always `attested-write` | the enrolled signer | kept | no |
| `/cas`, `/fluent/observations`, `/align/apply`, `/project` | set by Quipu | varies | kept | no |
| `/graph/thaw` | copied from the archive, so it can be forged | copied too | none | no |
| `qp unpack`, `qp graph import` | copied from that database, so it can be forged | copied too | none, also when the database has one | no |
| `qp knot`, `qp ingest`, `qp databook import` on the database file | set by Quipu or on the command line | none, or from the command line | none | no |
| `qp restore` | replaced with the whole store | replaced too | replaced too | yes, if the backup is forged |

The other write routes put no chosen fact into that graph:

- `/set`, `/predicate/cas` and `/proposal/accept` write the root graph only.
- `/reason`, `/ontology` and `/impact` write what they derive, under Quipu's own source.
- `/overlay/create`, `/overlay/write`: an overlay is another graph.
- `/retract`, `/retract/source`, `/episode/retract` and `DELETE /rdf-graph-store`
  only take facts away.
- `/mapping/apply`, `/propose`, `/proposal/reject`, `/deck/*`, `/attest/challenge`, `/shapes`,
  `/queries`, `/datasets`, `/subscriptions`, `/events/commit`, `/events/graph/commit`,
  `/graph/create`, `/graph/label`, `/graph/freeze`, `/mini/hold`, `/mini/recover`,
  `/knot/cancel`, `/update/seal`, `/owner/knot/seal` and `/embed_*` keep records of
  their own.
- `/share/asof` and `/replicate/*` write no fact.

`/attest/commit` writes up to 64 chosen facts that an enrolled person signed on their
own device, and only into a graph that the operator opened for such writes. So it can
write every fact of an approval. It cannot count, because Quipu sets the source itself
and the request has no field for it.

### What reading the approvals costs

One query reads all rulings. The history of each ruling is a read of its own, by index.
To run a command, `cy` reads only the histories of rulings about exactly that command,
and `cy mcp` only of those about the commands on offer. With two approved commands and
50 promoted rulings about others, that is 4 requests instead of 54, and 14 ms instead of
166 ms. `list`, `approve` and `revoke` still read all of them.

Quipu can also give the history of the whole graph in one request (`/changes`), but
that walks the log of the whole store. In a small store it took 4 ms, against 70 ms for
50 single reads. In a store with 2.3 million transactions the last 100,000 of them took
0.6 seconds, so the whole log would take longer than the time limit of `cy mcp`.

### What this does not cover

- A client with write access that sends the same source and actor as `cy` is not
  told apart from it. See the last rule below.
- `qp restore` replaces the whole store, its transaction log included. Restore only
  your own backups.
- After a freeze and a thaw of the approvals graph, your own approvals do not count
  either. Give them again.
- The approvals graph must be in the store that holds the commands. `approve` and
  `revoke` refuse if the graph routes send it elsewhere.

## Withdrawing an approval

A promotion can change or remove a rejection. So `revoke` writes the rejection and
then retracts every approval of the command in this store, whoever gave it. The
transaction log keeps both. `approve` does the same with the version it replaces.

The rejection comes first, so a withdrawal that stops half way leaves the command
not approved. It then ends with an error that names the approvals still in the
store. Running it again finishes the work. The clock that dated an approval may have
been ahead, so a ruling is always dated after the earlier ones about the same command.

## Approvals from the first version

The first version of `cy commands` wrote the source `cy commands`, without the store
ID, and did not retract anything. **Its approvals do not count and must be given
again** with `cy commands approve <name>`. `list` says so for each of them. If a
pendant was updated since, `approve` can first ask you to delete the replaced recipe.
What that version revoked or rejected stays not approved.

## Running a command

```bash
cy people --help
cy people find --name Bob
cy people record --id http://example.org/bob --name Bob
```

The MCP tools are `people_find` and `people_record`. One function runs both
surfaces, so the same input gives the same text, refusals included. `cy` reads the
command, its approval and its hash from the store for every call. A command that the
graph of a pendant does not have is refused on both, with the names it does have.

**Inputs.** One value has at most 10,000 characters. An IRI with a hidden character,
such as a direction mark, is refused.

**Numbers.** The store compares spellings, so `cy` gives each number one spelling:
`007` and `+7` are `7`, `7.50` is `7.5`, `.5` is `0.5`, and `-0` is `0`. If the zeros
matter, the input has to be a string. Another program can have stored `7.50`:

- A read that matches no row says which spelling it looked for. If only some rows are
  spelled that way, it shows only those. A query that compares with
  `FILTER(?price = $price)` finds every spelling.
- A write to a node that has the same number in another spelling is refused, and the
  refusal shows that spelling.

**Times.** `cy` sends a date and time as it was given. The store compares spellings
here too, so `12:00:00Z` does not find `12:00:00+00:00` or `14:00:00+02:00`. A read that
matches no row and a write behave as they do for numbers.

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
3. If the store already holds another value for one of the inputs of that node, or
   another class for the node, the write is refused. A command records; it does not
   change.
4. The command and its approval are read again. If the approval was withdrawn or the
   command changed since the start, nothing is written.
5. The write itself. The store's own shapes apply. The transaction carries the
   recipe IRI as its source, so the record gets no fact that the preview did not
   show.
6. The record is read back. If the node now has a second value or class, the answer
   is CONFLICT, exit code 4. Nothing is deleted.

If graph routes send the default graph to another store, steps 2, 3, 5 and 6 all ask
that store. The command and its approval stay in the store at home. A read asks the store
at home too, so it does not find such a record.

What remains, because these steps are separate calls to the store:

- **Two writers at the same moment.** Both values can end up in the store. The one
  whose write came last is always told CONFLICT. The other one is told only if the
  second value was there when it read back. The store's own shapes can forbid it.
- **A change during the last check.** Step 4 is several requests, one after the other:
  first the command, then the rulings, then their history. A change of the recipe, a second
  command that claims the name, or a rejection that leaves the approval in place can come
  after the request that would have shown it. Then it is missed, and **the approved text
  runs**: never the new one, because `cy` runs the text it read and checked. A `revoke`
  that finished before the history of the approval is read is not missed.
- **An approval withdrawn after the last check.** A write also misses what happens
  between step 4 and step 5. A read checks only once, at the start, in the same several
  requests, so a read that is already running still gives its answer. A withdrawal does
  not undo a record.

| Exit code | Meaning |
|---|---|
| 0 | done, also when no row matches |
| 1 | more rows than shown, and no `limit` was given |
| 2 | refused |
| 3 | UNKNOWN: the store did not answer, or not completely. Never shown as empty |
| 4 | CONFLICT: the record was written, but the node now has more than one value or class |

A first word that `cy` does not know, such as a typo, waits at most two seconds for
the store. Without an answer it is the usual usage error, exit code 2, with one more
line that the store did not answer. An unknown MCP tool gets the same line. If the store
answers and has no commands under that name, it stays a usage error, or an unknown tool.

The list of MCP tools waits at most five seconds for the store, all its reads together.
After that no pendant command is offered, standard error says that they are UNKNOWN, and
the other tools of `cy mcp` are listed as usual.

## Several pendants at the same time

Each pendant has its own graph, `urn:camayoc:interfaces:<name>`, and its own
approvals. All of them are available together, and revoking one leaves the others
as they are.

- **A graph claims a name of another graph.** A name counts only in its own graph:
  `people.find` only in `urn:camayoc:interfaces:people`. The claim is refused by
  name, and so is `approve` for the graph that makes it. The graph that owns the
  name is not affected, so its command still runs and can still be approved.
- **Two pendants are promoted into the same graph.** The command then has two
  recipes and does not run. The refusal names both sources.
- **Two commands in one graph claim the same name.** Neither counts. The name is
  refused everywhere: when run, in `--help`, in the MCP tools and by `approve`.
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
  approvals graph can approve, or imitate `cy`. Limiting what an agent may do is
  the job of grants.

## Quipu's own command terms

`qp share --competency` compiles `[[command]]` blocks into `quipu:Command` with a
`quipu:template`, a second vocabulary for the same thing. `cy` does not read it.
The plan is a versioned compiler output in the terms above, with the present
check kept for shares that already exist.

## Build order

| Part | What proves it | State |
|---|---|---|
| `cy commands approve`, `list`, `revoke` | A pulled pendant adds no command. The preview names query, writes and source. One changed recipe asks about that command only. A credential, a wrong hash and a pendant's own approval are refused, also a forged one | **built** |
| Execution, as a `cy` subcommand and an MCP tool | Both appear from the store with no other file edited, with the same text for answers and refusals. Writes are marked on both. Two pendants are live together, and neither can take or block a name of the other | **built** |
| The pendant connector lists commands by the same query; it runs approved reads and refuses writes, because it has no sign-in | Adding a command to a pendant changes the list with no connector edit | not built |
| A public example pendant and a parity test | Every answer and refusal has the same text on both surfaces | not built |
| A how-to page | A test runs the commands on the page | not built |

## Later: external commands

A command that runs an installed program already has a recipe kind, `argv`. What
is missing is a fact that says how to install the program in a given context.
Until then `cy commands approve` refuses commands that run outside Quipu.
