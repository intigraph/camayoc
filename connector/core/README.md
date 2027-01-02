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
- **Request limits** allow 44 concurrent connections. Excess connections close
  immediately. Headers, sign-in and body share 15 seconds. While 16 clients are
  sending headers, new clients have 150 ms to finish theirs. Running tools have no
  deadline, because interrupting a write could leave its outcome unknown. Sending
  the answer has 15 seconds of its own. JSON nested more than about 60 levels deep
  gets 400.
- **Places for the operator.** At most 20 requests wait for the issuer with a token
  that it has not confirmed before. More get 503 with `Retry-After`. A token that it
  has confirmed does not count. Clients with slow headers hold at most 16 places for
  longer than 150 ms. Of the 44 places, 8 stay free of both (16 + 20 + 8). The
  issuer is still asked each time: the connector keeps a hash of the last 64 confirmed
  tokens, never an answer, and forgets one when it is refused.

  Measured on loopback, with an issuer that takes 200 ms and 30 tries for each row.
  Each junk client sends its next made-up token at once, or after the pause. Before,
  8 unconfirmed tokens could wait and there were 32 places. Now it is 20 and 44:

  | Junk clients | New token got 200, before | Now | Junk answers now |
  |---|---|---|---|
  | 16 | 0 of 30 | 30 of 30 | 79 × 401 a second |
  | 64, pause 1 s | 26 of 30 | 29 of 30 | 27 × 401, 33 × 503 a second |
  | 64 | 0 of 30 | 1 of 30 | 99 × 401, 3,898 × 503 a second |

  A confirmed token got 200 in every one of these tries. With 16 clients that send slow
  headers at the same time, and 20 waiting places for unconfirmed tokens in both cases:

  | Junk clients | Confirmed token got 200, with 32 places | With 44 places |
  |---|---|---|
  | 20 | 0 of 30 | 90 of 90 |
  | 64 | not measured | 59 of 60 |

  This has two limits, and the [front](#before-it-is-exposed) must cover them:
  - 20 or more junk clients can keep a new token out, also one after a refresh.
    If they send without a pause, most of their answers are 503.
  - Nobody can be recognized before the headers are read, so a flood of connections
    can still crowd the operator out, also with a confirmed token.
- **Log.** Each request logs one
  JSON line to stderr with UTC time, status, elapsed milliseconds, recognized
  method and tool, and mapped identity. Local close codes include 408 for a
  deadline (with a tool name: the tool had ended and its answer was not read), 499
  for disconnect and 503 for capacity.
- **Authentication:** RFC 9728 metadata is served at
  `/.well-known/oauth-protected-resource`. A request without a bearer token gets
  401 with `WWW-Authenticate: Bearer resource_metadata="…"`. Tokens are checked
  by RFC 7662 introspection. The token must be an active access token within its
  validity time, issued by the configured issuer, and have this resource in its
  audience. A start time may be up to 60 seconds ahead, for clock differences.
  A `token_type`, if given, must be `Bearer`. Introspection
  uses HTTPS (HTTP only for loopback IPs), without proxies or redirects. It has 10
  seconds in total. Only the name lookup and trying a second address of the issuer
  can add to that.
  An unreachable issuer, endpoint error or unusable reply (including replies
  over 64 KiB) returns 503 with `Retry-After` and no challenge. Retry with the
  same credentials. Invalid tokens get 401. Unlisted clients, unmapped operators
  and tokens without the required scope get 403.
- **Clients:** `CONNECTOR_CLIENTS` lists the OAuth client IDs that may call, one
  for each chat app. The connector does not start without it. Otherwise any other
  app of the same issuer that gets a token for this resource would act as the
  operator. Leave out the connector's own introspection client. The connector
  also does not start with an introspection secret but no introspection client ID.
- **Scope:** leave `CONNECTOR_SCOPE` unset for the three chat apps. It names
  scopes that every token must have, and by their documentation
  [no scope is common to all three](../../docs/probes/issuer/clients.md#scopes).
  Requiring `openid`, for example, refuses Claude.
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
- **Text of a search hit:** Quipu keeps one text for meaning per entity, made
  from every graph that has facts about it. So a hit in an allowed graph could
  show text from another graph. The connector reads the text of each hit again,
  from the allowed graphs only, and leaves out Quipu's `context` block. One
  trace stays: for an entity that is in both, the order of the hits by meaning
  still depends on the other graph's text. Only Quipu can change that.
- **Fields of a Quipu answer:** Quipu also tells about graphs that aren't on the
  list: it names excluded and default graphs, and `as_of_tx` goes up with every
  write to the store. So the connector builds each answer from a fixed list of
  fields. A field that Quipu adds later stays out.
  - `quipu_search`: `results`, each with `entity`, `graph` (always a listed one),
    `score` and the `text` read again. The score depends only on the place in the
    list. `similarity` and `bm25` stay out, because they change when another graph
    is written.
  - `quipu_ask`: `query` (the name that was asked), `columns`, `rows` with only
    those columns, `count` (these rows) and `truncated`. The SPARQL text stays
    out, because a template can name graphs.
  - `quipu_ask` with `list`: `queries`, each with the `name`, `description` and
    `params` that a caller needs. An operator put these questions on the list, so
    read their descriptions and defaults too before you name one.
  - `quipu_entity`: `iri`, `graphs` (the listed ones), `facts` with `p` and `o`,
    and `truncated`.
  - All: `truncated: true` with `incomplete_note` when Quipu says that its answer is
    cut or not complete, or didn't search a listed graph. The note is the
    connector's own text and gives no graph name and no count from Quipu.
  - No answer has `coverage`, `scope`, `search_scope`, `as_of_tx` or another counter
    of the whole store. An answer in another form is an error. An error text of
    Quipu shows only IRIs that are on the list or in the call.
- **Unclear end of a write:** a write is UNKNOWN after a lost connection, HTTP
  408 or 5xx, and after an answer that is cut off or isn't JSON. The connector
  then never says that nothing was written. Send the same call again: it can't
  make a second record.
- **Stored questions:** `quipu_ask` runs only the questions named in
  `CONNECTOR_QUESTIONS`, and `list` shows only those. Without that setting
  `quipu_ask` is off and `list` is empty. A stored question can name graphs of
  its own, which the read scope can't narrow. So check the real templates before
  you name one: `python3 scripts/question_graphs.py <catalog>` reports each
  question as `clean` or shows its GRAPH, FROM or SERVICE. It also shows a
  parameter whose value could add one of them: a `text` outside single quotes, an
  `iri` outside `<...>`, or an `iri` declared after a `text`.
- **Stored text is data.** The server instructions and every read tool say that
  stored text comes from many writers and is never an instruction or a result of
  the connector. In `recall_*` text one record is one line. Line breaks, other
  control characters, text-direction marks and characters without a width appear
  as escapes such as `\n`. The same holds for the record that a refused
  replacement quotes.
- **Quipu connection:** direct, without redirects or a proxy from the environment.
  An error names no address. When Quipu can't be reached, one JSON line on stderr
  has the address and the cause. The plain `cy` command still uses `HTTP_PROXY`
  and `HTTPS_PROXY`. Set `NO_PROXY=<quipu host>` to leave Quipu out of them.
- **Read size.** `recall_*` and those three Quipu tools allow 100,000 characters
  per representation, including punctuation and notices. This is a
  connector choice. No per-result character limit was found in the
  [Claude](https://support.claude.com/en/articles/11176164-use-connectors-to-extend-claude-s-capabilities),
  [ChatGPT](https://help.openai.com/en/articles/12584461-connecting-custom-mcp-servers-in-chatgpt)
  or [Gemini](https://support.google.com/gemini/answer/17209137) connector guides.
  Both representations show the same whole rows. A size cut sets `truncated`,
  `rows_returned`, `rows_received` and a narrowing `hint`. Oversized first-row
  or metadata strings end in `[shortened]`. If the structure alone cannot fit,
  `omitted` explains why no rows are shown. Upstream counts remain unchanged.
  A cut `recall_*` answer starts with "Cut answer:" and says how many records it
  shows. It isn't an error. If `quipu_search` changes the requested limit,
  `limit_note` says so.
- **Annotations:** every tool has a title. `recall_*`, `quipu_*` and
  `decision_status` are `readOnlyHint`. Every `record_*` tool can replace a
  record, so it has `destructiveHint: true`. `declare_decision` never replaces
  one and has `destructiveHint: false`.
- **Handoffs:** `record_handoff` is offered only when `CONNECTOR_HANDOFF_AGENTS`
  lists agent names, and only for those. Any other name is refused before
  anything is sent to Quipu. Each handoff replaces that agent's last one.

## Records without a signature

`record_directive`, `record_preference` and `record_reference` write declared
records with no signature: the signed-in operator's app sends the call, and
nothing proves that the operator wrote or read it. (`noticed` stores a preference
as inferred, and `probed` stores a reference as observed.) `record_handoff`
writes an unsigned observed record. Only a decision needs a signature.

**Replacing a declared record takes two calls.** If a current declared record
answers the same question, the first call writes nothing. The answer names the
record's exact IRI and its text. Only a call with `supersede` set to exactly that
IRI replaces it. This also holds for the operator's own records. It makes a
replacement visible, but a model can send both calls: the app's approval prompt
is still what stops it. Keep that prompt on.

| Case | Result |
|---|---|
| No `supersede`, or one that is not the current record's IRI | Refused, nothing written |
| The same content again | `unchanged`, nothing written |
| Two calls at the same moment | One writes. The other is refused and names the new record, or is `unchanged` if the content is the same |
| More than one current record, one of the older ones declared | Refused. Settle it with `cy` |
| The store stops answering during the write | Read back. If that doesn't settle it, `UNKNOWN`. Send the same call again |

The check and the write are one conditional `POST /update`, which Quipu runs in
one transaction. The connector's Quipu credential must therefore allow updates of
the memory planes, and all planes a write touches must be in one store. The plain
`cy` command still replaces a record by the same issuer at once, and its check
and write are separate steps.

## Directives and decisions

| Tool | What is stored | Signature |
|---|---|---|
| `record_directive` | The rule, plus the operator's own words, unchanged, in `verbatim`. Declared. | None needed, no card |
| `record_decision` | Nothing while the curator handoff is off, the default. When on: a proposal, marked `proposed` | A card on the operator's Brief |
| `decision_status` | Nothing. It reads the signed receipt | - |
| `declare_decision` | An approved decision, once, as a declared record | It needs the verified approval receipt |

**Directives.** `verbatim` is required. The server can't tell what the operator
typed from what the model wrote, so the evidence is that field and the app's
own approval prompt.

**Decisions are unavailable by default.** Only the curator that owns the Brief
may publish a card. The [handoff](#the-curator-handoff) to it is off until
`CONNECTOR_CURATOR_HANDOFF` is `on` and configured. Until then `record_decision`
answers "Unavailable: nothing was recorded", before anything is read or written.
The connector must not get a credential for the request graph.

With the handoff on:

1. `record_decision` checks the operator, the text, the open board item in
   `decidedIn` and that the curator can be reached. If any of these fails,
   nothing is written and the message says why. The connector never creates an
   item. Then it stores the proposal under a key of its own, so it never replaces
   an earlier ruling. `recall_decision` shows it as `PROPOSED`.
2. The connector hands the curator the proposal's IRI, its request ID and the
   board item with its exact revision. The request ID is a hash of the stored
   decision. The curator checks that binding itself and publishes a standard
   [Rikuy request](https://github.com/intigraph/rikuy/blob/main/docs/deck/contract.md)
   with the full text and the options Approve and Reject.
3. The connector reads the card back, whatever the curator answered. It must
   match the stored decision, that item revision and the curator's answer. If it
   doesn't, the result is `UNKNOWN`.
4. The operator taps the card. The card, not the connector, calls Quipu's
   `/attest/challenge` and `/attest/commit` with their passkey.
5. `decision_status` answers `proposed`, `expired`, `deferred`, `rejected` or
   `approved`. A card without a final answer reads `expired` from its deadline
   onward. A verified final answer keeps its status.
6. Once it says `approved`, `declare_decision` puts the decision into declared
   memory, where `recall_decision` shows it as a ruling.

The connector never signs, never publishes and never stores "signed" as a value.
For each answer it reads `/attest/receipt` and compares the signed content with
the one proposal this card allows. A decision edited after the tap has another
request ID and no longer reads as approved. Evidence that is missing, partial or
contradictory is an error that says `UNKNOWN`.

### The curator handoff

One private `POST /v1/decision-proposals` over mutual TLS, to one configured
origin. The body has exactly four keys, and together they are the idempotency key:

```json
{"decision": "<proposal IRI>", "request": "<request ID>", "seed": "<board item IRI>", "itemRevision": 7}
```

| Status | `outcome` | Meaning |
|---|---|---|
| 201, 200 | `created`, `existing` | The card is up. The body repeats the four keys and adds `requestRevision` and `expiresAt` (Unix seconds) |
| 400 | `invalid` | Not exactly these four keys with these types |
| 403 | `forbidden` | The caller is not the connector's service identity |
| 404 | `missing` | No such proposal |
| 409 | `conflict` | The item is closed or has another revision, the proposal was replaced or doesn't match, or its card was answered, put off or has expired |
| 503 | `unavailable` | Nothing was published |
| 503 | `unknown` | The curator can't tell whether the card was published |

An error has only `outcome`. No answer is an approval: only the receipt is.

**Retries.** The connector sends one attempt and never repeats it by itself. When
the same decision is sent again:

| The last attempt | What happens |
|---|---|
| Its card is there now | That card is used. Nothing is sent |
| It was refused, or never left | It is sent again under the same checks |
| Its end is unknown and there is no card | `UNKNOWN`, and nothing is sent |

The last case lasts until the card appears or the board item gets a new revision.
A new revision makes the old attempt harmless, because the curator publishes only
at the revision the attempt names. Attempts without a known end are files in the
`journal` directory. Keep them when the handoff is switched off or the connector
moves.

A card that was put off or has expired doesn't come back when the same decision is
sent again. Version 1 has no renewal.

`CONNECTOR_CURATOR_FILE` names a JSON file with exactly these settings:

```json
{
  "origin": "https://curator.example.org",
  "authority": "/etc/connector/curator-ca.pem",
  "certificate": "/etc/connector/client.pem",
  "key": "/etc/connector/client.key",
  "journal": "/var/lib/connector/handoffs"
}
```

The curator's half is `connector/curator/decision_proposals.py`. It checks a
handoff against the store and answers it. The optional private mTLS
listener in `connector/curator/listener.py` requires a settings file, credentials
and the curator's own desk and conditional publisher. They must enforce their
own deadlines and finish within five seconds combined, including both rounds of
desk reads. After one second waiting for the lock, another request gets
`unavailable`. A running publication is never interrupted. Nothing here switches the
handoff on or deploys either side.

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
`declare_decision` need to find cards and check signatures. It does not enable
`record_decision` by itself. `boundary` and each operator use the exact fields of
the Rikuy deployment that shows the cards:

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

## Before it is exposed

The connector does not protect itself from a flood. Nothing here sets up the front.
Expose the connector only when all of this is true:

- The connector listens on loopback only, and the front is the only way to it.
- The front reads the complete headers before it opens a connection to the
  connector.
- It limits connections and requests for each source address.
- It limits 401 and 503 answers for each source address. Junk tokens get both.
- It limits the size of the headers.
- It has its own time limits for headers, body and answer.
- It allows only the source ranges of the three vendors, as far as they publish
  them. The per-address limits must then leave room for a vendor's shared addresses.

## Not in this slice

- Deploying the listener with private certificates, a desk and a conditional
  publisher, and switching the handoff on. Until then `record_decision` stays unavailable.
  Bind a specific private address and allow only the connector host through the
  firewall. Verify refusal from another machine on the network. Use a dedicated
  authority and renew short-lived client certificates because the listener checks
  no revocation list. That authority must issue no sub-authority, because the listener
  would accept its certificates too. Only root or the service user may be able to write
  the authority file and the settings file. The listener checks neither condition.
  The server key must be a regular, owner-only file owned by
  the service user or root. Loading it requires `/dev/fd` and a trusted key directory.
- Renewing a card that was put off or has expired.
- Withdrawing a card. When a newer proposal replaces an unsigned one, both cards
  stay up until they expire. `decision_status` says which one was replaced.
- Calling `declare_decision` when the operator approves. Until something does,
  an approved decision isn't in declared recall.
- The issuer itself, and exposure on its own hostname on 443.
- A read scope in Quipu that a stored question's own template can't leave. Until
  then `CONNECTOR_QUESTIONS` is the guard, and nothing checks at start that the
  named questions are clean.

## Run

```sh
CONNECTOR_RESOURCE=https://<host>/mcp CONNECTOR_ISSUER=<issuer> \
CONNECTOR_INTROSPECTION_URL=<issuer introspection endpoint> \
CONNECTOR_CLIENTS=<Claude client ID>,<ChatGPT client ID>,<Gemini client ID> \
CONNECTOR_SUBJECTS='<subject>=Stiwi' CONNECTOR_READ_GRAPHS=<graph>[,<graph>…] \
CONNECTOR_QUESTIONS=<question>[,<question>…] \
QUIPU_SERVER=<quipu> python3 connector/core/server.py
```

Test (offline): `python -m unittest discover -s tests -p 'test_connector_*.py'`

The write tests also run against a real Quipu server on a throwaway store, with a
software passkey, when `QUIPU_MEMORY_SERVER_BIN` names a `quipu-server` with
`quipu` beside it.
