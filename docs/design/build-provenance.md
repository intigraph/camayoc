# Build provenance ingress

Status: implemented source and disposable native-mini acceptance; real release
SBOM acceptance pending. No production store enrollment or deployment performed.

`scripts/build_provenance.py` maps CycloneDX JSON 1.4–1.6 plus a release artifact's
name, version and SHA-256 into deterministic RDF. Every listed component,
including nested components, needs a name, version and unambiguous SHA-256.
Missing hashes are rejected, never inferred from names or package URLs. The
mapping describes the supplied SBOM's component inventory; it does not verify
that the release build actually used those inputs or authenticate its producer.

The producer supplies the artifact identity separately. Stable entity identities
include all three identity fields. Sorting and deduplication make identical
input inventories byte identical. Both competency queries live in
[competency/build-provenance](../../competency/build-provenance).

## Vocabulary and validation

The namespace ledger and Quechua's published `ns-stable.ttl` were checked before
choosing terms. Reuse retained Quechua `Artifact`, `SoftwareVersion`, `name`,
`version`, and `contentSha256`, and PROV `wasDerivedFrom` for “built from”.
Quechua marks these legacy profile terms deprecated; this is an explicit
compatibility profile, not a new vocabulary extension. No shared predicate gets
an `rdfs:domain`. The local shape profile requires identity fields and typed
dependency links. The CLI validates the complete generated dataset before any
write; Quipu also enforces the home-pinned shapes when writing the mini.

## Separate file and merge boundary

Provision a native Quipu mini using the owner-controlled lifecycle. Before
materialization, load `shapes/build-provenance.shapes.ttl` at home so the mini
pins the reviewed validation contract. Its sole writable member must be
`<instance-base>graph/ingress/build-provenance`. Provisioning, enrollment and
merge authority belong to the owner, rather than the input SBOM.

Run the producer against that existing mini file:

```sh
python3 scripts/build_provenance.py release.cdx.json \
  --name example-tool --version 1.0 --sha256 "$ARTIFACT_SHA256" \
  --base https://example.org/build/ --lane ./minis/build.db \
  --timestamp 2026-01-01T00:00:00Z
```

The producer reads the native mini identity and refuses ordinary stores or minis
whose writable members differ. It never creates a store, changes its shapes,
writes ROOT, imports into home or merges automatically. A subprocess failure
returns `not-confirmed`: inspect the lane before retrying a write whose outcome
is uncertain. Home sees the proposals only after the owner's native `quipu mini
merge` passes its current authority, shapes and merge checks.

The query files contain example graph IRIs and literal placeholders. Substitute
the exact instance graph and escaped RDF literal values before running them.

## Verification and remaining acceptance

`python3 -m unittest discover -s tests -p test_build_provenance.py -v` exercises
mapping refusals and a disposable native mini lifecycle with loaded shapes,
separate home and lane files, both competency queries, absence at home before
merge and both answers at home after merge. The native test uses `QUIPU_PROVENANCE_BIN` or `quipu` on PATH. CI pins a
separate native-mini CLI; a promised missing binary fails instead of skipping.
Without either binary locally, the integration case is explicitly skipped.

The public release `quipu-ai-v0.19.11` was inspected on 2026-12-05. Its asset list
contains archive checksums and repository-pack provenance receipts, but no
CycloneDX SBOM. Re-inspected on 2026-12-12 against `quipu-ai-v0.19.23`: still
no SBOM among the release assets, and none inside the verified
`x86_64-unknown-linux-gnu` archive (binaries, completions, man pages, README,
FEATURES and LICENSE only). A provenance receipt is not a substitute SBOM, and
an SBOM generated here from the tagged source would not be release-produced
either. The next step belongs to the quipu release workflow: emit a CycloneDX
asset with per-component SHA-256 checksums. Real-release
acceptance needs a release-produced CycloneDX file carrying dependency SHA-256
checksums, plus the corresponding artifact identity. This requirement remains
open; the synthetic integration fixture does not establish it.
