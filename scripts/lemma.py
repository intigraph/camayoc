#!/usr/bin/env python3
"""Check a pack's lemmas, report validation failures by lemma, release shapes.

A lemma is one condition a competency question depends on. It names its level
(MUST, SHOULD, MAY), its questions, and the shape that enforces it. See
docs/design/lemmas.md.

    lemma.py check                               is the lemma file consistent?
    lemma.py report --results R.json --data D    group failures by lemma and question
    lemma.py enforce                             print the shapes accepted lemmas release

`report` reads what Quipu already prints: `quipu validate --format json`, or the
body of POST /validate or a refused POST /knot. It runs no validator and writes
nothing. Satisfaction is a judgment about data at one moment, so it is computed
here and never stored on the lemma.

Exit: 0 done (for `report`: no accepted MUST is breached), 1 a finding,
2 unusable input.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from rdflib import Graph, Literal, Namespace, RDF, RDFS, SH, URIRef

sys.path.insert(0, str(Path(__file__).resolve().parent))
import competency  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
PACK = ROOT / "packs/memory"
#: Camayoc's own pack vocabulary, until Quechua publishes shared lemma terms.
CL = Namespace("https://w3id.org/intigraph/camayoc/lemma/ns#")
AEGIS = Namespace("http://aegis.gastown.local/ontology/")
SCHEMA = Namespace("https://schema.org/")
ON_VIOLATION = (URIRef("http://quipu.dev/ontology/onViolation"),
                URIRef("https://quipu.dev/ontology/onViolation"))
SEVERITY = {"MUST": SH.Violation, "SHOULD": SH.Warning, "MAY": SH.Info}
#: What a lemma's failures mean, by level.
FAILED = {"MUST": "BREACHED", "SHOULD": "GAP", "MAY": "UNUSED"}


class Unusable(Exception):
    """The input cannot be read as what it claims to be."""


def local(iri):
    return str(iri).rstrip("/").replace("#", "/").rsplit("/", 1)[-1]


def load(paths):
    graph = Graph()
    for path in paths:
        try:
            graph.parse(path)
        except Exception as exc:
            raise Unusable(f"{path}: {exc}") from exc
    return graph


class Lemma:
    def __init__(self, graph, node):
        def one(predicate):
            value = graph.value(node, predicate)
            return None if value is None else str(value)

        self.iri = node
        self.id = local(node)
        self.text = one(SCHEMA.text)
        self.level = one(CL.level)
        self.status = one(SCHEMA.creativeWorkStatus)
        self.origin = one(CL.origin)
        self.deciders = list(graph.objects(node, AEGIS.decidedBy))
        self.questions = sorted(graph.objects(node, CL.fromQuestion))
        self.enforcers = sorted(graph.objects(node, CL.enforcedBy))
        self.paths = {str(p) for p in graph.objects(node, CL.onPath)}


def lemmas_in(graph):
    return [Lemma(graph, n) for n in sorted(graph.subjects(RDF.type, CL.Lemma))]


def questions_in(graph):
    """Question IRI -> suite id, in suite order."""
    found = {q: str(graph.value(q, SCHEMA.identifier))
             for q in graph.subjects(RDF.type, SCHEMA.Question)}

    def order(item):
        stem, _, number = item[1].partition("#")
        return stem, int(number) if number.isdigit() else 0, item[1]
    return dict(sorted(found.items(), key=order))


def constraints(shapes, shape, paths):
    """The shape's property constraints on the given paths, or all of them."""
    return [p for p in shapes.objects(shape, SH.property)
            if not paths or str(shapes.value(p, SH.path)) in paths]


def is_node_shape(shapes, node):
    return (node, RDF.type, SH.NodeShape) in shapes


def emits(shapes, shape):
    return any((shape, p, Literal("emit")) in shapes for p in ON_VIOLATION)


