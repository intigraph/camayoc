# Signed answers for Asks: `ask_signed_answers_v1`

**Status: source only. Not registered; no consumer uses it yet. See
"Before a deployment uses it".**

One stored query that Seeds, the crew orchestrator and the live brief share. It
returns the evidence for signed decisions on exact Asks. The reader decides
whether an Ask is answered. `tests/ask_answer_reader.py` is the reference reader
and `tests/ask_answer_fixture.py` holds the synthetic cases.

## Input (`POST /ask`, name + params; never send "graph")

- project, requests, answers: iri, required. The three graph IRIs, from trusted deployment configuration.
- ask1: iri, required. ask2 to ask50: iri, optional, default `https://schema.org/version`. The default is a term that every Seeds graph holds and that is never an Ask. A default the store does not know makes the engine scan the graph.
- One call covers 1 to 50 DISTINCT full Ask IRIs. One of them is always the control Ask (below), so a call answers for up to 49 others. More than that: more calls, never one call per Ask.

## Columns (an unbound column is absent from the JSON row)

- ask, ask_revision (int, schema:version now): on every row.
- decision, decision_type (`r:Decision`), seed (the Ask again), request, request_revision (int), action ("choose" or "later"): absent when no record points at the Ask.
- option (string): absent for "later".
- attestation (urn:quipu:attest:<64 hex>), attestation_type (`AttestedWrite`), signer, actor, attest_graph (strings), recorded_at (int, epoch seconds): absent when not attested.
- Every record in the answers graph that points at the Ask with `r:seed` gives a row, also without its type or any other detail, and so does each attestation link. The missing columns are absent. Such a row is unknown; it never reads as "no Decision" or as "one good attestation".
- A fact with two values gives two rows for one decision. That is unknown.
- expect (JSON string, the conditions Quipu checked at commit), manifest (JSON string, the published request).
request_revision is the revision of the REQUEST. It is never the Ask revision. The signed Ask revision is the schema:version condition in expect, and must equal itemRevision in manifest.

## Which records point at an Ask

Two types of record use `r:seed`, and the card page writes both: `r:Decision` for "choose" and "later",
and `r:Comment` for a comment. Only an ordinary comment gives no row and changes nothing: its only type
is `r:Comment`, its only action is "comment", and it has no option. Everything else that points at the
Ask must pass the checks for a Decision, or the Ask is unknown. This includes a record without a type,
a comment without an action, and any type added later. A new type therefore needs a new version of this
query first.

## Coverage and missing rows

- Every Ask that exists in the project graph gives at least one row, also with no Decision. No row for a requested Ask = unknown, never unanswered.
- All Asks in the call are unknown if: any status other than 200, or a timeout (Quipu sends HTTP 408); "query" is not the name; "sparql" is not exactly your own rendering of the template with your own params; truncated is not false; count differs from the number of rows; count >= 501; or any row is not an object with an ask string. The server always sends truncated=false on /ask, so the 501 limit is the real check.

## Graph authority

- Never take trust from a returned row. Trusted configuration holds: endpoint, the three graph IRIs, the open status IRI, a LIST of admitted (signer, actor) pairs, the pinned g + creation of the answers graph, the control, and the operator evidence. The signer pairs are a list so that a retired key keeps its history readable.
- Quipu gives no rows and no error for a graph it does not know. A wrong or missing answers graph therefore looks like "unanswered". Two checks are therefore required, and all Asks in the call are unknown if either fails:
  - Pins: read GET /graphs?graph=`<answers>` once per process. It must give count 1, the same IRI, class "committed", and g and creation equal to the pins.
  - Control: every call includes one configured Ask that already has a signed choice. That exact decision (attestation, option, signed revision) must be in the response and pass every check below. An old choice is a good control, because a closed Ask no longer changes.
- The other two graphs need no pins: without them you get no row, or no manifest, and both already mean unknown.
- "Attested-only" is not visible over the API. It is permanent once set, so an operator proves it once, at admission, and records the evidence with the pins. The same holds for the reader credential: it must cover all three graphs. Configuration that names no evidence for either one makes every Ask unknown.

## Checks per decision (any failure = that ask is unknown)

Malformed evidence gives unknown, never an exception. The same holds for the control, where it makes the whole call unknown. First check the types: every column has the type above, null is not a value, and an integer is not a boolean, a float or text. A row without a decision has only ask and ask_revision.

1. attestation and decision have the expected IRI form; one row, and so one attestation, per decision. decision_type is `r:Decision`, attestation_type is `AttestedWrite`, and seed is this Ask.
2. (signer, actor) is in the configured list; attest_graph = the configured answers graph.
3. expect has exactly one condition each for: schema:version of this Ask (int), schema:actionStatus of this Ask = the open status, rikuy currentRevision of this request = request_revision. It also has exactly one condition each, with the value null, for the type of this decision IRI and for `r:decided` of this request revision (request + `#revision-` + request_revision). These two name the decision that was signed. Other conditions may be there as well.
4. manifest id, revision, seed and itemRevision equal request, request_revision, ask and the signed Ask revision. action is in manifest.actions; for "choose", option is in manifest.options. Both are arrays of strings, and the match is the exact string: an options text "Yes" does not offer "Y".
5. expect and manifest are strict JSON. The same key twice in one object, at any depth and also with equal values, is malformed. So are NaN, Infinity and any number with a fraction or an exponent. Most parsers keep the last of two equal keys without a word, so use one that refuses them. Parse the HTTP bodies in the same way.

