# Design: pendant commands

**Status: accepted (2026-12-25), partly built.** The State column under
[Build order](#build-order) says which parts exist. Approval is built;
execution is not.

A pendant can declare questions and commands. One step turns them into a `cy`
subcommand and an MCP tool of the same name, with no hand-written code. Pulling
a pendant is never that step.

## Where the declaration lives

In the pendant's `competency.toml` (schema `quipu-competency/1`), beside its
questions. `qp share --competency` seals the file and its compiled RDF into the
share ID. `qp import` checks the hashes, compiles the file again, refuses any
difference, and executes nothing. Quipu needs no change for this design.

```toml
[[command]]
id = "record-person"
does = "Record a person's name"
inputs = { person = "iri", name = "string" }
template = '<{person}> a <http://example.org/Person> ; <http://example.org/name> "{name}" .'
satisfies = ["http://example.org/PersonShape"]
write_class = "people"
key = ["person"]
example = { person = "http://example.org/bob", name = "Bob" }
```

A `[[question]]` becomes a command that reads, a `[[command]]` one that writes.
IDs are unique across both kinds, so the generated names cannot collide.

## The one step

```bash
cy pendant enable ./people-pendant --as people
```

1. Quipu verifies a private copy of the pendant by importing it into a
   throwaway store. The contract is read from that same copy.
2. `enable` refuses text that matches camayoc's secret rules, a name that is
   taken, and forms this version cannot run (`query_ref`, `INSERT DATA`). It
   skips retired commands.
3. It shows where the pendant came from: path, share ID, producer store, and
   whether a signature or only the hashes vouch for it. For each command it
   shows the full query or template and READS or WRITES. For a write it adds the
   classes, predicates and write class. Control characters are made visible.
4. It asks once. Without a terminal it refuses, unless `--accept <digest>` names
   the digest the preview printed.
5. It writes `~/.config/camayoc/pendants/<name>.json`, readable only by the
   user: the approved text of each command with its SHA-256, the share ID, the
   target store and graph, and who approved it, on which host and when.

`cy pendant list` shows the approvals and `cy pendant disable <name>` removes
one. None of the three is an MCP tool.

## Rules

- **Only approved text runs.** A call reads the approval file, never the
  pendant, so replacing a pendant changes nothing.
- **An update asks again** about new or changed commands only. If the answer is
  no, the earlier text stays in force.
- **One store.** A call against a store other than the approved one is refused.
- **Writes are marked** in the CLI help and in the MCP tool annotations.
- **No unchecked write.** Before a write, the filled template is checked against
  the pendant's own shapes. If the store cannot do that check, the write is
  refused. The store's own shapes still apply to every write.
- **Values cannot become syntax.** Each value is checked by type and escaped. A
  string is allowed only inside quotes, an IRI only inside `<>`.
- **Consent is a record, not a barrier.** An agent with a shell can pass
  `--accept` itself. Limiting what an agent may do is the job of grants.

## Findings behind the design

Measured with quipu 0.19.28 on throwaway stores.

| Finding | Effect |
|---|---|
| After import and promotion, a question declared in the contract is not registered: `/ask` does not know it | `cy` sends the approved query text to `/query` |
| A string value containing `" .` broke out of a template when pasted in, and the store accepted an extra fact | Values are checked and escaped before the template is filled |
| `qp compose` refuses a pendant that carries a contract; delta shares and merges do too | The repository's own release pendant carries no commands yet; the public example will be a pendant of its own |

## Build order

| Part | What proves it | State |
|---|---|---|
| `cy pendant enable`, `list`, `disable` | A pulled pendant adds no command. The preview names query, writes and origin. One changed command asks about that one only. A planted credential and a tampered file are refused | **built** |
| Execution, as a `cy` subcommand and an MCP tool | Both appear from one contract with no other file edited. The value that broke out is refused on both, and writes are marked on both | not built |
| The pendant connector lists declared commands; it runs enabled reads and refuses writes, because it has no sign-in | Adding a command to a pendant changes the list with no connector edit | not built |
| A public example pendant and a parity test | Every answer and refusal has the same text on both surfaces | not built |
| A how-to page | A test runs the commands on the page | not built |

## Later: external commands

A command that runs an installed program needs a new contract version, with a
body kind `external` and a statement of how to install the program in each
context. The approval file already stores a body kind per command, and a kind
that this version does not know is refused.
