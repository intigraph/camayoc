# Requeue quarantined GitHub deliveries

Use this only after the underlying refusal is resolved. Keep unrelated
quarantines isolated by choosing a specific, literal reason substring.
The match is case-sensitive; `%` and `_` have no wildcard meaning.

## Exact delivery selection

Use `--ids` instead of `--limit` to select 1 to 500 distinct, hyphenated
UUIDs. Preserve the stored spelling. Supply the same frozen list and literal
reason to preview and apply. Each invocation checks its own arguments.
A preview does not reserve rows or detect edits to the list between commands.
Keep arguments private because shell history and process listings can expose them.

For example, with a disposable offline fixture containing these two synthetic
quarantines, run the preview first in Bash.

```bash
batch=(python3 scripts/github_ingress.py requeue --spool ./fixture.sqlite
  --reason-like 'synthetic refusal' --ids
  00000000-0000-4000-8000-000000000001
  00000000-0000-4000-8000-000000000002)
"${batch[@]}"
```

Verify that `matched`, `selected` and `remaining_matched` are 2 and `moved`
is 0. Then run `"${batch[@]}" --apply` on the fixture. Expect 2 matched,
2 selected, 2 moved and 0 remaining. These counts cover only the supplied IDs.
If any delivery is missing, no longer quarantined or fails the reason filter,
the whole command fails. Repeating the command immediately should fail.
Stop on a refusal and check the frozen list before retrying.

Run the offline regression suite with generated fixtures to verify rollback,
concurrent changes and preservation of unrelated rows.

```bash
python3 -m unittest discover -s tests -p test_github_ingress_requeue.py
```

## Oldest-first selection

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

## After release

Watch drain progress and refusal counts before repeating batches of about 500.
Stop if the original refusal returns. The command can run while the receiver
and drain are active: apply uses the spool lock and one SQLite write transaction.
Attempts and retry times reset so released rows are immediately due. The original
reason remains until the drain records its next outcome; there is no history table.
For a group-shared spool, add `--spool-group-shared` when applying.

Rollback of the source change is a revert. Reverting does not undo rows already
released or facts already drained; preview and observe each batch before continuing.