## Changes that the reader cannot see

The tests take one answered Ask and change each fact the query reads, one at a time: missing, twice with
different values, of the wrong type, and with the value from elsewhere (another Ask or decision). They do the same
to each member of expect and manifest that the checks use. Everything reads unknown except the lines
here. The tests read this table.

| Fact | Change | Reads as | Why |
| --- | --- | --- | --- |
| seed | missing | unanswered | The record no longer points at any Ask. The query finds records by this fact only. |
| seed | wrong type | unanswered | The same. |
| seed | IRI as text | unanswered | The same. |
| seed | from elsewhere | unanswered | The record now points at the other Ask, and that one reads unknown. |
| option | from elsewhere | answered | Another option of the same request is a valid choice. expect does not hold the option. |
| recorded_at | from elsewhere | answered | Any time is valid. It matters only for the order of "later" and "choose". |
| signer | from elsewhere | answered | Another pair from the configured list is admitted as well. |
| decision_type, request, attestation_type | IRI as text | answered | Quipu's JSON shows an IRI and a text with the same characters alike. |

The manifest comes from the ordinary request graph, and the signature does not cover its text. The
checks bind it to the Ask and to both revisions. If its options changed later and still offer the
signed choice, the Ask reads as answered.

A missing seed also hides a second, contradicting choice. None of the changes in the table can come from
the ordinary writer: Quipu writes all facts of one signed answer together, and the attested-only graph
takes nothing else. That graph is therefore the protection here, and its evidence is required (see
"Graph authority"). The receipt in a single-item view holds the signed facts, option included.

## Result per ask, kept separate from status

- unknown + reason.
- answered: exactly one "choose" signed at the current ask_revision, and ask_revision equals the revision you read for the item yourself. A "later" at the same revision is fine only if it was recorded before.
- unanswered: covered, and no such "choose". Reason "later" if a "later" stands at the current revision.
- history: every other checked decision, with its option and signed revision, also after closure (signed at 12, closed at 13 = history, "signed at revision 12"). A signed revision above the current one = unknown.
- Two "choose" at the current revision = unknown, also when the option is the same.
Never infer closure or execution. No target needed. Do not print expect, manifest or signer to users.
Single-item views (sd show, st item, one Brief card): for an answered Ask, also read POST /attest/receipt with the 64 hex; found and verified must be true and the challenge must name the same signer, actor and option, otherwise unknown. Lists do not do this: they rest on the attested-only graph and the pins.

## Read cost

The query first finds the records that point at the Asks of the call. Each later part starts from a
record, an attestation or a request revision found that way. Where none was found, it starts from
`https://schema.org/version`, which has no such facts. This keeps the work tied to the Asks in the
call and not to the size of the graphs.
`tests/test_ask_signed_answers_engine.py` holds that on a disposable Quipu.

| Stored decisions | Asks in the call | Allocated | Peak | Time |
| --- | --- | --- | --- | --- |
| 50 | 1 | 3.0 MB | 0.08 MB | 3 ms |
| 250 | 1 | 3.0 MB | 0.08 MB | 3 ms |
| 2,000 | 1 | 3.0 MB | 0.08 MB | 3 ms |
| 50 | 50 | 17.8 MB | 0.64 MB | 8 ms |
| 250 | 50 | 17.8 MB | 0.64 MB | 9 ms |
| 2,000 | 50 | 17.8 MB | 0.64 MB | 9 ms |

Measured by that test in CI with synthetic data, each on the second call. The test prints these
numbers and holds limits on the peak. Allocated bytes are the stable number; the times are only an
indication. The first form of this query, with nested parts and a text comparison to find the
manifest, took more than 7 seconds and 13 GB of allocations for one Ask at 2,000 decisions. The first
call after a large load is slower: 2 seconds in a local run of an earlier form.

A reader sets its own time limit. Quipu answers a query that exceeds the server limit with HTTP 408.

These are local test costs. They do not admit the query on a deployment.

## Before a deployment uses it

**A merge can register this query.** `scripts/bootstrap.sh` and `cy queries sync` load every file in
`queries/`. The next such run on a deployment after the merge registers this one too. Registration
runs nothing by itself, but it makes the query available to every caller.

These are open for each deployment, and consumers stay off until all of them are recorded:

- Read cost on the served store, for 1 and 50 Asks.
- Operator evidence that the answers graph accepts only attested writes. An ordinary graph takes
  hand-made attestation facts, so an attestation link alone proves nothing.
- The graph pins, the control, and the list of admitted (signer, actor) pairs.
- Proof that the credential of each consumer reads all three graphs.
- One real signed receipt read through POST /attest/receipt. The fixtures hold no signatures.
