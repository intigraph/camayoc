# Gemini custom app checklist

**Live acceptance open.** The [offline test](../../../tests/test_connector_gemini.py)
uses the [existing connector](../../../connector/core/README.md) on loopback.
It simulates issuer introspection. It cannot prove that Google accepts discovery,
completes OAuth, loads the tools or invokes them on either device.

## Reproduce offline

With a compatible local quipu-server and its sibling quipu CLI, run from the repository root.

```sh
QUIPU_MEMORY_SERVER_BIN="$(command -v quipu-server)" \
  uv run --frozen --python 3.11 --group review python -m pytest -q -rs tests/test_connector_gemini.py
```

Require two passes. Without the memory server the scratch session skips and
only the HTTP boundary is covered. The scratch fixture uses a disposable
store and test curator. A configured curator and human signing path are
separate prerequisites for real decision proposals.

### Pinned issuer exchange

**Passed offline** with Go 1.27.5 and Python 3 OAuthLib 3.3.1. Supply a local
Git checkout containing `github.com/tailscale/tsidp` commit
`a2a5cff0b782dc90dca3de801212dc0816854b70` and a file proxy containing the
server test dependencies from its go.mod and go.sum. Run from the repository
root with OAuthLib importable by `python3 -I`.

```sh
docs/probes/gemini/run.sh /path/to/tsidp "$(go env GOMODCACHE)/cache/download"
```

The runner exports the pinned tree into scratch space and uses disposable
module and build caches. Go reads only the file proxy with the pinned module
files read-only. Checksum database lookups and toolchain downloads are disabled.

The [probe](gemini_probe_test.go) uses tsidp's own test signer and synthetic
WhoIs response with a single user and MCP resource grant. The
[OAuthLib client](client.py) passes requests and responses through pipes.
The real server mux handles tailnet browser requests and Basic-authenticated
token requests with the Funnel marker. No listener, relay or MCP call is needed.

| Case | Authorization | Token exchange |
| --- | --- | --- |
| Changed callback | 400 invalid_request without Location | No exchange |
| Matching callback and S256 verifier | 302 | 200 Bearer with exact MCP resource |
| Changed verifier | 302 | 400 invalid_grant, code verification failed |
| Changed exchange redirect | 302 | 400 invalid_request, redirect_uri mismatch |

Each 302 returned a distinct code and matching state to the exact synthetic
callback. The four cases above were unchanged from
`ac61632fd213c1757a94762547be6c23ccd31bce`. Google discovery and relay
behavior remain open.

The same probe also checked three token requests on both revisions.
The refresh requests omit `resource` to exercise the inherited grant.
The first uses the matching callback exchange's refresh token. The second
uses the rotated token after removing the synthetic user's grant from WhoIs.

| Token request | ac61632f | a2a5cff0 |
| --- | --- | --- |
| Refresh while still allowed | 200 | 200 with the exact MCP resource |
| Refresh after revocation | 200 | 400 invalid_grant, previously granted resources are no longer authorized |
| Verifier after a 302 without a challenge | 200 | 400 invalid_grant, code_verifier sent but no code_challenge was used |

To reproduce the negative control, change only the runner's `pin` in a
scratch copy of this directory to the earlier revision. Expect the last two
rows to fail the current assertions.

## Before a human connects

- [ ] Obtain explicit approval for exposure, account linking and the test data.
  Keep credentials in approved secret storage. Use no public listing.
- [ ] Check [Gemini Apps eligibility and setup](https://support.google.com/gemini/answer/17209137?hl=en).
  Use a US adult's personal Google Account, English and History enabled.
  Work and school accounts are excluded. Review data retention before proceeding.
- [ ] Verify an unauthenticated POST returns 401 with a Bearer metadata link.
  Follow it and check the exact HTTPS MCP URL including path and trailing slash
  against `resource`, and the intended issuer against `authorization_servers`.
- [ ] Review the [issuer transcript](../issuer/transcript.txt) and
  [probe analysis](../issuer/README.md). In that tsidp configuration Funnel
  hides registration and refuses both registration and authorization.
  The user's browser must reach authorization on the tailnet from an eligible
  user device. Google needs reachable discovery and token endpoints.
  The fake code produced 400 invalid_grant, proving reachability alone.

## Web setup and OAuth checkpoints

1. On a computer open [Gemini](https://gemini.google.com/), Settings,
   Connected Apps (possibly under Personal Intelligence), Custom apps.
   Choose Add a custom app and enter the exact MCP URL.
2. For an issuer without dynamic registration, Google's help offers Advanced
   features, Show more. Use a dedicated static client ID and secret there.
   Keep the connector's introspection client separate. The
   [Google OAuth guide](https://developers.google.com/connected-apps/mcp/oauth)
   also warns that Gemini requires a discovery `registration_endpoint`.
   If setup stops there, record a discovery incompatibility and stop.
   Static fallback against this issuer remains unverified.
3. Verify the exact Google-provided redirect URI before registration and
   consent. The guide lists Google relay families including
   `https://oauth-redirect.googleusercontent.com/r/…` and `/a/…`.
   Never register a wildcard, a guessed suffix or another app's callback.
   If the exact URI is unavailable, stop. Select Next and follow sign-in.
   Check client binding, state round trip, S256 challenge and return of the
   code to Google's relay. The connector receives no authorization code.
4. Confirm a backend POST to the issuer's token endpoint with the matching
   redirect, authorization code, PKCE verifier and supported client authentication
   (the probe advertises client_secret_basic and client_secret_post).
   Check the exact MCP URL is granted and sent as `resource` at exchange.
   Google's actual method and resource parameter remain unknown.
   Confirm refresh after expiry separately.
5. Verify introspection reports active, matching issuer, future expiry,
   allowlisted subject and MCP URL in `aud`. A client ID alone yields 401.
   A different account yields 403. The connector enforces operator identity
   and graph limits. This test establishes no per-tool OAuth scope grant.

### If consent stalls

The [Gemini Spark report and replies](https://discuss.ai.google.dev/t/gemini-spark-custom-mcp-oauth-stops-after-302-callback-and-never-calls-token/177327)
describe a 302 after consent with no token POST. A responder observed a
browser CSP form-action block on a later relay hop. That cause is unconfirmed
for the original report and for this connector. Check browser navigation and
CSP errors, exact callback matching and state continuity before diagnosing
token rejection. Preserve policy. Record only stage, time, status and sanitized
error class. Exclude redirect queries, headers, codes, state, verifiers and tokens.

## Live proof after approval

- [ ] On web, select the app with @. Confirm initialization and tool listing.
  Recall a seeded decision by topic and compare the expected text and IRI.
- [ ] Verify an unauthorized write fails without mutation. With the approved
  operator record a synthetic chat preference and recall that exact value.
  Confirm a different author is refused.
- [ ] For an eligible open test item check that record_decision produces a card,
  decision_status stays proposed and unsigned, and premature declaration fails.
  Leave signing to the human via the separate approval flow.
- [ ] On mobile with the same account select the connected app and repeat
  recall of the known record and preference. Setup is web-only.
  Record web and mobile outcomes separately, then disconnect and revoke
  the test link in Connected Apps when finished.
