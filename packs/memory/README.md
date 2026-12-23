# Memory pack: questions and lemmas

The [agent-memory questions](../../competency/agent-memory.md) and the conditions
each answer depends on. [The design note](../../docs/design/lemmas.md) explains
lemmas and how Quipu treats their severity.

| file | what it holds |
|---|---|
| `lemmas.ttl` | seven questions and 23 lemmas, all drafted by a model and awaiting a person |
| `candidate-shapes.ttl` | four shapes for lemmas nothing enforced before; not for loading as is |
| `vocabulary.ttl` | terms the memory queries reuse |
| `manifest.json` | the files above and the shapes they refer to |

This pack is source only. Nothing here is loaded into a store.

## Accept or reject a lemma

A person edits the lemma in `lemmas.ttl`: set `schema:creativeWorkStatus` to
`"accepted"` or `"rejected"`, and add `aegis:decidedBy` with their own IRI. The
same file must type that IRI as `aegis:Person`. Leave `cl:origin` as it is.

```sh
just lemma check      # refuses an acceptance that names no person
just lemma enforce    # prints the candidate shapes that acceptance releases
```

## Report failures by lemma and question

Combine the shapes, validate with Quipu, then group the results:

```sh
cat shapes/agent-memory.shapes.ttl packs/memory/candidate-shapes.ttl > /tmp/shapes.ttl
quipu validate --shapes /tmp/shapes.ttl --data records.ttl --format json > /tmp/report.json
just lemma report --results /tmp/report.json --data records.ttl --with-candidates
```

Leave out the candidate shapes and `--with-candidates` to report on the shapes
in use today.
