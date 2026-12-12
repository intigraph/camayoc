# Native source epoch migration

Implementation status: opt-in offline maintenance. Deployment, production
rehearsal and source adoption remain separate acceptance steps.

`scripts/seed_source_epoch_migration.py` preserves native ingress custody when
an existing source store first adopts ownership and changes its log epoch.
Ordinary stream binding continues to refuse replacement. This maintenance
command permits only the same store lineage with a new epoch, an exact ready
initial ownership marker and otherwise identical source state and schema.

The shared `source_epoch_proof.py` and `source_epoch_pages.py` verifiers are
byte-identical to Chaski's source modules. The maintenance modules use only
the standard library and support Python 3.10.

Source evidence uses the v2 bounded page contract. Every application page must
remain byte-identical at its original position, including indexes, nonce/grant
storage and built-in FTS/RTree shadow tables. The verifier checks allocated-page
coverage and the bounded metadata/freelist transition separately from the exact
native identity and ownership checks. It does not serialize every source row.
Auto-vacuum, compaction and unknown virtual-table storage refuse. Limits are
64 GiB per source image, 4096 schema objects / 16 MiB schema, 65536 metadata
pages and 65536 free pages per image, and 30 minutes per source comparison.
Unapplied v1 plans must be regenerated; page counts are never logical row counts.
Consumer custody retains complete typed logical hashing with its existing bounds.

Finalize private WAL-profile exports using SQLite checkpoint and
journal_mode=DELETE, close them and verify no companion journals remain.
The verifier never changes a source image or normalizes a live database.

## Custody and locking

The command requires the existing private database and its existing
`.with_suffix('.lock')` lock file. It takes the producer's normal exclusive
flock before opening the database. Missing, aliased or replaced lock files
refuse the operation. The database remains at its original inode.

Only `stream_source` and an immutable `stream_epoch_migration` receipt change
inside one immediate transaction. The authority cursor, graph, prefix and
server remain unchanged. Pending bodies, verified effects, send history,
retired records and other tables retain their exact logical contents.
A repeated matching receipt succeeds without rewinding subsequent progress.

## Maintenance phases

1. Stop the producer through its managed service path. Preserve independent
   operational holds. Take protected standalone SQLite backups of the source
   before and after initial adoption; do not vacuum them.
2. Run `plan` with `--db`, `--before`, `--after`, `--plan`, `--operation` and
   the observed `--expected-cursor`. The plan binds source proofs, complete
   custody preimage and exact original file identity.
3. Run `apply` with the same database, source backups and plan, plus the
   observed `--expected-plan-sha256`. It re-proves inputs under the normal lock
   and commits only the binding and receipt.
4. Update the explicit source identity through the managed configuration path,
   then resume only a previously active producer and verify normal progress.

When large source backups live on another host, plan and apply against a small
custody staging copy. Supply the observed original `--origin-db` absolute path
and `--origin-inode` device:inode pair during planning. Transfer the completed
standalone staging database and plan through the authenticated managed path.
Run `promote` on the original database with `--staged`, `--plan`,
`--expected-plan-sha256` and `--expected-staged-sha256`.

Expected digests must come from the completed qualified staging operation.
File ownership, a matching digest or arbitrary JSON alone does not establish
producer authority. Promotion verifies the completed receipt and retained
state, then checks the exact original placement and complete preimage under
the normal producer lock. It updates the original database transactionally;
it does not replace it with the staging file. Changed custody or cursor refuses
promotion. Large source images are not required on the producer host.

The command never changes source ownership itself, resets cursors, starts a
service, releases a hold, modifies the serving identity file or sends effects.
