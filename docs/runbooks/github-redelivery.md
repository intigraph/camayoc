# Send lost GitHub deliveries again

GitHub does not retry a webhook delivery on its own. When the receiver cuts the
connection, or answers with an error, the event is lost unless somebody asks
GitHub to send it again. `scripts/github_redelivery.py` finds such deliveries
and asks. It is off by default, and nothing in this repository starts it.

A failed attempt is not always a loss: the receiver may have stored the
delivery before the connection was cut. A delivery is a gap only when no attempt
was answered 2xx, its newest attempt is at least 15 minutes old, the receiver
does not ignore that event, and its GUID is not in the spool. An attempt
answered 409 is not a gap either: the receiver already had the same body, usually
under another GUID.

## Two halves

| half | runs on | has | does |
|---|---|---|---|
| `lookup` | the receiver host | the spool, no GitHub credential | says which GUIDs the spool holds; read-only |
| `run` | a host with a GitHub credential | `gh`, and a way to start `lookup` | one pass, then exits |

Use the same revision of this repository on both hosts. `run` applies the
receiver's own ignore rules from `mappings/github.json`.

`lookup` needs read access to the spool file and its `-wal` and `-shm` files. It
takes GUIDs on standard input only. If `run` starts it over SSH, give that key a
forced command, so that the key can do nothing else. SSH joins the arguments of
`--lookup-command` into one line for the remote shell; keep them plain words.

The `gh` credential needs the repository permission **Webhooks: read and write**
(for a classic token, `admin:repo_hook`), for the listed repositories only. Read
is enough while the mode is `report`.

## One pass

```bash
python3 scripts/github_redelivery.py run --mode report \
  --url https://receiver.example/hook --repos ./repositories \
  --state ./redelivery-state \
  --prometheus http://prometheus.example:9090 --max-pending 8000 \
  --metrics-file ./textfile/github_redelivery.prom \
  --report-file ./redelivery-report.json \
  --lookup-command ssh receiver.example \
  python3 /path/to/scripts/github_redelivery.py lookup --spool /path/to/spool.sqlite
```

`--url` must equal the hook's `config.url` exactly. `--repos` names a file with
one `owner/name` per line. `--lookup-command` must be the last option. Start the
command from an existing hourly job. A second pass that starts too early refuses
because of the lock. `run --help` lists every limit and its default.

| exit | meaning |
|---|---|
| 0 | complete, or mode `off` |
| 1 | internal error, for example a file could not be written |
| 2 | wrong arguments |
| 3 | refused: the lock is taken, or the state or repository file is not usable |
| 4 | unknown: the lookup or a gate could not be read, or no repository could |
| 5 | partial: a repository failed, GitHub or the quota stopped the pass, a gate is closed, or the probe did not arrive |

Standard output is one JSON line with counts. Standard error names each
repository that failed and why. `hook_not_found` and `hook_ambiguous` mean that
none or more than one hook has the given URL. The others name the call and its
HTTP status; status 0 is a timeout or no answer.

## Report mode for 24 hours

Run with `--mode report` first. This mode has no code path that can send.

Read the report file after each pass. It lists each delivery that is not
settled, with its GUID, repository, hook, delivery ID, event, action, last
status and time, and one result:

| result | meaning |
|---|---|
| `gap` | lost; `send` would ask for it |
| `sent` | asked for, no proof of arrival yet |
| `replay` | answered 409; the receiver had the same body before; never sent |
| `gave_up` | still missing after two requests |
| `expired` | older than 72 hours; GitHub cannot send it again |
| `unknown` | the spool could not be asked |

The counts on standard output also show `stored`, `delivered` and `ignored`,
which need nothing, and `waiting`, which is too young to judge.

`delivered_at` is the time at which the attempt ended, as GitHub reports it. The
attempt itself began up to ten seconds earlier; allow for that when you search
the receiver's log.

Compare a few entries with the hook's **Recent Deliveries** page and with the
spool. Go on only when passes end with 0 and each `gap` is a real loss. A `gap`
with no delivery ID is a failed redelivery whose original is not in GitHub's
list. It is never sent. Neither is a `gap` with a status from 300 to 499: the
receiver answered, and would give the same answer again. Correct the cause, then
use **Redeliver** on the hook's page.

