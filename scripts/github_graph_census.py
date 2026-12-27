"""Count unique GitHub quads in one offline N-Quads document."""
# arming: manual offline analysis only.

import argparse
from contextlib import closing
from dataclasses import dataclass
import json
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory

from pyoxigraph import BlankNode, Literal, NamedNode, RdfFormat, parse

TYPE = NamedNode("http://www.w3.org/1999/02/22-rdf-syntax-ns#type")
GENERATED = NamedNode("http://www.w3.org/ns/prov#wasGeneratedBy")
DERIVED = NamedNode("http://www.w3.org/ns/prov#wasDerivedFrom")
MAX_REPOSITORIES = 10000
MAX_LINE = 8 * 1024 * 1024
MAX_EVIDENCE = 64 * 1024 * 1024


def ingest(db, stream, graph, membership, repository):
    db.execute("CREATE TABLE facts(s, p, o, PRIMARY KEY(s,p,o)) WITHOUT ROWID")
    records = 0
    # Preserve document-scoped blank labels and literal lexical forms. Parsing
    # bounded lines also limits memory on an unterminated literal.
    for number, line in enumerate(iter(lambda: stream.readline(MAX_LINE + 1), b""), 1):
        if len(line) > MAX_LINE:
            raise ValueError(f"oversized line {number}")
        try:
            for q in parse(line.decode("utf-8"), RdfFormat.N_QUADS, rename_blank_nodes=False):
                if q.graph_name != graph:
                    continue
                if q.predicate == membership and not isinstance(q.object, NamedNode):
                    raise ValueError(f"invalid repository at line {number}")
                if q.predicate == TYPE and q.object == repository and not isinstance(q.subject, NamedNode):
                    raise ValueError(f"invalid repository subject at line {number}")
                if q.predicate in (GENERATED, DERIVED) and not isinstance(q.object, (NamedNode, BlankNode)):
                    raise ValueError(f"invalid provenance at line {number}")
                db.execute("INSERT OR IGNORE INTO facts VALUES (?,?,?)",
                           (str(q.subject), str(q.predicate), str(q.object)))
                records += 1
        except (UnicodeDecodeError, SyntaxError):
            raise ValueError(f"invalid N-Quads at line {number}") from None
    return records


@dataclass
class Delivery:
    repository: str
    owned: set[str]
    fork: str | None
    foreign: set[str]
    position: int
    body: dict


def load_plans(path, ns):
    """Plan every supplied delivery alone. Return plans by activity and the refused count."""
    # Only evidence mode needs the ingress mapper.
    import github_delivery_plan as planner

    with path.open("rb") as stream:
        raw = stream.read(MAX_EVIDENCE + 1)
    if len(raw) > MAX_EVIDENCE:
        raise ValueError("oversized delivery evidence")
    plans, refused = {}, 0
    try:
        evidence = json.loads(raw)
        if not all(isinstance(evidence[key], list) for key in ("deliveries", "watches", "admitted_types")):
            raise ValueError
        watches = []
        for watch in evidence["watches"]:
            if not isinstance(watch, dict) or not all(
                isinstance(watch[key], str) for key in ("node_id", "full_name")
            ):
                raise ValueError
            watches.append(planner.Watch(watch["node_id"], watch["full_name"]))
        types = set()
        for pair in evidence["admitted_types"]:
            if not isinstance(pair, list) or len(pair) != 2 or not all(isinstance(v, str) for v in pair):
                raise ValueError
            types.add(tuple(pair))
        # A refused plan still occupies its mapper activity in the evidence.
        deliveries = {}
        for delivery in evidence["deliveries"]:
            if (not isinstance(delivery, dict) or not isinstance(delivery["body"], dict)
                    or not isinstance(delivery["payload"], dict)
                    or not isinstance(delivery["authenticated_id"], str)):
                raise ValueError
            body = delivery["body"]
            if not all(isinstance(body[key], str) for key in (
                "name", "graph", "group_id", "episode_body", "source", "actor"
            )):
                raise ValueError
            if not isinstance(body["nodes"], list) or not isinstance(body["edges"], list):
                raise ValueError
            nodes = body["nodes"]
            if not nodes or nodes[0]["type"] != "GitHubActivity":
                raise ValueError
            activity = str(NamedNode(ns + nodes[0]["name"]))
            if activity in deliveries:
                raise ValueError
            deliveries[activity] = delivery
        for activity, delivery in deliveries.items():
            try:
                plan = planner.plan_delivery(
                    delivery["body"], delivery["payload"], watches=watches,
                    authenticated_id=delivery["authenticated_id"], admitted_types=types)
            except planner.Refused:
                refused += 1
                continue
            repository = str(NamedNode(ns + plan.episode["nodes"][2]["name"]))
            owned = {str(NamedNode(ns + n["name"])) for n in plan.episode["nodes"]}
            fork = plan.fork and str(NamedNode(ns + plan.fork.repository))
            foreign = {fork, str(NamedNode(ns + plan.fork.branch))} if fork else set()
            plans[activity] = Delivery(repository, owned, fork, foreign, len(plans), delivery["body"])
    except (AttributeError, KeyError, TypeError, ValueError, RecursionError):
        raise ValueError("invalid or duplicate delivery evidence") from None
    return plans, refused


