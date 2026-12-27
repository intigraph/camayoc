# Repository pendant source

The repository-owned release job exports code and document **pointers**, plus
reviewed summaries of ideas, interfaces, decisions, freshness and starting points.
It does not export source chunk text or line spans. Source witnesses bind each
summary to its defining tracked file. The native index must resolve every
curated pointer before the build can proceed. Stored queries and validating
shapes travel with the share.

Source hashes are generated, never manually refreshed as part of a source edit.
CI runs `python3 scripts/build-repository-knowledge.py --refresh` on PR, merge-queue
and main checkouts and retains the registry as a CI artifact. Regeneration at the
merge-queue boundary uses the existing `merge_group` workflow without branch
writes or additional credentials. Fork PRs use the same read-only workflow.
Generated hashes need no source commit.

The release renderer also hashes the source snapshot directly, so the emitted
`sourceHash` always describes the content being packaged. A changed source emits
a warning to review its curated summary; regeneration changes neither summary
text nor review dates. The registry hashes are comparison baselines, not proof
that a summary has been reviewed again. Missing sources, escaping paths and
unresolved indexed pointers still refuse publication. The alignment carrier seal
is a separate approval boundary and remains checked rather than regenerated.

`alignments.ttl` is currently a valid empty SSSOM/RDF carrier. Its accompanying
status file explicitly records zero approved mappings and seals those bytes.
This is not evidence of global absence. Missing, changed or malformed input
refuses; an explicit empty carrier does not. Dependencies and glossary references
are not identity alignments. Code/commit deduplication and unrelated exactMatch
records are not cross-repository mapping approval.

Candidate mappings must go through Quipu's existing `align propose` and
`align decide` curation path. Keep their source graphs and source witnesses;
do not fill an approval author from a lexical score. Only the reviewed mapping
record may produce derived identity through the engine's existing apply path.
The current source profile deliberately does not import arbitrary nonempty
mapping data until an actual curated artifact and its transport are reviewed.

The copied release workflow verifies the three public assets only after the
ordinary release finishes. The managed trusted host runs this repository's own
publisher, keeps its publication policy private, pins both native engine
executables and the indexer, and refuses retained uncertain upload outcomes.
Default configuration still publishes only the existing Quipu corpus. Enabling
another repository requires its actual trusted host configuration and a clean
release containing this job; committing this source does not publish an asset.

The release job waits at most 40 minutes for the three assets, reads included.
While one is absent it also reads the producer's small public status file,
`camayoc-<tag>-repository-share-status.json`. That file can only end the wait
early: a valid `failed` status stops the job with its failure class and a
sentence kept in the verifier. It never proves a pendant. A complete set of
assets always wins over the status and gets every check, so a set that fails a
check still fails the job. A missing, malformed or unknown status, or one for
another repository or release, changes nothing: the job keeps waiting. Its log
shows each change, such as `queued, builds ahead: 2`, and the final error names
the last known state. Text from the status file is never printed. If the
producer repeats a failed build later, run the release job again.

The publisher requires the engine's model/digest/dimension manifest recipe.
Loading and vector rebuilding belong to the native engine. No hosted job gets
private publication policy or a new credential route. These source controls do
not establish public asset availability, live loading or service acceptance.

Camayoc query names use the `camayoc_repository_` prefix so importing another
repository pendant does not reuse these names. Fresh indexing explicitly uses
`camayoc`; the release builder must resolve every curated pointer in that actual
private index.
