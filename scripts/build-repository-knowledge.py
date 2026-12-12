#!/usr/bin/env python3
"""Render reviewed summaries onto existing indexed pointers, never new identities."""

import argparse
import datetime
import hashlib
import json
from pathlib import Path
import re
import runpy
import sys
from urllib.parse import quote

repository_identity = runpy.run_path(str(Path(__file__).with_name("repository_identity.py")))["repository"]

A = "http://aegis.gastown.local/ontology/"
RDF = "http://www.w3.org/1999/02/22-rdf-syntax-ns#"
RDFS = "http://www.w3.org/2000/01/rdf-schema#"
PROV = "http://www.w3.org/ns/prov#"
XSD = "http://www.w3.org/2001/XMLSchema#"
KINDS = {"idea", "interface", "decision", "start-here"}
PROPERTIES = {"interfaceKind", "publicName", "status", "supersessionStatus", "startHereOrder", "glossaryTerm"}


def source_digest(source, path):
    source = Path(source)
    witness = source / path
    if (Path(path).is_absolute() or ".." in Path(path).parts
            or not witness.resolve().is_relative_to(source.resolve())):
        raise ValueError("source witness escapes snapshot: " + path)
    return hashlib.sha256(witness.read_bytes()).hexdigest()


def refresh(source):
    """Regenerate only hashes; review text and review dates remain curated."""
    source = Path(source)
    target = source / "docs/knowledge/repository-knowledge.json"
    registry = json.loads(target.read_text())
    changed = False
    for record in registry["records"]:
        digest = source_digest(source, record["source"])
        if digest != record.get("source_sha256"):
            print("warning: source changed; review curated summary: " + record["source"], file=sys.stderr)
            record["source_sha256"] = digest
            changed = True
    if changed:
        target.write_text(json.dumps(registry, indent=2, ensure_ascii=False) + "\n")
    return changed


def render(source, revision, lookup):
    source = Path(source)
    repository = repository_identity()
    if not re.fullmatch("[0-9a-f]{40}", revision):
        raise ValueError("release revision must be explicit")
    registry = json.loads((source / "docs/knowledge/repository-knowledge.json").read_text())
    reviewed = datetime.datetime.fromisoformat(registry["reviewed_at"].replace("Z", "+00:00"))
    age = registry["max_age_seconds"]
    if reviewed.tzinfo is None or type(age) is not int or age <= 0:
        raise ValueError("freshness requires an explicit UTC review time and positive seconds")
    after = (reviewed + datetime.timedelta(seconds=age)).isoformat().replace("+00:00", "Z")
    records = registry["records"]
    if {record["kind"] for record in records} != KINDS:
        raise ValueError("ideas/interfaces/decisions/start-here inventory incomplete")
    lines, seen = [], set()

    def fact(subject, predicate, obj, iri=False, datatype=None):
        if iri:
            if not re.fullmatch(r'[^\s<>"{}|\\^`]+:[^\s<>"{}|\\^`]*', obj):
                raise ValueError("invalid referenced IRI")
            value = "<" + obj + ">"
        else:
            value = json.dumps(str(obj), ensure_ascii=False)
            if datatype:
                value += "^^<" + datatype + ">"
        lines.append("<" + subject + "> <" + predicate + "> " + value + " .")

    for record in records:
        path = record["source"]
        source_hash = source_digest(source, path)
        if source_hash != record.get("source_sha256"):
            print("warning: source changed; review curated summary: " + path, file=sys.stderr)
        subject = record["subject"]
        bases = (A + "doc/camayoc/" + quote(path, safe=""), A + "code/camayoc/" + quote(path, safe=""))
        if not any(subject == base or subject.startswith(base + "#") for base in bases):
            raise ValueError("subject is not the source-backed indexed pointer")
        # lookup must use the actual index: a deterministic-looking guessed IRI
        # is not an identity proof. Never mint another node when it is absent.
        label = lookup(subject)
        if not isinstance(label, str) or not label:
            raise ValueError("source pointer absent or ambiguous in actual index: " + subject)
        if (subject, record["kind"]) in seen:
            raise ValueError("duplicate knowledge record")
        seen.add((subject, record["kind"]))
        if record.get("type") not in ("Concept", "DecisionRecord", None):
            raise ValueError("unsupported knowledge type")
        fact(subject, RDFS + "label", label)
        fact(subject, A + "filePath", path)
        if record.get("type"):
            fact(subject, RDF + "type", A + record["type"], iri=True)
        summary = record["summary"]
        if (
            not summary.strip()
            or len(summary) > 1000
            or re.search(r"\b[\w-]+\.(?:svc|lan)\b|/home/|\baegis-[A-Za-z0-9]", summary)
        ):
            raise ValueError("unreviewed or private summary")
        fact(subject, RDFS + "comment", summary)
        fact(subject, A + "knowledgeKind", record["kind"])
        fact(subject, A + "sourceHash", source_hash)
        fact(subject, A + "reviewAfter", after, datatype=XSD + "dateTime")
        fact(subject, A + "maxAge", age, datatype=XSD + "integer")
        fact(subject, "http://purl.org/dc/terms/modified", registry["reviewed_at"], datatype=XSD + "dateTime")
        fact(
            subject,
            PROV + "wasDerivedFrom",
            "https://github.com/" + repository + "/blob/" + revision + "/" + path,
            iri=True,
        )
        for key, value in record.get("properties", {}).items():
            if key not in PROPERTIES:
                raise ValueError("unknown content property")
            if key == "startHereOrder":
                if not str(value).isdigit() or int(value) <= 0:
                    raise ValueError("start-here order must be a positive integer")
                fact(subject, A + key, int(value), datatype=XSD + "integer")
            elif key == "glossaryTerm":
                fact(subject, A + key, value, iri=True)
            else:
                fact(subject, A + key, value)
        for dependency in record.get("depends_on", []):
            fact(subject, A + "depends_on", dependency, iri=True)
        for term in record.get("see_also", []):
            fact(subject, RDFS + "seeAlso", term, iri=True)
    return "\n".join(sorted(set(lines))) + "\n"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Regenerate repository source witnesses")
    parser.add_argument("--refresh", action="store_true", required=True)
    parser.add_argument("--source", type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args()
    refresh(args.source)
