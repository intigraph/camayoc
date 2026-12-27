# Brief release interface v0

**Implementation status:** declared CLI/MCP command and offline recipe fixtures
implemented. Host recipe installation, release publication and live rehearsal
acceptance are separate work.

`interfaces/brief.toml` declares one executable command, `brief.rikuy-pin`, with
reach `act` and `runsVia = "external-cli"`. Invoke it as
`cy brief rikuy-pin rikuy-v1.2.3`, or MCP `brief_rikuy_pin` with `tag`.
The tag is the only parameter and must match `^rikuy-v\d+\.\d+\.\d+$`.
Unknown parameters, wrong types and invalid tags produce typed validation
refusals before any recipe executes. The MCP schema includes the same pattern.

The undo instruction is "revert the pin commit named in the receipt". The
capability graph describes that manual recovery as `brief.revert-pin`; it is
not an installed CLI/MCP command. The adapter never runs recovery automatically.

## Program binding and recipe contract

A host opts in by installing its private `brief.toml` beside its other interface
configurations. Use a `[programs]` table with
`rikuy-pin = "/absolute/path/to/pin-helper"`. The reviewed
[interface recipe](interfaces-v0.md#governed-recipes) passes the tag as one
argument. Install the matching command graph before use. Remove old
`[commands.rikuy-pin]` sections. The adapter refuses local argv overrides.
Keep credentials and artifact paths private. The helper must be idempotent
on tag even when a previous process acted but returned invalid evidence.
It must inspect its own pin state before writing and return existing evidence
with `noOp: true` for a tag already pinned outside this adapter's history.

Exactly one recipe step is permitted. It must exit zero and emit exactly one
JSON object on stdout with these string fields:

| Field | Required value |
| --- | --- |
| `pinSha` | Forty lowercase hexadecimal characters naming the pin commit |
| `artifactSha256` | Sixty-four lowercase hexadecimal characters |
| `stagingPath` | Absolute path without line breaks |
| `rehearsalRun` | Nonempty rehearsal identifier without whitespace |

An optional boolean `noOp` defaults to false. Unknown output fields are ignored.
Missing fields, invalid values, non-object JSON, invalid JSON, a nonzero exit,
or timeout produce a typed precondition refusal. Stderr is not evidence.
Successful output is reduced to the validated fields and the no-op marker.

## Receipts and idempotence

The shared external-cli adapter retains its validate-all-then-run, sanitized
environment, secret-file handling, bounded execution and secure receipt sink.
Home device policy and confirmation checks continue to apply to home commands.
The default sink is `brief.receipts.nt` beside the local configuration; the
existing absolute `receipts` override is supported. It remains private, mode
0600. Staging paths are private evidence, never sent to a central store.

Successful Receipts assert the four fields and `noOp` as string literals under
the declaration's namespace. Rejected Receipts contain a closed rejection
reason and no pin evidence. Calls retain only their argument digest.
An event-driven caller can add its reaction label, event ID and attempt UUID to
every Receipt; see [caller context](interfaces-v0.md#caller-context).
Before executing, the adapter looks for a prior asserted receipt for the same
command and argument digest. A missing or different recipe IRI, recipe
SHA-256 or program hash in that evidence refuses reuse and execution. A match returns its validated evidence and writes
a new asserted no-op receipt without executing the recipe. Preserve the receipt
history: deleting it removes this local duplicate check. The host recipe is the
authority for pin state after a manual revert or history loss.

As with home, the receipt file assumes one writer. Failed or interrupted calls
can follow a side effect, and a receipt append failure reports uncertainty.
The adapter never retries such a call automatically. The host recipe must
reconcile actual pin state before any later execution.

The competency questions in `competency/brief-release.md` run entirely against
fake executables. They prove routing, argument refusal, structured evidence,
no-op replay and malformed-output rejection without a network or live service.
