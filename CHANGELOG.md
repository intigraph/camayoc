# Changelog

## 0.1.15 — preparation

- The release that carries everything listed under 0.1.14 below. v0.1.14 was
  prepared (#385) but never tagged or published, so it is skipped as a
  published version: there is no v0.1.14 tag, release or package.
- `camayoc_github_pr_current_state` reads a PR from its exact node IRI rather
  than scanning by repository and number, and the open-PR focus set is
  ordered by event instant (#384).
- GitHub edge-only deliveries require typed repository targets
  (aegis-xxoa.5.1.1, #386).
- A test refuses personal-domain interfaces in the public repository (#387).

## 0.1.14 — prepared, never published

- Directive work-item links align with operator capture: `cy` writes
  `quechua:aboutWorkItem` alongside `aegis:trackedBy`, and the overdue
  traceability read accepts both (#369).
- Directive assignees are validated against asserted tracker evidence (#365).
- A refused write names the property of each refusing constraint and labels
  warnings as not the cause, so two violations that share a generic message
  are no longer collapsed behind an unrelated warning (aegis-5gh, #367).
- New memory IRIs are minted under `https://camayoc.local/mem/` by default (#377).
- `cy queries check|sync` reports stored-query drift (#383).
- Ingress: bounded explicit requeue batches, a full `--apply` flag to requeue,
  adaptive drain write size on batched timeouts, and a deployment-raisable
  receiver pending cap (#362, #370, #360, #382).
- Quipu reads declare bounded causes (#364); finished runs accept matching jobs
  pack AgentTypes (#379); release compatibility compares blank-node components
  (#381).

## 0.1.13

- GitHub ingress omits unchanged repository nodes while preserving repository
  edges, preventing per-delivery provenance growth (aegis-xxoa.5.1). Full
  edge shapes accept IRI references without an episode-local class stub, but
  the target must match a producer repository IRI form (`sh:pattern`). Full
  metadata is still sent on first sight, change, or retry after a failed write.

- Add private local memory provisioning, free-text recall and explicit truncation.
- Package native Claude Desktop bundles for macOS and Windows.
- Add governed Directive tracking links and signed gate attribution vocabulary.
- Batch ingress and verdict reads; preserve adoption custody and verify moved
  operations.
- Add isolated CycloneDX build provenance and per-item cost source coverage.
- Carry the offline jobs pack in trusted repository pendant artifacts.
