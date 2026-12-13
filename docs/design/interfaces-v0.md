# Declarative interfaces v0

**Implementation status:** local-graph and external-cli adapters implemented; the
shipped declaration is `interfaces/brief.toml`. Personal domains (job search,
home entertainment) were removed from this repository; fin, print, other adapters,
pendant recipes and warrant binding remain follow-up work. No release or
private-store migration is performed by this change.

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
