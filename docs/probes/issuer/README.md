# Issuer probe: tsidp or a thin GitHub-federated authorization server

> **Status: steps 0 and 1 done; step 2 (the Claude app sign-in) is open.**
> This is a throwaway spike with no production change. Nothing here is deployed.
> PASS needs a person to complete OAuth from the Claude app, which this record
> cannot do.

The chat-app connector is only a resource server. It needs one authorization
server that the Claude app can sign in against. There are two candidates:

- **A. tsidp**, Tailscale's OIDC/OAuth identity provider. The login is the
  tailnet identity.
- **B.** A thin authorization server that sends login to GitHub and allows one
  GitHub account id.

The decision rule is: prefer A if it passes, and build B only if A fails.

The [client comparison](clients.md) checks this choice against Claude, ChatGPT and Gemini.

## Step 0: what the Claude app requires (verified 2026-12-16)

Sources:

- [Authentication for connectors](https://claude.com/docs/connectors/building/authentication)
- [Get started with custom connectors using remote MCP](https://support.claude.com/en/articles/11175166-getting-started-with-custom-connectors-using-remote-mcp)

| Requirement | Source says |
| - | - |
| Start of sign-in | A `401` with `WWW-Authenticate: Bearer resource_metadata="…"`. A header on a `200` is ignored. |
| Protected-resource metadata | Its `resource` must equal the MCP URL exactly as entered. Claude uses only the **first** entry in `authorization_servers`. |
| Authorization-server metadata | RFC 8414 or OIDC discovery. It must be reachable from Anthropic's published egress range, not only from the user's browser. |
| Client identity, custom connector | Three choices in the add dialog: "Claude's OAuth client (CIMD)", "Automatic registration (DCR)" or "Your own OAuth client" (client ID plus an optional secret). |
| CIMD selection | Claude picks CIMD only if the metadata advertises `client_id_metadata_document_supported: true` **and** `none` in `token_endpoint_auth_methods_supported`. Otherwise it falls back to DCR. |
| Redirect URI | `https://claude.ai/api/mcp/auth_callback` covers web, Desktop, mobile and Cowork. |
| PKCE | Claude always sends `S256`. The metadata should advertise it. |
| Refresh | Claude refreshes on a `401` and up to five minutes before expiry. It requests `offline_access` when the issuer lists it. Invalid refresh tokens must get `invalid_grant`. |
| Token endpoint | Form-encoded body. 10 s limit for the code exchange, 30 s for a refresh. |

This corrects one assumption in the design detail. The **authorize** endpoint
is opened by the user's browser, not by Anthropic's cloud. Only discovery,
registration and token have to be reachable from the cloud.

## Step 0: what tsidp does off the tailnet

Pinned source: `tailscale/tsidp` at `a2a5cff0b782dc90dca3de801212dc0816854b70`
(2026-12-22). A request through Tailscale Funnel carries a
`Tailscale-Funnel-Request` header, and tsidp's `isFunnelRequest()` branches on
it. [`funnel_probe_test.go`](funnel_probe_test.go) drives tsidp's real HTTP mux
with that header. [`transcript.txt`](transcript.txt) is its output.
All six rows matched `ac61632fd213c1757a94762547be6c23ccd31bce`, including
the simulated tailnet control. See the [token comparison](../gemini/README.md#pinned-issuer-exchange)
for the refresh and verifier changes.

To reproduce:

```sh
git clone https://github.com/tailscale/tsidp && cd tsidp
git checkout a2a5cff0b782dc90dca3de801212dc0816854b70
git rev-parse HEAD
cp /path/to/camayoc/docs/probes/issuer/funnel_probe_test.go server/
go test -count=1 ./server -run TestIssuerProbeFunnel -v
```

| Row | Over Funnel (what Anthropic's cloud or an off-tailnet browser sees) | Meaning for Claude |
| - | - | - |
| discovery | `200`, **no `registration_endpoint`**, no CIMD flag, auth methods `client_secret_post` and `client_secret_basic`, S256 and `offline_access` advertised | DCR is not offered. CIMD is not offered (no flag, no `none`). |
| control | The same request from the tailnet **does** list `/register` | Row 1 is caused by Funnel, so the probe can tell the two cases apart. |
| `/register` | `401 access_denied - not available over funnel` | "Automatic registration (DCR)" **fails**. |
| `/authorize` | `401 access_denied - not allowed over funnel` | Sign-in works only from a browser that is on the tailnet. |
| `/token` | `400 invalid_grant - code not found` for a static client | Reachable. It fails on the fake code, not on the transport. |
| `/introspect` | `200 {"active":false}` | Reachable. Tokens are opaque, so the resource server has to introspect. |

More facts from reading the same source:

- **Opaque access tokens.** They are random hex with a five-minute lifetime and
  are held in memory. Introspection returns `aud` (the client id plus any
  RFC 8707 `resource`), `sub` (the numeric Tailscale user id) and `username`
  (the login name). The resource server needs its own tsidp client to call
  introspection.
- **RFC 8707.** A `resource` sent at `/token` is checked against the user's
  `tailscale.com/cap/tsidp` grant (`users`, `resources`). The ACL grant must
  name the connector URL, or the code exchange fails with `invalid resource`.
- **Refresh tokens** last 30 days and rotate on use, which is what Claude
  requires. Access and refresh tokens are **in memory only**. A tsidp restart
  signs Claude out, and signing back in needs the phone on the tailnet.
- **Tagged nodes are refused** at authorize. The phone must be a user device,
  not a tagged one.
- **Static clients** are made in tsidp's admin UI or under `/clients/`, from the
  tailnet only, with the `allow_admin_ui` capability. Their secrets persist
  under `-dir`.

## Verdict on A and B

**A as specified (tsidp with DCR, reachable from the cloud): FAILS at step 0.**
tsidp refuses registration over Funnel by design and hides the endpoint from
off-tailnet discovery. It does not support CIMD. Measured by
`funnel_probe_test.go`.

**A′ (tsidp with "Your own OAuth client"): viable, and the recommendation.**
It is still UNVERIFIED end to end until step 2 runs. It needs:

1. tsidp started with `-funnel -dir <persistent>` on its own Funnel node,
   on 443.
2. A tsidp ACL grant with `allow_admin_ui` for the operator, and
   `users: [<operator login>]` and `resources: [<connector URL>]`.
3. A static confidential client with redirect URI
   `https://claude.ai/api/mcp/auth_callback`. Its ID and secret go into Claude's
   "Your own OAuth client" fields. The secret lives in the secret store, never
   in a repository.
4. A second static client for the resource server's introspection calls.
5. The phone signs in **with Tailscale connected**, so that MagicDNS resolves
   the issuer to its tailnet address and `/authorize` is not a Funnel request.
   Claude's cloud then reaches `/token` through Funnel.

Requirement 5 doubles as a control: sign-in is possible only from a device on
the tailnet. The cost is that a re-login after a tsidp restart also needs
the tailnet.

**B (thin authorization server federated to GitHub): not needed unless A′
fails in step 2.** Signing in from anywhere would need either DCR or CIMD
served publicly, or the same static-client path. B would be a new service to
run and to secure. Its design in the parent item stands as the fallback.

The two risks that only step 2 can settle:

- The Claude mobile app opens `/authorize` in a system browser sheet. Whether
  that sheet uses the Tailscale VPN route on iOS or Android is UNVERIFIED. If
  it doesn't, the authorize step gets the Funnel `401` above.
- Whether Claude sends `resource` at `/token`. The MCP specification says it
  must, but if Claude omits it, `aud` holds only the client id. The probe
  server would then refuse with `token not bound to this resource`, which is
  visible and not a silent pass.

## Step 1: the throwaway resource server

[`connector/issuer-probe/server.py`](../../../connector/issuer-probe/server.py)
uses only the standard library and sends stateless JSON replies to POST `/mcp`.
That matches the measured request pattern of the Claude app.

- It serves RFC 9728 metadata at `/.well-known/oauth-protected-resource`, and
  at the same path with `/mcp` appended. The first `authorization_servers`
  entry is the candidate issuer.
- An unauthenticated call gets `401` with
  `WWW-Authenticate: Bearer resource_metadata="https://<host>/.well-known/oauth-protected-resource"`.
  This is acceptance A1.
- It validates tokens by RFC 7662 introspection. The token must be active,
  come from this issuer, and name this resource in `aud`.
- The subject must be on an allowlist (`sub` or `username` mapped to an
  operator label). Any other subject gets `403`. This is acceptance A2.
- If the issuer is unreachable, the call gets `503`. It is refused, never
  admitted.
- It has one tool, `echo`, with `readOnlyHint`. The tool returns the text plus
  the operator the token mapped to.

[`tests/test_issuer_probe.py`](../../../tests/test_issuer_probe.py) runs these
cases over real loopback HTTP against a fake introspection endpoint.

## Step 2: the human session (open)

Batch this with the phone acceptance session. It needs the operator, a tsidp
Funnel node and an issuer deploy, and none of these are available to an
ephemeral job.

1. Deploy tsidp as in A′, items 1 to 4, and the probe server behind its own
   Funnel hostname on 443. Use `tailscale funnel`, not `tailscale serve`.
2. Configure the probe with environment variables:
   - `PROBE_RESOURCE=https://<probe-host>/mcp`
   - `PROBE_ISSUER=https://<idp-host>`
   - `PROBE_INTROSPECTION_URL=https://<idp-host>/introspect`
   - `PROBE_CLIENT_ID=<the introspection client>`
   - `PROBE_CLIENT_SECRET_FILE=<path to its secret>`
   - `PROBE_ALLOWLIST=<numeric tailscale user id>=Stiwi`
3. From outside the tailnet, `curl -i -X POST https://<probe-host>/mcp`. Record
   the `401` header (A1).
4. In the Claude app, add a custom connector with
   `https://<probe-host>/mcp`. Choose "Your own OAuth client" and enter the
   static client. Sign in with Tailscale connected.
5. **PASS** means OAuth completes and `echo` returns `… (operator: Stiwi)`.
   Also record that a second tailnet user who is not on the allowlist gets `403`
   (A2). Record whether Tailscale had to be on, and whether `aud` held the
   connector URL.
6. Tear down the Funnel hostnames and record the result on the parent item.
