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
| `record_decision` | A proposal, in the inferred plane, marked `proposed` | A card on the operator's Brief |
| `decision_status` | Nothing. It reads the signed receipt | - |

**Directives.** `verbatim` is required. The server can't tell what the operator
typed from what the model wrote, so the evidence is that field and the app's
own approval prompt.

**Decisions.** A decision is only a proposal until the operator approves it:

1. `record_decision` stores the proposal under a key of its own, so it never
   replaces an earlier ruling. `recall_decision` shows it as `PROPOSED`.
2. The connector publishes a standard
   [Rikuy request](https://github.com/intigraph/rikuy/blob/main/docs/deck/contract.md)
   with the full text and the options Approve and Reject. The card is bound to
   the open board item named in `decidedIn`. Without an open item, or without
   a card configuration, the call is refused and nothing is written.
3. The operator taps the card. The card, not the connector, calls Quipu's
   `/attest/challenge` and `/attest/commit` with their passkey.
4. `decision_status` answers `proposed`, `deferred`, `rejected` or `approved`.

The connector never signs and never stores "signed" as a value. For each answer
it reads `/attest/receipt` and compares the signed content with the one proposal
this card allows. The request ID is a hash of the stored decision, so a decision
edited after the tap no longer reads as approved. Evidence that is missing,
partial or contradictory is an error that says `UNKNOWN`.

If the card can't be confirmed, the result is an error and the decision stays
proposed. Sending the same decision again retries only the card.

### Card configuration

`CONNECTOR_CARD_FILE` names a JSON file. `boundary` and each operator use the
exact fields of the Rikuy deployment that shows the cards:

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
  },
  "lifetimeSeconds": 604800
}
```

`CONNECTOR_CARD_TOKEN_FILE` names a separate credential for the card. Limit it
to the request graph.

### Is a receipt a W3C Verifiable Credential proof?

No. It proves the same thing, that this person approved this content, but in a
different format:

- A Data Integrity proof signs a hash of the canonical document and the proof
  options, under a named cryptosuite.
- A passkey signs `authenticatorData` and a hash of `clientDataJSON`. The
  decision is inside, as the WebAuthn challenge. A generic Data Integrity
  verifier can't check that signature, and rewrapping it can't change what was
  signed.

So the receipt stays the only proof of approval. If another system needs a
credential, an issuer key can sign one that carries the receipt as `evidence`.
That credential would say "this issuer verified the receipt". It would not be
the operator's signature, and it must never approve anything here.

## Not in this slice

- Withdrawing a card. When a newer proposal replaces an unsigned one, both cards
  stay up until they expire. `decision_status` says which one was replaced.
- Moving an approved decision into the declared plane. Readers that look only
  at declared records don't see it yet. `decision_status` does.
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
