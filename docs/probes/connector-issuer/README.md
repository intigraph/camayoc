# Our connector against the real tsidp

> **Status: passed offline, 2026-12-30. No client has signed in.** The issuer
> code and the connector server are real. The tailnet, the three chat apps and
> Quipu are simulated.

[`connector/core/server.py`](../../../connector/core/server.py) runs unchanged as
its own process. It checks tokens issued by the HTTP handlers of
`github.com/tailscale/tsidp` at `a2a5cff0b782dc90dca3de801212dc0816854b70`.
Claude, ChatGPT and Gemini each have a static client that follows the
[documented differences](../issuer/clients.md). Their client IDs are in
`CONNECTOR_CLIENTS`. A fourth client is for introspection.

## What it shows

- **The pair works** for all three apps when the app sends the exact connector
  URL as `resource` in the token request.
- **Gemini without `resource`: tsidp issues a token, and our connector refuses
  it** with 401. The audience then holds only the client ID. tsidp reads
  `resource` only in the token request, so sending it to `/authorize` alone does
  not help.
- **Another client of the same issuer is refused** with 403, although tsidp gives it
  a token for our resource and the user is the operator.
- **Requiring the scope `openid` refuses Claude**, which by its documentation asks
  only for `offline_access`. Leave `CONNECTOR_SCOPE` unset.
- **`resource` must match exactly.** Without `/mcp`, or with a trailing slash,
  tsidp refuses the code exchange. If the grant lists that form too, our connector
  refuses the token.
- **A wrong introspection secret is not refused**, except from an address that
  tsidp cannot name. See below.
- **A wrong client secret at `/token` is refused on every path**, for the code
  exchange and for the refresh. See below.
- **After the grant is removed**, refresh is refused, but an access token that was
  already issued works until it expires, at most five minutes. Deleting the
  client stops both at once.

### The introspection secret protects less than it seems

If the secret is wrong, tsidp's `identifyClient` goes on to identify the caller by
its address. Loopback passes, and so does any node that WhoIs knows. Over Funnel the
address is that of the Funnel relay, which is also a known node. We read that last
step in `tailscale.com` v1.106.4 (`ipn/ipnlocal/peerapi.go`, `ServeConn`) and
simulated it here. We did not see it on a real Funnel.

- This does not let anyone in. The caller must already hold a valid access token,
  and our connector still checks its issuer, audience, client, times and subject.
- A working connector does not prove that its secret is right. Compare the secret
  itself.
- Our connector cannot detect this, because tsidp answers `active: true`.

### The client secret at `/token` is checked strictly

