# Public scope review: personal usage

**Implementation status:** review complete; the home-entertainment and
job-search interfaces are removed. The deployment domain under `shapes/aegis/`
is recorded as personal or deployment-specific but **not yet moved**, because a
deployment pins those files by commit and checksum. No git history was rewritten.

## Ruling

This public repository holds general agentic usage of the Quipu stack only.
Personal, household and deployment-specific extensions live elsewhere,
preferably by the same method Camayoc itself uses: a Quipu pendant plus command
declarations, kept in the deployment's own repository. Hostnames and crew names
are acceptable in public repositories; secrets and personal data are not. This
review is about scope, not name scrubbing.

## Method

A filename sweep of `main` produced the candidate list; a content grep then
looked for personal-usage terms (media playback, household devices, job search,
recruiters, compensation, family, seasonal events) across every tracked file.
Each hit was read and given one verdict below.

## Verdicts

| Area | Files | Verdict | Action |
|---|---|---|---|
| Home-entertainment interface | `interfaces/home.toml`, `interfaces/home.commands.ttl`, `camayoc_cli/home_device.py`, `camayoc_cli/data/home.shapes.ttl`, the home design note, its tests and fake device | Personal (household media playback and TV control) | **Removed.** The home-only device policy and media-server URL plumbing in `camayoc_cli/external_cli.py` went with it. |
| Job-search interface | `interfaces/job.toml`, `interfaces/job.commands.ttl`, `camayoc_cli/data/job.shapes.ttl`, `tests/fixtures/interfaces/job.nt` | Personal (roles, recruiters, compensation bands) | **Removed.** The generic local-graph adapter is now tested through the synthetic, unshipped `tests/fixtures/interfaces/sample.toml`. |
| Brief interface | `interfaces/brief.toml` | General: pins a release of a Quipu-stack component | Kept as the shipped external-cli example. |
| Jobs pack | `packs/jobs/`, `competency/jobs.md`, `scripts/repository_jobs.py`, `tests/test_jobs_pack.py` | General: ephemeral agent job kinds and their verdict contracts, not job search | Kept. |
| Deployment domain | `shapes/aegis/` (including `personal-media.shapes.ttl` and `homelab-infra.shapes.ttl`), `competency/aegis-*`, `scripts/build_aegis_compatibility.py`, `tests/test_aegis_*`, the upstream fixtures for that domain under `tests/fixtures/`, personal-media rows in `namespaces/intigraph/mapping.json`, the `FamilyMember`, `Movie` and `plexId` terms in `governance/`, and the shapes-split design note | Personal or deployment-specific | **Deferred.** A deployment pins these shape files by commit and sha256. They need a new home and a re-pin first; the domain removal plan in `docs/` describes the staged move. |
| Jev examples and secret detection fixtures | `docs/design/jev-typed-decisions.md`, `scripts/jev.py`, `scripts/jev_bench.py`, `scripts/settled_decisions.py`, `tests/test_memory_secret_rules.py` | Personal workflow references and deployment-specific examples | Removed the job-search example, documented portable key configuration and substituted synthetic paths in the tests. |
| Generic uses of "family" | windows, liveness, diagram fonts | Not personal (stream families, question families, font families) | None. |

## Example provenance

The memory design uses a fictional field guide to illustrate classification,
conflict resolution and migration. The GitHub ingress design specifies the
permissions and verification contract. Each deployment maintains its own
registration checklist.

The competency benchmark introduced in `3879b5c4` uses labelled questions.
Rows 1, 6, 13 and 14 exercise the crew task lifecycle templates for rationale,
conflict, source kind and point-in-time recall. Row 16 exercises document
chunk order. Row 23 adapts an earlier CLI example to test an ambiguous
choice between metric discovery and retrieval. These are authored inputs.
A host in a question supplies the subject, and the expected answer is a
question ID. The scorer does not query that host. The two historical result
files preserve the original inputs and predictions for reproducibility.

## Releases that contain removed files

The home and job interfaces first shipped in the `v0.1.12` source tag and are
in the `v0.1.12` and `v0.1.13` `cy` wheels. The deployment-domain shapes have
been in every source tag since `v0.1.3`; they are not in the wheel's package
data. Removing files from `main` does not withdraw those releases.

## Guard

`tests/test_public_scope.py` refuses a personal interface on `main`. It
rejects any declaration, generated surface, device helper or fixture
directory for a domain on its explicit list of personal domains. It also
rejects an interface TOML that declares one of those domains under another
file name. The list names domains, not words, so general features such as
agent jobs are unaffected. Extend the list when a new personal domain
appears; never shorten it to admit one.

## Follow-up

- **Extension path.** `cy` reads interface declarations only from its own
  package data, so a personal repository cannot yet add a domain. Loading
  declarations from a host-local or pendant-carried source is the remaining
  work that lets personal domains return outside this repository.
- **Deployment domain move.** Run the staged plan, re-pin the deployment, then
  remove `shapes/aegis/` and its dependants here in a separate change.
- **History.** Whether git history needs rewriting is a separate decision for
  the maintainer; the default is no rewrite.
