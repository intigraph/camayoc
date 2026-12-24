# Quipu /episode schema (VERIFIED against quipu source + live round-trip)

The episode JSON shape is defined by `quipu/src/episode/mod.rs`. Use EXACTLY these field names —
unknown fields are silently dropped, and missing required edge fields cause an HTTP 400.

```json
{
  "name": "<episode-name>",
  "episode_body": "<short factual paragraph of source material>",
  "source": "graph-extract",
  "group_id": "${GRAPH_GROUP}",
  "nodes": [
    {"name": "<EntityName>", "type": "<EntityLabel>", "description": "<one-line fact>",
     "properties": {"<key>": "<value>"}}
  ],
  "edges": [
    {"source": "<EntityName>", "target": "<EntityName>", "relation": "<relationship>"}
  ]
}
```

- **Node fields:** `name` (required), `type`, `description`, optional `properties` (JSON map).
  NOT `labels[]` / `summary`.
- **Edge fields:** `source`, `target`, `relation` — ALL required. NOT
  `name` / `fact` / `source_node_name` / `target_node_name`.
- **Episode source field** is `source` (not `source_description`).
- `group_id` is provenance/namespacing (best-effort, not hard isolation).

## Example: a Decision with its door

A new `Decision` node needs `sourceKind`, `chose` and exactly one door choice in `properties`
(see "Decision nodes" in `SKILL.md`). Quipu writes the node `name` as its `rdfs:label`, and each
property key as a predicate in the store's base namespace, the namespace of the `Decision` class.

```json
{
  "name": "capture-hostname-policy",
  "episode_body": "The team chose to keep service hostnames out of public examples; any example can be rewritten later.",
  "source": "graph-extract",
  "group_id": "${GRAPH_GROUP}",
  "nodes": [
    {"name": "decision-hostnames-in-examples", "type": "Decision",
     "description": "Public examples use placeholder hostnames.",
     "properties": {"sourceKind": "declared",
                    "chose": "Use placeholder hostnames in public examples.",
                    "door": "two-way"}},
    {"name": "topic-public-examples", "type": "Topic"}
  ],
  "edges": [
    {"source": "decision-hostnames-in-examples", "target": "topic-public-examples",
     "relation": "about"}
  ]
}
```

- For irreversible work set `"door": "one-way"`. That says the operator is needed; it does not
  say the operator approved, and the choice grants no approval either way.
- For neither, set `"door": "override"` and `"doorOverride": "<nonblank reason>"`.
  `doorOverride` beside `two-way` or `one-way` is refused.
- The same node without `door` is refused with the prompt that names the three choices.

## Success / failure signal

- Success: **HTTP 200** with a JSON body containing `count` (triples written, must be > 0),
  `episode` (the name), and `tx_id`.
- `count: 0` or any non-200 → the ingest did NOT take. Treat as failure.
- Do NOT rely on a SPARQL `regex(str(?l))` self-check to confirm — that FILTER is unreliable on
  this deployment. The `count` + `tx_id` in the POST response is the authoritative signal.

## Lookalike format — do NOT use

Graphiti-style extraction guides document a different schema
(`labels` / `summary` / `fact` / `source_node_name` / `target_node_name`), and an LLM that has seen
one will reach for it. Quipu REJECTS that with HTTP 400 ("missing field source"). Use the entity
LABELS and RELATIONSHIP vocabulary from the taxonomy, but the JSON SHAPE above.

## Forward-looking: confidence qualifier

When the store adds a per-edge `confidence` qualifier (tracked feature), include it on each edge:

```json
{"source": "...", "target": "...", "relation": "...", "confidence": "EXTRACTED|INFERRED|AMBIGUOUS"}
```

Until then, if uncertainty matters, note it in the node `description` or the `episode_body`.