## Switch on

Change the mode to `send`. `--prometheus` and `--max-pending` are then required.
Choose `--max-pending` below the receiver's own limit.

Before its first request, a pass reads the gates. It sends only if all are open:

- fewer pending spool rows than `--max-pending`;
- no `deadline`, `busy`, `spool_full`, `spool_error` or `spool_uncertain`
  verdict from the receiver in the last 5 minutes;
- the receiver accepted a delivery in the last 10 minutes
  (`--max-silence-minutes`). What another receiver accepted does not count.

A gate that cannot be read counts as unknown and nothing is sent. This includes
a last accepted time that is missing, comes from more than one `instance`, or is
more than 60 seconds in the future.

The first request of each pass is a probe. The pass waits up to 60 seconds for a
sign that it arrived, and only then sends the rest. There are two signs: the
probe's GUID is in the spool, or the receiver's counter of accepted deliveries
rose twice after the request. The second sign is read from Prometheus together
with the last accepted time, in one query, and each look is compared with the
one before. The first comparison is with a look from just before the request:

| counter compared with the look before | action |
|---|---|
| same: counter and time unchanged | wait, send nothing |
| newer: counter and time both higher, seen once | wait, send nothing |
| newer, seen twice | send the rest |
| older: counter lower, time not later | send nothing; only the spool can still answer |
| reset: counter lower, time later; the receiver restarted | send nothing; only the spool can still answer |
| missing: no series, or an unreadable or ambiguous answer | wait, send nothing |
| other receiver: any label differs | send nothing; only the spool can still answer |
| unclear: anything else, for example only one of the two moved | send nothing; only the spool can still answer |

One rise is not enough. It can be a delivery from before the request that was
scraped late. The first look after the request can still show such a scrape too,
so its rise does not count. Without a counter just before the request, the probe
is not sent either. The clocks of the two hosts are not compared for this.

A pass makes at most 25 requests (`--max-sends`), the probe included, 12 seconds
apart. A GUID gets at most one request in a pass and at most two over all
passes; the second one comes only in a later pass, after the spool and GitHub's
list were read again. The probe is the delivery with the fewest tries of all
that are due. For the rest, closed pull requests go first, then all others,
oldest first. Only failures without an answer from the receiver are sent: status
0 and 5xx. GitHub's answer to a request is not taken as proof. A later pass
closes the GUID when it sees a 2xx attempt or a spool row.

A pass ends at the first 403 or 429 from GitHub and when the remaining quota
falls below 100. The next pass continues from the stored state.

## When nothing reaches the receiver

A receiver that is down or cut off counts no trouble, and its last metrics can
stay visible. The silence itself is the sign. These reasons appear in `reasons`
on standard output and in the report file, and as
`camayoc_github_redelivery_reason{reason="..."} 1`:

| reason | meaning | tries used |
|---|---|---|
| `gate_silent` | the receiver accepted nothing in the last 10 minutes, or only started and accepted nothing yet | none |
| `probe_not_arrived` | the first request was made, and no sign of an arrival came within 60 seconds | one, for one delivery |
| `wait_after_silence` | one of the two above happened less than 20 minutes ago | none |

The probe is needed because the silence gate is late: in the first 10 minutes of
an outage, the last accepted delivery is still recent enough.

After `gate_silent` or `probe_not_arrived`, nothing is sent for 20 minutes
(`--silence-wait-minutes`). The time is in the state file, so a pass started by
hand waits too. It still reads and reports. Do not edit the state file to skip
the wait. Find out first why nothing arrives: the receiver's process, its public
address, and the hook's **Recent Deliveries** page.

Known limits:

- An outage that begins after the probe arrived is not seen in that pass. The
  rest of its requests, at most 24 in about 5 minutes, can each lose one try.
- A delivery that is the probe in two outages has used both tries. The next
  probe is therefore the delivery with the fewest tries.
