# Claude Desktop extension

The release workflow builds `camayoc-<version>-macos-arm64.mcpb` for Apple
Silicon and `camayoc-<version>-macos-x64.mcpb` for Intel Macs. Each contains a
frozen `cy`, its memory resources, and Quipu server v0.14.1. Python, uv,
Homebrew and a separate Quipu installation are unnecessary.

Download the matching extension from the release and double-click it to install
in Claude Desktop. Enable Camayoc Memory when prompted. Ask Claude to record:

> Record a decision by owner, about owner, on the new topic desktop-trial:
> I chose to keep my decisions in local memory.

Then ask Claude to recall decisions on `desktop-trial`. `owner` is the initial
person and `claude-desktop` is the initial agent. New plain-name topics are
registered automatically by this extension; entity names still need to exist
in the store. The extension exposes only the generated memory tools, with no
job or external command interfaces. Other `cy` modes retain their existing tools.

The manifest launches `server/cy desktop-mcp`. It starts its bundled server on
loopback with a private credential, provisions the ontology, shapes, queries and
identities through the normal initialization gate, then serves MCP on stdio.
Inherited Quipu endpoints and credentials are ignored. State stays in
`~/Library/Application Support/Camayoc`, independently of extension upgrades.
Closing the MCP session stops its server. A second simultaneous session refuses
the database lock; reconnect after closing the first session. Removing the
extension preserves memory. Back up the state directory with Claude closed.

## Release proof and manual acceptance

`desktop-bundle.yml` freezes and builds on native arm64 and Intel macOS runners.
It verifies pinned Quipu archive checksums, runs MCPB 2.1.2 validation and packing,
then unpacks the resulting bundle into a clean HOME. The smoke proof executes
the manifest command from an unrelated directory with a minimal PATH. It checks
first-use store creation, a new-topic decision and recall, memory-only discovery,
refusal of an external interface command, and recall after a complete restart.
Release publication depends on both native proofs and attaches both bundles and
their checksums alongside the existing source and wheel artifacts.

The binaries are not Developer ID signed or notarized by this workflow.
CI cannot establish Claude Desktop installation or Gatekeeper behavior on a
downloaded, quarantined bundle. Before declaring desktop acceptance complete,
Stiwi must double-click the downloaded artifact on his Mac, record and recall
the example above, and record the release version, architecture, macOS and
Claude Desktop versions, exact Gatekeeper result, and read-back result on the
release's acceptance record. A successful command-line smoke proof does not
close this human gate.

To reproduce a native build after freezing `cy` into `dist/cy` and obtaining the
checksum-verified native `quipu-server`:

```sh
python scripts/build_desktop_bundle.py --cy-dir dist/cy \
  --quipu-server native/quipu-server --arch arm64 --output bundles
python scripts/smoke_desktop_bundle.py bundles/*.mcpb
```
