# Desire Path Feedback

[Desire Path](https://github.com/scbrown/desire-path) (`dp`) records failed
and refused agent tool calls in a per-host SQLite store, `~/.dp/desires.db`.
`scripts/dp-desires-to-quipu.py` groups those rows and lands them in Quipu.
Cross-host reads can then rank gaps, for example a missing command, a
rejected call or a request for wider access. Those gaps feed proposals for
new commands or wider scope templates.

The dp store stays the only feedback store. Quipu holds a projection of it:
each host publishes its complete grouped state as one snapshot, and the next
publication replaces it.

## What lands

One `aegis:DesireGroup` per host and per (category, tool, subject, rejection
reason), validated by `shapes/desire-path.shapes.ttl`:

| Property | Meaning |
|----------|---------|
| `desireCategory` | `env-need`, `turn-pattern`, `argument-desire`, `correction`, `missing-command`, `rejected-call`, `access-request` or `uncategorized` |
| `desireTool` | The tool the agent called |
| `desireSubject` | A structural key: missing command name, command shape, turn pattern, argument rule or requested scope |
| `rejectionReason` | Why a `rejected-call` was refused; required for that category and refused for the others |
| `desireHost` | The host whose dp store was read |
| `occurrenceCount`, `sessionCount` | How many desires and how many distinct sessions |
| `firstSeen`, `lastSeen` | The group's earliest and latest desire |

The shape is closed. A group cannot carry tool input, an error body or a
session ID, because those hold arbitrary command output and can hold secrets.
The connector never emits them. Only a reason code from
`metadata.rejection_reason` is emitted (1–512 ASCII letters, digits, hyphens
or underscores). Missing or malformed codes become `unspecified`. Raw errors
never supply rejection reasons.

Use `--since` for Turtle previews only. It includes rows at or after the
given RFC 3339 instant. Both `--post` and `--knot-json` require a full host
snapshot, so the connector refuses either option with `--since`.

## Categories

The connector takes dp's own `category` column. A producer that has not set
one can mark a row with a metadata key instead:

| Metadata key | Category | Subject |
|--------------|----------|---------|
| `missing_command` | `missing-command` | The command the agent expected, such as `st work item comments` |
| `rejection_reason` | `rejected-call` | `command_shape`, or the command name |
| `requested_scope` | `access-request` | The scope requested |

Rows with no category are skipped unless `--include-uncategorized` is given.
They are then grouped by tool alone. A dp category the connector does not
model yet is skipped, so a newer dp cannot land values the shape would refuse.

## Publish a host's snapshot

The connector opens the dp store read-only.

```bash
# Review the Turtle first
scripts/dp-desires-to-quipu.py --db ~/.dp/desires.db > desires.ttl

# Post it as this host's replacement snapshot
scripts/dp-desires-to-quipu.py --post http://localhost:3030 --token-file ~/.quipu/token
```

`--post` sends `POST /knot` with `replace_snapshot: true` and the stable key
`desire-path:<host>`. Groups that have disappeared from this host's store are
retracted in the same transaction, and other hosts' snapshots are untouched.
`--knot-json` prints the same request body instead of sending it. The body
carries the shape inline; pass `--no-inline-shapes` once the server loads it.

## Load and verify before switching producers

Both `scripts/bootstrap.sh` and `cy init` load the named shape set
`camayoc-desire-path` and register `queries/desire_proposals.json`.
For an existing store, have the deployment owner load those two resources
through the same shapes and queries endpoints. Check the loaded shape set
and run `desire_proposals` before and after the change on each served graph.
Compare the rows and validate both host fixtures and a reasonless rejection
against the loaded shape. Keep inline validation and the old resources in
place until the fixtures pass, the rejection fails and the rows agree.
Keep the same host key and run only one publisher per host.

## Rank proposals

`desire_proposals` sums each group over hosts and ranks by sessions and occurrences.

| Parameter | Default | Meaning |
|-----------|---------|---------|
| `category` | empty (all) | Rank one category, such as `missing-command` |
| `min_sessions` | `1` | Smallest summed session count to report |

A `missing-command` that recurs across sessions and hosts is a proposal for a
new command. A recurring `rejected-call` or `access-request` with the same
reason is a proposal for a wider scope template, or evidence that the refusal
is working as intended.
