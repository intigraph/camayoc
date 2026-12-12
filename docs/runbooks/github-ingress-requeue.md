# Requeue quarantined GitHub deliveries

Use this only after the underlying refusal is resolved. Keep unrelated
quarantines isolated by choosing a specific, literal reason substring.
The match is case-sensitive; `%` and `_` have no wildcard meaning.

Preview the oldest 500 matching deliveries (no writes):

```bash
python scripts/github_ingress.py requeue --spool /path/to/spool.sqlite \
  --reason-like 'post-state SHACL context exceeds' --limit 500 --dry-run
```

Review the JSON, then release one batch:

```bash
python scripts/github_ingress.py requeue --spool /path/to/spool.sqlite \
  --reason-like 'post-state SHACL context exceeds' --limit 500 --apply
```

The command defaults to preview. Spell out `--apply` to write.
Abbreviated options are rejected. `matched` counts all matching
quarantines; `selected` counts the bounded batch; `moved` counts writes;
`remaining_matched` counts matches left after this command. `oldest` and `newest`
are receipt timestamps (Unix seconds) for the selected batch, or null if empty.
Rows are ordered by receipt time, then delivery ID to break ties.

Watch drain progress and refusal counts before repeating batches of about 500.
Stop if the original refusal returns. The command can run while the receiver
and drain are active: apply uses the spool lock and one SQLite write transaction.
Attempts and retry times reset so released rows are immediately due. The original
reason remains until the drain records its next outcome; there is no history table.
For a group-shared spool, add `--spool-group-shared` when applying.

Rollback of the source change is a revert. Reverting does not undo rows already
released or facts already drained; preview and observe each batch before continuing.