def attribute(db, ns, plans):
    """Replace episode-wide inheritance with per-delivery owners where proven.

    An episode reconciles only when each of its activities has a plan whose
    repository the snapshot confirms. Return reconciled plans and the number
    of unplanned and mixed episodes.
    """
    member, repository = str(NamedNode(ns + "inGitHubRepository")), str(NamedNode(ns + "GitHubRepository"))

    def stated(s, p, o):
        return db.execute("SELECT 1 FROM facts WHERE s=? AND p=? AND o=?", (s, p, o)).fetchone()

    def confirmed(activity):
        if activity not in plans:
            return False
        memberships = db.execute("SELECT o FROM facts WHERE s=? AND p=?", (activity, member))
        return memberships.fetchmany(2) == [(plans[activity].repository,)]

    episodes = {}
    for episode, activity in db.execute(
            "SELECT g.o, g.s FROM facts a JOIN facts g ON g.s=a.s AND g.p=? WHERE a.p=? AND a.o=?",
            (str(GENERATED), str(TYPE), str(NamedNode(ns + "GitHubActivity")))):
        episodes.setdefault(episode, []).append(activity)
    reconciled, unplanned, mixed = set(), 0, 0
    for episode, activities in episodes.items():
        if not all(map(confirmed, activities)):
            unplanned += 1
            continue
        reconciled.update(activities)
        if len({plans[a].repository for a in activities}) > 1:
            mixed += 1
            # Only the exact metadata of the reconstructed batch is shared.
            # Keep all other facts and provenance subject to normal resolution.
            import github_ingress as ingress

            ordered = sorted(activities, key=lambda a: plans[a].position)
            try:
                batch = ingress.merge_episodes([plans[a].body for a in ordered])
            except (AttributeError, KeyError, TypeError, RecursionError):
                raise ValueError("invalid batch evidence") from None
            metadata = [
                (episode, str(TYPE), str(NamedNode(ns + "Episode"))),
                (episode, str(NamedNode(ns + "label")), str(Literal(batch["name"]))),
                (episode, str(NamedNode(ns + "source")), str(Literal(batch["source"]))),
            ]
            if all(stated(*row) for row in metadata):
                db.executemany("INSERT INTO shared VALUES (?,?,?)", metadata)
        owned, foreign, unproven = set(), set(), set()
        for activity in activities:
            plan = plans[activity]
            for repo, subjects, group in ((plan.repository, plan.owned, owned),
                                          (plan.fork, plan.foreign, foreign)):
                for s in subjects:
                    # A plan claim the snapshot does not state competes with
                    # the inherited evidence. It never replaces it.
                    proven = (stated(s, str(TYPE), repository) if s == repo
                              else stated(s, member, repo))
                    (group if proven else unproven).add(s)
                    db.execute("INSERT OR IGNORE INTO claims SELECT ?,? WHERE EXISTS "
                               "(SELECT 1 FROM facts WHERE s=?)", (s, repo, s))
        for s in (owned | foreign) - unproven:
            db.execute("DELETE FROM provenance WHERE origin=? AND subject=? AND predicate=?",
                       (episode, s, str(GENERATED)))
            if s not in owned and stated(s, str(GENERATED), episode):
                db.execute("INSERT INTO foreign_links VALUES (?,?)", (s, episode))
    return len(reconciled), unplanned, mixed


