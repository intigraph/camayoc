# Native metadata change stream

The finite native sync tick still supports the explicit legacy polling path.
For a persistent deployment, `sync_work_items.py --native-authority-stdin
--native-stream --stream-identity identity.json` holds one scoped
`/changes/stream` subscription. Supply the existing `--state`, `--actor` and
`--source` arguments and the same protected authority projection on stdin.
`--state` must name an existing native `.sqlite3` journal: a missing file or
another suffix is refused before stdin is read, and no journal is created.
It also refuses `--initial-tx`, unknown store identity, wrong capture, a
foreign graph (a journal bound to another graph, prefix or receiving server,
or a transaction row outside the selected board graph), and a malformed or
oversized transaction. There is no tail reset, automatic enrollment or
polling fallback: an unverified or disconnected stream reports UNKNOWN and
never reverts to the finite tick. The single idle verification GET described
below ingests no records.

The protected identity file contains exactly `store_id` and `log_epoch`, each
an independently verified nonempty string. Before switching, the separately
reviewed `--bind-stream-source --expected-stream-cursor N` transition binds those
values to the existing journal under its producer lock. It requires the exact
current cursor and never changes pending effects or the cursor. An existing
binding cannot be replaced. Normal stream startup refuses missing or changed
bindings before opening a connection; a modified identity file cannot silently
adopt prior custody into another epoch. This source does not execute that
transition in production. Transport connection alone never
proves current data: the source remains UNKNOWN until a complete transaction
confirms that identity. A changed epoch stops admission; it is not adopted.

One exception covers a planned restart on a quiet board, where no
transaction may arrive for a long time. At startup the driver samples the
receiving server's `process_start_time_seconds` once and records it in every
receipt as `stream_server_start`. A new process keeps the prior verified
state only when the prior receipt reported `stream_source_verified=1`, is at
most 15 minutes old, and recorded the same server process start that is
running now. A restarted server, an unproved sample or an older receipt keeps
nothing. The kept state holds only while the new connection is up with no
error. The first transaction confirms or refutes it, and the first error
ends it for the life of the process. Reconnecting does not restore it.
Receipts report it as `stream_source_carried=1`, so it is never presented as
a fresh confirmation. A real disconnect still reports UNKNOWN /
`StreamUnverified`.

When verification cannot be carried (including an upgrade from a receipt
without a server start), the first idle wait on the initial connection
allows one bounded `/changes` GET for the same graph and durable cursor.
Only an empty `old_and_new_values` page naming the bound store and log
epoch, answering exactly that cursor without advancing it, can verify
the source. Receipts mark this as `stream_source_probed=1`. No records
are ingested from the probe. Failure or a nonempty page leaves verification
to the stream. The first transport error invalidates the proof even if
the GET is still in flight. Reconnection never repeats the probe.

The standard-library decoder is copied byte-for-byte from Chaski, with its
immutable origin and hash in `protocol/change-frames-origin.json`. No separate
multipart parser or RDF projection is implemented here. The stream supplies
`old_and_new_values`; custody explicitly accepts that richer capture alongside
its prior `new_values` pages, preserving old edge references. `new_row` remains
refused. Complete transactions must fit the existing 512 KiB/4,096-record
custody bounds; staging can lower its budget but cannot raise it. An oversized
transaction stays UNKNOWN, with the prior cursor retained.

The network reader queues at most one complete transaction. Only the SQLite
owner thread commits candidates and the cursor together, then acknowledges
transport delivery. When a complete transaction would push pending custody
past its 256-item cap, the owner holds that transaction unacknowledged: the
reader stops reading the stream, the cursor stays put, and effect ticks keep
draining the existing pending set. The same transaction is offered again each
turn and admitted, in order and once, as soon as it fits. A restart while
paused resumes from the retained cursor, so the source redelivers it. Only a
transaction larger than all of custody, with nothing left to drain, is still
refused. Receipts report `stream_admission_paused`. Projection effects remain separate: pending bodies are
prepared before a write and verified before acknowledgement. A lost response
is read back, never blindly resent. The existing maximum four serial effects,
request ceiling and minute cadence remain unchanged; idle ticks have no feed
request. No new graph query is issued per heartbeat.