def check(graph, shapes, suite=None):
    """Every inconsistency between the lemmas, the suite and the shapes."""
    problems = []
    suite = {q.id: q.text for q in competency.parse_suite(ROOT / "competency")} if suite is None else suite
    for question, identifier in questions_in(graph).items():
        text = str(graph.value(question, SCHEMA.text))
        if identifier not in suite:
            problems.append(f"{identifier}: not in the competency suite")
        elif suite[identifier] != text:
            problems.append(f"{identifier}: text differs from the competency suite")

    for lemma in lemmas_in(graph):
        def bad(message):
            problems.append(f"{lemma.id}: {message}")

        if not (lemma.text or "").strip():
            bad("has no text")
        if lemma.level not in SEVERITY:
            bad(f"level is {lemma.level!r}, not MUST, SHOULD or MAY")
            continue
        if lemma.origin not in ("person", "model"):
            bad(f"origin is {lemma.origin!r}, not person or model")
        if not lemma.questions:
            bad("no question depends on it")
        for question in lemma.questions:
            if (question, RDF.type, SCHEMA.Question) not in graph:
                bad(f"depends on undeclared question {question}")

        if lemma.status not in ("proposed", "accepted", "rejected"):
            bad(f"status is {lemma.status!r}, not proposed, accepted or rejected")
        elif lemma.status == "proposed":
            if lemma.deciders:
                bad("is proposed but names a decider")
        elif len(lemma.deciders) != 1 or not is_person(graph, lemma.deciders[0]):
            bad(f"is {lemma.status} without exactly one deciding Person")

        for enforcer in lemma.enforcers:
            if not is_node_shape(shapes, enforcer):
                # A policy or stored query lives outside these shape files.
                if not str(enforcer).startswith("urn:quipu:query:") and not is_policy(graph, enforcer):
                    bad(f"enforcer {local(enforcer)} is not a known shape, policy or stored query")
                continue
            found = constraints(shapes, enforcer, lemma.paths)
            missing = lemma.paths - {str(shapes.value(p, SH.path)) for p in found}
            for path in sorted(missing):
                bad(f"{local(enforcer)} has no constraint on {local(path)}")
            for prop in found:
                severity = shapes.value(prop, SH.severity) or SH.Violation
                if severity != SEVERITY[lemma.level]:
                    bad(f"is {lemma.level} but {local(enforcer)} raises {local(severity)}")
            if lemma.level == "MUST" and emits(shapes, enforcer):
                bad(f"is MUST but {local(enforcer)} has quipu:onViolation "
                    '"emit", so Quipu would write the record anyway')
            if lemma.level != "MUST" and not emits(shapes, enforcer):
                bad(f"is {lemma.level} but {local(enforcer)} lacks quipu:onViolation "
                    '"emit", so /knot would refuse the write')
    return problems


def is_person(graph, node):
    return any((node, RDF.type, c) in graph for c in (AEGIS.Person, SCHEMA.Person))


def is_policy(graph, node):
    return any(local(t) == "Policy" for t in graph.objects(node, RDF.type))


def instances(data, classes):
    """Nodes of any given class or its subclasses; None when no class is given."""
    classes = list(classes)
    if not classes:
        return None
    return {str(n) for cls in classes for sub in data.transitive_subjects(RDFS.subClassOf, cls)
            for n in data.subjects(RDF.type, sub)}


def seen_by(entry, reads):
    """The lemma's entry as one question sees it: failures outside the records
    that question reads do not count against it. An enforcer that did not run
    still leaves the lemma unchecked."""
    if reads is None or not entry["failures"] or reads & set(entry["failures"]):
        return entry
    return {**entry, "verdict": "NOT CHECKED" if entry["not_checked"] else "OK"}


def explains(shapes, shape, paths, row):
    """Whether a result came from the shape's constraints on the given paths.

    Two lemmas can share a path, so the message decides between them. A
    constraint or a result without one is matched on its path alone.
    """
    if not paths:
        return True
    for prop in constraints(shapes, shape, paths):
        messages = {str(m) for m in shapes.objects(prop, SH.message)}
        if str(shapes.value(prop, SH.path)) == row["path"] and (
                not messages or row.get("message") in messages | {None}):
            return True
    return False


