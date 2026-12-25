# Reference

Every entry point is a script under `scripts/`, most with a `just` recipe.
Each takes `--help`.

| command | what it does |
|---|---|
| `scripts/bootstrap.sh [--with-claude-hooks]` | reach or install a quipu, load ontology + shapes, prove the gate |
| `scripts/competency.py "<question>"` | is a question covered by the competency suite? (`--map` asks Jev and returns a stored query) |
| `scripts/competency.py --list` | the whole suite, with its watermark |
| `scripts/query_coverage.py` | which competency questions have a stored query that answers them |
| `scripts/lemma.py check\|report\|enforce` | which conditions the memory questions depend on, and which answers a validation failure affects |
| `scripts/planes.py status` | the quarantine planes, and whether each is labelled |
| `scripts/settled_decisions.py "<proposal>" --declared <file>` | does a proposal collide with a decision already made? |
| `scripts/jev.py noul\|choice\|score ...` | ask Jev for one typed decision (needs a TypeSafe key) |
| `scripts/jev_mcp.py` | the same, as an MCP server (declared in the plugin) |
| `scripts/backfill_work_items.py` | every tracker record as a WorkItem, paced and resumable |
| `just check` / `just test` | the local quality gate and the test suite |

The competency questions themselves live in
[`competency/`](https://github.com/intigraph/camayoc/tree/main/competency); the
stored queries that answer them live in
[`queries/`](https://github.com/intigraph/camayoc/tree/main/queries).

Measured on 2026-11-28: **124 competency questions** across eleven slices —
**44 stored**, **33 expressible and unwritten**, and **47 competency gaps**
(`just query-coverage`). The query library contains **67 stored queries**;
that counts query files, not covered questions. Re-run the coverage command
and count the 66 `queries/*.json` plus one `queries/*.rq` file to refresh
these figures.

## Approving the commands in a store

A pendant can carry commands as facts. Importing and promoting it does not make
them runnable. `cy commands approve` is the step that approves them.

| command | what it does |
|---|---|
| `cy commands approve <name>` | show each new or changed command with READS or WRITES, its query or record, its inputs, its source and the recipe it replaces, and ask once |
| `cy commands list` | every command in the store, with who approved it, or that it is not approved; also what it skips, and each approval that does not count, with the reason |
| `cy commands revoke <name>` | withdraw every approval of every command under a name, whoever gave it; if it stops half way, it says what is left, and running it again finishes |

The approval is a fact in the store, so it applies to everyone who uses that
store. A changed command cannot run until it is approved again, also when it goes
back to an earlier recipe. Without a terminal, `approve` prints the
preview and a digest, and `--accept <digest>` approves exactly what was shown.
That records consent; it does not stop an agent that can write to the store. Such
a client can also imitate an approval.

An approval that came with a pendant never counts, whichever graph it is in.
Approvals given with the first version of `cy commands` do not count either: give
them again. What that version revoked stays revoked.

The store needs Quipu 0.19.11 or newer with its governance shapes and the recipe
shapes. An approved command is `cy <name> <command>` and the MCP tool
`<name>_<command>`, with the same answers and refusals on both. The commands of
several pendants are available together. This build refuses to run them: the switch
stays off until forged approvals are handled. The [design](design/pendant-commands.md) says how a pendant
carries a command and what comes next.
