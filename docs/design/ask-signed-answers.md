# Signed answers for Asks: `ask_signed_answers_v1`

**Status: source only. Not registered; no consumer uses it yet.**

One stored query that Seeds, the crew orchestrator and the live brief share. It
returns the evidence for signed decisions on exact Asks. The reader decides
whether an Ask is answered. `tests/ask_answer_reader.py` is the reference reader
and `tests/ask_answer_fixture.py` holds the synthetic cases.

## Input (`POST /ask`, name + params; never send "graph")

- project, requests, answers: iri, required. The three graph IRIs, from trusted deployment configuration.
- ask1: iri, required. ask2 to ask50: iri, optional, default urn:camayoc:no-ask (matches nothing).
- One call covers 1 to 50 DISTINCT full Ask IRIs. More than 50: more calls of up to 50, never one call per Ask.

## Columns (an unbound column is absent from the JSON row)

- ask, ask_revision (int, schema:version now): on every row.
- decision, request, request_revision (int), action ("choose" or "later"): absent when there is no Decision.
- option (string): absent for "later".
- attestation (urn:quipu:attest:<64 hex>), signer, actor, attest_graph (strings), recorded_at (int, epoch seconds): absent when not attested.
- expect (JSON string, the conditions Quipu checked at commit), manifest (JSON string, the published request).
request_revision is the revision of the REQUEST. It is never the Ask revision. The signed Ask revision is the schema:version condition in expect, and must equal itemRevision in manifest.

## Coverage and missing rows

- Every Ask that exists in the project graph gives at least one row, also with no Decision. No row for a requested Ask = unknown, never unanswered.
- All Asks in the call are unknown if: HTTP error or timeout; "query" is not the name; "sparql" is not exactly your own rendering of the template with your own params; truncated is not false; count differs from the number of rows; or count >= 501. The server always sends truncated=false on /ask, so the 501 limit is the real check.

## Graph authority

- Never take trust from a returned row. Trusted configuration holds: endpoint, the three graph IRIs, the open status IRI, a LIST of admitted (signer, actor) pairs, and the pinned g + creation of the answers graph. It is a list so that a retired key keeps its history readable.
- Quipu gives no rows and no error for a graph it does not know. A wrong or missing answers graph therefore looks like "unanswered". Before trusting any "unanswered", read GET /graphs?graph=<answers> once per process: count 1, class "committed", g and creation equal to the pins. Otherwise all unknown. The other two graphs need no such read: without them you get no row, or no manifest, and both already mean unknown.
- "Attested-only" is not visible over the API. It is permanent once set, so it is proved once, at admission, and recorded with the pins.

## Checks per decision (any failure = that ask is unknown)

1. attestation and decision have the expected IRI form; one attestation per decision.
2. (signer, actor) is in the configured list; attest_graph = the configured answers graph.
3. expect has exactly one condition each for: schema:version of this Ask (int), schema:actionStatus of this Ask = the open status, rikuy currentRevision of this request = request_revision.
4. manifest id, revision, seed and itemRevision equal request, request_revision, ask and the signed Ask revision. action is in manifest.actions; for "choose", option is in manifest.options.

## Result per ask, kept separate from status

- unknown + reason.
- answered: exactly one "choose" signed at the current ask_revision, and ask_revision equals the revision you read for the item yourself. A "later" at the same revision is fine only if it was recorded before.
- unanswered: covered, and no such "choose". Reason "later" if a "later" stands at the current revision.
- history: every other checked decision, with its option and signed revision, also after closure (signed at 12, closed at 13 = history, "signed at revision 12"). A signed revision above the current one = unknown.
- Two "choose" at the current revision = unknown, also when the option is the same.
Never infer closure or execution. No target needed. Do not print expect, manifest or signer to users.
Single-item views (sd show, st item, one Brief card): for an answered Ask, also read POST /attest/receipt with the 64 hex; found and verified must be true and the challenge must name the same signer and actor, otherwise unknown. Lists do not do this: they rest on the attested-only graph and the pins.
