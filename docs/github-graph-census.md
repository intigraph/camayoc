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
  (`assigned + ambiguous + unassigned = source`) and zero unresolved quads.
  Exit 1 emits an unqualified report. Exit 2 refuses input or processing
  errors without totals. Limits are 8 MiB per LF-delimited line, 10,000
  reported repositories and three distinct ownership candidates per source
  quad on average across the graph.

Qualification covers only graph accounting under these evidence rules.
It does not establish delivery rates, watch authorization or migration
readiness. Review unresolved ownership against the original snapshot.
