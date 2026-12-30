# Our connector against the real tsidp

> **Status: passed offline, 2026-12-30. No client has signed in.** The issuer
> code and the connector server are real. The tailnet, the three chat apps and
> Quipu are simulated.

[`connector/core/server.py`](../../../connector/core/server.py) runs unchanged as
its own process. It checks tokens issued by the HTTP handlers of
`github.com/tailscale/tsidp` at `a2a5cff0b782dc90dca3de801212dc0816854b70`.
Claude, ChatGPT and Gemini each have a static client that follows the
[documented differences](../issuer/clients.md). A fourth client is for
introspection.

## What it shows

- **The pair works** for all three apps when the app sends the exact connector
  URL as `resource` in the token request.
- **Gemini without `resource`: tsidp issues a token, and our connector refuses
  it** with 401. The audience then holds only the client ID. tsidp reads
  `resource` only in the token request, so sending it to `/authorize` alone does
  not help.
- **`resource` must match exactly.** Without `/mcp`, or with a trailing slash,
  tsidp refuses the code exchange. If the grant lists that form too, our connector
  refuses the token.
- **A wrong introspection secret is not refused**, except from an address that
  tsidp cannot name. See below.
- **After the grant is removed**, refresh is refused, but an access token that was
  already issued works until it expires, at most five minutes. Deleting the
  client stops both at once.

No case needed a change to our server.

### The introspection secret protects less than it seems

If the secret is wrong, tsidp's `identifyClient` goes on to identify the caller by
its address. Loopback passes, and so does any node that WhoIs knows. Over Funnel the
address is that of the Funnel relay, which is also a known node. We read that last
step in `tailscale.com` v1.106.4 (`ipn/ipnlocal/peerapi.go`, `ServeConn`) and
simulated it here. We did not see it on a real Funnel.

- This does not let anyone in. The caller must already hold a valid access token,
  and our connector still checks its issuer, audience, expiry and subject.
- A working connector does not prove that its secret is right. Compare the secret
  itself.
- Our connector cannot detect this, because tsidp answers `active: true`.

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
the probe was asked to cover, and 7 is the subject format.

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
| 4 Issuer stopped | - | - | 401 | 0 | connector: the token could not be verified |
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

Every 401 and 403 carried `WWW-Authenticate` with the `resource_metadata` address,
so an app can find the issuer again and refresh.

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
With our audience check or our subject check switched off in a scratch copy, it
exits with 1.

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