These are two separate checks in tsidp. `/introspect` falls back to the caller's
address, as described above. `/token` calls `allowRelyingParty`, which needs the
exact ID and secret of the client that the code or refresh token belongs to, and has
no fallback. So the static clients of the chat apps are protected by their secret,
also over Funnel, the tailnet and loopback. The [second table](#client-secret-at-token)
shows both kinds of token request.

**A refused attempt uses up the code or the refresh token.** tsidp deletes it before
it checks the client, so the same request with the right secret then gets 400
`invalid_grant`. For the user this means:

- If the app was set up with a wrong secret, correcting it is not enough. The user
  must also sign in again.
- Someone who holds a user's refresh token but not the secret gets no access, but can
  end that user's connection.

The status alone does not identify the cause. A wrong or missing secret gets 401, and
another client's ID gets 400. The error code is `invalid_client` for both.

### Finding the number for `CONNECTOR_SUBJECTS`

tsidp's introspection returns the tailnet user ID as plain digits. The operator can
read it without signing in to the connector. On the operator's own untagged device:

```sh
tailscale status --json | jq .Self.UserID
```

`tailscale whois --json <device address>` shows the same number as
`.UserProfile.ID`. We read both fields in the Tailscale source and ran neither
command. On a tagged device the number is not the operator's.

- Use the digits only. tsidp's ID token and log write `userid:<number>`, and that
  form gets 403.
- Copy every digit. The probe uses an ID above 2^53, which some JSON tools round.

## Results

`-` means that the request was not part of the case. Each `/mcp` entry stands for
`initialize`, `tools/list` and one `quipu_search`, which all got that status. A read
counts only if it reached the stub Quipu. The numbers follow the list of cases that
the probe was asked to cover. 7 is the subject format, and 8 is the client and the
scope.

| Case | `/authorize` | Token request | `/mcp` | Reads at Quipu | Answer |
| --- | --- | --- | --- | --- | --- |
| 1 Claude, Basic secret | 302 | 200 | 200 | 1 | read works |
| 1 Claude, secret in form | 302 | 200 | 200 | 1 | read works |
| 1 ChatGPT, secret in form | 302 | 200 | 200 | 1 | read works |
| 1 ChatGPT, Basic secret | 302 | 200 | 200 | 1 | read works |
| 2 Gemini, `resource` in both requests | 302 | 200 | 200 | 1 | read works |
| 2 Gemini, no `resource` | 302 | 200 | 401 | 0 | connector: the token is not for this resource |
| 2 Gemini, `resource` at `/authorize` only | 302 | 200 | 401 | 0 | connector: the token is not for this resource |
| 3 `resource` with no path | 302 | 400 | - | 0 | tsidp: invalid_request - invalid resource |
| 3 `resource` with only `/` as path | 302 | 400 | - | 0 | tsidp: invalid_request - invalid resource |
| 3 `resource` with `/mcp/` | 302 | 400 | - | 0 | tsidp: invalid_request - invalid resource |
| 3 `resource` with no path, and the grant lists it | 302 | 200 | 401 | 0 | connector: the token is not for this resource |
| 3 `resource` with only `/` as path, and the grant lists it | 302 | 200 | 401 | 0 | connector: the token is not for this resource |
| 3 `resource` with `/mcp/`, and the grant lists it | 302 | 200 | 401 | 0 | connector: the token is not for this resource |
| 3 Good token, app calls `/mcp/` | - | - | 404 | 0 | connector: not found |
| 4 Token for another resource | 302 | 200 | 401 | 0 | connector: the token is not for this resource |
| 4 Unknown user without a grant | 302 | 400 | - | 0 | tsidp: invalid_request - invalid resource |
| 4 Unknown user with a grant | 302 | 200 | 403 | 0 | connector: this account is not an operator of this connector |
| 4 Made-up token | - | - | 401 | 0 | connector: the token is not active |
| 4 Right introspection secret, over Funnel | - | - | 200 | 1 | read works |
| 4 **Wrong** introspection secret, over Funnel | - | - | 200 | 1 | read works |
| 4 Right introspection secret, over the tailnet | - | - | 200 | 1 | read works |
| 4 **Wrong** introspection secret, over the tailnet | - | - | 200 | 1 | read works |
| 4 Right introspection secret, over loopback | - | - | 200 | 1 | read works |
| 4 **Wrong** introspection secret, over loopback | - | - | 200 | 1 | read works |
| 4 Right introspection secret, over an address tsidp cannot name | - | - | 200 | 1 | read works |
| 4 **Wrong** introspection secret, over an address tsidp cannot name | - | - | 401 | 0 | connector: the token is not active |
| 4 Issuer stopped | - | - | 503 | 0 | Issuer unavailable. Please retry. |
| 5 Claude refreshes, with `resource` | - | 200 | 200 | 1 | read works |
| 5 The used refresh token again | - | 400 | - | 0 | tsidp: invalid_grant - invalid refresh token |
| 5 ChatGPT refreshes, with `resource` | - | 200 | 200 | 1 | read works |
| 5 Gemini refreshes, without `resource` | - | 200 | 200 | 1 | read works |
| 5 Grant removed, access token not expired | - | - | 200 | 1 | read works |
| 5 Grant removed, refresh without `resource` | - | 400 | - | 0 | tsidp: invalid_grant - previously granted resources are no longer authorized |
| 5 Grant removed, refresh with `resource` | - | 400 | - | 0 | tsidp: invalid_request - resource validation failed |
| 5 Grant restored, that refresh token again | - | 400 | - | 0 | tsidp: invalid_grant - invalid refresh token |
| 5 Client deleted, access token not expired | - | - | 401 | 0 | connector: the token is not active |
| 5 Client deleted, refresh | - | 400 | - | 0 | tsidp: invalid_grant - invalid refresh token |
| 6 Access token before expiry | - | - | 200 | 1 | read works |
| 6 The same token after expiry | - | - | 401 | 0 | connector: the token is not active |
| 6 Claude refreshes after that 401 | - | 200 | 200 | 1 | read works |
| 7 `CONNECTOR_SUBJECTS` holds `userid:<number>` | - | - | 403 | 0 | connector: this account is not an operator of this connector |
| 8 An app that `CONNECTOR_CLIENTS` does not list | 302 | 200 | 403 | 0 | connector: this app is not allowed to use this connector |
| 8 `CONNECTOR_SCOPE` is `openid`, Claude | 302 | 200 | 403 | 0 | connector: the token does not have the required scope |
| 8 `CONNECTOR_SCOPE` is `openid`, ChatGPT | 302 | 200 | 200 | 1 | read works |
| 8 `CONNECTOR_SCOPE` is `openid`, Gemini | 302 | 200 | 200 | 1 | read works |

Every 401 and 403 from our connector carried `WWW-Authenticate` with the
`resource_metadata` address, so an app can find the issuer again and refresh.
With the issuer stopped, all three calls returned the same 503 answer with
`Retry-After` and no `WWW-Authenticate`. The app can retry with the same token.

### Client secret at `/token`

Every attempt had its own new code or refresh token. The wrong secret differs from
the right one only in its last character. The last column is the answer when the same
code or refresh token was sent again with the right secret. No refusal contained a
token, only `error` and `error_description`.

| Token request | Client sends | In | Over Funnel | Over the tailnet | Over loopback | Over an address tsidp cannot name | Reads at Quipu | Then the right secret |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Code exchange | Right secret | Basic header | 200, read works | 200, read works | 200, read works | 200, read works | 4 | 400 invalid_grant |
| Code exchange | Right secret | form | 200, read works | 200, read works | 200, read works | 200, read works | 4 | 400 invalid_grant |
| Code exchange | **Wrong** secret | Basic header | 401 invalid_client | 401 invalid_client | 401 invalid_client | 401 invalid_client | 0 | 400 invalid_grant |
| Code exchange | **Wrong** secret | form | 401 invalid_client | 401 invalid_client | 401 invalid_client | 401 invalid_client | 0 | 400 invalid_grant |
| Code exchange | Only its ID, no secret | Basic header | 401 invalid_client | 401 invalid_client | 401 invalid_client | 401 invalid_client | 0 | 400 invalid_grant |
| Code exchange | Only its ID, no secret | form | 401 invalid_client | 401 invalid_client | 401 invalid_client | 401 invalid_client | 0 | 400 invalid_grant |
| Code exchange | ID and secret of another client | Basic header | 400 invalid_client | 400 invalid_client | 400 invalid_client | 400 invalid_client | 0 | 400 invalid_grant |
| Code exchange | ID and secret of another client | form | 400 invalid_client | 400 invalid_client | 400 invalid_client | 400 invalid_client | 0 | 400 invalid_grant |
| Refresh | Right secret | Basic header | 200, read works | 200, read works | 200, read works | 200, read works | 4 | 400 invalid_grant |
| Refresh | Right secret | form | 200, read works | 200, read works | 200, read works | 200, read works | 4 | 400 invalid_grant |
| Refresh | **Wrong** secret | Basic header | 401 invalid_client | 401 invalid_client | 401 invalid_client | 401 invalid_client | 0 | 400 invalid_grant |
| Refresh | **Wrong** secret | form | 401 invalid_client | 401 invalid_client | 401 invalid_client | 401 invalid_client | 0 | 400 invalid_grant |
| Refresh | Only its ID, no secret | Basic header | 401 invalid_client | 401 invalid_client | 401 invalid_client | 401 invalid_client | 0 | 400 invalid_grant |
| Refresh | Only its ID, no secret | form | 401 invalid_client | 401 invalid_client | 401 invalid_client | 401 invalid_client | 0 | 400 invalid_grant |
| Refresh | ID and secret of another client | Basic header | 400 invalid_client | 400 invalid_client | 400 invalid_client | 400 invalid_client | 0 | 400 invalid_grant |
| Refresh | ID and secret of another client | form | 400 invalid_client | 400 invalid_client | 400 invalid_client | 400 invalid_client | 0 | 400 invalid_grant |

### Refusals and apps

Two details of tsidp's refusals can matter to an app:

- A refresh that sends `resource` after the grant is removed gets
  `invalid_request`. Without `resource` it gets `invalid_grant`, the code that
  [Claude expects](../issuer/clients.md#claude) when a refresh token is no longer
  valid.
- Any failed refresh uses up the refresh token, so the user must sign in again even
  if the grant comes back. Refusals are labelled `text/plain`, and the body is JSON
  only if the request accepts `application/json`.

## Reproduce

You need Go 1.27.5, Python 3, a local Git checkout of tsidp that contains the
commit above, and a file proxy with its modules. From the repository root:

```sh
docs/probes/connector-issuer/run.sh /path/to/tsidp "$(go env GOMODCACHE)/cache/download"
```

To fill the module cache first, run `go mod download` in the tsidp checkout at that
commit. After that no network is needed. The run also passes in a network namespace
that has only loopback.

[`run.sh`](run.sh) builds tsidp in scratch space with
[`issuer_test.go`](issuer_test.go) added. [`probe.py`](probe.py) then starts the
processes, prints the table and exits with 1 if a row differs from what it expects.
With our audience, subject or client check switched off in a scratch copy, it
exits with 1. It also does so if tsidp's comparison of the client secret in
`allowRelyingParty` is switched off: the wrong secret then gets tokens that work.

## Limits

- **Not in the normal test suite.** It needs a second Go toolchain and about 270 MB
  of modules. No skipped test stands in for it. Run it again when the tsidp commit or
  the connector's token check changes.
- **The apps are ours.** They follow the vendors' documentation. Whether Gemini sends
  `resource`, and how Claude sends its client secret, is still unknown. The probe
  sends no `Origin` header. Our connector accepts only Claude's origins by default,
  so a different one would get 403.
- **The tailnet is simulated.** WhoIs answers from a table, and each listener reports
  the address of one network path. There is no TLS, real Funnel or access policy.
- **Expiry is simulated** by moving the token's end time into the past. tsidp's
  own check then refuses it.
