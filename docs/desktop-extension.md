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
Closing the MCP session stops its server, also when Claude Desktop kills `cy`.
Removing the extension preserves memory.

## The server log

The bundled server writes to `server.log` in the state folder. At startup, a log
above 5 MiB is renamed to `server.previous.log`, which replaces the one before, so
at most two log files exist. On macOS and Linux only your account can read them. On
Windows they have the permissions of your `%APPDATA%` folder. The size is checked
only at startup: one long session can take the file past 5 MiB. On Linux, with Quipu
0.14.1, a startup wrote about 86 kB and each recorded decision about 10 kB. With
0.19.27 it was about 172 kB and 30 kB.

If the log cannot be renamed, for example because a leftover server on Windows
still has it open, memory starts anyway and the log keeps growing until a later
start can rename it. If `server.log` cannot be written, or either name is a link or
a folder, memory does not start and the error says so.

In tests with both versions, the log held no text of a decision or preference and
no credential. It does hold names you mention, such as a person or a subject, the
name of your computer and the path of the state folder. Read it before you share it.

## If memory is unavailable after an upgrade

Read the Camayoc extension log in Claude Desktop before retrying. Exit code 3
and `camayoc: local memory unavailable` cover several startup errors. Check
the detail that follows.

- **Already in use.** The guard for a running session holds an operating
  system lock on `desktop.lock`. Only one session can own the store. Close
  the first session so its guard can stop the server and release the lock.
- **Leftover file.** An unlocked `desktop.lock` does not block startup.
  Leave it in place. The file alone cannot tell you whether a server is running.
- **Startup or initialization failed.** If the bundled store exited, check
  `server.log` in the state folder below. It always holds the lines of the
  latest start. Initialization can also fail after
  the server starts, for example during query registration. Neither error
  proves an old server is running.

### Preserve your memory and retry

1. Fully quit Claude Desktop. On macOS use **Quit** (Command-Q). On Windows
   choose **Quit** from the tray icon near the clock. Wait for the session
   and its server to exit.
2. Locate the existing state folder for the account that ran the extension.
   In Finder use **Go to Folder** with `~/Library/Application Support/Camayoc`.
   In Windows File Explorer enter `%APPDATA%\Camayoc`. If the folder or
   `store.db` is missing, stop and get help before starting a new store.
3. Check for a server left behind by an older version. It may run without
   holding the guard lock. Inspect the command line with `ps -ww -o pid,user,command -ax`
   on macOS or the **Command line** column in Task Manager's **Details** tab
   on Windows. Match your account, the extension's bundled `quipu-server`
   (Windows `quipu-server.exe`), and the full `--db` path to this folder's
   `store.db`. A name or loopback address alone is insufficient. If a confirmed
   orphan remains, stop only that instance gracefully and verify it exited.
   If ownership is unclear or you cannot confirm a clean shutdown, stop and
   get help. Do not force quit or copy a live store.
4. With the store closed, copy the **entire Camayoc folder**, including hidden
   files, to a new private backup location outside the original. Verify the
   copy includes `store.db`. Keep any earlier backup separate. Leave the
   original in place and never share the backup or `.bobbin/config.toml`,
   which contains a credential.
5. Start one session with the updated extension against the original folder.
   Recall a known decision or preference before recording anything. If startup
   fails again or memory is missing, quit and seek help with the extension
   version, operating system and redacted error message. Keep both copies
   intact. Do not overwrite the store or assume an older release can read it.

On Linux x86_64, desktop setup succeeded when upgrading Quipu from 0.14.1
to 0.19.13 or 0.19.27 and from 0.19.13 to 0.19.27. In the last case, the
connector automatically restarted the local server once during setup. For
each upgrade, the older version reopened a copy and recalled both decisions
(including one written after the upgrade) and the preference exactly once,
with unchanged identifiers and text. These tests do not establish rollback
support on macOS or Windows.

What the tests cover:

- Linux: a real server, with `cy` ended by SIGKILL, a leftover lock file, and a
  second session.
- macOS and Windows: the guard with a stand-in server, with its owner killed,
  and a second owner refused.
