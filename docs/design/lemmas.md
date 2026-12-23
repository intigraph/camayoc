# Design: lemmas, from question to enforcing shape

**Status: source slice built (2026-12-23) for the memory pack. It uses
Camayoc's own pack terms; the shared vocabulary is still to be proposed to
Quechua. No lemma is accepted, and nothing is loaded into a store.**

A competency question rests on conditions nobody wrote down. "What is the
current decision about X?" assumes that every decision says what was chosen. If
one does not, the stored query leaves it out and the answer looks complete.

A **lemma** is one such condition, written as a sentence. It names the questions
that depend on it, how strongly, and the shape that checks it. When validation
fails, the lemma tells you which answers to stop trusting.

The idea comes from Kurt Cagle's
[Competency Questions, Lemmas and Shapes](https://ontologist.substack.com/p/competency-questions-lemmas-and-shapes)
and Patrick Audley's
[Lemmas, Lambdas and Lattices for Executable Holons](https://theholonicweb.substack.com/p/lemmas-lambdas-and-lattices-for-executable).

## The record

`shapes/lemma.shapes.ttl` declares the terms and the shape that admits them.
`cl:` is `https://w3id.org/intigraph/camayoc/lemma/ns#`, a Camayoc scope for this
pack format.

| property | count | meaning |
|---|---|---|
| `schema:text` | 1 | the condition, in one sentence |
| `cl:level` | 1 | `MUST`, `SHOULD` or `MAY` |
| `cl:fromQuestion` | 1 or more | a `schema:Question` that depends on it |
| `cl:enforcedBy` | any | the shape, policy or stored query that checks it |
| `cl:onPath` | any | which property's constraints in that shape check it |
| `cl:origin` | 1 | `person` or `model`: who drafted it |
| `schema:creativeWorkStatus` | 1 | `proposed`, `accepted` or `rejected` |
| `aegis:decidedBy` | 1 once decided | the person who accepted or rejected it |

`cl:onPath` was not in the source article. It is needed because the memory
shapes put many constraints in one node shape, and the property shapes inside
are blank nodes with no name to point at.

Quechua retired its own `status` in favour of `schema:creativeWorkStatus`, so
the lemma uses that. Whether data meets a lemma is never stored. It changes with
the data, so the report computes it each time.

### What Quechua needs

Quechua owns the shared vocabulary, and as of 0.18.1 it has no lemma term. This
repository therefore declares nothing in Quechua's namespace. The proposal is one
class and five properties, with the meanings above:

| proposed Quechua term | pack term used until then |
|---|---|
| `Lemma`, a subclass of `prov:Entity` | `cl:Lemma` |
| `level` | `cl:level` |
| `fromQuestion`, range `schema:Question` | `cl:fromQuestion` |
| `enforcedBy` | `cl:enforcedBy` |
| `onPath` | `cl:onPath` |
| `origin` | `cl:origin` |

When Quechua publishes them, the pack and `lemma.py` switch to that namespace and
the declarations in `shapes/lemma.shapes.ttl` are deleted. No store holds a lemma,
so there is no data to migrate.

### Alignment to the Holon group

There is nothing to align to yet. The group's repository (`w3c-cg/holon` at
`2e58abdb`, 2026-11-20) contains no lemma term, and neither article publishes a
term IRI. The vocabulary links the articles with `rdfs:seeAlso`. The
`skos:closeMatch` links wait for a published namespace.

## Does Quipu's gate honour severity?

It depends on the write path. Measured on 2026-12-23 with Quipu 0.19.28 (commit
`5bae6129`), on a fresh local server for each row. The record broke one
`sh:minCount 1` constraint.

| severity | `quipu:onViolation` | `POST /episode` | `POST /knot` |
|---|---|---|---|
| Violation | not set | refused | refused |
| Warning | not set | written | **refused** |
| Info | not set | written | **refused** |
| Violation | `"emit"` | written | written |
| Warning | `"emit"` | written | written |
| Info | `"emit"` | written | written |

`/episode` refuses only on a Violation. `/knot` refuses on any result, because it
tests `conforms`, which SHACL defines as false for a result of any severity. The
refusal then reads "SHACL validation failed: 0 violation(s)".

Quipu 0.16.1 was stricter: without the annotation, `/episode` refused Warning
and Info results too. With it, every row was written there as well.

So severity alone does not make a shape advisory. A shape for a SHOULD or MAY
lemma also needs `quipu:onViolation "emit"`, on the node shape itself.
`lemma.py check` refuses an advisory shape without it. It also refuses a MUST
lemma whose shape has it, because Quipu would write the record anyway.

Two related behaviours, from the same build:

- `quipu validate` exits 1 on a Warning or Info result. Read its `violations`
  count, not its exit status.
- `quipu knot` on the command line wrote a record that broke a loaded Violation
  shape. It checked shapes only when given `--shapes`.

The `/knot` difference looks like an oversight in Quipu, and fixing it there
would remove the need for the annotation. This note changes nothing in Quipu.

## A model proposes, a person accepts

- The admission shape refuses an accepted or rejected lemma that does not name
  one `aegis:Person` or `schema:Person`. Quipu applies it once it is loaded.
- `lemma.py check` applies the same rule to the source files.
- `lemma.py enforce` prints a candidate shape only when every lemma that names
  it is accepted.
- The report calls a question untrustworthy only when an accepted lemma is
  breached. A breached proposal reads "untrustworthy if accepted".

This checks who is named, not who did the naming. A model that can write the
file can also type a person's IRI into it. Review of the change, or a signed
decision, has to supply that proof.

Shapes already in `shapes/agent-memory.shapes.ttl` were reviewed on their own.
They stay in force whatever the status of the lemmas that describe them.

## The report

`lemma.py report` reads Quipu's JSON validation report and the data it was run
on. It matches each result to a lemma by record, property and message. The message
is needed because two lemmas can check different things about one property.

| lemma verdict | meaning |
|---|---|
| `OK` | checked against at least one record, no failure |
| `BREACHED`, `GAP`, `UNUSED` | a MUST, SHOULD or MAY failed |
| `NO DATA` | the shape ran and the data held no record for it |
| `NOT CHECKED` | the enforcer was not part of this validation |
| `UNENFORCED` | nothing enforces it |

| question verdict | meaning |
|---|---|
| `UNTRUSTWORTHY` | an accepted MUST is breached |
| `UNTRUSTWORTHY IF ACCEPTED` | a proposed MUST is breached |
| `UNKNOWN` | nothing breached, and at least one MUST was not checked |
| `DEGRADED` | only a SHOULD has a gap |
| `NO BREACH` | every MUST was checked or had no data |

Failures no lemma explains are listed at the end. On the test fixture that is a
missing `recordedBy`, which no memory question reads.

## What the memory questions showed

The seven stored memory queries had no competency question. They now have one
each, and the suite stands at 151 questions with 53 stored. Their answers depend
on 23 lemmas: 21 MUST, one SHOULD and one MAY. Sixteen of the MUST lemmas are
already enforced. The other five are not:

| lemma | why it matters |
|---|---|
| Every memory record has a natural key. | The shape that requires a key targets only records that have one. A decision without a key passes validation, and the queries for questions 1, 2 and 7 leave it out. The change feed does return a directive without a key. |
| An expiry is a single UTC instant. | The recall queries compare expiry as text, so another offset gives a wrong answer without an error. A candidate shape is ready. |
| The instant a record was recorded is in UTC. | The handoff query and the change feed compare it as text, but its shape only requires an `xsd:dateTime`. A candidate shape is ready. |
| The instant a record was superseded is in UTC. | The change feed compares it as text, with the same gap. A candidate shape is ready. |
| At most one record per natural key is current. | Two current records both come back as the answer. Core SHACL cannot compare records, and Quipu refuses SHACL-SPARQL, so this needs a stored query. |

Until the first is enforced, no memory question can score better than `UNKNOWN`.

## Next

1. A person reviews the 23 proposed lemmas.
2. The terms above go to Quechua as a proposal. Its catalog tables need one row
   for the class and one for each new property.
3. `/knot` admits Warning and Info results in Quipu, or the difference is
   documented there as intended.
4. A shape or query covers the missing natural key and the duplicate current
   record.
5. The other slices get lemmas once the memory pack's have been reviewed.
