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

## Not in this slice

- Decision and directive write semantics: a decision lands proposed, gets a
  brief card and is signed through the attest gateway.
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

Test (offline): `python -m unittest discover -s tests -p test_connector_core.py`