def focus_nodes(shapes, shape, data):
    """The nodes a shape targets in the data, for the targets this repo uses."""
    nodes = {str(n) for n in shapes.objects(shape, SH.targetNode)}
    nodes |= instances(data, shapes.objects(shape, SH.targetClass)) or set()
    for prop in shapes.objects(shape, SH.targetSubjectsOf):
        nodes |= {str(n) for n in data.subjects(prop, None)}
    for prop in shapes.objects(shape, SH.targetObjectsOf):
        nodes |= {str(n) for n in data.objects(None, prop)}
    return nodes


def read_results(payload):
    """Results from the CLI (`results`) or the server (`issues`)."""
    if not isinstance(payload, dict) or not isinstance(payload.get("conforms"), bool):
        raise Unusable("not a Quipu validation report: no boolean `conforms`")
    rows = payload.get("results", payload.get("issues"))
    if rows is None and payload["conforms"]:
        return []
    if not isinstance(rows, list) or any(
            not isinstance(r, dict) or "focus_node" not in r or "path" not in r for r in rows):
        raise Unusable("not a Quipu validation report: no result list")
    if not rows and not payload["conforms"]:
        raise Unusable("the report does not conform but lists no result")
    return rows


def report(graph, shapes, data, rows):
    """Join results to lemmas, then lemmas to questions.

    The join is (enforcing shape's focus nodes, path, message), not the result's
    source shape: the memory property shapes are blank nodes, whose labels do not
    survive from one parse to the next.
    """
    claimed, entries = set(), []
    for lemma in lemmas_in(graph):
        entry = {"lemma": lemma.id, "text": lemma.text, "level": lemma.level,
                 "status": lemma.status, "origin": lemma.origin,
                 "questions": [str(graph.value(q, SCHEMA.identifier)) for q in lemma.questions],
                 "enforcedBy": [local(e) for e in lemma.enforcers],
                 "not_checked": [], "checked_nodes": 0, "failures": []}
        entries.append(entry)
        known = [e for e in lemma.enforcers if is_node_shape(shapes, e)]
        if lemma.status == "rejected":
            entry["verdict"] = "REJECTED"
            continue
        if not lemma.enforcers:
            entry["verdict"] = "UNENFORCED"
            continue
        # A policy, a stored query, or a shape this validation did not run.
        entry["not_checked"] = [local(e) for e in lemma.enforcers if e not in known]
        targets = {e: focus_nodes(shapes, e, data) for e in known}
        nodes = set().union(*targets.values())
        entry["checked_nodes"] = len(nodes)
        failed = set()
        for index, row in enumerate(rows):
            if any(row["focus_node"] in targets[e] and explains(shapes, e, lemma.paths, row)
                   for e in known):
                claimed.add(index)
                failed.add(row["focus_node"])
        entry["failures"] = sorted(failed)
        if failed:
            entry["verdict"] = FAILED[lemma.level]
        elif entry["not_checked"]:
            entry["verdict"] = "NOT CHECKED"
        else:
            entry["verdict"] = "OK" if nodes else "NO DATA"

    questions = []
    for question, identifier in questions_in(graph).items():
        reads = instances(data, graph.objects(question, SCHEMA.about))
        mine = [seen_by(e, reads) for e in entries if identifier in e["questions"]]
        questions.append({"question": identifier, **judge(mine)})
    return {
        "lemmas": entries,
        "questions": questions,
        "unattributed": [r for i, r in enumerate(rows) if i not in claimed],
    }