Deploy through the existing service-management lane. First stop the finite
producer at a natural boundary; preserve its journal, receipt and lock; verify
the source identity; then select this persistent mode. It holds the same lock
for its lifetime, so an overlapping finite tick cannot poll or write. Record
the actual installed source, cursor progression, natural delivery and measured
per-client route rates. This source PR does not start a service or change a
schedule. Roll back by stopping this mode and restoring the prior finite
command with the same custody files; never rewind, reinitialize or discard a
pending effect.

## Split Seeds readers

Leave `CAMAYOC_SEEDS_OWNER` unset for the single-store deployment. To
select a split board, supply one JSON object in that variable. Each field
is a nonempty string.

| Field | Meaning |
| --- | --- |
| `graph` | Exact project graph IRI from the protected board authority |
| `endpoint` | HTTP or HTTPS origin serving the owner's local feed |
| `credential_file` | Reference to the feed reader's bearer file |
| `store_id` | Published owner identity |
| `log_epoch` | Independently verified epoch of that log |

Keep `QUIPU_SERVER` and the receiving authority pointed at the central
service. Configure a central bearer authorized to read the selected graphs.
The board readers send explicit datasets to central `/query`. Default
scope stays on ROOT. Planned actions use the repository query template
and fetch records separately. For effective priority run
`python3 scripts/seed_reads.py --project PROJECT_IRI --inferred COMPANION_IRI`
with the reviewed companion graph after checking inference freshness.
Distribute both query templates and the shared `seed_reads.py` module
with the readers. Existing local stored queries alone cannot read a
remote board.

The finite tick, subscription, idle probe and burn-down feed use the
owner origin. The receiving process start time cannot verify a remote
feed, so split subscriptions require a fresh frame or idle proof after
restart. Each page must match the configured source and previous cursor.

Before switching, reconcile outstanding effects under the old authority.
Use a separate journal and a reviewed owner-local starting transaction
for the finite tick. It binds the source when creating the journal. Use
the matching protected identity file for subsequent stream starts. A
changed store or epoch requires fresh reconciliation. Never copy the old
numeric position into a new history. For burn-down, enroll a separate
window using a committed transaction from that owner. The opening query
pins the store, epoch and local transaction together. Previous journals
remain bound to their original histories.

## Eligibility counts (off by default)

`--eligibility-state DIR` counts how much new or changed work-item text an
advisory check could be asked about. It makes no model call and no request,
adds no label and refuses nothing. Without the flag nothing is loaded or
written. Activation needs separate approval.

Counting runs after a delivery's acknowledgement has committed, on both the
normal path and the stored readback after a lost response. An error in it
cannot change the acknowledgement, the receipt or the exit status. Moves,
archive drops and the backfill are not counted.

`counters.json` holds totals since the directory was created:

| Counter | Meaning |
| --- | --- |
| `created` | first sighting, at version 1 |
| `text_changed` | known item, title or body not seen before |
| `baseline` | first sighting above version 1; may be an old item, so not classed |
| `unchanged` | replay, status-only edit, or text already counted for this item |
| `eligible`, `blank` | class of each `created` or `text_changed` text |
| `oversized` | each delivery above 2048 UTF-8 bytes of serialized title and body, including replays |
| `over_limit` | the item's digest file was full; nothing was written |
| `hook_error` | counting failed; the error type alone goes to stderr |

Oversized deliveries increment only `oversized`. They bypass digest calculation
and leave item files untouched. The next in-limit delivery compares against
the saved history, or counts as a first sighting if none exists.

In-limit text is compared by a SHA-256 digest after NFC, LF and trailing-space
normalization. Each item has one file, named by a digest of its ID. Every file
is mode 0600 and at most 2048 bytes; a larger state is never truncated or
written. No title, body or item ID is stored.

Limits: a create that is edited before its first delivery is a `baseline`; an
interruption between the two file writes loses one count; one small file per
item observed within the limit remains until the directory is removed.
