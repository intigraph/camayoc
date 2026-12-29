# Directive and topic vocabulary compatibility

> **Status: DESIGN ONLY.** Offline branch experiment. No approval, schema
> publication, record changes, runtime changes or deployment.

## Which terms have exact replacements?

The baseline is the minimal directive in
[the instance tests](../../tests/test_memory_instance_base.py) and the
[writer](../../camayoc_cli/memory.py), including its 90-day review field.
The source prefix below is the exact `namespace` in
[definitions.json](../../camayoc_cli/data/definitions.json).
Each listed name retains its spelling under the target prefix.
The evidence files are in [namespaces/intigraph](../../namespaces/intigraph/).
Core means `https://w3id.org/intigraph/camayoc/core/ns#` and Quipu means
`https://w3id.org/intigraph/quipu/ns#`.

| Source local names | Proposed target | Exact pair evidence |
| --- | --- | --- |
| Directive | Core | mapping.json, published snapshot |
| MemoryTopic | Core | agent-memory.json, unpublished |
| appliesTo, contentHash, reviewAfter, sourceKind | Core | mapping.json |
| issuedBy | Quipu | mapping.json |
| naturalKey, recordedAt, recordedBy, rule, topic | Core | agent-memory.json, unpublished |
| alias, supersedes, supersededAt | Core | agent-memory.json, unpublished |
| supersededBy | Core | stage-two.json, unpublished |
| expiresAt (recall filter) | Core | mapping.json |
| issuedOn, why, verbatim (optional) | Core | agent-memory.json, unpublished |
| trackedBy, governedBy (optional) | Quipu | mapping.json |
| MemoryDirectiveShape, MemoryDirectiveBodyShape, MemoryTopicShape | Core | agent-memory.json, unpublished |

Keep RDF type, RDFS label, XSD datatypes and PROV session association unchanged.
Keep the existing Quechua traceabilityDueAt and aboutWorkItem IRIs unchanged.

**Missing mappings.** Neither class nor any of the ten baseline predicates
lacks a candidate. Published pairs are missing for every unpublished row.
No exact legacy-to-Quechua pair for the two classes or ten predicates is
established here. In particular the Quechua Directive pair starts from a
different IRI. Matching the suffix cannot settle ownership. A Quechua-only
requirement therefore remains unresolved. Keep the vocabulary pause pending
owner review, publication and separate evidence of service loading.

The crew object has no pair in these maps. Person and agent instance identities
also need explicit configuration or an approved crosswalk. The synthetic crew
and issuer URNs below confer no identity outside the fixture. Existing topic,
key and version IRIs remain references, including legacy objects and subjects
of historical backlinks. A zero-legacy metric must specify how it counts these
links before choosing a migration strategy.

## Can a replacement leave two current records?

Run `just review-test tests/test_memory_vocabulary_design.py`.
The fixture uses a single in-memory graph and removes the three dataset
clauses from the shipped recall template. It binds a fixed reader and time.
It does not exercise graph permissions, stored queries or a live writer.

1. Treat the configured base as a memory root when its last segment is
   `mem`. Otherwise append that segment once. Probe the legacy root, the
   historical doubled path and the canonical root for a logical key.
   Never rewrite stored IRIs or collapse arbitrary path segments.
2. Project exact predicate and type pairs onto one read vocabulary before
   recall, topic lookup and current-version selection. Preserve literal
   contents and resource identities. The fixture separately recognizes its
   synthetic crew object. Raw legacy recall misses the mapped record.
3. Resolve a unique topic by label or alias across vocabularies, refusing
   collisions. Reuse its IRI and canonical slug for the key. In the absence
   of a match, the example path is `/mem/topic/example`.
4. Match the same scope and topic across all key roots, including hash and
   source kind. A changed body with no backlink leaves two current versions.
   Link the replacement to the exact old version using supersedes and the
   old version back using supersededBy and supersededAt. The fixture checks
   both links, one current version and continued recall of an unrelated rule.
   A production design would need atomicity or recovery and an explicit
   conflict policy before accepting another write.

The fixture exercises candidate terms regardless of publication status.
It makes no claim about installed behavior or daily legacy counts.
