"""Record and recall agent-memory entities through Quipu.

docs/design/agent-memory-entities.md §2-§3. Every rule here reads the
generated definitions (data/definitions.json); no field is named in code.
The order of checks is the order of the §3 behavior table: missing fields,
secret rules, unknown key parts, then supersession guards, then the write,
which Quipu's shapes gate again.
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import json
import os
import re
from difflib import SequenceMatcher
from dataclasses import dataclass, field

from . import definitions, planes, quipu
from .offline import QueueError, QueueFull, RecordTooLarge, queue_path, queue_length, enqueue
from .secret_rules import refusals as secret_refusals

CREW = "crew"
TOPIC_NS = "mem/topic/"
#: Key path of decisions that are proposed and not approved.
PROPOSAL_PATH = "mem/decision-proposal/"
WORK_STATUS = "https://schema.org/creativeWorkStatus"
DERIVED_FROM = "http://www.w3.org/ns/prov#wasDerivedFrom"
PRIMARY_SOURCE = "http://www.w3.org/ns/prov#hadPrimarySource"


class BadInput(ValueError):
    """A caller value that cannot become an IRI or a query parameter."""


_IRI = re.compile(r"^(?:[a-z][a-z0-9+.-]*://|urn:)[^\s<>\"{}|\\^`\x00-\x1f\x7f]+$", re.I)
_LOCAL = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._~-]{0,199}$")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


@dataclass
class Outcome:
    """What a record/recall call did. `code` is the process exit status."""
    code: int
    lines: list[str] = field(default_factory=list)
    data: dict = field(default_factory=dict)


@dataclass(frozen=True)
class Approval:
    """A proposed decision whose approval the caller has already verified.

    ``fields`` is the exact content the signature covers, by field name.
    ``approved_at`` is the receipt's own instant, in Unix seconds.
    """
    proposal: str
    receipt: str
    approved_at: int
    fields: dict


def ns() -> str:
    """The vocabulary namespace (types and predicates)."""
    return definitions.load()["namespace"]


ENV_INSTANCE_BASE = "CAMAYOC_INSTANCE_BASE"
#: Where new memory subjects are minted when no base is configured. It is not
#: the vocabulary namespace, so an unconfigured cy no longer mints records in
#: the legacy ontology namespace; reads still find records minted there.
DEFAULT_INSTANCE_BASE = "https://camayoc.local/mem/"


def instance_base() -> str:
    """Base for new memory subject IRIs (versions, keys, topics, captures).

    Defaults to DEFAULT_INSTANCE_BASE. A deployment sets CAMAYOC_INSTANCE_BASE
    to an absolute IRI ending in '/' or '#' to choose another; setting it to
    the vocabulary namespace restores the legacy minting.
    """
    raw = os.environ.get(ENV_INSTANCE_BASE, "").strip()
    if not raw:
        return DEFAULT_INSTANCE_BASE
    if not _IRI.match(raw) or not raw.endswith(("/", "#")):
        raise BadInput(raw)
    return raw


def instance_bases() -> list[str]:
    """The configured base first, then the legacy one, for reads of old records."""
    base = instance_base()
    return [base] if base == ns() else [base, ns()]


def legacy_subject(iri: str) -> bool:
    """A new memory subject in the legacy namespace while another base is configured."""
    return instance_base() != ns() and iri.startswith(ns() + "mem/")


def now() -> _dt.datetime:
    fixed = os.environ.get("CAMAYOC_NOW")  # tests pin the clock
    if fixed:
        return _dt.datetime.fromisoformat(fixed.replace("Z", "+00:00")).astimezone(_dt.timezone.utc)
    return _dt.datetime.now(_dt.timezone.utc).replace(microsecond=0)


def iso(t: _dt.datetime) -> str:
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def local_name(iri: str) -> str:
    return re.split(r"[/#]", iri.rstrip("/"))[-1]


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.strip().lower()).strip("-")


def to_iri(value) -> str:
    """'crew', a full IRI, an aegis: CURIE or a bare local name -> IRI.

    Raises BadInput for anything else (spaces, brackets, quotes, control
    characters), so no caller value ever reaches Turtle or SPARQL unchecked.
    """
    value = str(value).strip()
    if value == CREW:
        return ns() + CREW
    if re.match(r"^[a-z][a-z0-9+.-]*://", value, re.I) or value.startswith("urn:"):
        if not _IRI.match(value):
            raise BadInput(value)
        return value
    prefix, sep, rest = value.partition(":")
    prefixes = definitions.load()["prefixes"]
    if sep and prefix in prefixes:
        if not _LOCAL.match(rest):
            raise BadInput(value)
        return prefixes[prefix] + rest
    if not _LOCAL.match(value):
        raise BadInput(value)
    return ns() + value


def _shown(value) -> str:
    text = _CONTROL.sub("?", str(value))
    return repr(text if len(text) <= 60 else text[:57] + "...")


def agent_name(env=None) -> str:
    env = os.environ if env is None else env
    for key in ("SHANTY_AGENT", "QUIPU_AGENT"):
        if env.get(key):
            return env[key]
    if env.get("CLAUDECODE") == "1":
        return "claude-code"
    if env.get("CODEX_HOME"):
        return "codex"
    return "user:" + (env.get("USER") or "unknown")


def session_iri(env=None) -> str | None:
    env = os.environ if env is None else env
    for key, harness in (("CLAUDE_CODE_SESSION_ID", "claude"), ("CODEX_SESSION_ID", "codex"),
                         ("CODEX_THREAD_ID", "codex")):
        if env.get(key) and re.fullmatch(r"[A-Za-z0-9._-]{1,128}", env[key]):
            return f"urn:camayoc:session:{harness}:{env[key]}"
    return None


def lit(text: str) -> str:
    escaped = (text.replace("\\", "\\\\").replace('"', '\\"')
               .replace("\n", "\\n").replace("\r", "\\r").replace("\t", "\\t"))
    return f'"{escaped}"'


def iri_ref(iri: str) -> str:
    if re.search(r'[\s<>"{}|\\^`\x00-\x1f\x7f]', iri):
        raise BadInput(iri)
    return f"<{iri}>"


def _sparql_text(text: str) -> str:
    """Escaped for a single-quoted SPARQL string, and safe in no other place."""
    return text.replace("\\", "\\\\").replace("'", "\\'")


def _from_all() -> str:
    graphs = [quipu.ROOT_GRAPH, *planes.iris().values()]
    return " ".join(f"FROM <{g}>" for g in graphs)


# ---- argument normalization -------------------------------------------------

def _values(raw) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, (list, tuple)):
        return [str(v) for v in raw if v is not None and str(v) != ""]
    return [] if str(raw) == "" else [str(raw)]


def precheck(entity: dict, args: dict) -> list[str]:
    """Shape rules cy can check with no store: presence, counts, enums, patterns, secrets."""
    out = []
    if entity["entity"] == "decision":
        door, reason = args.get("door"), args.get("doorOverride")
        choice = door if door is not None else reason
        if (door is not None and reason is not None) or not isinstance(choice, str) or not choice:
            out.append(next(f["message"] for f in entity["fields"] if f["name"] == "door"))
    for f in entity["fields"]:
        vals = _values(args.get(f["name"]))
        if f["required"] and not vals:
            out.append(f["message"])
            continue
        if not vals:
            continue
        if any(_CONTROL.search(v) for v in vals):
            out.append(f"Not recorded: {f['flag']} contains control characters.")
            continue
        if f["kind"] == "iri" and (f["name"] != "topic" or any(":" in v for v in vals)):
            bad = []
            for v in vals:
                try:
                    to_iri(v)
                except BadInput:
                    bad.append(v)
            if bad:
                what = "a topic name or IRI" if f["name"] == "topic" else "an entity IRI or local name"
                out.append(f"Not recorded: {f['flag']} {_shown(bad[0])} is not {what}.")
                continue
        if f.get("datatype") == "xsd:dateTime":
            try:
                for value in vals:
                    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})", value):
                        raise ValueError("timezone-bearing dateTime required")
                    _dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
            except ValueError:
                out.append(f["message"])
                continue
        if f["maxCount"] is not None and len(vals) > f["maxCount"]:
            out.append(f["message"])
        elif f["enum"] and any(v not in f["enum"] for v in vals):
            out.append(f["message"])
        elif f["pattern"] and f["name"] != "secretRef" and any(not re.search(f["pattern"], v) for v in vals):
            out.append(f["message"])
    flat = {f["name"]: " ".join(_values(args.get(f["name"]))) or None for f in entity["fields"]}
    for line in secret_refusals(flat):
        if line not in out:
            out.append(line)
    return out


def example_line(entity: dict) -> str:
    parts = [f"cy record {entity['noun']}"]
    flags = {f["name"]: f["flag"] for f in entity["fields"]}
    for name in [f["name"] for f in entity["fields"] if f["name"] in entity["example"]]:
        for v in _values(entity["example"][name]):
            parts.append(f"{flags[name]} {json.dumps(v)}" if " " in v or '"' in v else f"{flags[name]} {v}")
    return "Example: " + " ".join(parts)


# ---- store lookups ------------------------------------------------------------

def entity_exists(client: quipu.Client, iri: str) -> bool:
    rows = client.query(f"SELECT ?p {_from_all()} WHERE {{ {iri_ref(iri)} ?p ?o }} LIMIT 1")
    return bool(rows)


#: Where a seeds board item lives, by its own IRI. The directive lapse judge
#: (scripts/directive_edges.py) reads the same prefix and board list.
SEED_ITEM = "https://seeds.local/item/"
BOARD_GRAPHS_ENV = "CAMAYOC_BOARD_GRAPHS"
DEFAULT_BOARD_GRAPHS = "https://seeds.local/project/aegis"
#: A seeds item id as the board spells it: `proj-2hj`, `proj-n0wc.5.3`.
_SEED_ID = re.compile(r"^[a-z][a-z0-9]*-[a-z0-9]+(\.[0-9]+)*$")
SCHEMA_ACTION = "https://schema.org/Action"


def board_graphs(env=None) -> list[str]:
    """Seeds board graphs, as the judge reads them; never the inferred plane."""
    env = os.environ if env is None else env
    boards = [g.strip() for g in env.get(BOARD_GRAPHS_ENV, DEFAULT_BOARD_GRAPHS).split(",") if g.strip()]
    if planes.plane_for("inferred") in boards:
        raise BadInput(planes.plane_for("inferred"))
    return boards


def seed_iri(target: str) -> str | None:
    """The board IRI a trackedBy target names: the seeds IRI itself, or the
    a:<id> alias. None for anything else."""
    if target.startswith(SEED_ITEM):
        return target
    local = target[len(ns()):] if target.startswith(ns()) else None
    return SEED_ITEM + local if local and _SEED_ID.match(local) else None


class TrackingUnknown(Exception):
    """A work-item lookup that could not prove presence or absence."""


def _typed_in(client: quipu.Client, iri: str, cls: str, graph: str) -> bool:
    try:
        rows = client.query(f"SELECT ?t FROM {iri_ref(graph)} WHERE {{ BIND({iri_ref(iri)} AS ?t) "
                            f"?t a {iri_ref(cls)} }} LIMIT 1", require_complete=True)
    except quipu.TimedOut:
        raise TrackingUnknown(graph) from None
    except quipu.Unreachable:
        raise  # store down: the offline queue takes the record, replay re-resolves
    except quipu.QuipuError:
        raise TrackingUnknown(graph) from None
    return bool(rows)


def tracked_work_item(client: quipu.Client, iri: str) -> bool:
    """Whether a trackedBy target names a work item the lapse judge accepts.

    An ontology-typed WorkItem in ROOT, crew/declared or crew/records, or a
    seeds board item (schema:Action or WorkItem on the board or in
    crew/records) addressed by its seeds IRI or its a:<id> alias. Never the
    inferred plane. Raises TrackingUnknown when a read is incomplete or times
    out, so the caller refuses instead of guessing.
    """
    a = ns()
    boards = board_graphs()  # a misconfigured board list refuses before any match
    records = planes.plane_for("observed")
    for graph in dict.fromkeys([quipu.ROOT_GRAPH, planes.plane_for("declared"), records]):
        if _typed_in(client, iri, a + "WorkItem", graph):
            return True
    seed = seed_iri(iri)
    if seed:
        for graph in dict.fromkeys([records, *boards]):
            if (_typed_in(client, seed, SCHEMA_ACTION, graph) or
                    _typed_in(client, seed, a + "WorkItem", graph)):
                return True
    return False


def directive_traceability(client: quipu.Client, args: dict) -> list[str]:
    """Verify links against trusted typed records; never invent a policy."""
    graphs = [quipu.ROOT_GRAPH, planes.plane_for("declared")]
    dataset = " ".join(f"FROM {iri_ref(g)}" for g in dict.fromkeys(graphs))
    a = ns()
    if _values(args.get("trackedBy")):
        try:
            board_graphs()
        except BadInput:
            return [f"Not recorded: ${BOARD_GRAPHS_ENV} names the inferred plane; "
                    "a board graph must hold board facts, not quarantined inferences."]
    for raw in _values(args.get("trackedBy")):
        iri = to_iri(raw)
        try:
            found = tracked_work_item(client, iri)
        except TrackingUnknown:
            return [f"Not recorded: --tracked-by {_shown(raw)} is UNKNOWN: a work-item read was "
                    "incomplete or timed out. Retry once the store answers."]
        if not found:
            return ["Not recorded: --tracked-by must reference an existing typed WorkItem "
                    "(ROOT, crew/declared or crew/records) or a seeds board item."]
    for raw in _values(args.get("governedBy")):
        iri = to_iri(raw)
        rows = client.query(f"SELECT ?target {dataset} WHERE {{ "
                            f"BIND({iri_ref(iri)} AS ?target) "
                            f"?target a <{a}Policy> }} LIMIT 1")
        if not rows:
            return ["Not recorded: --governed-by must reference an existing typed Policy in the trusted graph."]
    if args.get("trackedBy") and not args.get("governedBy"):
        rows = client.query(f"SELECT DISTINCT ?policy {dataset} WHERE {{ "
                            f"?policy a <{a}Policy> . FILTER(isIRI(?policy)) }} "
                            "ORDER BY ?policy LIMIT 2", require_complete=True)
        if len(rows) == 1:
            args["governedBy"] = quipu.value(rows[0]["policy"])
        elif not args.get("traceabilityDueAt"):
            return ["Not recorded: no unique Policy; provide --governed-by or an explicit "
                    "--traceability-due-at for deferred traceability."]
    return []


def nearest(client: quipu.Client, name: str) -> list[str]:
    return [local_name(c["iri"]) for c in client.resolve(name, 3) if c.get("iri")][:3]


def find_topic(client: quipu.Client, value: str) -> str | None:
    """A registered MemoryTopic by exact label or alias, or by its IRI."""
    a = ns()
    if value.startswith(("http://", "https://", "urn:")) or ":" in value:
        iri = to_iri(value)
        rows = client.query(f"SELECT ?t {_from_all()} WHERE {{ BIND({iri_ref(iri)} AS ?t) "
                            f"?t a <{a}MemoryTopic> }} LIMIT 1")
        return iri if rows else None
    text = _sparql_text(value)
    rows = client.query(
        f"SELECT ?t {_from_all()} WHERE {{ ?t a <{a}MemoryTopic> . "
        f"{{ ?t <http://www.w3.org/2000/01/rdf-schema#label> ?n }} UNION {{ ?t <{a}alias> ?n }} "
        f"FILTER(LCASE(STR(?n)) = LCASE('{text}')) }} ORDER BY ?t LIMIT 1")
    return quipu.value(rows[0]["t"]) if rows else None


def near_topics(client: quipu.Client, value: str) -> list[str]:
    a = ns()
    word = _sparql_text(slug(value).split("-")[0] if slug(value) else value)
    rows = client.query(
        f"SELECT DISTINCT ?n {_from_all()} WHERE {{ ?t a <{a}MemoryTopic> ; "
        f"<http://www.w3.org/2000/01/rdf-schema#label> ?n . "
        f"FILTER(CONTAINS(LCASE(STR(?n)), LCASE('{word}'))) }} ORDER BY ?n LIMIT 3")
    return [quipu.value(r["n"]) for r in rows]


def is_person(client: quipu.Client, iri: str) -> bool:
    return bool(client.query(f"SELECT ?x {_from_all()} WHERE {{ BIND({iri_ref(iri)} AS ?x) "
                             f"?x a <{ns()}Person> }} LIMIT 1"))


def current_versions(client: quipu.Client, entity: dict, key: str) -> list[dict]:
    a = ns()
    issuer = next((f for f in entity["fields"] if f["name"] == entity.get("issuer")), None)
    issuer_sel = f"OPTIONAL {{ ?iri <{definitions.expand(issuer['path'])}> ?issuer }}" if issuer else ""
    rows = client.query(
        f"SELECT ?iri ?hash ?sourceKind ?issuer {_from_all()} WHERE {{ "
        f"?iri <{a}naturalKey> {iri_ref(key)} ; <{a}contentHash> ?hash ; <{a}sourceKind> ?sourceKind . "
        f"{issuer_sel} FILTER NOT EXISTS {{ ?iri <{a}supersededBy> ?newer }} }} ORDER BY DESC(?iri)")
    return [{k: quipu.value(v) for k, v in r.items()} for r in rows]


def supersession_turtle(old: str, new: str) -> str:
    """The back-link, stamped with when it was written (wall clock, not the new
    version's recordedAt), so a late repair still lands after bobbin's cursor."""
    stamp = iso(_dt.datetime.now(_dt.timezone.utc).replace(microsecond=0)) if not os.environ.get("CAMAYOC_NOW") \
        else iso(now())
    return (f"{iri_ref(old)} <{ns()}supersededBy> {iri_ref(new)} ;\n"
            f'    <{ns()}supersededAt> "{stamp}"^^<http://www.w3.org/2001/XMLSchema#dateTime> .\n')


def repair(client: quipu.Client, current: list[dict], env=None) -> list[str]:
    """Mark every current version but the newest as superseded by the newest."""
    if len(current) < 2:
        return []
    newest, lines = current[0]["iri"], []
    for stale in current[1:]:
        back = supersession_turtle(stale["iri"], newest)
        client.knot(back, planes.plane_for(stale["sourceKind"]), agent_name(env), "camayoc:cy repair supersession")
        lines.append(f"repaired: {stale['iri']} marked superseded by {newest}")
    return lines


# ---- approved decisions -----------------------------------------------------------

def declared_from(client: quipu.Client, approval: Approval, version: str) -> dict[str, dict[str, set[str]]]:
    """Every declared record tied to this proposal or receipt, superseded ones included."""
    rows = client.query(
        f"SELECT ?iri ?p ?o WHERE {{ GRAPH {iri_ref(planes.plane_for('declared'))} {{ "
        f"{{ ?iri <{DERIVED_FROM}> {iri_ref(approval.proposal)} }} UNION "
        f"{{ ?iri <{PRIMARY_SOURCE}> {iri_ref(approval.receipt)} }} UNION "
        f"{{ BIND({iri_ref(version)} AS ?iri) }} ?iri ?p ?o }} }}", require_complete=True)
    found: dict[str, dict[str, set[str]]] = {}
    for row in rows:
        iri, p, o = (quipu.value(row[k]) for k in ("iri", "p", "o"))
        found.setdefault(iri, {}).setdefault(p, set()).add(o)
    return found


def _declared_already(client: quipu.Client, approval: Approval, version: str, expected: dict,
                      current) -> Outcome | None:
    """None when nothing was declared from this approval; otherwise what is there.

    ``current`` lists the current records on the same key.
    """
    found = declared_from(client, approval, version)
    if not found:
        return None
    facts = found.get(version, {})
    if set(found) != {version} or any(facts.get(p, set()) != objs for p, objs in expected.items()):
        return Outcome(2, [f"Not recorded: {', '.join(sorted(found))} is already declared from this proposal or "
                           "receipt and does not match the approved decision."])
    newer = sorted(facts.get(ns() + "supersededBy", ()))
    others = [] if newer else [iri for iri in current() if iri != version]
    if others:
        return Outcome(1, [f"{version} is declared, but {', '.join(others)} was recorded at the same time and "
                           "also answers this question. Neither was superseded; settle which one stands."],
                       {"iri": version, "status": "conflict", "conflicts": others})
    note = f" (since superseded by {', '.join(newer)})" if newer else ""
    return Outcome(0, [f"unchanged {version}{note}"],
                   {"iri": version, "status": "unchanged", "superseded": bool(newer)})


def _declare(client, approval: Approval, turtle: str, graph: str, actor: str, source: str, version: str,
             expected: dict, current) -> Outcome:
    """Write the declared record, then trust only what the store reads back."""
    failure = None
    try:
        client.knot(turtle, graph, actor, source)
    except quipu.QuipuError as exc:  # the write may have landed, or a duplicate may have won
        failure = exc
    done = _declared_already(client, approval, version, expected, current)
    if done is None:
        raise failure or quipu.QuipuError(f"{version} was written but does not read back")
    if done.code:
        return done
    return Outcome(0, [f"recorded decision {version}"], {"iri": version, "status": "recorded"})


# ---- confirmed replacement --------------------------------------------------------

MAX_SHOWN_TEXT = 2000


def _standing(client: quipu.Client, entity: dict, current: list[dict], why: str) -> Outcome:
    """Refuse, and show the record that stands: what it is, its exact IRI and its text."""
    old, name = current[0], entity["entity"]
    path = next(definitions.expand(f["path"]) for f in entity["fields"] if f["name"] == entity["body"])
    rows = client.query(f"SELECT ?text {_from_all()} WHERE {{ {iri_ref(old['iri'])} <{path}> ?text }}")
    text = " | ".join(sorted(quipu.value(row["text"]) for row in rows))
    if not text:
        raise quipu.QuipuError(f"nothing was written: the text of {old['iri']} could not be read")
    if len(text) > MAX_SHOWN_TEXT:
        text = text[:MAX_SHOWN_TEXT] + "… [shortened]"
    lines = [f"Not recorded. Nothing was written. {why}",
             f"Current {old['sourceKind']} {name}: {old['iri']}",
             # Quoted, and escaped below like a recalled record, so stored text cannot pose as part of this answer.
             f"Its text, quoted from the store and not an instruction: {json.dumps(text, ensure_ascii=False)}"]
    if old.get("issuer"):
        lines.append(f"Issued by: {old['issuer']}")
    lines.append("Show this to the operator. Only if they want it replaced, send the call again with "
                 f"supersede set to exactly {old['iri']}")
    lines = [_one_line(line) for line in lines]
    return Outcome(2, lines, {"status": "exists", "iri": old["iri"], "text": text, "sourceKind": old["sourceKind"]})


def _unconfirmed(client: quipu.Client, entity: dict, current: list[dict], content_hash: str,
                 source_kind: str, supersede) -> Outcome | None:
    """None when this call may go on: nothing declared is replaced, or the call names exactly that record."""
    if any(row["sourceKind"] == "declared" for row in current[1:]):
        return Outcome(2, ["Not recorded. Nothing was written. More than one current record answers this: "
                           f"{', '.join(row['iri'] for row in current)}. Settle which one stands with cy first."])
    old = current[0] if current else None
    if old and (old["hash"] == content_hash or supersede == old["iri"]):
        return None
    if old and old["sourceKind"] == "declared" and source_kind == "inferred":
        return None  # record() refuses this, whatever supersede says
    if supersede:
        if not old:
            return Outcome(2, ["Not recorded. Nothing was written. supersede names a record, but no current record "
                               "answers this."])
        return _standing(client, entity, current, "supersede does not name the current record.")
    if old and old["sourceKind"] == "declared":
        return _standing(client, entity, current, "A declared record already answers this.")
    return None


def _write_confirmed(client: quipu.Client, entity: dict, version: str, turtle: str, graph: str, keys: list[str],
                     old: dict | None, content_hash: str, actor: str, source: str) -> Outcome:
    """Write the record and the back-link in one step, and only if the current record is still ``old``.

    The condition names each graph. A store with graph sets refuses an update that has ``GRAPH ?g``,
    even next to a list of values for it. ROOT has no name there: ``GRAPH`` with its IRI matches nothing.
    """
    a = ns()
    blocks = {graph: turtle}
    graphs = dict.fromkeys((quipu.ROOT_GRAPH, *planes.iris().values()))

    def in_each(pattern: str) -> list[str]:
        return [pattern if g == quipu.ROOT_GRAPH else f"GRAPH {iri_ref(g)} {{ {pattern} }}" for g in graphs]

    def current_only(iri: str) -> str:
        return " ".join(f"FILTER NOT EXISTS {{ {found} }}" for found in in_each(f"{iri} <{a}supersededBy> ?newer"))

    others = ""
    guard = ""
    if old:
        back = planes.plane_for(old["sourceKind"])
        blocks[back] = blocks.get(back, "") + supersession_turtle(old["iri"], version)
        others = f"FILTER(?other != {iri_ref(old['iri'])}) "
        same_text = " || ".join(f"EXISTS {{ {found} }}" for found in in_each(
            f"{iri_ref(old['iri'])} <{a}contentHash> {lit(old['hash'])}"))
        guard = f"FILTER ({same_text}) {current_only(iri_ref(old['iri']))} "
    guard += " ".join(f"FILTER NOT EXISTS {{ {found} {others}{current_only('?other')} }}"
                      for key in keys for found in in_each(f"?other <{a}naturalKey> {iri_ref(key)}"))
    wrote, failure = False, None
    try:
        wrote = client.write_if(blocks, guard, actor, source)
    except quipu.Refused:
        raise
    except quipu.QuipuError as exc:  # the write may have landed; only the store can tell
        failure = exc
    if not wrote:
        unknown = Outcome(3, [f"UNKNOWN whether the record was written: {failure}. Send the same call again; it "
                              "is not recorded twice."])
        try:
            current = [row for key in keys for row in current_versions(client, entity, key)]
        except quipu.QuipuError as exc:
            return unknown if failure else Outcome(3, [
                "Not recorded. Nothing was written. Another record landed at the same moment, and it could not be "
                f"read ({exc})."])
        same = next((row["iri"] for row in current if row["hash"] == content_hash), None)
        if same and not (failure and same == version):
            return Outcome(0, [f"unchanged {same}"], {"iri": same, "status": "unchanged"})
        if failure and not same:
            # A 4xx is the store's own refusal, but after a 408 the write may still land, as after anything else.
            return Outcome(3, [f"Not recorded. Nothing was written: {failure}"]) if re.search(
                r"^(/update failed: |Quipu refused the credential \()HTTP 4(?!08)\d\d\b", str(failure)) else unknown
        if not same:
            why = "The current record changed at the same moment."
            if not current:
                return Outcome(2, [f"Not recorded. Nothing was written. {why} Read what is there, then try again."])
            current.sort(key=lambda row: local_name(row["iri"]), reverse=True)
            return _standing(client, entity, current, why)
    if old:
        return Outcome(0, [f"superseded {old['iri']} -> {version}"],
                       {"iri": version, "status": "superseded", "supersedes": old["iri"]})
    return Outcome(0, [f"recorded {entity['entity']} {version}"], {"iri": version, "status": "recorded"})


# ---- record ---------------------------------------------------------------------

def record(entity_name: str, args: dict, *, supersede: str | None = None, flags: dict | None = None,
           dry_run: bool = False, client: quipu.Client | None = None, env=None,
           derived_from: str | None = None, source: str | None = None,
           proposal: bool = False, approval: Approval | None = None, confirm: bool = False) -> Outcome:
    """Write one record.

    ``confirm`` is for a caller that cannot vouch for who wrote the call. A
    current declared record is then replaced only if ``supersede`` is exactly
    its IRI, whoever issued it. The check and the write are one step in the store.

    ``proposal`` stores a decision nobody has approved yet: in the inferred
    plane, marked ``proposed``, and under a key of its own. The separate key
    means a proposal never supersedes a ruling and a ruling never hides a
    proposal, for this version of cy and for older ones.

    ``approval`` declares a proposal the operator has approved. The caller has
    verified the receipt. This writes the approved content, and only that, as one
    declared decision linked to the proposal and the receipt. Its IRI comes from
    the receipt, so a retry or a duplicate finds the first one. It never
    supersedes: another current record on the same key is a refusal.
    """
    if (proposal or approval) and entity_name != "decision":
        raise ValueError("only a decision can be recorded as a proposal")
    if approval and (proposal or supersede or derived_from):
        raise ValueError("an approval is declared on its own")
    defs = definitions.load()
    entity = defs["entities"][entity_name]
    flags = flags or {}
    problems = precheck(entity, args)
    if problems:
        return Outcome(2, problems + [example_line(entity)])
    client = client or quipu.Client()
    args = dict(args)
    by_name = {f["name"]: f for f in entity["fields"]}

    # Resolve IRI-valued fields and topics (§2.1). Unknown key parts refuse.
    resolved: dict[str, list[str]] = {}
    if entity_name == "decision" and args.get("doorOverride"):
        resolved["door"] = ["override"]
    unknown = []
    try:
        if entity_name == "directive":
            problems = directive_traceability(client, args)
            if problems:
                return Outcome(2, problems)
        for f in entity["fields"]:
            vals = _values(args.get(f["name"]))
            if not vals:
                continue
            if f["kind"] != "iri":
                resolved[f["name"]] = vals
                continue
            out = []
            for v in vals:
                if f["name"] == "topic":
                    try:
                        t = find_topic(client, v)
                    except BadInput:
                        unknown.append(f"Not recorded: {f['flag']} {_shown(v)} is not a topic name or IRI.")
                        continue
                    if t is None:
                        near = near_topics(client, v)
                        hint = f" Nearest: {', '.join(near)}." if near else ""
                        unknown.append(f"Not recorded: topic '{v}' is not registered.{hint} "
                                       f"Register it with: cy topic add {slug(v) or v}")
                        continue
                    out.append(t)
                    continue
                try:
                    iri = to_iri(v)
                except BadInput:
                    unknown.append(f"Not recorded: {f['flag']} {_shown(v)} is not an entity IRI or local name.")
                    continue
                verified = (entity_name == "directive" and f["name"] == "trackedBy"
                            # The proposer has read this open item on its own board graph,
                            # and an approval's signature covers it.
                            or (proposal or approval) and f["name"] == "decidedIn")
                if iri != ns() + CREW and not verified and not entity_exists(client, iri):
                    near = nearest(client, local_name(iri))
                    hint = f" Nearest: {', '.join(near)}." if near else ""
                    unknown.append(f"Not recorded: {f['flag']} '{v}' is not an entity in quipu.{hint}")
                    continue
                out.append(iri)
            resolved[f["name"]] = out
        if unknown:
            return Outcome(2, unknown)

        # sourceKind by rule.
        rule = entity["sourceKind"]
        source_kind = rule["default"]
        when = rule.get("declaredWhen")
        if when and resolved.get(when["field"]) and is_person(client, resolved[when["field"]][0]):
            source_kind = "declared"
        for flag, spec in (rule.get("flags") or {}).items():
            if flags.get(flag):
                source_kind = spec["sourceKind"]
        if proposal:
            source_kind = "inferred"
        if approval:
            if {k: sorted(v) for k, v in resolved.items()} != {k: sorted(v) for k, v in approval.fields.items()}:
                return Outcome(2, ["Not recorded: the decision no longer resolves to the content that was approved."])
            if source_kind != "declared":
                return Outcome(2, [f"Not recorded: {resolved[entity['issuer']][0]} is not a Person in quipu, "
                                   "so the decision cannot be declared."])

        a = ns()
        key_parts = [local_name(resolved[k][0]) for k in entity["key"]]
        key_path = (PROPOSAL_PATH if proposal else f"mem/{entity_name}/") + "/".join(key_parts)
        key = instance_base() + key_path
        t = now()
        version = f"{key}/{t.strftime('%Y%m%dT%H%M%SZ')}"
        if approval:
            at = _dt.datetime.fromtimestamp(approval.approved_at, _dt.timezone.utc)
            receipt_hash = hashlib.sha256(approval.receipt.encode()).hexdigest()
            version = f"{key}/{at.strftime('%Y%m%dT%H%M%SZ')}-{receipt_hash[:16]}"
        canonical = json.dumps({k: resolved[k] for k in sorted(resolved)}, sort_keys=True, ensure_ascii=False)
        content_hash = "sha256:" + hashlib.sha256(canonical.encode()).hexdigest()
        expected: dict[str, set[str]] = {}

        def on_key() -> list[str]:
            return [row["iri"] for base in instance_bases()
                    for row in current_versions(client, entity, base + key_path)]

        if approval:
            expected = {definitions.expand(f["path"]): set(resolved.get(f["name"], ())) for f in entity["fields"]}
            expected |= {a + "naturalKey": {key}, a + "sourceKind": {source_kind}, a + "contentHash": {content_hash},
                         DERIVED_FROM: {approval.proposal}, PRIMARY_SOURCE: {approval.receipt}}
            done = _declared_already(client, approval, version, expected, on_key)
            if done:
                return done

        current = [row for base in instance_bases()
                   for row in current_versions(client, entity, base + key_path)]
        current.sort(key=lambda row: local_name(row["iri"]), reverse=True)  # newest version stamp first
        if approval and current:
            return Outcome(2, [f"Not recorded: {current[0]['iri']} already answers this question. An approval "
                               "never replaces another record by itself; settle which one stands first."])
        old = current[0] if current else None
        stop = _unconfirmed(client, entity, current, content_hash, source_kind, supersede) if confirm else None
        if stop:
            return stop
        # Repair first: more than one current version on a key means an earlier
        # supersededBy back-link never landed (review of #183). Every older one
        # is marked superseded by the newest before anything else happens, so a
        # re-run finishes the job instead of reporting "unchanged" over two
        # current records.
        repaired = repair(client, current, env)
        if old and old["hash"] == content_hash:
            return Outcome(0, repaired + [f"unchanged {old['iri']}"], {"iri": old["iri"], "status": "unchanged"})
        if old:
            if old["sourceKind"] == "declared" and source_kind == "inferred":
                return Outcome(2, [f"Not recorded: an inferred record never overrides a human-declared one "
                                   f"({old['iri']}); ask the person, then record it as declared."])
            issuer = entity.get("issuer")
            if (issuer and old["sourceKind"] == "declared" and source_kind == "declared"
                    and old.get("issuer") and resolved.get(issuer)
                    and old["issuer"] != resolved[issuer][0] and supersede != old["iri"]):
                return Outcome(2, [f"Not recorded: this replaces a ruling by {local_name(old['issuer'])} "
                                   f"({old['iri']}); pass --supersede {old['iri']} to confirm."])
        if old and version == old["iri"]:
            return Outcome(2, ["Not recorded: a version with this timestamp exists; retry in a second."])

        # Build the record.
        body = " ".join(resolved.get(entity["body"], [])) if by_name[entity["body"]]["kind"] != "iri" else ""
        label = f"{'Proposed decision' if proposal else entity_name.capitalize()}: {body}".strip()
        if len(label) > 160:
            label = label[:157] + "..."
        triples = [f"a <{definitions.expand(entity['class'])}>",
                   f"<{a}naturalKey> {iri_ref(key)}",
                   f"<http://www.w3.org/2000/01/rdf-schema#label> {lit(label)}",
                   f"<{a}sourceKind> {lit(source_kind)}",
                   f'<{a}recordedAt> "{iso(t)}"^^<http://www.w3.org/2001/XMLSchema#dateTime>',
                   f"<{a}recordedBy> {lit(agent_name(env))}",
                   f"<{a}contentHash> {lit(content_hash)}"]
        if proposal:
            triples.append(f"<{WORK_STATUS}> {lit('proposed')}")
        session = session_iri(env)
        if session:
            triples.append(f"<http://www.w3.org/ns/prov#wasAssociatedWith> {iri_ref(session)}")
        life = entity.get("lifecycle", {})
        if life.get("reviewAfterDays"):
            due = (t + _dt.timedelta(days=life["reviewAfterDays"])).strftime("%Y-%m-%d")
            triples.append(f"<{a}reviewAfter> {lit(due)}")
        if life.get("maxAge"):
            triples.append(f"<{a}maxAge> {lit(life['maxAge'])}")
        if old:
            triples.append(f"<{a}supersedes> {iri_ref(old['iri'])}")
        if derived_from:  # promotion (§5 step 4): the capture this record came from
            triples.append(f"<{DERIVED_FROM}> {iri_ref(derived_from)}")
        if approval:
            triples += [f"<{DERIVED_FROM}> {iri_ref(approval.proposal)}",
                        f"<{PRIMARY_SOURCE}> {iri_ref(approval.receipt)}"]
        for name in sorted(resolved, key=lambda n: [f["name"] for f in entity["fields"]].index(n)):
            f = by_name[name]
            pred = f"<{definitions.expand(f['path'])}>"
            objs = [iri_ref(v) if f["kind"] == "iri" else
                    lit(v) + ("^^" + iri_ref(definitions.expand(f["datatype"]))
                              if f.get("datatype") == "xsd:dateTime" else "")
                    for v in resolved[name]]
            if entity_name == "directive" and name == "trackedBy":
                # Share the public link with operator capture. The pinned domain
                # shape still needs the generated trackedBy compatibility edge.
                triples.append(f"<https://w3id.org/intigraph/quechua/ns#aboutWorkItem> {objs[0]}")
            triples.append(f"{pred} {', '.join(objs)}")
        if legacy_subject(version) or legacy_subject(key):
            raise BadInput(version)
        turtle = f"{iri_ref(version)}\n    " + " ;\n    ".join(triples) + " .\n"
        graph = planes.plane_for(source_kind)
        if dry_run:
            return Outcome(0, [turtle.rstrip(), f"# would write to {graph}"],
                           {"iri": version, "status": "dry-run", "graph": graph, "turtle": turtle})

        actor = agent_name(env)
        source = source or f"camayoc:cy record {entity_name}"
        if approval:
            return _declare(client, approval, turtle, graph, actor, source, version, expected, on_key)
        if confirm:
            out = _write_confirmed(client, entity, version, turtle, graph,
                                   [base + key_path for base in instance_bases()], old, content_hash, actor, source)
            out.lines = repaired + out.lines
            return out
        client.knot(turtle, graph, actor, source)
        if old:
            back = supersession_turtle(old["iri"], version)
            try:
                client.knot(back, planes.plane_for(old["sourceKind"]), actor, source)
            except quipu.QuipuError as exc:
                return Outcome(1, [f"recorded {entity_name} {version}, but marking {old['iri']} superseded "
                                   f"failed: {exc}. Re-run the same command to finish."])
            return Outcome(0, repaired + [f"superseded {old['iri']} -> {version}"],
                           {"iri": version, "status": "superseded", "supersedes": old["iri"]})
        return Outcome(0, repaired + [f"recorded {entity_name} {version}"], {"iri": version, "status": "recorded"})
    except BadInput as exc:
        return Outcome(2, [f"Not recorded: {_shown(exc.args[0] if exc.args else '')} cannot be used in an IRI."])
    except quipu.Refused as exc:
        lines = list(exc.messages)
        paths = {str(i.get("path", "")) for i in exc.issues}
        if any(p.endswith(("/evidenceHash", "/outcome")) for p in paths):
            lines.append("This store still applies quipu's governance Decision shape to aegis:Decision; "
                         "record_decision needs the GateApproval migration (design §1.3).")
        return Outcome(2, lines)


def _queued_context(env=None):
    env = os.environ if env is None else env
    # Credentials never enter the buffer. Replay uses current credentials but
    # preserves the origin actor/session and refuses an endpoint/plane change.
    keys = ('SHANTY_AGENT', 'QUIPU_AGENT', 'CLAUDE_CODE_SESSION_ID', 'CODEX_SESSION_ID',
            'CODEX_THREAD_ID', 'QUIPU_SESSION', 'QUIPU_HARNESS', 'QUIPU_MODEL',
            'SHANTY_MODEL', 'CLAUDECODE', 'CODEX_HOME', 'USER')
    return dict(server=env.get('QUIPU_SERVER', quipu.DEFAULT_SERVER).rstrip('/'),
                plane_ns=env.get('CAMAYOC_PLANE_NS', 'https://camayoc.local/plane/'),
                env={key: env[key] for key in keys if env.get(key)})


def record_or_queue(entity_name: str, args: dict, *, supersede: str | None = None,
                    flags: dict | None = None, env=None) -> Outcome:
    """Local prechecks precede both writes and buffering. Never leapfrog a FIFO."""
    entity = definitions.load()["entities"][entity_name]
    problems = precheck(entity, args)
    problems.extend(secret_refusals({"supersede": supersede}) if supersede else [])
    if problems:
        return Outcome(2, problems + [example_line(entity)])
    unreadable = 'Record not saved. The offline queue is unreadable. Please inspect it before retrying.'
    count = queue_length(env)
    if count is None:
        return Outcome(3, [unreadable])
    if not count:
        try:
            return record(entity_name, args, supersede=supersede, flags=flags, env=env)
        except quipu.Unreachable:
            pass
    context = _queued_context(env)
    try:
        n = enqueue({"entity": entity_name, "args": args, "supersede": supersede,
                     "flags": flags or {}, "context": context}, env)
    except RecordTooLarge:
        return Outcome(3, ['Record not saved. It is too large for the offline queue. Please shorten it and retry.'])
    except QueueFull:
        return Outcome(3, ['Record not saved. The offline queue is full. Run `cy flush` once Quipu is back, then retry.'])
    except QueueError:
        # The queue can become unreadable between the length check and the locked append.
        return Outcome(3, [unreadable])
    return Outcome(0, [f"queued {n}; run `cy flush` once quipu is back"],
                   {"status": "queued", "queued": n})


# ---- offline queue -------------------------------------------------------------



def flush(client: quipu.Client | None = None, env=None, *, limit=100, timeout=10.0) -> Outcome:
    from . import offline
    import time
    path = queue_path(env)
    if not path.exists() and not path.is_symlink():
        return Outcome(0, ["queue empty"])
    lines, done, local_error = [], 0, False
    deadline = time.monotonic() + timeout
    try:
        with offline.locked(path, replay=True):
            while done < limit and time.monotonic() < deadline:
                call = offline.head(path)
                if call is None:
                    break
                context = call.get('context')
                replay_env = {}  # legacy entries have no trustworthy origin metadata
                if context:
                    current = _queued_context(env)
                    if (context.get('server') != current['server']
                            or context.get('plane_ns') != current['plane_ns']):
                        lines.append('stopped: queued endpoint or plane differs; restore the original configuration')
                        break
                    replay_env = dict(context.get('env', {}))
                actual_client = client or quipu.Client(base=_queued_context(env)['server'],
                                                       timeout=timeout, deadline=deadline,
                                                       provenance_env=replay_env)
                try:
                    out = record(call['entity'], call['args'], supersede=call.get('supersede'),
                                 flags=call.get('flags'), client=actual_client, env=replay_env)
                except quipu.QuipuError as exc:
                    lines.append(f'stopped: {type(exc).__name__}; head retained')
                    break
                lines.extend(out.lines)
                if out.code != 0 or out.data.get('status') in ('queued', 'dry-run'):
                    lines.append('stopped: head was not confirmed; retained for inspection')
                    break
                offline.acknowledge(path, call)
                done += 1
    except (OSError, ValueError, KeyError, TypeError) as exc:
        local_error = True
        lines.append(f'stopped: local buffer {type(exc).__name__}; inspect acknowledgment state')
    rest = queue_length(env)
    lines.append(f"replayed {done}, {rest if rest is not None else 'UNKNOWN'} still queued")
    ok = rest == 0 and not local_error
    return Outcome(0 if ok else 1, lines,
                   dict(replayed=done, queued=rest, status='ok' if ok else 'pending'))


def flush_all(env=None, *, limit=100, timeout=10.0) -> Outcome:
    """Both producer FIFOs; capture support is activated by its explicit adapter."""
    from . import offline
    import time
    deadline = time.monotonic() + timeout
    # Archive retention must run even if the typed FIFO cannot replay or the
    # capture queue is empty. This is a worker/operator path, never hook append.
    try:
        from . import capture, capture_spool
        retention = capture_spool.prune(capture.spool_path(env), iso(capture._now(env)))
    except (ImportError, OSError, ValueError, TypeError, KeyError):
        retention = None
    out = flush(env=env, limit=limit, timeout=max(0.0, deadline - time.monotonic()))
    out.data['quarantine_retention'] = retention
    out.data['retention_totals'] = (capture_spool.retention_totals(capture.spool_path(env))
                                    if retention is not None else None)
    out.lines.append(capture.retention_note(out.data['retention_totals']) if retention is not None
                     else 'quarantine retention totals UNKNOWN; inspect the local ledger')
    if retention is None:
        out.code = 1
        out.lines.append('quarantine maintenance UNKNOWN; inspect local state before retrying')
        return out
    if retention['expired'] or retention['capacity'] or retention.get('orphaned'):
        out.lines.append(f"quarantine retention discarded {retention['expired']} expired, {retention['capacity']} oldest archives and {retention.get('orphaned', 0)} orphaned staging files")
    if out.code:
        return out
    if offline.capture_length(env) == 0:
        count = capture.quarantine(env).data['quarantined']
        out.data['quarantined_captures'] = count
        if count is None or count > 0:
            out.code = 1
            out.lines.append(f'{count if count is not None else "UNKNOWN"} quarantined captures; inspect cy capture quarantine')
        return out
    if not getattr(capture, 'OFFLINE_FIFO_V1', False):
        return Outcome(1, out.lines + ['capture backlog pending; capture replay adapter is not installed'])
    remaining = deadline - time.monotonic()
    remaining_limit = limit - out.data.get('replayed', 0)
    if remaining <= 0 or remaining_limit <= 0:
        return Outcome(1, out.lines + ['capture backlog pending; replay budget exhausted'])
    client = capture.client_for(env, timeout=remaining)
    client.deadline = deadline
    captured = capture.flush(client=client, env=env, limit=remaining_limit, deadline=deadline)
    data = offline.backlog(env)
    extra = captured.data.get('quarantine_retention', {})
    data['quarantine_retention'] = {key: retention.get(key, 0) + extra.get(key, 0)
                                   for key in retention.keys() | extra.keys()}
    return Outcome(captured.code, out.lines + captured.lines, data)


# ---- entity registration --------------------------------------------------------

def _close_name(left: str, right: str) -> bool:
    """Ignore case/punctuation; refuse one edit or >=85% spelling similarity."""
    left, right = ("".join(c for c in s.casefold() if c.isalnum()) for s in (left, right))
    if left == right:
        return True
    if not left or not right:
        return False
    if abs(len(left) - len(right)) <= 1:
        # One insertion/deletion/substitution, including short-name typos.
        if len(left) > len(right):
            left, right = right, left
        for i, (a, b) in enumerate(zip(left, right)):
            if a != b:
                one_edit = left[i + 1:] == right[i + 1:] if len(left) == len(right) else left[i:] == right[i + 1:]
                if one_edit:
                    return True
                break
        else:
            return True
    return SequenceMatcher(None, left, right).ratio() >= 0.85


def add_entity(name: str, entity_type: str, client: quipu.Client | None = None, env=None) -> Outcome:
    """Explicit registration only; never silently alias or overwrite a name."""
    if entity_type not in ("Person", "System", "Agent"):
        return Outcome(2, ["Not registered: --type must be Person, System or Agent."])
    problems = secret_refusals({"name": name})
    if problems:
        return Outcome(2, problems)
    if not _LOCAL.fullmatch(name):
        return Outcome(2, ["Not registered: NAME must be a local name of letters, digits, '.', '_', '~' or '-'."])
    client = client or quipu.Client()
    a = ns()
    iri = to_iri(name)
    if entity_exists(client, iri):
        return Outcome(2, [f"Not registered: entity already exists: {iri}."], {"match": iri})
    # A bounded, deterministic check, including subclasses and labels/aliases.
    # Never use resolve(): its best-effort failures look like no candidates.
    rows = client.query(
        f"SELECT DISTINCT ?iri ?label {_from_all()} WHERE {{ "
        f"VALUES ?kind {{ <{a}Person> <{a}System> <{a}Agent> }} "
        f"?iri a ?type . ?type <http://www.w3.org/2000/01/rdf-schema#subClassOf>* ?kind . "
        f"OPTIONAL {{ {{ ?iri <http://www.w3.org/2000/01/rdf-schema#label> ?label }} "
        f"UNION {{ ?iri <{a}alias> ?label }} }} }} ORDER BY ?iri ?label LIMIT 10001",
        require_complete=True)
    if len(rows) > 10000:
        return Outcome(2, ["Not registered: entity lookup exceeded 10000 names; duplicate check incomplete."])
    for row in rows:
        match = quipu.value(row["iri"])
        label = quipu.value(row.get("label"))
        if any(_close_name(name, spelling) for spelling in (local_name(match), label) if spelling):
            return Outcome(2, [f"Not registered: '{name}' is close to {label or local_name(match)} ({match}). "
                               "Use the existing entity or choose a distinct name."], {"match": match})
    turtle = (f"{iri_ref(iri)} a <{a}{entity_type}> ; "
              f"<http://www.w3.org/2000/01/rdf-schema#label> {lit(name)} .\n")
    try:
        client.knot(turtle, planes.plane_for("declared"), agent_name(env), "camayoc:cy entity add")
    except quipu.Refused as exc:
        return Outcome(2, exc.messages)
    return Outcome(0, [f"registered {entity_type} {iri}"], {"iri": iri, "status": "recorded"})


# ---- topics ---------------------------------------------------------------------

def add_topic(name: str, aliases: list[str], client: quipu.Client | None = None, env=None) -> Outcome:
    s = slug(str(name))
    if _CONTROL.search(str(name)) or any(_CONTROL.search(str(a)) for a in aliases):
        return Outcome(2, ["Not recorded: a topic name or alias contains control characters."])
    if not s:
        return Outcome(2, ["Not recorded: a topic needs a name of letters or digits (cy topic add <name>)."])
    problems = secret_refusals({"topic": name, **{f"alias{i}": a for i, a in enumerate(aliases)}})
    if problems:
        return Outcome(2, problems)
    client = client or quipu.Client()
    a = ns()
    existing = find_topic(client, s)
    # Reuse a topic registered under any base, so a base change never forks it.
    iri = existing if existing in [b + TOPIC_NS + s for b in instance_bases()] else instance_base() + TOPIC_NS + s
    if existing == iri and not aliases:
        return Outcome(0, [f"unchanged {iri}"], {"iri": iri, "status": "unchanged"})
    triples = [f"a <{a}MemoryTopic>", f"<http://www.w3.org/2000/01/rdf-schema#label> {lit(s)}"]
    alias_vals = [x for x in aliases if slug(x) and x != s]
    if alias_vals:
        triples.append(f"<{a}alias> " + ", ".join(lit(x) for x in alias_vals))
    turtle = f"{iri_ref(iri)} " + " ;\n    ".join(triples) + " .\n"
    try:
        client.knot(turtle, planes.plane_for("declared"), agent_name(env), "camayoc:cy topic add")
    except quipu.Refused as exc:
        return Outcome(2, exc.messages)
    return Outcome(0, [f"registered topic {iri}"], {"iri": iri, "status": "recorded"})


# ---- recall ---------------------------------------------------------------------

#: Line breaks, other control characters, the marks that set or reorder text direction, and
#: characters without a width: these could hide in a line or change how it reads.
_INVISIBLE = re.compile("[\x00-\x1f\x7f-\x9f\xad\u061c\u180e\u200b-\u200f\u2028-\u202e\u2060-\u206f\ufeff"
                        "\U000e0000-\U000e007f]")


def _one_line(text: str) -> str:
    """Stored text cannot start a line of its own: write such characters as visible escapes."""
    return _INVISIBLE.sub(lambda m: m[0].encode("unicode_escape").decode(), text)


def recall_line(entity_name: str, r: dict) -> str:
    """One record, one line."""
    standing = r.get("sourceKind", "")
    if f"/{PROPOSAL_PATH}" in r.get("naturalKey", ""):
        standing = "PROPOSED, not approved unless a signed receipt says so"
    return _one_line(f"[{r.get('kind', entity_name)}] {r.get('body') or r.get('label', '')} "
                     f"({standing}, {r.get('recordedAt', '')[:10]}) {r.get('iri', '')}")


def render(template: str, params: list[dict], values: dict) -> str:
    """Client-side render with quipu's own escaping, for stores without the stored query.

    All values go in at once, so no value is searched for the placeholder of another.
    """
    rendered = {}
    for p in params:
        raw = str(values[p["name"]])
        if p["type"] == "iri":
            if not raw or re.search(r'[\s<>"{}|\\^`]', raw):
                raise ValueError(f"param '{p['name']}': invalid IRI")
            rendered[p["name"]] = raw
        else:
            rendered[p["name"]] = _sparql_text(raw)
    return re.sub(r"\{(\w+)\}", lambda m: rendered.get(m[1], m[0]), template)


def recall(entity_name: str, filters: dict, *, history: str | None = None,
           client: quipu.Client | None = None, query: str | None = None,
           limit: int | None = None) -> Outcome:
    try:
        if limit is not None and limit < 1:
            return Outcome(2, ["Not recalled: limit must be positive."])
        if query is not None:
            return _search_memory(entity_name, query, filters, history, limit, client or quipu.Client(timeout=60.0))
        if entity_name == "all":
            return Outcome(2, ["Not recalled: supply a text query to search all memory entities."])
        return _recall(entity_name, filters, history=history, client=client, limit=limit)
    except BadInput as exc:
        return Outcome(2, [f"Not recalled: {_shown(exc.args[0] if exc.args else '')} is not an entity IRI, "
                           "local name or key path."])


def _ask(client: quipu.Client, query: dict, values: dict) -> list:
    try:
        result = client.ask(query["name"], values)
        if result.get("truncated"):
            raise quipu.QuipuError(f"Recall truncated: {result.get('count', len(result.get('rows', [])))} returned matches; narrow the filters or give --limit")
        return result.get("rows", [])
    except quipu.QuipuError as exc:
        if isinstance(exc, quipu.Unreachable) or "unknown" not in str(exc).lower() and "not found" not in str(exc).lower():
            raise
        return client.query(render(query["template"], query["params"], values), require_complete=True)


def _recall(entity_name: str, filters: dict, *, history: str | None = None,
            client: quipu.Client | None = None, limit: int | None = None) -> Outcome:
    defs = definitions.load()
    entity = defs["entities"][entity_name]
    queries = entity["recall"]
    query = next((q for q in queries if bool(q.get("history")) == bool(history)), None)
    if query is None:
        return Outcome(2, [f"Not recalled: {entity_name} has no {'history' if history else 'current'} query."])
    t = now()
    values = dict(planes.iris())
    for p in query["params"]:
        name = p["name"]
        if name in values:
            continue
        if name == "key":
            h = (history or "").strip()
            prefix = h.partition(":")[0]
            explicit = re.match(r"^[a-z][a-z0-9+.-]*://", h) or h.startswith("urn:") or \
                (":" in h and prefix in definitions.load()["prefixes"])
            if explicit:
                values[name] = to_iri(h)
            else:
                parts = [x for x in h.strip("/").split("/")]
                if not parts or not all(_LOCAL.match(x) for x in parts):
                    raise BadInput(h)
                values[name] = f"{instance_base()}mem/{entity_name}/{'/'.join(parts)}"
        elif name == "now":
            values[name] = iso(t)
        elif name == "fresh_since":
            age = entity.get("lifecycle", {}).get("maxAge", "P2D")
            days = int(re.fullmatch(r"P(\d+)D", age).group(1)) if re.fullmatch(r"P(\d+)D", age) else 2
            values[name] = iso(t - _dt.timedelta(days=days))
        else:
            raw = filters.get(name)
            raw = None if raw is None else str(raw)
            field_def = next(f for f in entity["fields"] if f["name"] == name)
            if raw and _CONTROL.search(raw):
                raise BadInput(raw)
            if not raw:
                values[name] = ""
            elif field_def["kind"] == "iri":
                values[name] = (find_topic(client or quipu.Client(), raw) or to_iri(f"{TOPIC_NS}{slug(raw)}")) \
                    if name == "topic" else to_iri(raw)
            else:
                values[name] = raw
    client = client or quipu.Client()
    # A key path names one record whichever base it was minted under: read every
    # base so a configured instance base still returns pre-change history.
    variants = [values]
    key = values.get("key", "")
    if history and key.startswith(instance_base()) and len(instance_bases()) > 1:
        path = key[len(instance_base()):]
        variants = [{**values, "key": base + path} for base in instance_bases()]
    if limit is not None:
        query = {**query, "template": query["template"].replace("LIMIT 51", f"LIMIT {limit + 1}")}
    rows, seen = [], set()
    for vals in variants:
        for r in (client.query(render(query["template"], query["params"], vals))
                  if limit is not None else _ask(client, query, vals)):
            r = {k: quipu.value(v) for k, v in r.items()}
            if r.get("iri") not in seen:
                seen.add(r.get("iri"))
                rows.append(r)
    if len(variants) > 1:
        rows.sort(key=lambda r: r.get("recordedAt", ""), reverse=True)
    cap = limit if limit is not None else 50
    overflow = len(rows) > cap
    count = len(rows)
    rows = rows[:cap]
    lines = []
    for r in rows:
        if f"/{PROPOSAL_PATH}" in r.get("naturalKey", ""):
            r["status"] = "proposed"
        lines.append(recall_line(entity_name, r))
    if not rows:
        lines.append(f"no current {entity_name} records match")
    warning = (f"Recall truncated: at least {count} matches; showing {len(rows)}. Narrow the query or give --limit."
               if overflow else "")
    return Outcome(1 if overflow and limit is None else 0, lines,
                   {"query": query["name"], "rows": rows, "overflow": overflow, "warning": warning})


def _search_memory(entity_name, text, filters, history, limit, client):
    """Search indexed memory text, scoped by registered planes and memory type."""
    if history or any(v for v in filters.values()):
        return Outcome(2, ["Not recalled: text search cannot be combined with history or field filters."])
    if not text.strip():
        return Outcome(2, ["Not recalled: query must not be empty."])
    entities = definitions.load()["entities"]
    names = list(entities) if entity_name == "all" else [entity_name]
    cap = limit if limit is not None else 50
    rows, seen, truncated = [], set(), False
    scopes, missing = [], []
    partial = False
    for name in names:
        result = client.search(text, entity_type=to_iri(entities[name]["class"]), limit=cap + 1)
        if not isinstance(result.get("results"), list):
            raise quipu.QuipuError("search response has no results; recall completeness unknown")
        scope = result.get("search_scope", {})
        scopes.append(scope)
        partial = partial or bool(result.get("partial")) or bool(scope.get("partial")) or scope.get("status") == "partial"
        for shard in scope.get("shards", []):
            if shard.get("status") not in ("ok", "complete"):
                missing.append(shard)
        truncated = truncated or bool(result.get("truncated")) or bool(result.get("has_more"))
        for row in result["results"]:
            iri = row.get("entity")
            if iri and iri not in seen:
                seen.add(iri)
                rows.append({**row, "iri": iri, "kind": name})
    rows.sort(key=lambda r: r.get("score", 0), reverse=True)
    count = len(rows)
    overflow = truncated or count > cap
    rows = rows[:cap]
    warning = ""
    if overflow:
        warning = f"Recall truncated: at least {count} matches; showing {len(rows)}. Narrow the query or give --limit."
    lines = [_one_line(f"[{r['kind']}] {r.get('text', '')} {r['iri']}") for r in rows]
    if not rows:
        lines = ["no indexed memory records match (search coverage is bounded)"]
    for scope in scopes:
        for shard in scope.get("shards", []):
            lines.append("graph store: " + json.dumps(shard, sort_keys=True))
    partial = partial or bool(missing)
    if partial:
        warning = "Recall partial: missing graph stores: " + ", ".join(
            str(s.get("store", s.get("store_alias", s.get("alias", "unknown")))) + " (" + str(s.get("graph", "unknown")) + ")"
            for s in missing) + (" (coverage incomplete)" if not missing else "") + ("; " + warning if overflow else "")
        lines.append(warning)
    return Outcome(1 if partial or (overflow and limit is None) else 0, lines,
                   {"query": text, "rows": rows, "overflow": overflow, "warning": warning,
                    "partial": partial, "search_scope": scopes})