- In a quiet time, when GitHub has nothing to send for 10 minutes, the gate is
  closed as well. The gaps wait for the next pass with traffic.
- The receiver answers some deliveries without storing them. Such a probe counts
  as arrived only if the counter rises twice within the wait. That needs traffic
  and about three scrapes, so with a scrape interval above 20 seconds expect only
  the spool to answer. If neither does, the pass stops, and the next one sees the
  2xx answer in GitHub's list.

Set the mode to `report` during a planned stop, so that no probe is wasted.

## Switch off

Set `--mode off`. The command then reads nothing and changes nothing; the state
stays, and a later `report` or `send` continues from it. If the pause is long,
silence the alarms or remove the metrics file, which `off` leaves as it is.

## Alarms

Install these rules where the metrics are collected. The numbers fit an hourly
pass:

- a lost delivery is older than 3 hours:
  `camayoc_github_redelivery_oldest_open_gap_age_seconds > 3 * 3600`
- GitHub sent events, but the receiver accepted nothing for 10 minutes:
  `max(camayoc_github_redelivery_newest_attempt_timestamp_seconds) - max(camayoc_github_ingress_last_accepted_timestamp_seconds) > 600`
- the rule above is blind, because no pass was complete for two intervals or a
  metric is missing:
  `time() - max(camayoc_github_redelivery_last_success_timestamp_seconds) > 2 * 3600 or absent(camayoc_github_redelivery_last_success_timestamp_seconds) or absent(camayoc_github_redelivery_newest_attempt_timestamp_seconds) or absent(camayoc_github_ingress_last_accepted_timestamp_seconds)`

The second rule compares the newest attempt that GitHub lists, with any status,
with the receiver's own time. In a quiet night there is no new attempt, so it
does not fire. Its limits:

- It knows only what the last pass read, so it fires up to one pass interval
  late. An outage that begins and ends between two passes does not fire it; the
  gaps it left are still found.
- It fires only if GitHub tried something more than 10 minutes after the last
  accepted delivery. A pass in the first 10 minutes of an outage is too early.
- A restart of the receiver sets its last accepted time to the start time. If
  still nothing arrives, the rule fires only for an attempt more than 10 minutes
  after the restart.
- Deliveries that the receiver ignores are attempts, but are not accepted. If
  only such events come for 10 minutes, the rule fires although nothing is lost.
- Without a newest attempt or a last accepted time the expression is empty,
  which looks healthy. That is why the third rule is needed.

`camayoc_github_redelivery_seconds_since_accepted` is the age of the last
accepted delivery as a sending pass read it. It is missing when the pass did not
read it: in report mode, when nothing was due, or when an earlier gate closed.

In report mode nothing closes a gap, so the first rule fires for each real loss.
Add `and on (instance) camayoc_github_redelivery_mode{mode="send"} == 1` to it to
wait until sending is on.

## When a delivery gave up or expired

`gave_up`: look at the attempts on the hook's **Recent Deliveries** page. The
response shows why the receiver refuses this delivery. Correct the cause, then
use **Redeliver** there while the delivery is less than 72 hours old. The next
pass sees the result and closes the GUID. Do not edit the state file.

`expired`: GitHub cannot send the event any more. Read the current state of the
object from GitHub instead, for example with the `poll` command of
`scripts/github_ingress.py`. Then find out why the passes did not send it in
time: closed gates, a stopped job, or more than 25 losses each hour.

Both counts fall again when the deliveries are 7 days old and are forgotten.

## State

The state directory holds a lock and `state.json`: the high-water time of each
hook, the GUIDs with their tries, and, only during a wait after a silence, the
time `send_not_before`. A pass refuses a state file that is
corrupt, has an unknown version, or is missing from a directory used before,
because a fresh start forgets which GUIDs were already sent twice.

A revision of the script from before the silence gate refuses a state file with
`send_not_before`. To go back to one, first run a pass with this revision after
the wait has ended, in `report` mode; it removes the field.

Restore the file from a backup if there is one. To start again from nothing,
wait until 72 hours after the last request, when GitHub no longer accepts the
old deliveries, and then point `--state` at a new directory.