def resolve(db, ns, total, plans=None):
    # Only an activity anchors an episode in reverse. A fork branch
    # described by the same episode must never make it a fork delivery.
    db.execute("CREATE TABLE candidates(s, repo, PRIMARY KEY(s,repo)) WITHOUT ROWID")
    db.execute("CREATE TABLE provenance(origin, subject, predicate, "
               "PRIMARY KEY(origin,subject,predicate)) WITHOUT ROWID")
    db.execute("INSERT INTO provenance SELECT o,s,p FROM facts WHERE p IN (?,?)",
               (str(GENERATED), str(DERIVED)))
    db.execute("CREATE TABLE claims(s, repo, PRIMARY KEY(s,repo)) WITHOUT ROWID")
    db.execute("CREATE TABLE foreign_links(s, episode, PRIMARY KEY(s,episode)) WITHOUT ROWID")
    db.execute("CREATE TABLE shared(s, p, o, PRIMARY KEY(s,p,o)) WITHOUT ROWID")
    attributed = attribute(db, ns, plans) if plans is not None else None
    # UNION terminates cycles. Reject pathological fan-out rather than
    # silently counting a truncated set of competing ownership claims.
    limit = 3 * total + 1
    db.execute("""
        WITH RECURSIVE
        seeds(s, repo) AS (
            SELECT s, o FROM facts WHERE p = :member
            UNION SELECT o, o FROM facts WHERE p = :member
            UNION SELECT s, s FROM facts WHERE p = :type AND o = :repository
            UNION SELECT g.o, m.o FROM facts a
                JOIN facts g ON g.s = a.s AND g.p = :generated
                JOIN facts m ON m.s = a.s AND m.p = :member
                WHERE a.p = :type AND a.o = :activity
        ),
        evidence(s, repo) AS (
            SELECT * FROM seeds
            UNION
            SELECT f.subject, e.repo FROM evidence e JOIN provenance f ON f.origin = e.s
            UNION
            -- Claims can contest snapshot evidence but cannot seed ownership.
            SELECT c.s, c.repo FROM evidence e JOIN claims c ON c.s = e.s
                WHERE c.repo <> e.repo
            LIMIT :bound
        )
        INSERT INTO candidates SELECT * FROM evidence
    """, dict(member=str(NamedNode(ns + "inGitHubRepository")), type=str(TYPE),
              repository=str(NamedNode(ns + "GitHubRepository")),
              activity=str(NamedNode(ns + "GitHubActivity")),
              generated=str(GENERATED), bound=limit))
    if db.execute("SELECT count(*) FROM candidates").fetchone()[0] >= limit:
        raise ValueError("provenance expansion exceeds census bound")
    db.execute("CREATE TABLE owners(s PRIMARY KEY, repo) WITHOUT ROWID")
    db.execute("""INSERT INTO owners
                  SELECT s, CASE WHEN count(*) = 1 THEN min(repo) END
                  FROM candidates GROUP BY s""")
    # Descriptions are foreign only when every origin is a planned fork reference.
    db.execute("""CREATE TABLE foreign_subjects AS SELECT DISTINCT s FROM foreign_links l
                  WHERE NOT EXISTS (SELECT 1 FROM facts f WHERE f.s = l.s AND f.p IN (?,?)
                      AND NOT EXISTS (SELECT 1 FROM foreign_links k WHERE k.s = f.s
                                      AND k.episode = f.o AND f.p = ?))""",
               (str(GENERATED), str(DERIVED), str(GENERATED)))
    return attributed


