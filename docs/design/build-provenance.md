# Build provenance ingress

Status: implemented and tested in a disposable native mini with a release
wheel inventory enriched with one source archive checksum. No production store enrollment or deployment performed.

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

## Release acceptance

`python3 -m unittest discover -s tests -p test_build_provenance.py -v` exercises
mapping refusals and a disposable native mini lifecycle with loaded shapes,
separate home and lane files, both competency queries, absence at home before
merge and both answers at home after merge. The native test uses `QUIPU_PROVENANCE_BIN` or `quipu` on PATH. CI pins a
separate native-mini CLI; a promised missing binary fails instead of skipping.
Without either binary locally, the integration case is explicitly skipped.

The [Quipu 0.19.23 release](https://github.com/intigraph/quipu/releases/tag/quipu-ai-v0.19.23)
includes a CycloneDX 1.5 inventory inside its CPython 3.11 Linux x86-64 wheel.
The fixture retains all 359 components and the 358 supplied SHA-256 values.
The wheel itself identifies the artifact by package name, version and the
published wheel SHA-256.

The raw SBOM fails ingress because its local `quipu-ai` component has no hash.
The [wheel workflow](https://github.com/intigraph/quipu/blob/quipu-ai-v0.19.23/.github/workflows/python-bindings.yml)
checks out the release tag and the [binding manifest](https://github.com/intigraph/quipu/blob/quipu-ai-v0.19.23/bindings/python/Cargo.toml)
depends on the repository root by path. For this component only, the fixture
uses the SHA-256 of the GitHub source archive for the tag's commit. This
identifies a source snapshot. It makes no claim about a registry crate or the
bytes of a build directory. The fixture builder pins both input files and
projects the inventory to the fields needed for ingress. Production validation
still rejects missing hashes.

To reproduce the offline fixture, run the following
in a scratch directory with `repo` set to the repository's absolute path.

```sh
release=https://github.com/intigraph/quipu/releases/download/quipu-ai-v0.19.23
wheel=quipu_kg-0.19.23-cp311-cp311-manylinux2014_x86_64.manylinux_2_17_x86_64.whl
curl -fsSL "$release/$wheel" -o release.whl
curl -fsSL https://github.com/intigraph/quipu/archive/3dc43cb13c9419708634fc109324fe0516773902.tar.gz -o source.tar.gz
fixture="$repo/tests/fixtures/build-provenance"
python3 "$fixture/rebuild.py" release.whl source.tar.gz > inventory.json
cmp inventory.json "$fixture/quipu-kg.cdx.json"
```

The native test checks all 359 dependency identities and the reverse lookup
for `adler2` at its exact checksum. Both results must be empty at home before
merge and identical to the lane answers after merge.
