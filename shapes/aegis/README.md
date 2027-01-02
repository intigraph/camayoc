# Staged domain profiles

These files transfer domain ownership from Quipu to Camayoc. They are source
candidates, with no automatic load, schedule or data rewrite. `placement.json`
records every source shape and the pinned Quipu and Quechua inputs.

- `homelab-infra.shapes.ttl`: hosts, containers, networking, services and storage.
- `personal-media.shapes.ttl`: accounts, libraries, people and entertainment.
- `software-factory.shapes.ttl`: crew, code production and shared work relations.
- `public-term-profiles.shapes.ttl`: existing DROP decisions target their public
  replacements, rather than adding homelab terms to Quechua.
- `shared-vocabulary.ttl`: unchanged declarations shared across constraints.

The test fixture `tests/fixtures/aegis-upstream/legacy-compatibility.shapes.ttl`
preserves the exact original bytes for a staged
load-before-remove transition. It is not a new canonical work-item profile.
Reversing only declared public-target substitutions and recombining the split
graphs, including the upstream KEEP-only test fixture, is RDF-isomorphic to that original.
Only `InternalIdentifierPatternShape` remains in that fixture for Quipu's
egress gate. Its placement record names `outward_scrub_patterns` in
`src/share_scrub.rs` at the exact reviewed Quipu revision; the compiler carries
that reference in the compatibility manifest. A historical KEEP label is not
an engine claim. Directive, verification, operational and incident constraints
belong to the software-factory pack, including both Directive shapes. Missing
or changed engine references and a domain row placed back in the engine fixture
refuse compilation. The fixture grants Camayoc no engine ownership or loading
authority. This is source equivalence, not a
claim that the new public targets already validate the production graph.

Work items use **Seeds**, whose authoritative source is referenced by exact
commit and blob paths in `seeds-profile.json`, not copied into this repository.
`schema:Action` is canonical. An iCalendar `Vtodo` is a separate node linked by
`skos:exactMatch`; it is not an identical IRI. Historical Bead/WorkItem names are
deprecated compatibility vocabulary. Camayoc's core WorkItem gate is retired;
the Seeds profile owns tracker validation and the governance terms on Actions.
Existing legacy-reader code does not authorize new legacy writes.

`competency/aegis-domain-classes.json` supplies executable class/label inventory
questions. Each runs against a positive fixture and a missing-label negative.
Those controls establish CQ coverage, not the full semantic coverage of every
domain question. The original constraints remain subject to the engine tests.

The copied property and rule files retain original bytes. In particular, the
property file documents domain-inference consequences and the transitive rules
are not automatically loaded. Their additive per-domain split is described below; retained engine
claims still require review before activation. No new inference is enabled here.

Rollout requires reviewed released artifacts, an admitted Gold pin candidate,
same-SHA rehearsal/apply, unchanged loaded-set count, no new data violations and
alias-query proof. Load destination bytes before removing Quipu source copies.
Retain prior exact pins/artifacts for the scoped rollback. No live unload is
part of this source change.

## Existing CI entrypoint

The existing just test job executes profile-source and domain-pack controls.
The profile helper requires Git. It fetches the exact Seeds commit into a
temporary bare repository with object verification enabled. It computes
SHA256 from each pinned blob and compares the separately supplied bytes
before bootstrap contacts the server and again before profile submission.
Only the full profile is submitted. The manifest supplies both provider URLs.
A profile download that returns HTTP 429 or 5xx is tried three times in all,
with a short pause between tries. Any other error, or wrong bytes, stops at once.
Tests, bootstrap tests included, resolve the profile from the local copy in
`tests/fixtures/seeds-profile`, so they do not need the network for it.

For offline use, set `CAMAYOC_SEEDS_SOURCE` to a Seeds checkout containing
both files and the pinned Git objects. For an exported directory, also set
`CAMAYOC_SEEDS_GIT` to a local repository containing the commit. No local
branch or working tree determines the expected bytes. Missing or changed
source fails closed. Run `python scripts/seed_profile.py --check` to verify
without installing anything.

## Offline haul receipts

With the review dependencies installed, put `scripts` on the Python path
and call `seed_haul_receipt.receipt(graph, haul_id)` with an RDFLib graph
from one complete Seeds board snapshot. Run the offline examples with
`python -m unittest discover -s tests -p 'test_seed_haul_receipt.py'`.

