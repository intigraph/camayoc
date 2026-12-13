# Grant observation

Implementation status: implemented in source; unsigned, observe mode only.
Deployment and the Shantytown resolver are separate acceptance steps.

Camayoc consumes the `st-grant/v0` JSON file named by `CAMAYOC_GRANT` for
interface calls through both CLI and MCP, including local graph and external CLI
adapters. With the variable unset, calls retain their original behavior.

The consumer checks the schema, canonical SHA-256 digest and timezone-aware
expiry. Canonical JSON uses sorted keys and no whitespace, with `digest` omitted.
This digest detects changes; it is not a signature or an authorization credential.
The record must declare `signed: false` and `mode: observe`. Existing adapter
policy and receipts still apply.

A granted command receives omitted bound arguments from the record. Bound
arguments leave the MCP input schema; CLI bound positional arguments become
optional. An explicitly supplied mismatch runs with the caller's value. Numeric
`min` and `max` limits compare decimal values, including string representations.
Missing, nonnumeric and nonfinite limited values produce a would-refuse verdict.

Each interface call appends one JSON object to `<grant path>.observe.jsonl`, a
private file with mode 0600. Events include `command`, `verdict`, `reason`,
`grant_digest`, `arguments_digest`, UTC `wall_time` and `monotonic_ns`. Arguments
are hashed after filling omitted bindings; their raw values never enter this log.
These observations remain outside the closed Quechua receipt shapes.

The reason is exactly one of `not-granted`, `removed:<reason>`,
`bound-mismatch:<param>`, `limit:<param>`, `grant-invalid`, or `expired`.
An allowed call has a null reason. Invalid or expired records do not fill any
arguments. Invalid records and log write failures never prevent adapter dispatch;
log failures emit a fixed diagnostic without private data. A grant verdict counts
an attempted call, independently of the adapter's eventual outcome.

```bash
cy grant check brief.rikuy-pin --arg tag=rikuy-v1.2.3
```

This dry check prints an observation without running a command or appending a log.
An unset grant prints `not-run` with reason `grant-unset`. Templates, administrator
assignments, briefing generation and aggregated statistics belong to Shantytown.
