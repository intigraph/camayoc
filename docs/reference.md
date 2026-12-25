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

## Approving the commands of a pendant

A pendant can declare questions and commands in its `competency.toml`. Pulling
one never makes them runnable. `cy pendant enable` is the step that approves
them.

| command | what it does |
|---|---|
| `cy pendant enable <dir> --as <name>` | have Quipu verify the pendant, show each query or template with READS or WRITES and where it came from, and ask once |
| `cy pendant list` | the approved pendants, their target store and their commands |
| `cy pendant disable <name>` | remove an approval |

The approved text is kept in `~/.config/camayoc/pendants/<name>.json`, readable
only by you, with who approved it and when. After an update, run `enable` again:
it asks only about new or changed commands, and until you agree the earlier text
stays in force. Without a terminal, `enable` prints the preview and a digest, and
`--accept <digest>` approves exactly what was shown. That records consent; it
does not stop an agent that has a shell.

This needs Python 3.11 and quipu 0.18 or newer. This version records approvals
only; running the commands is not implemented yet. The
[design](design/pendant-commands.md) says what comes next.