- Not tested: ending the frozen `cy` from a packed macOS or Windows bundle by
  force, and how Claude Desktop itself ends `cy` on either system. On Windows
  the server does not hold the lock itself, so if the guard process is killed
  too, a server it leaves behind does not keep the store closed.

## Release proof and manual acceptance

`desktop-bundle.yml` freezes and builds on native arm64 and Intel macOS runners.
It verifies pinned Quipu archive checksums, runs MCPB 2.1.2 validation and packing,
then unpacks the resulting bundle into a clean HOME. The smoke proof executes
the manifest command from an unrelated directory with a minimal PATH. It checks
first-use store creation, a new-topic decision and recall, memory-only discovery,
refusal of an external interface command, and recall after a complete restart.
Release publication depends on both native proofs and attaches both bundles and
their checksums alongside the existing source and wheel artifacts.

On macOS arm64, macOS Intel and Windows x64 the workflow also proves an upgrade.
It downloads the released v0.1.21 bundle, checks it against a pinned SHA256, and
runs `smoke_desktop_bundle.py <new bundle> --previous <old bundle>`. The old
bundle records a decision and a preference and stops. The proof then deletes the
bundle folder, unpacks the new bundle in its place, recalls both records, adds a
decision, and recalls all three after a restart. This shows that the packed
programs keep memory when the extension folder is replaced. It does not show how
Claude Desktop itself installs an update, or an upgrade on a real user's machine
with an existing store. It covers v0.1.21 as the only old version, and a change
of the bundled store version only when the two bundles contain different ones.
The manual acceptance steps below stay open.

On Windows x64 the two bundles do contain different stores: Quipu 0.19.13 in
v0.1.21 and 0.19.27 in the new one. Quipu 0.19.27 cannot continue the derivation
folder (`.owl-job-…`) of 0.19.13, so the connector stops the server, renames the
folder to `.previous-owl-job-…` and starts the server again. The Windows job
passes `--expect-retained-store-folder`, which also requires that this is the same
folder, renamed, and that a restart leaves it unchanged. Nothing removes such a
folder later. In tests it took 884,736 bytes (about 0.9 MB), whether the store held
1, 40 or 150 decisions.

### Developer ID signing and notarization

With Developer ID credentials configured, the macOS job signs every Mach-O file
in the frozen `cy`, its embedded Python framework and `quipu-server` with the
hardened runtime and a secure timestamp, before packing. After the smoke proof
it submits the packed bundle to Apple's notary service and requires `Accepted`.
It then unpacks the bundle with `ditto` and requires each binary to pass
`codesign --verify --strict` with a Developer ID authority, a timestamp and the
hardened runtime. Both `server/cy` and `server/quipu-server` must also pass
`codesign --verify --strict --check-notarization -R=notarized`. CI logs
`spctl --assess --type execute` for diagnosis because that assessment can
reject standalone tools as non-apps. A bare binary cannot hold a stapled
ticket, so Gatekeeper checks notarization online at first launch.

Signed builds validate the manifest with MCPB and pack the ZIP with `ditto`
to preserve framework symlinks. On the first credentialed run, compare
`Python.framework/Versions/Current` and its target in the frozen tree, the
unpacked archive and the Claude Desktop installation. Record any flattened
links and the result of `codesign --verify --strict` on the installed
framework. The CI extraction cannot prove how Claude Desktop handles links.

Configure the GitHub `macos-release` environment with required reviewers and
restrict deployments to version tags (`v*`) and the `main` branch for manual
releases. Dispatch from `main` with the existing tag as input. Keep the
`desktop-proof` environment secret-free. Pull requests always build ad-hoc
and skip credential selection, signing and notarization.

