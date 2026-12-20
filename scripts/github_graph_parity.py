"""Verify graph-only substitution on two complete synthetic N-Quads snapshots."""
# arming: manual offline analysis only.

import argparse
from contextlib import closing
import hashlib
import io
import json
import os
import sqlite3
import stat
import sys

from pyoxigraph import Literal, NamedNode, RdfFormat, parse

import github_dataset_manifest as dataset
import github_graph_census as census
from github_dataset_manifest import require


def snapshot(path, allowed):
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as stream:
        require(stat.S_ISREG(os.fstat(fd).st_mode), "regular file required")
        data = stream.read(census.MAX_LINE + 1)
    require(len(data) <= census.MAX_LINE, "fixture too large")
    quads = set()
    for q in parse(data.decode("utf-8"), RdfFormat.N_QUADS):
        require(q.graph_name in allowed, "unexpected graph")
        require(isinstance(q.subject, NamedNode) and isinstance(q.object, (NamedNode, Literal)),
                "unsupported term scope")
        quads.add((str(q.subject), str(q.predicate), str(q.object), str(q.graph_name)))
    return data, quads


def digest(quads):
    return hashlib.sha256(dataset.canonical(sorted(quads)).encode()).hexdigest()


def verify(args):
    manifest = dataset.build(dataset.load(args.watch), dataset.load(args.catalog),
                             dataset.load(args.pins))
    pinned = dataset.canonical(dataset.load(args.manifest, 8 * dataset.LIMIT))
    require(pinned == dataset.canonical(manifest), "stale dataset")
    routes = {str(NamedNode(args.namespace + m["entity"])): NamedNode(m["graph"])
              for owner in manifest["owners"] for m in owner["members"]}
    graph = NamedNode(dataset.ingress.graph_iri())
    membership = NamedNode(args.namespace + "inGitHubRepository")
    repository = NamedNode(args.namespace + "GitHubRepository")
    raw, source = snapshot(args.source, {graph})
    require(len(source) == args.expected > 0, "incomplete source")
    _, proposed = snapshot(args.members, set(routes.values()))

    # Use the exact bytes already checked for graph scope. The census alone
    # deliberately ignores records outside the selected graph.
    with closing(sqlite3.connect(":memory:")) as db:
        census.ingest(db, io.BytesIO(raw), graph, membership, repository)
        census.resolve(db, args.namespace, len(source))
        owners = dict(db.execute("SELECT s, repo FROM owners"))

    mapped = set()
    for s, p, o, _ in source:
        owner = owners.get(s)
        require(owner in routes, "missing, ambiguous or unauthorized owner")
        mapped.add((s, p, o, str(routes[owner])))

    restored = {(s, p, o, str(graph)) for s, p, o, _ in proposed}
    forward = mapped == proposed
    inverse = restored == source and len(restored) == len(proposed)
    return dict(parity=forward and inverse, forward=forward, inverse=inverse,
                source=len(source), proposed=len(proposed), missing=len(mapped - proposed),
                extra=len(proposed - mapped),
                membership_retractions=sum(p == str(membership) for _, p, _, _ in mapped - proposed),
                sha256=dict(manifest=hashlib.sha256(pinned.encode()).hexdigest(),
                            source=digest(source), mapped=digest(mapped),
                            proposed=digest(proposed), restored=digest(restored)))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("watch", "catalog", "pins", "manifest", "source", "members"):
        parser.add_argument(name)
    parser.add_argument("--namespace", required=True)
    parser.add_argument("--expected", type=int, required=True)
    try:
        report = verify(parser.parse_args())
    except (OSError, ValueError, SyntaxError, RecursionError, sqlite3.Error):
        print("graph parity refused", file=sys.stderr)
        return 2
    print(json.dumps(report, sort_keys=True))
    return 0 if report["parity"] else 1


if __name__ == "__main__":
    sys.exit(main())