def judge(entries):
    """One question's trust, from the lemmas it depends on.

    Only an accepted lemma can make a question untrustworthy. A breached
    proposal is shown as what would follow if a person accepted it.
    """
    def named(verdicts, level=None, status=None):
        return [e["lemma"] for e in entries if e["verdict"] in verdicts
                and level in (None, e["level"]) and status in (None, e["status"])]

    breached = named({"BREACHED"}, status="accepted")
    proposed = named({"BREACHED"}, status="proposed")
    unknown = named({"UNENFORCED", "NOT CHECKED"}, level="MUST")
    gaps = named({"GAP"})
    if breached:
        verdict = "UNTRUSTWORTHY"
    elif proposed:
        verdict = "UNTRUSTWORTHY IF ACCEPTED"
    elif unknown or not named({"OK", "NO DATA", "GAP", "UNUSED"}):
        verdict = "UNKNOWN"
    elif gaps:
        verdict = "DEGRADED"
    else:
        verdict = "NO BREACH"
    return {"verdict": verdict, "breached": breached, "breached_proposals": proposed,
            "unchecked": unknown, "gaps": gaps}


def render(result):
    lines = ["LEMMAS"]
    for e in result["lemmas"]:
        lines.append(f"  {e['verdict']:<12} {e['level']:<6} {e['status']:<9} {e['lemma']}"
                     f"  ({len(e['failures'])} of {e['checked_nodes']} nodes)  {e['text']}")
        lines += [f"{'':>15}{node}" for node in e["failures"]]
    lines += ["", "QUESTIONS"]
    for q in result["questions"]:
        lines.append(f"  {q['verdict']:<26} {q['question']}")
        for key, label in (("breached", "breached"), ("breached_proposals", "breached, not accepted"),
                           ("unchecked", "nothing checked"), ("gaps", "gap")):
            if q[key]:
                lines.append(f"{'':>29}{label}: {', '.join(q[key])}")
    lines += ["", f"FAILURES NO LEMMA EXPLAINS: {len(result['unattributed'])}"]
    lines += [f"  {r['focus_node']}  {r['path']}  {r.get('message')}" for r in result["unattributed"]]
    return "\n".join(lines)


def enforceable(graph, candidates):
    """Candidate shapes released by an accepted lemma, and the ones withheld.

    A shape shared by several lemmas is released only when all are accepted.
    """
    accepted, blocked = set(), set()
    for lemma in lemmas_in(graph):
        for enforcer in lemma.enforcers:
            (accepted if lemma.status == "accepted" else blocked).add(enforcer)
    shapes = set(candidates.subjects(RDF.type, SH.NodeShape))
    released = shapes & (accepted - blocked)
    out = Graph()
    for prefix, namespace in candidates.namespaces():
        out.bind(prefix, namespace)
    for shape in released:
        out += candidates.cbd(shape)
    return out, sorted(released), sorted(shapes - released)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=("check", "report", "enforce"))
    parser.add_argument("--pack", type=Path, default=PACK, help="pack directory (default: packs/memory)")
    parser.add_argument("--results", type=Path, help="Quipu validation report, JSON")
    parser.add_argument("--data", type=Path, help="the RDF that was validated")
    parser.add_argument("--with-candidates", action="store_true",
                        help="the validation also ran the pack's candidate shapes")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        manifest = json.loads((args.pack / "manifest.json").read_text())
        graph = load(args.pack / p for p in manifest["data"])
        shapes = load(args.pack / p for p in manifest["shapes"])
        candidates = load(args.pack / p for p in manifest["candidate_shapes"])
        problems = check(graph, shapes + candidates)
        if problems:
            print("\n".join(problems), file=sys.stderr)
            return 1
        if args.command == "check":
            print(f"{len(lemmas_in(graph))} lemmas consistent")
            return 0
        if args.command == "enforce":
            out, released, withheld = enforceable(graph, candidates)
            for shape in withheld:
                print(f"withheld {local(shape)}: its lemma is not accepted", file=sys.stderr)
            if released:
                print(out.serialize(format="turtle"), end="")
            return 0
        if not args.results or not args.data:
            parser.error("report needs --results and --data")
        rows = read_results(json.loads(args.results.read_text()))
        ran = shapes + candidates if args.with_candidates else shapes
        result = report(graph, ran, load([args.data]), rows)
    except (Unusable, OSError, ValueError, KeyError) as exc:
        print(f"cannot read the input: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2) if args.json else render(result))
    return int(any(q["breached"] for q in result["questions"]))


if __name__ == "__main__":
    sys.exit(main())
