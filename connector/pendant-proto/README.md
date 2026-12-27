# Pendant connector prototype

A read-only MCP server that answers one pinned Quipu repository pendant's competency
questions. It is meant to be added to the Claude app as a custom connector.

## Shape

- **Load:** download the release asset, verify its `.sha256`, then load it into a private store:
  1. `qp shapes load <name> shapes.ttl`, using the pendant's own shapes. Without them,
     every class is off-vocabulary and the import quarantines.
  2. `qp import <asset>`.
  3. `qp import promote <share_id>`.

  `qp restore` does not read pendants; it takes Quipu full or text packs.
- **Engine:** `quipu-server --db <that store> --bind 127.0.0.1:<port>`. Never point it at a
  shared or production store.
- **Front:** `server.py`, a FastMCP server over streamable HTTP with two tools, both
  `readOnlyHint`:
  - `list_questions()`: the stored queries the pendant's `queries.ttl` declares, plus the
    pendant version.
  - `ask(name, params)`: refuses any undeclared name or parameter. Otherwise it runs the query
    through the local engine and returns rows (at most 200), or an explicit `"empty result"`.
    Every answer carries the pendant version.
- **Commands:** if the pendant declares commands, `list_questions()` lists them after the
  questions: name, what the pendant says it does, inputs, read or write, and that it runs only in
  the user's own store after `cy commands approve <name>` there. They are read from the local
  engine on every call, so adding one to a pendant needs no change here.
  - The connector never runs, approves or writes one. `ask` with the name of a command says so.
  - Text from the pendant is cut to 200 characters, reduced to letters, digits and plain
    punctuation, and quoted as the pendant's own claim. That removes markup, not meaning: a
    description can still try to persuade. It never enters the server instructions or the tool
    descriptions.
  - Commands that cannot be read are `UNKNOWN` with the reason, all of them or one by one. A
    pendant without commands gets no `commands` key at all.

There is no authentication by ruling, because the data is a public release asset. So the
front exposes nothing else (no SPARQL, search, write or admin tool) and bounds every call
in rows, parameters and time.

## Run

```sh
PENDANT_DIR=<extracted pendant> PENDANT_RELEASE=<release tag> PENDANT_SHA256=<asset sha256> \
QUERY_NAMESPACE=<namespace the import reported> QUIPU_URL=http://127.0.0.1:<engine port> \
MCP_PORT=<front port> MCP_ALLOWED_HOSTS=<public host> \
uv run --no-project --with 'mcp>=1.12,<2' python server.py
```

Test: `uv run --no-project --with 'mcp>=1.12,<2' --with pytest python -m pytest -q test_server.py`