- The haul supplies its identifier, closed status, `seeds:haulState`,
  `seeds:haulJob`, `seeds:haulStartedAt`, `schema:endTime` and the
  handoff's `seeds:haulReason`. A completed haul has no reason.
- Each `seeds:inHaul` link contributes one member. The matching
  `seeds:haulSlot` tuple gives its one-based position, even when the
  member has historical slots. The reader joins `seeds:haulActuals`
  outcomes by identifier and returns them in slot order.
- `remaining_ids` derives from every outcome other than `done`. It says
  nothing about current member status, ownership or later work. The
  snapshot cannot prove its own completeness or authenticate a job.
  Optional token counts, elapsed seconds, PR URLs and forced-handoff
  details are outside this projection. Missing measurements are unknown.

Seeds owns write validation and permits omitted actuals. This reader raises
`ValueError` when the evidence cannot establish a receipt, including absent
actuals, ambiguous slots, mismatched membership or unfinished outcomes on a
claimed completion. It never writes a second record. The full profile checks
RDF fields. The smaller server admission gate stays separate and cannot
prove receipt completeness. Only explicit bootstrap installs the full
profile. Revert the source change to restore the previous pin and reader
behavior. No store rollback is involved in an offline check.

## Build a lossless compatibility candidate

The public-term profiles change targets intentionally. They are not a drop-in
replacement for the old graph. Prepare the unchanged-validation phase offline:

```sh
python3 scripts/build_aegis_compatibility.py \
  --source /path/to/pinned/upstream/aegis-ontology.shapes.ttl \
  --output /path/to/new/compatibility-bundle
```

The builder verifies the upstream SHA256 recorded in `placement.json`, restores
the original targets, and requires the complete recombined graph to be
RDF-isomorphic to that source. It emits deterministic domain compatibility files,
shared declarations, and a **separate retained-engine candidate**. The engine
file is an upstream handoff artifact; Camayoc does not acquire engine ownership.
Each file has a hash and role in `manifest.json`. A missing constraint, changed
source, duplicate assignment or unknown pack path refuses before output creation.
An existing output directory is never overwritten.

These are source candidates, not an installer or Quipu share bundle. There is no
network request, release, shape load, data write or automatic activation. Rule
and property files are not part of this constraint-only bundle; their inference
behavior still needs its own review. A deployment must compose the declared
files into its existing loaded-set contract, retain previous pins, and measure
loaded vocabulary, data validation and alias-query behavior before removal of
the upstream copies. Source isomorphism does not establish those runtime gates.

## Per-domain property and rule source

`inference-placement.json` pins the three unchanged copied inputs and assigns
every subject to exactly one file under `inference/`. This is additive source,
not a replacement release payload or a new inference activation. Existing
constraint compatibility compilation and publication remain unchanged.

- `software-factory.properties.ttl` owns declarations with explicit domains
  (policy, principals, workflow, verification and code-production classes).
- `shared.properties.ttl` owns declarations without an explicit domain. Range
  alone does not establish an exclusive owner; none is invented here.
- `homelab-infra.rules.ttl` owns `runs_on_transitive`.
- `software-factory.rules.ttl` owns `git_commit_subsumes_commit`.
- `shared.rules.ttl` owns the cross-domain `depends_on_transitive` rule and the
  unchanged RuleSet/default-prefix declaration.

No personal-media-only property or rule exists in these three original inputs;
its constraints remain in the existing media pack. The placement test verifies
pinned input bytes, complete subject assignments, exact per-file graphs, no
duplicate triples and RDF-isomorphic union. A missing infra rule fails the
union control. Compose all manifest members before evaluating the original
rules: individual files are ownership units, not independent activation units.
The existing class-subsumption versus transitive-closure separation remains an
operator concern; this source stage does not load either or enable a reasoner.

Raw alias acceptance queries and their populated/negative controls are in
[`competency/aegis-work-aliases`](../../competency/aegis-work-aliases/README.md).
Use the staged [removal plan](../../docs/aegis-domain-removal-plan.md) for the
separate lab and deployment steps. No upstream compatibility copy is removed.
