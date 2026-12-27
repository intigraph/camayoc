# Declarative interfaces v0

**Implementation status:** local-graph, quipu and external-cli adapters implemented. The
shipped declaration is `interfaces/brief.toml`. Personal domains (job search,
home entertainment) were removed from this repository; such domains can load from a configured
host-local declaration directory instead; fin, print, other adapters,
pendant distribution and warrant binding remain follow-up work. No release or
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

## Host-local declarations

Domains that do not belong in this repository are declared in a separate
repository and generated outside the package:

```bash
just interface-tools --extension /path/to/extension          # writes declarations/
just interface-tools --extension /path/to/extension --check  # refuses drift
```

The generator reads `<extension>/interfaces/*.toml`, validates them against the
same pinned capability profile, writes `<extension>/interfaces/<domain>.commands.ttl`
and writes `interfaces.json`, `interface-mcp-tools.json` and the domain shapes
into `<extension>/declarations/`. `--install DOMAIN --actor USER` works the same
way with `--extension`.

`cy` loads declaration directories only when configured, in
`~/.config/camayoc/interfaces.toml` (synthetic paths). One directory is a
path string:

```toml
declarations = "/path/to/extension/declarations"
```

Domains kept in separate repositories are switched on together with a list,
read in order:

```toml
declarations = [
  "/path/to/first-extension/declarations",
  "/path/to/second-extension/declarations",
]
```

`CAMAYOC_INTERFACE_DECLARATIONS` overrides the file; it takes one path, or
several joined with the platform path separator (`:` on macOS and Linux). There
is no default directory. Every path must be absolute and exist, and no path may
be listed twice. The generated tools in each directory must match its declared
commands. A domain may not reuse a packaged domain name, `record`, `recall`,
`grant`, a built-in command or a built-in MCP tool name. A domain declared in
two directories is refused with both directories named; neither one shadows the
other. Any of these errors is refused loudly rather than skipped. A loaded
domain then behaves like a packaged one. Its CLI commands, MCP tools (still gated on
`~/.config/camayoc/interfaces/<domain>.toml`), host-local store config and shapes
come from the same declarations. `scripts/interface_discovery.py --declarations DIR`
scores its discovery questions. The repository ships no host-local declaration;
tests generate the synthetic `sample` fixture into a temporary directory.

