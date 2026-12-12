# Changelog

## 0.1.13 — preparation

- A refused write names the property of each refusing constraint and labels
  warnings as not the cause, so two violations that share a generic message
  are no longer collapsed behind an unrelated warning (aegis-5gh).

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
