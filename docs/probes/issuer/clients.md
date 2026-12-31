# One issuer for Claude, ChatGPT and Gemini

> **Status: desk check of public documentation, 2026-12-30. No client has signed
> in.** PASS below means "the documented rules are met". It does not mean
> "seen working".

**Answer.** Choose **A′**: tsidp with one static client per vendor, over
Tailscale Funnel, with no extra metadata front.

| Does A′ serve | On paper | Why |
| - | - | - |
| Claude | **Yes** | A user-supplied OAuth client is documented, and tsidp meets every other row. |
| ChatGPT | **Yes** | A predefined OAuth client is documented, and tsidp meets every other row. |
| Gemini | **Unknown** | Google's pages disagree on whether discovery must contain `registration_endpoint`. They are silent on `resource`, which our connector needs. |

A′, B and the tsidp measurements are defined in the [issuer probe](README.md).

## Requirements by client

Codes such as C1 point to the exact sentences under [Evidence](#evidence).
UNKNOWN means that the vendor's pages are silent or contradict each other.

| Requirement | Claude (custom connector) | ChatGPT (custom MCP server) | Gemini (custom app) | tsidp over Funnel |
| - | - | - | - | - |
| Static client | Yes (C1) | Yes (O1). Where the custom-server dialog asks for it: UNKNOWN (O2) | Yes (G1, G2) | Yes |
| DCR | Yes (C1) | Yes (O1) | Yes (G1) | No, `401` |
| CIMD | Yes, needs the flag and `none` (C2) | Yes (O1) | UNKNOWN. G3 says it does not replace `registration_endpoint`. G4 describes it as an option. | No |
| `registration_endpoint` must be present | No, with your own client (C3) | No, only for DCR (O3) | **UNKNOWN**: G2 says no, G3 says yes | Absent |
| Redirect address | One fixed URL (C4) | `https://chatgpt.com/connector/oauth/{callback_id}`, because tsidp sends no `iss` (O4) | App-specific, on Google's relay (G5) | Exact match only |
| Redirect known in advance | Yes (C4) | After the connection is created, from its management page (O4) | UNKNOWN. The developer console shows it (G5). The Gemini help page does not mention it. | Editable later in the admin UI |
| PKCE | S256 always (C5) | S256, and it must be advertised (O5) | Required (G6). The guide says "usually" SHA256. | Advertises `plain` and `S256`, checks the verifier |
| Token endpoint authentication | Secret optional (C6). Basic or form body: UNKNOWN | `none`, `client_secret_post` or `client_secret_basic` (O6) | ID and secret as request parameters (G7) | `client_secret_post` or `client_secret_basic`. A secret is mandatory. |
| `resource` parameter | Sent at authorization and token (C7) | Sent at authorization and token (O7) | **UNKNOWN**: no page mentions it | Read only at `/token`, and must be in the user's grant |
| Scopes it asks for | `offline_access` (C11) | `openid email profile`, and `offline_access` for refresh (O12, O8) | **UNKNOWN**: the operator's configuration (G15) | Knows these four. Without a `scope` it grants `openid`. |
| Refresh | On `401` and before expiry. Expects `invalid_grant` on failure (C8) | Needs refresh tokens. Look for `offline_access` (O8). Rotation is allowed (O9) | Optional but advised (G8). **UNKNOWN** on rotation: G9 forbids it, G10 allows it | Always issued, 30 days, **rotates on every use** |

### Scopes

Our connector names no scope in its 401 or its metadata, so each app decides:

- **Claude** then adds only `offline_access`, which tsidp lists (C11). Its token
  has no `openid`.
- **ChatGPT** asks for the OpenID scopes that tsidp lists (O12).
- **Gemini** asks for default scopes from a configuration (G15). Whether the custom
  app dialog has such a field is UNKNOWN. If it sends none, tsidp grants `openid`.

So no scope is sure to be in all three tokens. The client ID tells the apps apart,
not the scope. What the apps really send is still to be seen in a live session.

### Who has to reach what

| Endpoint | Claude | ChatGPT | Gemini | Over Funnel |
| - | - | - | - | - |
| Connector and its resource metadata | Cloud (C9) | Cloud (O10) | Cloud (G11) | Needs its own public host |
| Issuer discovery | Cloud (C9) | Cloud, by O10. Not stated per endpoint. | Cloud (G12) | Works |
| `/authorize` | Browser | Browser (O11) | Browser (G13) | Refused, so the browser must be on the tailnet |
| `/token` | Cloud | Cloud. Not stated per endpoint. | Cloud (G14) | Works |
| `/register` | Not used with a static client | Not used with a static client | Not used with a static client, unless G3 holds | Refused |
| `/introspect` | Never. Only our connector calls it. | Never | Never | Works |

Whether any vendor also tests `/authorize` from its cloud is UNKNOWN. Such a
test would see tsidp's Funnel `401`.

## The three designs

Each verdict is against the documented rows only.

| Design | Claude | ChatGPT | Gemini |
| - | - | - | - |
| **A′** as it stands | **PASS**: static client | **PASS**: static client | **UNKNOWN**: `registration_endpoint`, then `resource`, then refresh rotation |
| **A′ + public metadata front** | **PASS**, but the front adds nothing | **PASS**, but the front adds nothing | **FAIL**: `registration_endpoint` cannot be both honest and safe |
| **B**, thin GitHub-federated server | **PASS** if built to the table | **PASS** if built to the table | **PASS** if built to the table. It is not built, and see the [relay reports](#user-reports-on-gemini). |

### Why not the front

Claude and ChatGPT need nothing that tsidp leaves out. For Gemini, the one field
a front could add is `registration_endpoint`, and there are three ways to do it:

1. **Advertise it without a working endpoint.** That is dishonest, and any client
   that tries registration breaks.
2. **Advertise one that refuses strangers.** No vendor page offers a way to enter
   a registration credential, so it would fail for every real client.
3. **Forward it to tsidp's `/register`.** This works, but it is unsafe. tsidp's
   `/authorize` has no consent page. It redirects with a code as soon as it
   recognizes the tailnet user. With open registration, a stranger could register
   a callback of their own and send the operator a link. One click would give the
   stranger the operator's token. This comes from reading `authorize.go` and
   `clients.go` at the pinned commit. It was not run.

Tailscale's refusal to register over Funnel closes that hole. A static client
keeps it closed, because the callback is fixed and the secret is needed at
`/token`. A front that adds its own consent page and tokens is no longer a front.
It is B.

### What B would have to do

- Offer real registration with a consent page that names the redirect host.
- Accept a public `/authorize`, so sign-in no longer needs the tailnet.
- Rotate refresh tokens for public clients, as Claude asks (C10), but not for
  Google's client (G9).
- Bind every token to the one connector URL, even if the client sends no
  `resource`.

## Recommendation: A′, without a front

B is the only design that passes all three on paper, but it is still the wrong
first step:

- **Gemini's first unknown is cheap to settle.** One setup attempt shows whether
  Google accepts discovery without `registration_endpoint`. B means building an
  internet-facing authorization server to avoid asking.
- **B might not fix Gemini.** Users report failures after sign-in with working
  registration too.
- **Little setup is wasted.** The connector needs its public host in either
  design. Moving to B would discard only the tsidp node, its grant and its static
  clients.

**Move to B only if** Gemini is required and the live session shows that it fails
on `registration_endpoint`, `resource` or refresh rotation. If it fails in
Google's relay instead, B would not help.

### What A′ costs to run and secure

| Item | Cost |
| - | - |
| Service | One tsidp node with a persistent state directory and Funnel on 443. No code of ours. Its own README calls it experimental. |
| Network policy | One grant that names the operator and the connector URL. Only the operator gets the admin UI. Do not grant `allow_dcr`. |
| Clients | Four static clients: one per vendor, plus one for the connector's introspection. Deleting one signs out that vendor alone. |
| Secrets | Three are held by the vendors and one by the connector. Keep our copies in the secret store. |
| Sign-in | Needs a browser on the tailnet, on an untagged user device. |
| Restart | Tokens are in memory, so a restart signs out all three vendors. |
| Short tokens | Access tokens last five minutes, so refresh and rotation happen often. A lost refresh reply means a new sign-in. |
| Version | Review an upgrade from the pinned commit to `a2a5cff` (2026-12-22) first. It rechecks the resource grant on every refresh and rejects a PKCE downgrade. |

The existing rules stay as they are: one operator identity, an allowlist in the
connector, refusal when the issuer is unreachable, and no change to shared
authentication policy. If Gemini sends no `resource`, the connector refuses the
token. Do not loosen the audience check to get past that.

## What only a live session can settle

Do them in this order, and stop a client at its first failure.

1. **Claude.** Does sign-in complete with the static client? If the phone's
   sign-in sheet bypasses the tailnet, retry from a computer on the tailnet, then
   check whether the phone can use the connector. Claude's documentation already
   answers one risk left open in the issuer probe: Claude does send `resource` at
   the token request (C7).
2. **ChatGPT.** Does the custom-server dialog accept a client ID and secret? Does
   the management page show the callback before the first sign-in? Is the
   operator's plan eligible? The [ChatGPT checklist](../chatgpt/README.md) covers
   plans.
3. **Gemini.** In order:
   - Does setup accept discovery without `registration_endpoint`?
   - Where is the exact redirect address shown? Never register a wildcard or a
     guess.
   - Does Google's relay finish and call `/token`?
   - Does the token request carry `resource`?
   - Does the link survive several refreshes, given that tsidp rotates?

## Evidence

All pages were read on 2026-12-30. Quotes are exact, with link markup removed.

### Claude

Pages: [authentication][c-auth], [troubleshooting][c-trouble],
[custom connector help][c-help].

| Code | Page | Sentence |
| - | - | - |
| C1 | authentication | "Claude identifies itself to your authorization server in one of three ways: with the Client ID Metadata Document that Anthropic hosts for it, through Dynamic Client Registration, or with an OAuth client ID the customer registered with you and enters in the dialog." |
| C2 | authentication | "Claude normally selects CIMD only when your authorization server metadata advertises both `"client_id_metadata_document_supported": true` and `"none"` in `token_endpoint_auth_methods_supported`, and otherwise falls back to DCR." |
| C3 | troubleshooting | "Whichever metadata document resolves should advertise a `registration_endpoint` (DCR), `"client_id_metadata_document_supported": true` (CIMD), or you should be using pre-registered credentials." |
| C4 | custom connector help | "Enter the client ID, and the client secret if the server issued one, and register `https://claude.ai/api/mcp/auth_callback` as the redirect URL for that client." |
| C5 | authentication | "Claude includes a PKCE `code_challenge` with `code_challenge_method=S256` on every authorization request, regardless of which registration mechanism it uses." |
| C6 | authentication | "the secret is optional in the dialog, so customers need one only if your authorization server requires confidential-client authentication" |
| C7 | troubleshooting | "Claude sends the RFC 8707 `resource` parameter on authorization and token requests, set to the canonical form of your MCP server URL, including any path component." |
| C8 | authentication | "Claude refreshes tokens reactively on a `401` response, and proactively up to five minutes before the stored expiry." and "Return RFC 6749-compliant error codes when a refresh token is no longer valid: `invalid_grant`, not `invalid_request` or a custom code" |
| C9 | authentication | "Discovery requests to the authorization server come from the same IP range as requests to your MCP server" |
| C10 | authentication | "Rotate refresh tokens for public-client connections." |
| C11 | authentication | "To control which scopes Claude requests, include a `scope` parameter in the `WWW-Authenticate` header on your `401` response. If you don't, Claude requests the scopes your protected resource metadata advertises in `scopes_supported`. Claude also appends `offline_access` when your authorization server metadata lists it in `scopes_supported`, to obtain a refresh token." |

### ChatGPT

Pages: [authentication][o-auth], [connect and test][o-connect],
[custom MCP help][o-help], [Secure MCP Tunnel][o-tunnel].

| Code | Page | Sentence |
| - | - | - |
| O1 | authentication | "Supported clients use Client ID Metadata Documents (CIMD), dynamic client registration (DCR), predefined OAuth clients, and PKCE." |
| O2 | custom MCP help | "Configure authentication for your server." The page does not list the fields. |
| O3 | authentication | "`registration_endpoint`: include this when you support dynamic client registration (DCR)" |
| O4 | authentication | "Copy the exact production redirect URI shown in the MCP server's management page into your authorization server's allowlist." and "If your authorization server does not meet the issuer identification requirements above, ChatGPT uses the callback-ID-specific redirect URI `https://chatgpt.com/connector/oauth/{callback_id}`." |
| O5 | authentication | "MCP servers are unsupported when their authorization server metadata omits this field or does not advertise `S256`" |
| O6 | authentication | "Other OAuth clients commonly use `none`, `client_secret_post`, or `client_secret_basic`." |
| O7 | authentication | "Expect ChatGPT to append `resource=https%3A%2F%2Fyour-mcp.example.com` to both the authorization and token requests." |
| O8 | custom MCP help | "If OAuth is configured without offline_access, ChatGPT may lose access after the original authorization expires because refresh-token renewal may be unavailable, and users may need to reauthenticate." |
| O9 | authentication | "Access and refresh tokens can still expire or rotate normally." |
| O10 | connect and test; tunnel | "The MCP server is reachable through a public HTTPS endpoint or Secure MCP Tunnel." and, on the authorization server, "If it is unreachable from the public internet and from the `tunnel-client` host, the OAuth flow can still fail even when the MCP server is reachable." |
| O11 | authentication | "ChatGPT and Codex record the selected metadata `issuer` before redirecting the user and check the returned `iss` before exchanging the authorization code." |
| O12 | authentication | "If your provider advertises OIDC scopes (for example, `openid`, `email`, `profile`) in `scopes_supported` of its `.well-known/oauth-authorization-server` or `.well-known/openid-configuration` document, ChatGPT requests those scopes by default during the OAuth flow." |

### Gemini

Pages: [OAuth guide][g-oauth], [Gemini help][g-help],
[registration troubleshooting][g-trouble], [Developer Mode][g-dev],
[account linking][g-al] and its [endpoint reference][g-api]. The troubleshooting
page describes the developer console, not the Gemini app's own dialog. The OAuth
guide links the two account-linking pages as configuration requirements.

| Code | Page | Sentence |
| - | - | - |
| G1 | Gemini help | "If the server doesn’t support Dynamic Client Registration, next to “Advanced features,” click Show more, then enter your credentials." |
| G2 | OAuth guide; Developer Mode | "You must provide a registration endpoint in your metadata, or input client id/secret directly in the Play Console UI." and "Manual Client Registration: Lets you provide a pre-registered Client ID and Client Secret manually." |
| G3 | OAuth guide | "Even if your server supports Client ID Metadata Documents, the Gemini app (acting as the OAuth client connecting to your server) currently requires a dedicated registration_endpoint to be present in the discovery JSON." |
| G4 | troubleshooting | "If your OAuth provider does not support CIMD or RFC 7591 DCR, select Pre-registered (for user-delegated OAuth) or Machine-to-machine (OAuth Client Credentials) in Access credentials and provide a static Client ID and Client secret." |
| G5 | troubleshooting | "Ensure your OAuth server allowlists all six app-specific Google Redirect URIs shown under Server auth credentials" |
| G6 | OAuth guide | "This request must include the PKCE parameter (`code_verifier`) to prove it is the same client that started the flow." |
| G7 | endpoint reference | "The client secret you assigned to Google." This describes the `client_secret` request parameter. |
| G8 | OAuth guide | "Although refresh tokens are optional, we strongly recommend configuring your authorization server to issue them." |
| G9 | OAuth guide | "to implement Persistent Linking, you must avoid rotating the Refresh Token during this exchange." |
| G10 | endpoint reference | "You can optionally return a new `refresh_token` in your response when Google exchanges a refresh token for a new access token." |
| G11 | troubleshooting | "Confirm that your MCP server is accessible from the public internet" |
| G12 | OAuth guide | "Please ensure the discovery URL is publicly accessible." |
| G13 | OAuth guide | "The chatbot initiates the flow by redirecting the user's browser (or displaying a link) to your authorization endpoint." |
| G14 | OAuth guide | "The backend behind Gemini sends a `POST` request to your token endpoint, exchanging the authorization code for an access token." |
| G15 | OAuth guide | "You will need to provide a list of default scopes (for example, openid, profile, email) that the Connected apps platform should request when initiating the flow." |

### User reports on Gemini

These are unconfirmed forum posts, not vendor rules, and no verdict rests on them.

- In [one thread][g-thread1] a user gave Gemini a static client, with metadata
  that left out `registration_endpoint`. Gemini still opened `/authorize`
  (2026-08-07), which speaks against G3. It then never called `/token`, and
  dynamic registration failed the same way.
- In the same thread another user traced that symptom to the
  `form-action` rule on their own consent page (2026-10-15). tsidp has no consent
  page or form, so that cause should not apply to A′. This is an inference.
- [Another user][g-thread2] saw no `/token` call with working dynamic registration
  (2026-10-02). The thread shows no fix.

### tsidp

The tsidp column comes from the [probe transcript](transcript.txt) and from the
source at `ac61632fd213c1757a94762547be6c23ccd31bce`: `authorize.go`, `token.go`,
`clients.go` and `oauth-metadata.go` under `server/`. The two later commits up to
`a2a5cff` change only the token endpoint and tests.

[c-auth]: https://claude.com/docs/connectors/building/authentication
[c-trouble]: https://claude.com/docs/connectors/building/troubleshooting
[c-help]: https://support.claude.com/en/articles/11175166-get-started-with-custom-connectors-using-remote-mcp
[o-auth]: https://developers.openai.com/plugins/build/auth
[o-connect]: https://developers.openai.com/plugins/deploy/connect-chatgpt
[o-help]: https://help.openai.com/en/articles/12584461-connecting-custom-mcp-servers-in-chatgpt
[o-tunnel]: https://developers.openai.com/api/docs/guides/secure-mcp-tunnels
[g-oauth]: https://developers.google.com/connected-apps/mcp/oauth
[g-help]: https://support.google.com/gemini/answer/17209137?hl=en
[g-trouble]: https://developers.google.com/connected-apps/gpc/troubleshooting
[g-dev]: https://developers.google.com/connected-apps/mcp/dev-mode/usage
[g-al]: https://developers.google.com/identity/account-linking
[g-api]: https://developers.google.com/identity/account-linking/your-api-reference
[g-thread1]: https://discuss.ai.google.dev/t/gemini-spark-custom-mcp-oauth-stops-after-302-callback-and-never-calls-token/177327
[g-thread2]: https://discuss.ai.google.dev/t/gemini-app-spark-custom-apps-mcp-oauth-never-exchanges-the-code-cannot-complete-request-on-oauth-redirect-googleusercontent-com/186405
