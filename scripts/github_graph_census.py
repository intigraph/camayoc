"""Count unique GitHub quads in one offline N-Quads document."""
# arming: manual offline analysis only.

import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory

from pyoxigraph import BlankNode, NamedNode, RdfFormat, parse

TYPE = NamedNode("http://www.w3.org/1999/02/22-rdf-syntax-ns#type")
GENERATED = NamedNode("http://www.w3.org/ns/prov#wasGeneratedBy")
DERIVED = NamedNode("http://www.w3.org/ns/prov#wasDerivedFrom")
MAX_REPOSITORIES = 10000
MAX_LINE = 8 * 1024 * 1024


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


def resolve(db, ns, total):
    # Only an activity anchors an episode in reverse. A fork branch
    # described by the same episode must never make it a fork delivery.
    db.execute("CREATE TABLE candidates(s, repo, PRIMARY KEY(s,repo)) WITHOUT ROWID")
    db.execute("CREATE TABLE provenance(origin, subject, PRIMARY KEY(origin,subject)) WITHOUT ROWID")
    db.execute("INSERT OR IGNORE INTO provenance SELECT o,s FROM facts WHERE p IN (?,?)",
               (str(GENERATED), str(DERIVED)))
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


def census(path, graph, namespace, expected):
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
        resolve(db, namespace, total)
        repositories = {}
        ambiguous = unassigned = assigned = 0
        for repo, missing, count, foreign in db.execute("""
            SELECT a.repo, a.s IS NULL, count(*), count(CASE WHEN b.repo <> a.repo THEN 1 END)
            FROM facts f LEFT JOIN owners a ON a.s = f.s LEFT JOIN owners b ON b.s = f.o
            GROUP BY a.repo, a.s IS NULL
        """):
            if missing:
                unassigned = count
            elif repo is None:
                ambiguous = count
            else:
                if len(repositories) >= MAX_REPOSITORIES:
                    raise ValueError("repository report exceeds census bound")
                assigned += count
                repositories[repo[1:-1]] = dict(quads=count, foreign_references=foreign)
        reconciled = assigned + ambiguous + unassigned == total == expected
        return dict(graph=graph.value, expected=expected, source=total, duplicates=records - total,
                    memberships=links, assigned=assigned, ambiguous=ambiguous, unassigned=unassigned,
                    repositories=repositories, reconciled=reconciled,
                    qualified=bool(total and reconciled and not (ambiguous or unassigned)))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("--graph", required=True)
    parser.add_argument("--namespace", required=True, help="GitHub vocabulary base including delimiter")
    parser.add_argument("--expected", type=int, required=True, help="independent unique source graph count")
    args = parser.parse_args(argv)
    try:
        result = census(args.snapshot, args.graph, args.namespace, args.expected)
    except (OSError, ValueError, sqlite3.Error) as exc:
        print(f"census refused: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, sort_keys=True))
    return 0 if result["qualified"] else 1


if __name__ == "__main__":
    sys.exit(main())
