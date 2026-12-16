# Issuer probe resource server

This is a throwaway, standard-library MCP echo server. It is protected by OAuth
and checks a candidate authorization server against the Claude app. It is a
resource server only: it issues no tokens, has no Quipu access and stores
nothing.

The findings, the A-versus-B verdict and the steps for the operator session are
in [docs/probes/issuer/README.md](../../docs/probes/issuer/README.md).

## Run

The server binds to `127.0.0.1` only. Put it behind its own Funnel hostname on
443.

```sh
PROBE_RESOURCE=https://<probe-host>/mcp \
PROBE_ISSUER=https://<idp-host> \
PROBE_INTROSPECTION_URL=https://<idp-host>/introspect \
PROBE_CLIENT_ID=<introspection client id> \
PROBE_CLIENT_SECRET_FILE=<path to its secret> \
PROBE_ALLOWLIST=<subject>=Stiwi \
python3 server.py
```

## Test

```sh
python3 -m unittest tests.test_issuer_probe -v
```

Run the test from the repository root.
