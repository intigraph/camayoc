# Connector core

The chat-app connector's resource server. It puts an OAuth-protected HTTP front
over cy's MCP dispatcher, so the operator can read and write camayoc memory from
a chat app's custom connector. It needs only the standard library and
`camayoc_cli`.

## Shape

- **Transport:** stateless `POST /mcp`, one JSON-RPC message in and one
  `application/json` reply out. There is no session id, GET stream or SSE.
  A notification gets 202, a batch gets 400, and an unknown method gets
  JSON-RPC method-not-found.
- **Authentication:** RFC 9728 metadata is served at
  `/.well-known/oauth-protected-resource`. A request without a bearer token gets
  401 with `WWW-Authenticate: Bearer resource_metadata="…"`. Tokens are checked
  by RFC 7662 introspection. The token must be active and unexpired, issued by
  the configured issuer, and have this resource in its audience. If the issuer
  can't be asked, the request is refused. A valid token whose subject isn't
  mapped to an operator gets 403.
- **Identity:** the operator identity comes from the token subject
  (`CONNECTOR_SUBJECTS`). It is stamped into the field that names who ruled:
  decision `by`, directive `issuedBy` or preference `person`. A call that
  supplies a different identity is refused, not rewritten.
- **Writes refuse, never queue:** `record_*` calls `memory.record`, never
  `memory.record_or_queue`. If Quipu is unreachable, the call returns an error
  and nothing enters the offline queue. Records carry
  `recordedBy camayoc-connector` and the source `camayoc:connector <tool>`.
- **Read scope:** `quipu_search`, `quipu_ask` and `quipu_entity` send only the
  allowlisted graphs (`CONNECTOR_READ_GRAPHS`) to Quipu as the query's scope:
  `graphs` for search, `graph` for ask, and `FROM` clauses for entity.
  `urn:stiwi:graph:job-search` is always denied, and a configuration that
  allowlists it won't start. `recall_*` reads only camayoc's own memory planes.
  There is no raw SPARQL tool and no raw Quipu write tool.
- **Annotations:** every tool has a title. `recall_*` and `quipu_*` are
  `readOnlyHint`, and `record_*` are writes with `destructiveHint: false`.

## Directives and decisions

| Tool | What is stored | Signature |
|---|---|---|
| `record_directive` | The rule, plus the operator's own words, unchanged, in `verbatim`. Declared. | None needed, no card |
| `record_decision` | Nothing in this version. With a curator: a proposal, marked `proposed` | A card on the operator's Brief |
| `decision_status` | Nothing. It reads the signed receipt | - |
| `declare_decision` | An approved decision, once, as a declared record | It needs the verified approval receipt |

**Directives.** `verbatim` is required. The server can't tell what the operator
typed from what the model wrote, so the evidence is that field and the app's
own approval prompt.

**Decisions are unavailable in this version.** Only the curator that owns the
Brief may publish a card, and there is no supported way yet to hand it a
decision. So `record_decision` is refused before anything is read or written.
No setting changes that, and the connector must not get a credential for the
request graph.

The rest of the flow is built and tested against scratch stores:

1. `record_decision` stores the proposal under a key of its own, so it never
   replaces an earlier ruling. `recall_decision` shows it as `PROPOSED`. The
   call needs the open board item in `decidedIn`. If that item is missing,
   closed or can't be verified, the call is refused, nothing is written and the
   message says how to retry. The connector never creates an item.
