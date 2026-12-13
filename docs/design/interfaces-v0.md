# Declarative interfaces v0

**Implementation status:** local graph writes, external programs, public read
adapters and five pendant recipes are implemented. The shipped declaration is
`interfaces/brief.toml`. Personal declarations belong in private extensions.
This repository has no private domain ports, store migration or warrant binding.

## Declaration and generated surfaces

`interfaces/<domain>.toml` contains public schemas and command definitions only.
The repository ships general domains only; personal and household domains
belong in the deployment's own repository (see
[the public scope review](../public-scope-review.md)). The local-graph adapter
is exercised by the synthetic test-only declaration
`tests/fixtures/interfaces/sample.toml`, which is never shipped. Publication
is deliberately omitted from v0. The original memory tool files remain unchanged.

Run `just interface-tools` to generate CLI definitions, MCP definitions,
Command Turtle and domain shapes. Run `just interface-tools --check` to refuse
drift. CLI and MCP dispatch the same adapter using these generated definitions.
The generator validates Command nodes with pySHACL against the vendored Quechua
capability profile from commit `09080a24815c65e5ab81bff252ba8e93cd078460`.
Its required SHA-256 is
`b132da422abcf7d5ad08319bf7c0ce23254e6299fe4de12bf3de979b11d2558d`.
A missing question is refused by that profile's competencyQuestion constraint.

## Private configuration

Interface commands require Python 3.11+ for standard-library TOML parsing;
Python 3.10 refuses them with a plain message while the memory commands remain
available. The wheel has no runtime dependencies.

The adapter requires `~/.config/camayoc/interfaces/<domain>.toml`. Nothing falls back
to the central Quipu server. Example configuration, using synthetic paths:

```toml
repo = "/path/to/private/repository"
data = "pendant/export.nt"
db = ".quipu/local.db"
# Optional existing local store identifiers and shapes:
# graph = "urn:local:graph:sample"
# namespace = "urn:local:sample#"
# shapes = "pendant/shapes.ttl"

[field_map]
quote = "legacyQuote"
```

Host-local `[defaults.<kind>]` tables may supply defaults. Private configuration
is checked recursively: an HTTP(S) URL anywhere is refused before invoking a
process. SPARQL SERVICE queries are also refused. The adapter uses only the
local `quipu` CLI; `LIFEGRAPH_QP` selects its executable for testing or installation.
The namespace and graph may be overridden locally for an existing store.
Generated shapes are used unless a local shapes path is explicitly configured.

Writes validate the complete prospective graph, build a fresh database, load
shapes and verify the triple count before replacing the record and database.
Keep the N-Triples record under Git as in lifegraph. The adapter preserves
lifegraph's single-writer assumption; concurrent writers are not supported.
Database and file replacement are separate filesystem operations: a crash between
them requires `cy <domain> rebuild`. `cy <domain> doctor` detects count disagreement and
uncommitted changes. No commit or push is performed by the adapter.

## Competency gate

Every command declares at least one question. Answer cases run their calls on
a synthetic temporary local store and evaluate their SPARQL ASK against the
resulting N-Triples, and assert command-specific output (including excluded
closed roles). Each write command has a refusal case that must fail with the
expected reason and preserve the tracked record. Discovery cases for every domain
call the existing Jev `map_question` with command-routing criteria from summaries
and parameter help, requiring the declared route at confidence 0.75 or greater.
The normal credential resolver supports environment and private file credentials.
With no key they print `NOT RUN` by command and question name; provider or
credential failures remain failures. Missing execution is not discovery acceptance.
Run `just interface-discovery --json --require-run` to require executed evidence;
without `--require-run`, missing credentials retain explicit `not_run` results.
Both integration and namespace-reports CI supply a checksum-pinned
Quipu CLI and runs the generator drift gate and all local fixture checks.

## External programs

The `external-cli` adapter runs host-local argv recipes with digest-only
receipts; `interfaces/brief.toml` is the shipped example. Personal and
household domains are not declared in this repository; see
[the public scope review](../public-scope-review.md).

## Host-local extensions

Place domain TOML files under `interfaces/` in a trusted private repository.
From the Camayoc checkout, generate the private repository's own data directory
and capability files. Set the same environment variable for CLI and MCP.

```sh
export CAMAYOC_INTERFACE_ROOT=/absolute/path/to/private/repository
just interface-tools --extension "$CAMAYOC_INTERFACE_ROOT"
just interface-tools --extension "$CAMAYOC_INTERFACE_ROOT" --check
```

Keep the generated files private. The generator uses Camayoc's pinned profile.
Choose unique lowercase alphanumeric domains starting with a letter. Shipped
domains remain available and cannot be overridden. Each domain still needs
its own host-local configuration to run or appear in MCP. Use local-graph for
personal records and keep the store, shapes and configuration on the same Mac.

A reviewed Quipu SELECT export can supply the same declarations. Pass
`--quipu-export /path/to/export.json` together with `--extension`. Each row in
`rows` must contain a distinct `domain` and its complete `toml` string. The export
replaces the TOML input for that run. Partial or truncated exports are refused.
Only use a trusted export. Local graph queries and writes strip ambient Quipu and
Camayoc environment settings before invoking child processes.

## Public read commands

A public domain explicitly declares `private = false` and omits graph and kind
definitions. For example, a file named `catalog.toml` could contain the following
stored query command.

```toml
name = "catalog"
private = false

[[commands]]
name = "catalog.lookup"
reach = "read"
runsVia = "stored-query"
records = "none"
summary = "Look up a public catalog entry by label."
query = "entries"
[commands.parameters.label]
positional = true
help = "Entry label"
[[commands.questions]]
kind = "answer"
question = "Which entry has the supplied label?"
[[commands.questions]]
kind = "discovery"
question = "How do I find an entry?"
routes = "catalog.lookup"
[[commands.questions]]
kind = "refusal"
question = "Does a missing label refuse before lookup?"
```

In the separate host configuration, set `enabled = true` under
`[commands.lookup]`. Run `cy catalog lookup example` or call `catalog_lookup`.
Stored queries use the normal Quipu client and receive named arguments.
An `http` adapter posts the arguments as JSON to the configured command
`url`. An `mcp` adapter also requires a declared `tool` and uses Streamable HTTP
with JSON responses. HTTPS and loopback HTTP are supported. Endpoints must
provide read-only operations. Camayoc cannot verify the effects of a remote tool.

For `runsVia = "pendant"`, supply a `[commands.recipe]` table. The command
returns the assembled context on demand. The host opts in as above.

| Recipe kind | Declaration and inputs |
| --- | --- |
| `construct` | Fixed `sparql` beginning with CONSTRUCT, no command arguments |
| `stored-query` | Stored `query` name and declared parameters |
| `search-neighbours` | A `query` argument and optional recipe `limit` from 1 to 50. Rank one-hop neighbours by directed PageRank over at most 1,000 edges in the default dataset. |
| `memory-recall` | Memory `entity` and declared recall filters |
| `bobbin-bundle` | Bobbin context `tool` and its named arguments over the configured MCP endpoint |