Commands that a pendant carries need no such directory. They are read from the
store, and several pendants work side by side; see
[pendant commands](pendant-commands.md#several-pendants-at-the-same-time). A domain
declared here keeps its name on this host, and a pendant's commands under the same
name are refused.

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

## Governed recipes

Declare the recipe on the command so both changes receive the same review.
The generated CLI definition pins that approved content. The installation
bundle adds a Quechua Recipe to the Command graph, linked by
`implementsCommand`, with matching reach and enforcement point and
`prov:wasDerivedFrom` naming the declaration. Load the vendored capability
profile and `camayoc_cli/data/recipes.shapes.ttl` together. With permission
to publish that command, use
`just interface-tools --install brief --actor USER`. This checks generated
files and submits both entities in one shaped Quipu knot to
`urn:camayoc:interfaces:brief`. Store authorization applies to the whole
write. Local generation and `--check` never write to Quipu.

The content SHA-256 covers compact, sorted, ASCII-escaped JSON of the
one-key recipe object. The recipe IRI includes command name and hash.
CLI and MCP require one complete Quipu result for this version and verify
the body before dispatch. A graph edit alone cannot activate new code.
Retain old versions for receipt verification.

- `runsVia = "external-cli"` accepts `recipe = { argv = ["helper", "{tag}"] }`
  or `recipe = { steps = [["prepare"], ["helper", "{tag}"]] }`. Bind program
  names to trusted absolute executables in the host's `[programs]` table.
  Use whole arguments for parameters. Shell and justfile bodies are refused.
- `runsVia = "quipu"` accepts `recipe = { sparql = { query = "list_events" } }`
  for read or `recipe = { sparql = { record = "event" } }` for write.
  The target store must supply the named query or the installed memory
  schema must support the record. Parameters go to the typed adapter.
  The hash covers this reference, not the remote query definition.
- Private local-graph domains continue to use the offline adapter.

Receipts identify the pinned recipe even on refusal. Each successfully
resolved program contributes its file SHA-256 before execution. Missing
bindings or unavailable recipes can therefore produce rejected receipts
without program evidence. Verify receipts alongside the corresponding
command bundle. Host paths, secrets and receipt files stay local.

## Caller context

An event-driven caller can name the firing that caused a call, and which of its
attempts at that firing made it. The options go between the interface and the
verb, so they never mix with command parameters:

```bash
cy brief --caller-reaction rikuy-release-pin --caller-event EVENT_ID \
  --caller-attempt 3f2b8c1e-5d47-4a90-8e6b-0c9d1f2a3b4c \
  rikuy-pin rikuy-v1.2.3
```

| Option | Value | Recorded on the Receipt as |
| --- | --- | --- |
| `--caller-reaction` | Reaction label | `https://w3id.org/intigraph/camayoc/core/ns#callerReaction` |
| `--caller-event` | Stable event ID of the firing | `https://scbrown.github.io/quechua/ns#eventId` |
| `--caller-attempt` (optional) | UUIDv4 of this one attempt | `https://w3id.org/intigraph/camayoc/core/ns#callerAttempt` |

The Receipt already names its CommandCall, and the call names the command, so
one receipt links reaction, firing and command. The reaction label and event ID
together identify the firing. `eventId` is the existing term for a producer
event identity. `callerReaction` and `callerAttempt` are new.
`ontology/command-receipts.ttl` declares them, and the namespace builder carries
them into the core namespace document. The public document lists them only after
that generated file is next published. All three sit on the Receipt because the
CommandCall shape is closed.

- **Pairing.** Supply reaction and event together or not at all. Each value is 1 to 256
  characters: an ASCII letter or digit, then letters, digits or
  `._:/#@?&=+,~%-`. Half a pair or an invalid value is refused with exit 2 and
  `REFUSED: invalid caller context` before any lookup or program runs. The
  rejected Receipt has reason `validation` and never stores the refused value.
- **Attempt.** The attempt needs the complete pair. It must be a canonical
  lowercase UUIDv4, 36 characters with hyphens. An attempt without the pair, or
  any other spelling, gets the same refusal as an invalid pair, and none of the
  three values is stored. The caller makes a new UUID for each attempt and saves
  it before the call, so it can find the Receipt of an attempt whose result it
  never saw.
- **Outcomes.** Asserted, no-op and rejected Receipts all carry a valid pair,
  and the attempt when one was given.
  A usage error from argument parsing still writes no Receipt.
- **Attribution only.** These values are the caller's unverified statement. They
  are not a warrant, and they are absent from the grant observation, argument digest,
  recipe arguments, program environment and command output.
- **No event deduplication here.** A replay under another event reuses evidence
  by command and arguments as before, and its new Receipt names the new event.
  One delivery per reaction and event stays the caller's responsibility.
- **One Receipt per call.** Each call that reaches the adapter writes its own
  Receipt, with its own ID and outcome. `cy` neither merges the Receipts of
  repeated attempts nor checks that an attempt UUID is new. The caller keeps the
  one logical record per event, reaction and command, and links these Receipts to
  it. An attempt with no Receipt has an unknown result, not a successful one.
- **Scope.** Commands that run via `external-cli` or `quipu` accept caller
  context. Local-graph commands write no Receipt and refuse it. MCP tools do not
  offer it. No environment variable sets it.

Direct calls and calls with only the pair need no change. Direct Receipts carry
none of the three properties, and pair-only Receipts carry no attempt. Older
`cy` versions reject an option they do not know as a usage error, also with exit
2 and no Receipt. A caller must therefore confirm that `cy <interface> --help`
lists each option before passing it. A caller that requires attribution holds the
call when an option is missing, rather than calling without it. To roll back,
stop the caller from passing the options, then install the earlier version. It
reads Receipts that carry these values.

The shipped example is `interfaces/brief.toml`. For personal domains see
[the public scope review](../public-scope-review.md).
