# Connector acceptance

All three real-client checks remain open. The offline probes use synthetic data.

| Client | Offline acceptance criteria | Still needs a real client |
| --- | --- | --- |
| [Claude Desktop](../../tests/test_desktop_startup.py) | Two profiles recall only their own decision after restart. The [bundle smoke test](../../tests/test_smoke_desktop_bundle.py) recalls without rewriting. | Install and launch the packaged extension on macOS and Windows. Repeat restart and isolation checks in Claude Desktop. |
| [ChatGPT](chatgpt/README.md) | Expired credentials yield 401. After same-user reauthorization, an immediate identical retry after a lost reply leaves one proposal. | Verify private web installation, OAuth renewal, tool discovery, write confirmation and readback. |
| [Gemini](gemini/README.md) | Check bearer and resource binding on loopback. The separate pinned issuer probe rejects a changed callback, redirect or PKCE verifier. | Verify Google discovery, relay and token exchange, then tool calls and readback on web and mobile separately. |

Run the desktop and connector suites from the repository root with a local
`quipu-server` and sibling `quipu` CLI. Check the skip report for missing coverage.

```sh
QUIPU_MEMORY_SERVER_BIN="$(command -v quipu-server)" \
  uv run --offline --frozen --python 3.11 --group review python -m pytest -q -rs tests/test_*desktop*.py tests/test_*connector*.py
```

The [pinned issuer exchange](gemini/README.md#pinned-issuer-exchange) requires
a separate local checkout and offline Go module proxy. The desktop platform
simulations and the issuer exchange leave native installation and provider
sign-in unverified.

The [connector and issuer probe](connector-issuer/README.md) runs our server against the
real tsidp handlers for all three clients. It has the same two requirements.
