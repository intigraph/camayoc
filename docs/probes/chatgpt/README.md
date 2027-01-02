# ChatGPT private MCP connection checklist

**Offline rehearsal only. Live acceptance remains open.** The target workspace,
plan, role, network path and sign-in have not been verified. No account, external
endpoint, credentials or marketplace listing are needed for this test.

## Check eligibility before setup

[OpenAI's custom MCP guide](https://help.openai.com/en/articles/12584461-connecting-custom-mcp-servers-in-chatgpt)
(checked 2026-12-27) describes full support on **ChatGPT web only**.
Phone apps cannot serve as acceptance clients. Confirm the actual plan and
permissions with the workspace owner. Treat any unlisted plan as unverified.

| Workspace | Who can create and test privately | Who can publish internally |
| --- | --- | --- |
| Business | Admin or owner | Admin or owner |
| Enterprise or Edu | Admin, owner or member granted Create plugins with MCPs via RBAC | Admin or owner |

Use a normal web conversation for reads and writes. Deep research can only
read or fetch. Company knowledge needs search/fetch support, which is optional
for ordinary chat. Do not assume the connector's named tools satisfy company
knowledge. Enterprise/Edu admins can restrict access and individual actions.
ChatGPT may prompt for confirmation or block a write. Neither the tool hints
nor a confirmation grant server authority.

## Reproduce locally

From the repository root run

```sh
uv run --frozen --python 3.11 --group review python -m unittest discover -s tests -p test_chatgpt_connector.py -v
```

[The test](../../../tests/test_chatgpt_connector.py) drives the
[existing server](../../../connector/core/server.py) over loopback with a stub
issuer and synthetic client. It checks a bearer challenge, initialization,
tool discovery and read/write hints. An in-memory RDF store runs the generated
recall query against a known email preference. An unmapped subject gets 403
and impersonation fails before storage. A chat preference written for the
mapped operator returns the same IRI and value on recall. A simulated pending
card cannot authorize declaration.

### Retry after expiry

The rehearsal also sends one `record_decision` with an expired token, repeats it
with a fresh token for the same operator, drops that reply and sends it again.
All three use the same JSON-RPC `id`. Observed:

| Attempt | Reply | Store |
| --- | --- | --- |
| Expired token | 401 `invalid_token` | Not read or written |
| Fresh token, reply never read | Sent by the server | One proposal |
| Same message again | 200 with the first proposal's IRI. Nothing marks it as a replay | Unchanged |

The JSON-RPC `id` is **not** an idempotency key. The server only echoes it. The
duplicate is prevented because the content equals the current record on the same
key. The limits follow from that:

- The same `id` with other content is a new write that supersedes the first.
- A replay that arrives after such a change is also a new write, so the older
  content becomes current again. Before resending a write whose reply was lost,
  recall it first if someone may have changed it since.
- Two copies in flight at the same time were not tested.

The card desk is a stand-in here. Both attempts ask it for the card of the same
proposal and item revision. The [handoff tests](../../../tests/test_connector_handoff.py)
cover that no second card appears.

### What this leaves open

This covers neither an actual ChatGPT request trace nor Quipu shape enforcement,
OAuth exchange or passkey verification. The [connector tests](../../../tests/test_connector_core.py)
cover token audience and graph limits. The [write suite](../../../tests/test_connector_writes.py)
includes a separate scratch-server signature test when its binary is available.

## Live gates after explicit approval

Keep the test private. Stop and record the exact missing capability at any
failed step. Do not relax shared authentication or publish the plugin.

1. Confirm the workspace, permitted tester, allowed actions and isolated test
   data. Obtain approval for an existing remote HTTPS MCP URL or Secure MCP
   Tunnel. ChatGPT cannot directly access localhost.
2. Review the [issuer probe](../issuer/README.md). Its callback targets another
   client and the probed Funnel discovery lacked dynamic registration and
   client metadata document support. Verify a compatible registration method
   and the exact ChatGPT redirect with the issuer. Check the 401 challenge,
   protected-resource URL, issuer discovery, PKCE S256, audience and mapped
   subject. Confirm refresh issuance and renewal (OIDC typically advertises
   `offline_access`) or document reauthentication on expiry.
3. On web choose **Plugins → + → Add custom MCP server**. Enter the approved
   connection and OAuth settings, review the risk warning and create privately.
   Current Plugins needs no Developer Mode toggle. In the legacy UI use
   **Apps → Create → Scan Tools** and keep the draft private. Complete OAuth,
   review discovered schemas and actions, then install privately and select
   the plugin with `@` in a fresh chat.
4. Recall the seeded preference and compare its exact value and IRI with the
   fixture. Verify an unauthorized attempt fails without mutation. If writes
   are allowed, call `record_preference` for a registered test topic, confirm
   if prompted and independently read back via `recall_preference`. Check the
   mapped person, context, value and returned IRI. This is identity binding,
   not a per-tool OAuth scope or a guarantee of per-user read isolation.
5. Check the [curator handoff](../../../connector/core/README.md#the-curator-handoff)
   and card configuration. With handoff off, expect `record_decision` to refuse
   before writing. With approved fixtures and an open test item, propose a
   decision. Require `decision_status` to show `proposed` and `signed=false`,
   and `declare_decision` to refuse. Only a human passkey approval on the
   separate card can supply the signed receipt. Verify approved and signed
   status before any authorized declaration. Treat unknown status as unverified.
6. Retain redacted evidence of plan, role, web surface, scan, sign-in, refusals,
   readback and receipt state. Record unavailable actions separately. Keep
   acceptance open until the actual client results have been reviewed.
