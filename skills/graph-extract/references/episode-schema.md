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

A new `Decision` needs a `door`: `two-way`, `one-way`, or `override` with a
nonblank `doorOverride` reason. The skill's section "The door question on a
Decision" says how to choose. The choice gives no approval.

```json
{
  "name": "ingest-notes-decision",
  "episode_body": "Alex decided to keep the design notes in the example-app repository instead of a wiki. Moving them later is easy: copy the files back.",
  "source": "graph-extract",
  "group_id": "${GRAPH_GROUP}",
  "nodes": [
    {"name": "decision-notes-in-repo", "type": "Decision",
     "description": "Design notes live in the repository. Rollback: copy the files to a wiki.",
     "properties": {
       "chose": "Keep the design notes in the repository.",
       "over": "A separate wiki.",
       "door": "two-way",
       "sourceKind": "declared"
     }},
    {"name": "alex", "type": "Person", "description": "Maintainer of example-app"},
    {"name": "example-app", "type": "GitRepo", "description": "The example application"},
    {"name": "design-notes", "type": "MemoryTopic", "description": "Where design notes live"}
  ],
  "edges": [
    {"source": "decision-notes-in-repo", "target": "alex", "relation": "decidedBy"},
    {"source": "decision-notes-in-repo", "target": "example-app", "relation": "about"},
    {"source": "decision-notes-in-repo", "target": "design-notes", "relation": "topic"}
  ]
}
```

These property and relation names come from the Decision shapes, not from the
taxonomy, so write them exactly like this. The store must also know the other
types: it refuses a type that none of its loaded shapes names. When no door fits, replace the door:

```json
{"door": "override", "doorOverride": "Records a choice from an archived document; nothing is left to decide."}
```

What a server does with an invalid Decision depends on its version. Use Quipu
v0.16.1 or newer to have the rule enforced with a readable message.

| Quipu tested | Invalid `/episode`, default settings | Episode reusing an old Decision |
|---|---|---|
| v0.14.1, v0.15.0 | written, no violation reported | accepted |
| v0.14.1, v0.15.0 with `validate_on_write = true` | refused, without the prompt text | refused |
| v0.16.0 | refused, with the prompt except as noted below | refused |
| v0.16.1, v0.16.6, v0.19.11, 0.19.28 | refused with the prompt | accepted |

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
