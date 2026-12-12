# Home entertainment interface v0

**Implementation status:** eight generated CLI/MCP commands and the external-cli
adapter implemented with offline fixtures. No device was contacted, no release
was made, and host installation and device acceptance remain outstanding.
Fin and print remain required for the parent interface item.

`interfaces/home.toml` is the public declaration. It generates CLI commands,
MCP tools, annotations and capability nodes through the existing generator.
`home play`, `tv-input`, `status`, `pause`, `resume`, `stop`, `speak` and
`christmas-sync` use host-local argv recipes. No shell is involved. Placeholders must occupy a whole
argv element; braces in argument values are refused. All steps are validated
before any executes, and their combined execution has a 180-second maximum.

## Device policy

The adapter checks `deny_devices` before `allow_devices`. A denied device gets
an `authorisation` refusal even if also allowed; an unknown device gets a
`precondition` refusal. Each action requires `--confirm` (MCP `confirm: true`).
The missing-confirm refusal says:

```text
needs an explicit request from a person; see the device rules
```

A command that declares no device parameter has no device to check, so the
allow and deny lists do not apply to it; `--confirm` is still required when its
reach is beyond `read`. `home christmas-sync` is the one such command: it runs a
host script that fetches a curated list of Christmas titles and updates the
Christmas collections in the media library. It is marked irreversible because
it can start downloads and no command undoes them.

This is a v0 duty marker: an agent can still set it. Warrant binding is deferred
to the planned February work and is what will make that duty enforceable.
The receipt's `urn:camayoc:warrant:unbound-v0` is an explicit placeholder,
never evidence of an authorising warrant. A host must configure its never-device
in the deny list, and only list devices safe for these operations in the allow
list. Safe volume and restoring a TV input remain the caller's duties.

The source runbook measured movie playback, TV input change, Cast status and
speech; pause, resume and stop against the Plex receiver were **not tested**.
Those three commands carry `tested = false`, visible in CLI help and MCP
descriptions as `(not yet tested on this device)`. These source measurements
do not establish acceptance on any newly configured host or device.

## Host-local configuration

Create `~/.config/camayoc/interfaces/home.toml`. The following is an illustrative
installation using synthetic paths and device aliases. Replace paths with real
absolute paths on the controlling host. The playback script is the existing
host-installed `plex-cast.py`; Camayoc does not vendor its third-party libraries.
The optional `camayoc_cli.home_device` helper uses only the standard library.

```toml
allow_devices = ["living-room TV"]
deny_devices = ["forbidden TV"]
timeout = 180
plex_url = "http://media.example.invalid:32400"
receipts = "/path/to/private/home.receipts.nt"

[secret_files]
PLEX_TOKEN = "/path/to/private/plex.token"
TV_TOKEN = "/path/to/private/tv.token"

[commands.play]
argv = ["/path/to/python", "/path/to/plex-cast.py", "{what}", "--device", "{device}"]

[commands.tv-input]
argv = ["/path/to/python", "-m", "camayoc_cli.home_device", "tv-input", "tv.example.invalid:7345", "{input}"]

[commands.status]
steps = [
  ["/path/to/catt", "-d", "{device}", "status"],
  ["/path/to/python", "-m", "camayoc_cli.home_device", "sessions"],
]

[commands.pause]
argv = ["/path/to/catt", "-d", "{device}", "pause"]

[commands.resume]
argv = ["/path/to/catt", "-d", "{device}", "play"]

[commands.stop]
argv = ["/path/to/catt", "-d", "{device}", "stop"]

[commands.speak]
argv = ["/path/to/python", "-m", "camayoc_cli.home_device", "speak", "{text}", "{device}", "controller.example.invalid", "/path/to/catt", "/usr/bin/say", "/usr/bin/afconvert"]

[commands.christmas-sync]
argv = ["/path/to/python", "/path/to/christmas-sync.py"]
```

The `christmas-sync` script is host-owned and not vendored. It reads its
credentials from environment variables, so list each one under `[secret_files]`.
Its whole run must fit the 180-second maximum.

Recipes select the real device, so the host configuration is trusted policy:
a recipe must address the same device alias that the adapter checks. For
multiple TVs use a host helper that maps allowed aliases to addresses.
The illustrative TV recipe addresses one TV only. The helper reads the current
SmartCast item before its PUT, uses that read's HASHVAL, and prints
`previous_input` before writing; undo is another confirmed tv-input call with
that previous value. A successful PUT is not proof of physical input read-back.
SmartCast's self-signed TLS certificate is accepted by this helper as in the
source runbook; use only a trusted LAN. Speech uses macOS say, afconvert, a
temporary HTTP server and catt cast. The clip is served for 45 seconds after
casting, then the server and temporary files are removed. The configured LAN
host must be reachable from the receiver; long speech may outlive this window.
Status returns Cast status and the Plex session response for caller inspection.

Only the declaration's top-level `plex_url` key admits HTTP(S) in configuration.
All other config URLs are refused, including nested values. Executable paths
must be absolute. Secret files must be regular files, mode 0600, without a
symlink at the final component. Secrets enter only environment variables;
inherited process environment is excluded except HOME and a minimal PATH.
The adapter redacts configured token values from returned process output.
Devices, LAN addresses, private paths and token values belong only in local
configuration. None are loaded from or sent to a central graph server.

## Receipts and verification

Each call appends one CommandCall and Receipt as plain N-Triples, including
rejected calls. The default sink is `home.receipts.nt` beside host configuration;
a configured absolute `receipts` path overrides it. The file must be mode 0600.
It contains the command, outcome, typed refusal reason, assertedAt/receivedAt
clocks, and a SHA-256 argument digest through callPayload. Raw arguments,
process output and credentials are excluded. Argument digests are deterministic,
so the receipt file remains private. Profile validation runs in tests against
the vendored Quechua capability profile; runtime needs no RDF library.

The adapter checks receipt-sink access before acting. A later write failure is
reported as uncertain, never silently successful. A timeout or failed multi-step
recipe can follow a physical side effect; a rejected receipt is not rollback.
The adapter does not retry actions automatically. Single-writer operation is
assumed, as for the local graph adapter.

`tests/test_home_interface.py` executes answer and refusal cases from every
command against a Python fixture that reports argv and environment variable
names. It validates receipts against the vendored profile, checks CLI/MCP
parity, credential redaction, device policy and the SmartCast read-before-write
sequence. Discovery questions are declared routing inputs; live Jev scoring
requires its separately configured API and is not established by offline tests.
CI runs this suite alongside the generated surface drift gate. Nothing in
these tests requires a live device or network.
