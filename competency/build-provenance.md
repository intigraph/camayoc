# Build provenance

1. What dependencies, versions and SHA-256 checksums was artifact X built against?
2. Which artifacts contain dependency D at checksum C?

The ingress profile uses retained Quechua `Artifact`, `SoftwareVersion`, `name`,
`version`, and `contentSha256` terms. These retained terms are deprecated in the
public profile but remain available for existing stack consumers. The relation
is PROV `wasDerivedFrom`, read as “built from” within this ingress graph; no new
`builtFrom` predicate is minted.

Queries must select the exact `<instance-base>graph/ingress/build-provenance`
graph in the lane database. Querying the home database before merge must return
no ingress facts; after native mini merge-back the same queries answer there.
