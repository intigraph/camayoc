# Offline GitHub graph census

Use a complete, authorized UTF-8 N-Quads export from one snapshot. Supply
the exact ingress graph IRI, the vocabulary prefix used for
`inGitHubRepository` (including its delimiter) and an independent count of
**distinct quads in that graph at the same snapshot**. A line count or
membership count cannot establish completeness. Verify export integrity
separately. Matching cardinality cannot detect same-size substitutions.

With the locked Python 3.11 review environment already cached, run

```sh
uv run --offline --frozen --python 3.11 --group review \
  python scripts/github_graph_census.py "$SNAPSHOT" \
  --graph "$GITHUB_GRAPH" --namespace "$VOCAB_NS" --expected "$GRAPH_QUADS"
```

Keep scratch storage and the JSON report in the authorized environment.
The script uses temporary SQLite files and makes no service calls. Allow
disk space for the graph and indexes. Use a single document so blank node
labels retain their scope. All records must parse, including other graphs.
Only the selected graph contributes evidence or counts. The parser preserves
distinct literal lexical forms. Repeated RDF quads count once.

## Attribute deliveries before batches

An ingress batch merges several deliveries into one episode. The snapshot
alone cannot say which delivery described which subject, so a batch across
repositories stays ambiguous, and so do the fork descriptions of a pull
request. Add `--deliveries evidence.json` to attribute each delivery with
the [delivery plan](github-delivery-plan.md) first. The JSON object holds

- `watches`, a list of authorized `node_id` and `full_name` bindings.
- `admitted_types`, a list of `[entity name, class]` pairs proven without
  the fork descriptions themselves.
- `deliveries`, a list with one `authenticated_id`, `payload` and full
  mapper `body` per activity, before batching and repository elision.
  Preserve the original order within each batch.

The evidence contains webhook payloads. Keep it with the snapshot. It
requires the configured ingress graph and can be at most 64 MiB.

An episode is reconciled only when every activity it generated has a plan
and the snapshot states that activity's planned repository. Each planned
subject then takes the owner from its own delivery, if the snapshot states
that membership too. Fork descriptions count as `foreign`, outside every
repository. A fork with its own delivery keeps its quads, and only the
link to the base delivery's episode is foreign. Everything else keeps the
episode-wide rule below.

When confirmed activities span repositories, the census rebuilds the
batch in evidence order. It counts the episode's type (`Episode`),
`label` and `source` once in `shared` only if all three match the expected
metadata under the supplied namespace. Other episode facts stay ambiguous.
For example, two repositories can own 40 quads each while sharing three
episode quads, accounting for 83 distinct quads. Even if every quad is
accounted for, a mixed episode exits 1 pending original delivery evidence.

The report adds `shared`, `foreign` and `deliveries`, with `supplied`,
`reconciled`, `refused`, `mixed_episodes` and `unplanned_episodes` counts. A refused plan, a delivery
missing from the snapshot or an unplanned episode prevents qualification.
Malformed evidence or two deliveries for one activity exit 2. The
[owner layout](github-owner-layouts.md) comparison refuses these reports.

## Reading the report

- `source` counts distinct selected quads. `duplicates` counts extra selected
  records. `memberships` counts distinct repository links for comparison.
- Repository IRIs own themselves when typed as `GitHubRepository` or named
  by membership. Membership also assigns the subject. A `GitHubActivity`
  with membership identifies its generating episode through
  `prov:wasGeneratedBy`. Other entities, including blank nodes, inherit
  evidence from their generators and `prov:wasDerivedFrom` sources.
  Ordinary links never transfer ownership.
- Each quad follows its subject. Conflicting candidates leave **all** that
  subject's quads ambiguous, including membership edges. Missing evidence
  leaves them unassigned. No order, name or URL breaks ties. A reference
  between two uniquely resolved, different owners contributes one to
  `foreign_references` within the source repository's `quads`, never an
  extra quad. Unknown targets cannot establish a foreign reference.
- Exit 0 requires a nonempty graph, the expected total, conservation
  (`assigned + foreign + shared + ambiguous + unassigned = source`,
  with `foreign` and `shared` zero without delivery evidence) and zero unresolved quads.
  Exit 1 emits an unqualified report. Exit 2 refuses input or processing
  errors without totals. Limits are 8 MiB per LF-delimited line, 10,000
  reported repositories and three distinct ownership candidates per source
  quad on average across the graph.

Qualification covers only graph accounting under these evidence rules.
It does not establish delivery rates, watch authorization or migration
readiness. Review unresolved ownership against the original snapshot.