def census(path, graph, namespace, expected, deliveries=None):
    plans = None
    if deliveries is not None:
        import github_ingress as ingress
        if graph != ingress.graph_iri():
            raise ValueError("delivery plans cover only the ingress graph")
        plans, refused = load_plans(deliveries, namespace)
    graph = NamedNode(graph)
    member = NamedNode(namespace + "inGitHubRepository")
    repository = NamedNode(namespace + "GitHubRepository")
    with TemporaryDirectory() as scratch, closing(sqlite3.connect(Path(scratch) / "facts.db")) as db:
        db.execute("PRAGMA temp_store = FILE")
        db.execute("PRAGMA cache_size = -16384")
        with path.open("rb") as stream:
            records = ingest(db, stream, graph, member, repository)
        total, links = db.execute("SELECT count(*), count(CASE WHEN p=? THEN 1 END) FROM facts",
                                  (str(member),)).fetchone()
        attributed = resolve(db, namespace, total, plans)
        repositories = {}
        shared = db.execute("SELECT count(*) FROM shared").fetchone()[0]
        ambiguous = unassigned = assigned = excluded = 0
        for repo, missing, fork, count, foreign in db.execute("""
            SELECT a.repo, a.s IS NULL, a.repo IS NOT NULL AND (
                       f.s IN (SELECT s FROM foreign_subjects) OR f.p = ? AND EXISTS (
                           SELECT 1 FROM foreign_links l WHERE l.s = f.s AND l.episode = f.o)) AS fork,
                   count(*), count(CASE WHEN b.repo <> a.repo THEN 1 END)
            FROM facts f LEFT JOIN owners a ON a.s = f.s LEFT JOIN owners b ON b.s = f.o
            WHERE NOT EXISTS (SELECT 1 FROM shared x WHERE x.s=f.s AND x.p=f.p AND x.o=f.o)
            GROUP BY a.repo, a.s IS NULL, fork
        """, (str(GENERATED),)):
            if fork:
                excluded += count
            elif missing:
                unassigned = count
            elif repo is None:
                ambiguous = count
            else:
                if len(repositories) >= MAX_REPOSITORIES:
                    raise ValueError("repository report exceeds census bound")
                assigned += count
                repositories[repo[1:-1]] = dict(quads=count, foreign_references=foreign)
        reconciled = assigned + excluded + shared + ambiguous + unassigned == total == expected
        report = dict(graph=graph.value, expected=expected, source=total, duplicates=records - total,
                    memberships=links, assigned=assigned, ambiguous=ambiguous, unassigned=unassigned,
                    repositories=repositories, reconciled=reconciled,
                    qualified=bool(total and reconciled and not (ambiguous or unassigned)))
        if plans is not None:
            matched, unplanned, mixed = attributed
            supplied = len(plans) + refused
            report.update(shared=shared, foreign=excluded, deliveries=dict(
                supplied=supplied, reconciled=matched, refused=refused, unplanned_episodes=unplanned,
                mixed_episodes=mixed))
            report["qualified"] = report["qualified"] and matched == supplied and not unplanned and not mixed
        return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("--graph", required=True)
    parser.add_argument("--namespace", required=True, help="GitHub vocabulary base including delimiter")
    parser.add_argument("--expected", type=int, required=True, help="independent unique source graph count")
    parser.add_argument("--deliveries", type=Path,
                        help="JSON watches, admitted_types and per-delivery mapper evidence")
    args = parser.parse_args(argv)
    try:
        result = census(args.snapshot, args.graph, args.namespace, args.expected, args.deliveries)
    except (OSError, ValueError, sqlite3.Error) as exc:
        print(f"census refused: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, sort_keys=True))
    return 0 if result["qualified"] else 1


if __name__ == "__main__":
    sys.exit(main())
