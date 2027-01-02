# Releases

## v0.1.22 — preparation

**The chat-app connector does not start without the new setting
`CONNECTOR_CLIENTS`, the list of OAuth client IDs that may call it (#573).**
**All 29 names in the stack inventory changed (#560), and the new version does not
read records under the old names: the [changelog](../CHANGELOG.md) lists each old
name with its new name.**

This release preparation selects the 77 source changes after v0.1.21, through
`f41a092b5863273daba78773ffcfc23b4bc1ddeb`. It changes version
metadata and release notes only. The lockfile changes only the local project
version. Publication is pending: no tag, artifact digest or installation is
claimed here.

What users and operators need to know is in the changelog. Four changes need action
at the upgrade: new connector settings, stack inventory records under the new names,
a `cy queries sync` against the store, and a backup before the Windows bundle moves
from Quipu 0.19.13 to 0.19.27.

Before publication:

1. Review the exact head, with complete CI on it.
2. Merge it as one squash commit on the main it was prepared on. If main has moved,
   refresh this preparation, its notes and its review first. The Release workflow
   refuses a tree that differs from the reviewed one.
3. Let the governed tag producer tag that merge commit.
4. Let the Release workflow pass the source release proof and build the three
   desktop bundles. Each bundle must keep memory in an upgrade from v0.1.21.
5. Check the published revision, all checksums and the trusted repository pendant
   before any separate consumer upgrade.

To go back, reinstall the verified v0.1.21 artifacts and pins, and run
`cy queries sync` from that version. Keep these limits in mind:

- Desktop: restore the backup of the Camayoc folder made before the upgrade. An
  older store version reopened a newer store in tests on Linux only.
- Connector: v0.1.21 accepts tokens from every client of the issuer and replaces
  a declared record without asking. Stop an exposed connector instead of going back.
- GitHub ingress: remove `--merge-superseded` first. Merged rows stay merged.
- Stack inventory: v0.1.21 does not read records under the new names.

Never move or overwrite a published tag.

## v0.1.21 — preparation

This is the first release in which approved pendant commands run. It selects the
source through `d2dd25b70b9480c8299bc777718b6b1c87b63bb5`, after v0.1.20. This preparation changes versions,
the changelog and this page only. Publication is pending the existing Release
workflow; no tag, artifact digest or installation is claimed here.

What users need to know is in the [changelog](https://github.com/intigraph/camayoc/blob/main/CHANGELOG.md):
commands approved with an earlier version start to run after the upgrade, and a
Quipu that contains `b181dc3a` (intigraph/quipu#1729) is needed to bring a
pendant's commands into a store.

The release runs of v0.1.17 and v0.1.20 ended red although both releases exist:

| Run | Failed job | Missing from the release | Now |
| --- | --- | --- | --- |
| v0.1.17 | Verify repository pendant assets, after 40 minutes | The repository pendant, for good: the receiver refused its `owl:sameAs` aliases | Fixed by #390 |
| v0.1.20, first try | Verify repository pendant assets, after 40 minutes | Nothing: the pendant arrived 81 minutes after the release, and that job passed when run again | Can happen again when the pendant producer is late |
| v0.1.20, both tries | Notify signed apt repository: no token is configured | Nothing: the apt schedule packages releases without the notice | Fixed by #458, which warns instead |

If only "Verify repository pendant assets" fails, look for the three
`*-repository.pendant.tar.gz*` files on the release. Once they are there, run that
job again alone. Do not move the tag or run the publish job again.

Keep v0.1.20 for rollback and never overwrite a published tag.

## v0.1.17 — preparation

This release preparation selects the source changes through
`0ebacb478c095335307ace929b659fc46b5abefc`, after v0.1.13. Publication is
pending the existing Release workflow; no tag, artifact digest or installation
is claimed here. Python project, CLI, plugin and marketplace versions agree
on 0.1.17. The lockfile updates only the local project version. This
preparation changes release metadata only; it adds no code or dependency
change.

v0.1.16 (prepared and merged at `0ebacb478c095335307ace929b659fc46b5abefc`),
v0.1.15 (`b48384b15fe1e22b593f3d6a8cf93965096fa1b9`) and v0.1.14
(`4e1efb524b59ff4886fdf1fc72fe9678f7372297`) were prepared and merged but never
tagged, so none of them will be published. v0.1.17 carries the v0.1.16 source
unchanged.

Everything new since v0.1.13 is listed under v0.1.16, v0.1.15 and v0.1.14
below. That includes the directive work-item link: `cy` writes
`quechua:aboutWorkItem` alongside `aegis:trackedBy`, and the overdue
traceability read accepts both (#369).

Use the existing source release proof and tag-triggered Release workflow after
complete CI. Verify source and wheel checksums, source revision, desktop assets
and trusted repository-pendant readback separately. Retain verified v0.1.13
artifacts for rollback and never overwrite a published tag. Consumer upgrades
require their own reviewed pins and verification.

## v0.1.16 — prepared, never tagged

This release preparation selects the source changes through
`ba982bbe9c8c3230222e967183cdaf38363c3f0e`, after v0.1.13. Publication is
pending the existing Release workflow; no tag, artifact digest or installation
is claimed here. Python project, CLI, plugin and marketplace versions agree
on 0.1.16. The lockfile updates only the local project version.

v0.1.15 was prepared at `b48384b15fe1e22b593f3d6a8cf93965096fa1b9` and v0.1.14
at `4e1efb524b59ff4886fdf1fc72fe9678f7372297`, but neither was tagged. In both
cases main moved past the preparation before the governed tag producer ran,
and the producer tags only the exact merged preparation, so both are
superseded and will not be published. v0.1.16 carries the v0.1.15 source plus
one later change: GitHub ingress keeps unchanged repositories reference-only on
transport retries (#407).

Everything new since v0.1.13 is listed under v0.1.15 and v0.1.14 below. That
includes the directive work-item link: `cy` writes `quechua:aboutWorkItem`
alongside `aegis:trackedBy`, and the overdue traceability read accepts both
(#369).

Use the existing source release proof and tag-triggered Release workflow after
complete CI. Verify source and wheel checksums, source revision, desktop assets
and trusted repository-pendant readback separately. Retain verified v0.1.13
artifacts for rollback and never overwrite a published tag. Consumer upgrades
require their own reviewed pins and verification.

## v0.1.15 — prepared, never tagged

This release preparation selects the source changes through
`be605c38a8d62eb8ad7d7eac69493d50df247d5a`, after v0.1.13. Publication is
pending the existing Release workflow; no tag, artifact digest or installation
is claimed here. Python project, CLI, plugin and marketplace versions agree
on 0.1.15. The lockfile updates only the local project version.

v0.1.14 was prepared at `4e1efb524b59ff4886fdf1fc72fe9678f7372297` but never
tagged. Main moved past that preparation before the governed tag producer ran,
and the producer tags only the exact merged preparation, so v0.1.14 is
superseded and will not be published. v0.1.15 carries the v0.1.14 source plus
the 17 later changes (#384 to #405).

Beyond v0.1.14, the source includes exact-node PR state and open-PR focus
queries; typed repository targets on edge-only GitHub deliveries; a public-scope
test that refuses personal interfaces; release publication bound to the exact
merged preparation, refusal of annotated tags and a tag provenance audit;
ingress drain passes that stop on an indeterminate write, with request-phase
failures treated as determinate; repository metadata checks at each batch
write; the Desire Path feedback pack; the OAuth resource-server connector front
and issuer probe; an index for the delivery retention purge; profile shapes
naming `sh:NodeShape` so the receiver admits the jobs pendant; stream
verification kept across a planned restart on a quiet board; and Developer ID
signing and notarization of macOS desktop bundles when credentials are
configured.

Use the existing source release proof and tag-triggered Release workflow after
complete CI. Verify source and wheel checksums, source revision, desktop assets
and trusted repository-pendant readback separately. Retain verified v0.1.13
artifacts for rollback and never overwrite a published tag. Consumer upgrades
require their own reviewed pins and verification.

## v0.1.14 — prepared, never tagged

This release preparation selects the source changes through
`c3c4d6943b218f74e83e2fb9225e7f52359cc87a`, after v0.1.13. Publication is
pending the existing Release workflow; no tag, artifact digest or installation
is claimed here. Python project, CLI, plugin and marketplace versions agree
on 0.1.14. The lockfile updates only the local project version.

The source includes Directive work-item links written as both
`quechua:aboutWorkItem` and `aegis:trackedBy`, with overdue reads accepting
either; assignee validation against tracker evidence; refusals that name the
refusing property; memory IRIs under `https://camayoc.local/mem/` by default;
`cy queries check|sync`; bounded ingress requeue and drain sizing; and release
compatibility over blank-node components.

Use the existing source release proof and tag-triggered Release workflow after
complete CI. Verify source and wheel checksums, source revision and trusted
repository-pendant readback separately. Retain verified v0.1.13 artifacts for
rollback and never overwrite a published tag. Consumer upgrades require their
own reviewed pins and verification.

## v0.1.13 — preparation

This release preparation selects the source changes through
`d6fbf6aa564e32c574242bd34a0e0ebebd1a5582`, after v0.1.12. Publication is
pending the existing Release workflow; no tag, artifact digest or installation
is claimed here. Python project, CLI, plugin and marketplace versions agree
on 0.1.13. The lockfile updates only the local project version.

The source includes private local memory provisioning and free-text recall with
explicit truncation; native Claude Desktop bundles for macOS and Windows;
governed Directive tracking links; batched GitHub ingress and verdict reads;
source-adoption custody and moved-operation verification; isolated CycloneDX
build provenance; per-item cost queries with observed-source coverage; and the
offline jobs pack carried by the trusted repository pendant.

Use the existing source release proof and tag-triggered Release workflow after
complete CI. Verify source and wheel checksums, source revision, desktop assets
and trusted repository-pendant readback separately. Retain verified v0.1.12
artifacts for rollback and never overwrite a published tag. Consumer upgrades
and live shape admission require their own reviewed pins and verification.

## v0.1.12 — published 2026-11-29

Source revision: `ec5d4acc6f88a18aeac433175406ffba6faaf73c`.
[Release](https://github.com/intigraph/camayoc/releases/tag/v0.1.12).
The [Release run](https://github.com/intigraph/camayoc/actions/runs/46263693803)
published the source archive and wheel at 12:50 UTC. Its source/wheel
verification, publication and trusted repository-pendant readback jobs all
succeeded; pendant verification completed at 13:09 UTC.

This release adds the dependency-free `cy` / `camayoc` Python wheel alongside
our source archive. All four version declarations (Python project, CLI, plugin
and marketplace) agree on 0.1.12. The release proof builds the wheel from the
verified source archive, installs it in a clean environment away from the source
tree, and exercises both entry points, the packaged primer and generated entity
definitions. `source.json` binds the wheel digest to the same source revision;
`SHA256SUMS` covers both artifacts. The build backend is pinned.

The source delta since v0.1.11 includes Alertmanager ingress, deterministic
release asset checks, repository review-mode queries, receiving-restart recovery,
review closure fixes and Directive deadline isolation. It also includes the
accepted packs design; publication does not implement its later phases or load
new shapes into a running store.

The published [source receipt](https://github.com/intigraph/camayoc/releases/download/v0.1.12/source.json)
binds both artifacts to that source revision, and
[SHA256SUMS](https://github.com/intigraph/camayoc/releases/download/v0.1.12/SHA256SUMS)
lists their digests. Verify the downloaded artifacts against those receipts
before installing the published wheel:

```bash
uv tool install https://github.com/intigraph/camayoc/releases/download/v0.1.12/camayoc-0.1.12-py3-none-any.whl
cy --version
```

Expected version: `camayoc 0.1.12`. Retain v0.1.11 source artifacts for rollback;
consumer adoption remains a separate pinned upgrade. No PyPI publication is
claimed: the wheel is a GitHub release asset.

## v0.1.11 — published 2026-11-24

Source revision: `78e59e036605b974f958781e611fdacfef47964f`.
[Release](https://github.com/intigraph/camayoc/releases/tag/v0.1.11).
This source release includes GitHub discussion ingress, event-armed review
deadlines, recruitment draining and exact native closure time/reason.
It predates wheel publication.

The [Release run](https://github.com/intigraph/camayoc/actions/runs/45503532973)
published source successfully at 22:50 UTC. Pendant readback failed at 23:30 UTC
with `repository pendant unverified after bounded trusted-producer wait; exit=1`.
GitHub's release asset records show all three pendant assets were uploaded on
2026-11-25 at 04:11:48 UTC, after the bounded wait had ended. This establishes
late asset availability; the underlying producer delay is not established by
that job. The failure did not retract the already published source release.
Do not weaken the verifier, extend waits without evidence, or replay a consumed
producer attempt to make the historical run green. Verify the late assets
against the exact release revision separately. On 2026-11-28, rerunning the
current verifier against `78e59e036605b974f958781e611fdacfef47964f` passed
checksum, provenance, member and share-content checks on those late assets.

## v0.1.10 — published 2026-11-21

[Release](https://github.com/intigraph/camayoc/releases/tag/v0.1.10).
Carries explicit typed Directive traceability deadlines (#269); the Release
workflow, including pendant verification, succeeded. Source archive only.

## v0.1.9 — published 2026-11-21

[Release](https://github.com/intigraph/camayoc/releases/tag/v0.1.9).
Carries the reviewed Directive deadline contract in the release profile (#268)
and the deferred traceability deadline and work-item reconciliation fixes since
v0.1.8. The Release workflow, including pendant verification, succeeded.
Source archive only.

## v0.1.8 release preparation

This source release carries the reviewed `MemberOfShape` change from
[PR254](https://github.com/intigraph/camayoc/pull/254), merged at
`a4c1964ccf441cc19d945c440a07c5ce0d0c2f51`. The release scope is recorded in
[`release-notes/v0.1.8.json`](release-notes/v0.1.8.json).

The software-factory domain pack admits one more `member_of` target: the exact
typed process rulebook `aegis:aegis-crew-process-rules` (a Document). Arbitrary
Documents remain refused. The upstream fixture is re-pinned to Quipu `e715342b`,
whose only change to the pinned file since the previous pin is that same branch;
all NodeShape names are retained. This is a source delta relative to v0.1.7 and
must not be represented as an isomorphic replacement of an installed snapshot.

Use the existing source-release workflow after one independent peer and complete
CI. Verify the published source revision, archive checksum, `source.json` and the
carried compatibility manifest separately. Retain verified v0.1.7 artifacts as the
previous release rollback. Runtime adoption needs a reviewed consumer pin change and
its own admission; this release loads nothing.

## v0.1.7 release preparation

This source release includes the reviewed domain placement and raw alias controls
from [PR231](https://github.com/intigraph/camayoc/pull/231), merged at
`f6372f6e43e762385b0b573c2ca5432afff544c9`. The release scope is recorded in
[`release-notes/v0.1.7.json`](release-notes/v0.1.7.json).

The domain fixture retains all 120 NodeShape names and carries five optional
`CommandDiskImpactObservation` constraints from the pinned upstream source:
`commandClass`, `aggregateState`, `runCount`, `maximumDeltaBytes` and
`p95DeltaBytes`. This is a source delta relative to the prior published bundle;
it must not be represented as an isomorphic replacement of an installed snapshot.
The five additive property/rule files compose to all 655 input triples and remain
inactive. Raw WorkItem/Bead views follow existing class mappings to canonical
Action IDs; calendar Vtodo remains a separate exactMatch-linked node. No legacy
type rewrite or inference activation accompanies publication.

Use the existing source-release workflow after one independent peer and complete
CI. Verify the published source revision, archive checksum, `source.json`, carried
compatibility manifest and repository pendant separately. Retain verified v0.1.6 artifacts as the previous release rollback. Existing
consumers keep their own exact prior pins until separately admitted adoption;
this release does not assert that consumers already run v0.1.6. Publishing immutable assets
cannot be undone by a Git revert: retain prior artifacts and do not overwrite or
reuse a published tag. Runtime adoption needs a reviewed pin/adapter change,
same-SHA lab rehearsal, exact named-set assertions and a proved inverse before
its separately admitted scoped operator apply. No production shape removal is
part of this release.

## v0.1.6 release preparation

Both plugin metadata files declare `0.1.6`. The release revision must also include
the private repository-share query budget correction (#218) and the shared-node
exclusion query optimization (#220). The earlier version-only merge (#219)
predates #220 and is not a suitable release revision.

Publish through the existing Release workflow from the reviewed release
preparation merge, then verify both the source assets and the trusted producer's
repository pendant assets. Source publication alone does not establish pendant
acceptance. Keep existing consumers pinned to v0.1.5 until their separate upgrade
and verification gates pass; do not replay its consumed producer attempt.

Camayoc releases contain the tracked source tree used by the plugin and shell
bootstrap, plus deterministic compatibility files built from that archived source. They do not contain a native Camayoc executable.

A stable version tag matching both plugin metadata files produces these source assets:

- `camayoc-vMAJOR.MINOR.PATCH.tar.gz`: tracked source under one enclosing directory.
- `SHA256SUMS`: the archive's SHA-256 digest and exact filename.
- `source.json`: repository, tag, full source revision, artifact name and digest.

From v0.1.12, the release also carries `camayoc-VERSION-py3-none-any.whl`,
covered by the same `SHA256SUMS` and a `wheel` descriptor in `source.json`.
The source archive and compatibility descriptors retain their existing formats.

Download the selected release assets and verify before extracting:

```bash
sha256sum -c --ignore-missing SHA256SUMS
tar -xzf camayoc-v0.1.0.tar.gz
```

From v0.1.17, `SHA256SUMS` also lists the Claude Desktop `.mcpb` bundles, so
`--ignore-missing` skips any assets you did not download.

The checksum establishes agreement with the published asset. Automated consumers
must also pin the independently reviewed digest and revision; a checksum fetched
from the same release is not an independent source of trust.

The Release workflow accepts an existing stable tag on main, either from its tag
push or an explicit dispatch. Before publication, the shared source-release proof
runs lint, private-key checks, the full test suite and packaging controls. It then
extracts the actual archive and runs bootstrap, repeat-bootstrap and ingest/refusal
controls against disposable loopback Quipu using the same reviewed dependency as
the existing integration job. A missing dependency or failed proof stops publication.
The same proof runs on packaging pull requests without publication permissions.

### Tag provenance

Stable tags come only from the governed tag producer, which creates a
lightweight ref through the forge's create-only ref API and journals each request
first. A hand-cut tag does not replace its checks. Release preparation reads the
tag's ref from the forge and refuses an annotated tag, since the producer never
makes one. A lightweight tag pushed by hand still passes that check, so it does
not prove who created the tag.

`scripts/release_tag_provenance.py` reports every stable tag on the remote with
no verified journal record for the same name and target:

```bash
python3 scripts/release_tag_provenance.py --journal JOURNAL_DIR --enforce-from vX.Y.Z
```

It exits 0 when every enforced tag is journaled, 1 with an `ALERT` listing each
`annotated`, `unjournaled`, `target-mismatch`, `journal-pending` or
`journal-invalid` tag, and 2 (`UNKNOWN`) when the journal or remote cannot be
read. Tags below `--enforce-from` are still listed. A finding is about who made
the tag, not about its content: it never says the target is wrong, and the check
creates, moves or deletes no tag.

Packaging reads an exact Git revision. Untracked files and modified checkout bytes
never enter the bundle. Stable versions must agree with both metadata files, and
the output directory must be empty. Repeating the same revision with the workflow's
Python 3.11 runtime produces the same archive bytes. Existing releases are not
overwritten. Publishing a source bundle does not install it or activate a service.

## Domain compatibility artifact

When the archived revision carries the pinned original domain ontology and its
compiler, the same producer adds `compatibility/aegis/` inside the existing source
tarball. Its `manifest.json` names every per-domain file, SHA256, byte count and
shape count. `source.json` adds a `compatibility` descriptor with that manifest's
path and SHA256. No extra release, publisher or automatic loader is introduced.
Older revisions without those inputs retain their original source-only format.

The build uses only archived Git objects, including the frozen upstream fixture;
dirty working files cannot alter its inputs. The compiler requires RDFLib 7.6.0,
restores original target IRIs and proves the independently parsed serialized
union RDF-isomorphic to the pinned upstream graph: 120 NodeShapes. Existing
legacy aliases and rule/property exclusions are not changed by packaging.

A consumer must independently pin the normal archive digest, full source revision
and compatibility manifest digest, verify regular members and all carried file
hashes, then use its normal scoped loader and rollback. A successful package does
not prove live loaded counts, current-data validation, alias-query equivalence or
removal of the old source copies. No tag, release or installed pin is selected by
this source change.