2. The connector hands the curator the proposal's IRI, its request ID and the
   exact revision of the board item. The request ID is a hash of the stored
   decision. The curator checks that binding itself and publishes a standard
   [Rikuy request](https://github.com/intigraph/rikuy/blob/main/docs/deck/contract.md)
   with the full text and the options Approve and Reject.
3. The connector reads the card back. It must match the stored decision and
   that item revision. If it doesn't, the result is `UNKNOWN`, and the message
   asks for `decision_status` before another try.
4. The operator taps the card. The card, not the connector, calls Quipu's
   `/attest/challenge` and `/attest/commit` with their passkey.
5. `decision_status` answers `proposed`, `deferred`, `rejected` or `approved`.
6. Once it says `approved`, `declare_decision` puts the decision into declared
   memory, where `recall_decision` shows it as a ruling.

The connector never signs, never publishes and never stores "signed" as a value.
For each answer it reads `/attest/receipt` and compares the signed content with
the one proposal this card allows. A decision edited after the tap has another
request ID and no longer reads as approved. Evidence that is missing, partial or
contradictory is an error that says `UNKNOWN`.

### Declaring an approved decision

Nothing calls `declare_decision` by itself. It takes the proposal's IRI, reads the
receipt again and writes one declared decision with exactly the approved content:

- `prov:wasDerivedFrom` links the proposal, which stays as it was.
- `prov:hadPrimarySource` links the approval receipt.
- `decidedIn` links the board item.

The record's IRI comes from the receipt. So after a lost reply, or when the same
event arrives twice, a repeat finds the first record and writes nothing. If the
decision has been replaced since, a repeat doesn't bring it back.

| Case | Result |
|---|---|
| Proposed, deferred or rejected; content changed after the tap | Refused, nothing written |
| Receipt missing, unverified or for another signer or request | `UNKNOWN`, nothing written |
| Another current record has the same subject and topic | Refused. Settle which one stands first |
| A record from this proposal or receipt has other content | Refused |
| Another record on the same subject and topic lands during the write | An error that names both, also on a repeat. Neither is superseded |
| The store stops answering during the write | `UNKNOWN`. Call it again with the same IRI |

A newer proposal does not block this one: only the operator's signature counts.

### Card configuration

`CONNECTOR_CARD_FILE` names a JSON file that `decision_status` and
`declare_decision` need to find cards and check signatures. It does not enable `record_decision`. `boundary` and each
operator use the exact fields of the Rikuy deployment that shows the cards:

```json
{
  "boundary": {
    "requestGraph": "https://example.org/graph/requests",
    "answerGraph": "https://example.org/graph/answers",
    "itemGraph": "https://example.org/graph/board",
    "itemPrefix": "https://example.org/item/",
    "revisionPredicate": "https://schema.org/version",
    "statusPredicate": "https://schema.org/actionStatus",
    "openStatus": "https://schema.org/PotentialActionStatus"
  },
  "operators": {
    "<operator identity>": {
      "signer": "<credential id>",
      "audience": "<store audience>",
      "origin": "https://cards.example.org",
      "rpId": "cards.example.org",
      "actor": "<enrolled actor>"
    }
  }
}
```

### W3C Verifiable Credentials

A Quipu receipt alone does not show conformance with
[Verifiable Credential Data Integrity](https://www.w3.org/TR/vc-data-integrity/).
A Data Integrity proof signs a hash of the canonical document and the proof
options, under a named cryptosuite. A passkey signs `authenticatorData` and a
hash of `clientDataJSON`, with the decision inside as the WebAuthn challenge.

Conformance is a separate requirement that this connector does not claim. The
receipt from Quipu's attest routes is the only proof of approval here.

## Not in this slice

- The curator handoff. Until it exists, `record_decision` stays unavailable.
- Withdrawing a card. When a newer proposal replaces an unsigned one, both cards
  stay up until they expire. `decision_status` says which one was replaced.
- Calling `declare_decision` when the operator approves. Until something does,
  an approved decision isn't in declared recall.
- The issuer itself, and exposure on its own hostname on 443.
- A stored query that names graphs inside its own template isn't narrowed by
  the `graph` override. Keep job-search queries out of the catalog the
  connector's store serves.

## Run

```sh
CONNECTOR_RESOURCE=https://<host>/mcp CONNECTOR_ISSUER=<issuer> \
CONNECTOR_INTROSPECTION_URL=<issuer introspection endpoint> \
CONNECTOR_SUBJECTS='<subject>=Stiwi' CONNECTOR_READ_GRAPHS=<graph>[,<graph>…] \
QUIPU_SERVER=<quipu> python3 connector/core/server.py
```

Test (offline): `python -m unittest discover -s tests -p 'test_connector_*.py'`

The write tests also run against a real Quipu server on a throwaway store, with a
software passkey, when `QUIPU_MEMORY_SERVER_BIN` names a `quipu-server` with
`quipu` beside it.
