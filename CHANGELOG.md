# Changelog

## Unreleased

- GitHub ingress omits unchanged repository nodes while preserving repository
  edges, preventing per-delivery provenance growth (aegis-xxoa.5.1). Full
  edge shapes accept IRI references without an episode-local class stub, but
  the target must match a producer repository IRI form (`sh:pattern`). Full
  metadata is still sent on first sight, change, or retry after a failed write.
