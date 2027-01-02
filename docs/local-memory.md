# Private local memory for Claude and Codex

Camayoc gives Claude Desktop, Claude Code and Codex CLI a private Quipu database
for decisions and directives.
Starting `cy mcp` creates the store, loads its vocabulary, shapes
and recall queries, and checks that incomplete decisions are refused. No separate
`cy init`, account, phone authentication or hosted connector is needed.

This page describes the source version containing first-use MCP setup. The
published Camayoc 0.1.12 wheel predates that setup. Use the source install below
after this change lands, or a subsequent released wheel from the
[release page](https://github.com/intigraph/camayoc/releases).

## Install

### macOS and Linux

Install Python 3.10+ and [uv](https://docs.astral.sh/uv/getting-started/installation/),
then run this setup block in a terminal. It uses Quipu's existing checksum-verified
release installer and Camayoc's existing Python tool installation path:

```sh
curl -fsSL https://raw.githubusercontent.com/intigraph/quipu/main/install.sh | sh
uv tool install git+https://github.com/intigraph/camayoc
"$HOME/.local/bin/quipu-server" --version
cy --version
```

The Quipu installer supports macOS and Linux on x86_64 and arm64. Keep its release
directory intact. See the [Quipu installation guide](https://intigraph.github.io/quipu/getting-started/installation.html)
for pinned releases, alternate prefixes and upgrades. No model download or
embedding provider is needed for recording and recalling memory.

### Windows

Use Python 3.10+, uv, Git, and the Rust MSVC toolchain with its native build
prerequisites. The existing Quipu installer is a Unix shell installer; Windows
uses its documented Cargo package instead. In PowerShell:

```powershell
cargo install quipu-ai --locked
if ($LASTEXITCODE -ne 0) { throw "Quipu installation failed" }
uv tool install git+https://github.com/intigraph/camayoc
if ($LASTEXITCODE -ne 0) { throw "Camayoc installation failed" }
quipu-server --version
cy --version
(Get-Command cy).Source
(Get-Command quipu-server).Source
```

Keep the printed absolute executable paths for client configuration. Windows
requires a source build today; this is not a native one-click installer. The
stdio acceptance test runs on Linux; the Windows and macOS instructions still
need a native client smoke test before claiming those platforms are verified.

## Connect Claude Desktop

Open Claude Desktop's developer configuration and edit
`claude_desktop_config.json`. It normally lives at
`~/Library/Application Support/Claude/claude_desktop_config.json` on macOS or
`%APPDATA%\Claude\claude_desktop_config.json` on Windows. Linux client packages
choose their own configuration location; use the package's developer settings.

Merge this `mcpServers` entry with any existing servers. Replace both executable
paths with absolute paths on your machine; GUI apps may not inherit your shell's
PATH. The example below uses macOS paths:

```json
{
  "mcpServers": {
    "camayoc-memory": {
      "command": "/Users/alex/.local/bin/cy",
      "args": ["mcp"],
      "env": {
        "QUIPU_SERVER_BIN": "/Users/alex/.local/bin/quipu-server"
      }
    }
  }
}
```

On Linux use `/home/alex/.local/bin/cy` and
`/home/alex/.local/bin/quipu-server`. On Windows use the paths printed by
`Get-Command`, escaping backslashes as JSON requires, for example
`"C:\\Users\\Alex\\.local\\bin\\cy.exe"` and
`"C:\\Users\\Alex\\.cargo\\bin\\quipu-server.exe"`.
Fully quit and restart Claude Desktop, then enable the memory tools.

## Connect Claude Code

With both commands on PATH:

```sh
claude mcp add --transport stdio --scope user camayoc-memory -- cy mcp
```

If Quipu is outside PATH, pass its absolute executable path with
`--env QUIPU_SERVER_BIN=/absolute/path/to/quipu-server` before the server name.
See [Claude Code's MCP reference](https://code.claude.com/docs/en/mcp).
Run one client per store at a time; give Desktop and Code different directories
if both must stay connected concurrently.

## Connect Codex CLI

With `cy` and `quipu-server` on PATH and `QUIPU_SERVER` unset, run

```sh
codex mcp add camayoc -- cy mcp
```

Start a new Codex session and try the example below. The command registers a
local stdio server. A public read-only connector URL cannot store your decisions.
Use a separate store per concurrent client by adding
`--data-dir /absolute/path` after `cy mcp`.

You can close Codex at any time and start the next session at once. If
reconnecting fails after an upgrade from Camayoc 0.1.20 or earlier, see
[store ownership](#storage-and-configuration).

## Record and read back

Ask your client to call `record_decision` with these arguments:

```json
{
  "chose": "Keep negotiation notes in my private local store.",
  "by": "https://w3id.org/intigraph/local/person",
  "about": "https://w3id.org/intigraph/local/assistant",
  "topic": "negotiation-notes",
  "door": "two-way"
}
```

Then call `recall_decision` with `{"topic":"negotiation-notes"}`. Require the
record tool to report `status: recorded` and recall to return the chosen text;
`queued` is not a successful store write. Restart the client and recall again to
check persistence. The two initial identities are supplied in MCP's initialize
instructions. Use the corresponding full IRIs if you choose a different base.

`record_directive` likewise accepts `rule`, `issuedBy`, `appliesTo` and `topic`;
use the person and assistant IRIs above for issuer and scope. Its read tool is
`recall_directive`, filtered by `appliesTo`.

New plain topic names are registered through the existing topic writer, which
records actor/source provenance. This convenience applies only to managed local
MCP stores, after field validation, and never to dry runs. It preserves topic
registration and SHACL checks instead of bypassing them. Explicit remote stores
retain the existing requirement to register topics with `cy topic add`.
Unknown people and other entities still refuse; they are not auto-enrolled.

## Storage and configuration

| Setting | Default or behavior |
| --- | --- |
| Linux directory | `$XDG_DATA_HOME/camayoc`, otherwise `~/.local/share/camayoc` |
| macOS directory | `~/Library/Application Support/camayoc` |
| Windows directory | `%LOCALAPPDATA%\camayoc` |
| Override | `cy mcp --data-dir /absolute/path` or `CAMAYOC_DATA_DIR` |
| Database | `.quipu/store.db` inside that directory |
| Instance IRIs | `https://w3id.org/intigraph/local/`; set `CAMAYOC_INSTANCE_BASE` before first start to change it |
| Store identity | `memory.json` persists the base; later conflicting overrides refuse |
| Remote store | Explicit `QUIPU_SERVER` disables managed local setup; existing credentials and namespaces apply |

The neutral base identifies records inside each private store; it does not make
them public or promise globally unique identities across exported stores. For
exports intended to be combined, choose your own absolute instance base ending
in `/` or `#` before creating the store. Vocabulary types and predicates retain
the existing schema namespace. Existing stores are never silently migrated.

A local session starts a bearer-protected server on a temporary loopback port.
The server stops when the session ends, also when the client kills `cy`. Its
credential, server configuration and log stay inside the private directory. Do
not publish that directory. Back it up with the client stopped, retaining the
whole directory. If startup fails, check `.quipu/server.log`; missing binaries
and gate failures are errors, not successful initialization.

`.mcp-lock` is a file with an operating system lock. The lock is held as long as
the session or its server runs, and is free as soon as both have ended, also
after a crash. A leftover file without that lock does not block anything, so
never remove it to get in: a refusal means a process is still running.

Camayoc 0.1.20 and earlier made `.mcp-lock` as a directory, which does not show
who owns it. If one is left after an upgrade, stop the old `cy` and its
`quipu-server`, then remove the empty directory once.

Memory tools are the default MCP surface. Existing
`~/.config/camayoc/interfaces/<domain>.toml` files each opt that
interface back in automatically, preserving configured installations. Without
its configuration, the corresponding interface is neither listed nor callable.
Removing the client entry disconnects it; uninstalling `cy` does not erase your
store. Use Quipu's documented removal procedure for its binaries.

## Read decision history across instance bases

With `cy` configured for the intended Quipu store and instance base, use
`--history` with a natural key path. For example, to see the two newest
versions of a decision about a fictional release process, run

```sh
cy recall decision --history crew/release-path --limit 2
```

Camayoc looks up `mem/decision/crew/release-path` under the active instance
base first, then under the legacy base (`http://aegis.gastown.local/ontology/`)
if different. A standalone CLI without `CAMAYOC_INSTANCE_BASE` defaults to
`https://camayoc.local/mem/`, distinct from the managed local default above.
A full key IRI under the active base gets the same lookup. Any other full key
IRI is queried as supplied. Camayoc does not discover arbitrary previous bases
or change the vocabulary for types and predicates.

Camayoc keeps one row per full record IRI and sorts the combined history by
`recordedAt`, newest first. Two versions with different IRIs count separately
even if their text matches. The cap applies across both bases. By default,
more than 50 distinct results produce 50 rows, a warning on stderr and exit
status 1. A positive `--limit` acknowledges partial results. With three
distinct matches, the example prints two, still warns and exits 0. The warning
gives a lower bound on the number of matches.