Store these six secrets only in `macos-release`. Remove any repository or
organization copies available to this repository. The secrets are `MACOS_DEVELOPER_ID_P12` (base64
Developer ID Application certificate and key), `MACOS_DEVELOPER_ID_P12_PASSWORD`,
`MACOS_DEVELOPER_ID_IDENTITY` (the certificate's common name),
`APPLE_NOTARY_KEY` (base64 App Store Connect API `.p8` key), `APPLE_NOTARY_KEY_ID`
and `APPLE_NOTARY_ISSUER`. If only some are set, the job refuses. If none are set,
the bundle stays ad-hoc signed. The job warns, and the release notes tell
the user to expect a Gatekeeper prompt and allow it once in System Settings >
Privacy & Security > Open Anyway. After the credentials are in place, set the
repository variable `REQUIRE_MACOS_NOTARIZATION=true`. Releases then refuse to
build an ad-hoc macOS bundle. Pull requests never require signing.

The release's `SHA256SUMS` lists every `.mcpb` bundle alongside the source
archive and wheel. The per-platform `desktop-*.sha256` receipts remain.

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

## Windows packaging support

The runtime and packager support Windows x64. Windows state lives in
`%APPDATA%\Camayoc`; an absent or relative `APPDATA` is refused. The manifest
launches `server/cy.exe desktop-mcp`, alongside `server/quipu-server.exe`.
Native Windows byte-range locking holds the database for the whole MCP session
and refuses a second session, just as the existing macOS lock does.

The desktop workflow builds Windows x64 on `windows-latest`, using the released
`quipu-ai-v0.19.27` Windows archive. It checks the archive against both a pinned
SHA256 and the publisher checksum before extracting it. The executable checksum
and store version are included in the bundle receipt. macOS retains its existing
store pin. Every platform must pass its native manifest smoke before the release
workflow publishes bundles and their checksum receipts. Cut the release tag only
after the Windows workflow has passed on the merged source.

For a native Windows packaging check, freeze `cy` with PyInstaller and place the
verified released `quipu-server.exe` and its license in `native`, then run:

```powershell
python scripts/build_desktop_bundle.py --cy-dir dist/cy `
  --quipu-server native/quipu-server.exe --platform win32 --arch x64 `
  --quipu-version $StoreVersion --quipu-sha256 $StoreExecutableSha256 --output bundles
python scripts/smoke_desktop_bundle.py (Get-ChildItem bundles/*.mcpb).FullName
```

Set `$StoreVersion` to the released store version and `$StoreExecutableSha256`
to the SHA256 of the extracted executable, after verifying the release archive
against its publisher checksum. Both inputs are required on Windows; a mismatch
is refused before staging. The bundle includes them in `quipu-source.json`.
The workflow selects the Windows store version and archive checksum explicitly.

This produces `camayoc-<version>-windows-x64.mcpb`. The smoke harness uses an
isolated Windows profile and APPDATA, starts the manifest command, provisions
memory, records and recalls a decision, stops, and verifies recall after restart.
On every platform the profile folder and the unpacked bundle folder have names
with spaces and non-ASCII characters.
The platform unit workflow exercises native lock contention on Windows, macOS
and Linux. The desktop workflow runs the actual Windows bundle smoke against the released
server before uploading the artifact.

### Windows manual acceptance

The user-facing install steps are in the [Windows install guide](windows-desktop.md).
The Windows bundle is not Authenticode-signed. CI cannot establish Claude Desktop
installation, SmartScreen or antivirus behavior on a downloaded bundle, so
Windows desktop acceptance stays open until a person runs it on a clean
Windows 10 or 11 machine with only Claude Desktop installed (no Python, Rust
or WSL) and records:

- the release version, Windows edition and build, and Claude Desktop version;
- local store: install by double-click, the `%APPDATA%\Camayoc` store created
  on first use, the example decision recorded, Claude Desktop fully quit and
  reopened, and the recall result;
- the exact SmartScreen and antivirus screens, if any, and what was clicked;
- recall under a user profile whose path has a space and a non-ASCII character;
- recall after installing a newer release over the old extension;
- read-only connector: the connector URL added under Settings → Connectors →
  Add custom connector, `list_questions` and one `ask` returning rows, and the
  Claude plan used.

The bundle smoke above, run by hand on real Windows hardware with an isolated
`APPDATA`, is useful evidence for the store but does not close this gate.

The platform unit workflow also exercises CLI imports, a stubbed store startup,
provisioning dispatch, MCP discovery and clean shutdown without downloading a
server. Native queue tests cover append, read and acknowledgement. On Windows,
queue files are flushed with `fsync`; directory `fsync` is unavailable through
the Windows CRT, so directory-entry crash durability follows the OS guarantees.
