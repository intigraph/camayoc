"""Build or check a pinned GitHub dataset from offline JSON evidence."""
import argparse
import base64
import json
import os
import re
import stat
import sys

import github_ingress as ingress

ROOT = "urn:quipu:graph:root"
LIMIT = 64 * 1024


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def unique_object(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs), "duplicate JSON key")
    return result


def load(path, limit=LIMIT):
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as stream:
        require(stat.S_ISREG(os.fstat(fd).st_mode), "regular file required")
        data = stream.read(limit + 1)
    require(len(data) <= limit, "input too large")
    return json.loads(data.decode("utf-8"), object_pairs_hook=unique_object)


def fields(obj, names):
    require(isinstance(obj, dict) and obj.keys() == set(names.split()),
            f"expected exactly {names}")


def rows(items):
    require(isinstance(items, list) and 1 <= len(items) <= 1024, "invalid list size")
    return items


def token(value):
    require(isinstance(value, str) and 0 < len(value.encode()) <= 512
            and value.isprintable() and not any(c.isspace() for c in value),
            "invalid identity or pin")
    return value


def number(value, minimum=1):
    require(type(value) is int and minimum <= value < 2**64, "invalid unsigned integer")
    return value


def repositories(watch):
    fields(watch, "complete generation catalog_revision watches")
    require(watch["complete"] is True, "incomplete watch authority")
    generation = number(watch["generation"])
    number(watch["catalog_revision"])
    base = token(ingress.graph_iri())
    require(re.fullmatch(r"https?://[A-Za-z0-9.-]+(?::[0-9]+)?/[-A-Za-z0-9_./]+", base),
            "invalid ingress graph namespace")
    members = {}
    names = set()
    entities = set()
    for row in rows(watch["watches"]):
        fields(row, "repository authorization")
        repo, auth = row["repository"], row["authorization"]
        fields(repo, "node_id full_name")
        fields(auth, "node_id full_name generation authorized")
        node, name = token(repo["node_id"]), token(repo["full_name"])
        require(auth["authorized"] is True and number(auth["generation"]) == generation
                and auth["node_id"] == node and auth["full_name"] == name,
                "missing or stale repository authorization")
        require(ingress._REPO.fullmatch(name) and not {".", ".."}.intersection(name.split("/")),
                "invalid repository name")
        graph = base + "/repo/" + base64.urlsafe_b64encode(node.encode()).decode().rstrip("=")
        entity = ingress.node_name(node)
        require(graph not in members and name.lower() not in names and entity not in entities,
                "ambiguous repository identity")
        names.add(name.lower())
        entities.add(entity)
        members[graph] = dict(repo, graph=graph, entity=entity)
    return members


def route(owner):
    fields(owner, "graph file_id store_id log_epoch generation policy")
    for key in ("graph", "store_id", "log_epoch", "policy"):
        token(owner[key])
    require(re.fullmatch(r"[A-Za-z0-9_-]{1,64}", token(owner["file_id"])), "invalid file ID")
    number(owner["generation"])


def catalog_sets(catalog, members, revision):
    fields(catalog, "version revision legacy_store_id max_graphs budget sets legacy")
    require(number(catalog["version"]) == 1 and number(catalog["revision"]) == revision,
            "unsupported or stale catalog")
    require(number(catalog["max_graphs"]) >= len(members) + 1, "graph budget exceeded")
    sets = rows(catalog["sets"])
    budget = catalog["budget"]
    fields(budget, "max_owners queued_per_owner readers_per_owner max_queued max_connections")
    for value in budget.values():
        number(value)
    require(len(sets) <= budget["max_owners"]
            and len(sets) * budget["queued_per_owner"] <= budget["max_queued"]
            and len(sets) * (2 + budget["readers_per_owner"]) <= budget["max_connections"],
            "owner budget exceeded")

    legacy = catalog["legacy"]
    fields(legacy, "participant graphs")
    participant = legacy["participant"]
    route(participant)
    require(participant["graph"] == ROOT and legacy["graphs"] == [ROOT]
            and participant["store_id"] == catalog["legacy_store_id"], "invalid legacy set")
    files = {participant["file_id"]}
    stores = {participant["store_id"]}
    seen = set()
    owners = {}
    for entry in sets:
        fields(entry, "owner graphs")
        owner = entry["owner"]
        route(owner)
        require(owner["file_id"] not in files and owner["store_id"] not in stores,
                "duplicate physical owner")
        files.add(owner["file_id"])
        stores.add(owner["store_id"])
        graphs = rows(entry["graphs"])
        require(owner["graph"] in graphs, "owner graph outside set")
        for graph in graphs:
            require(token(graph) in members and graph not in seen, "foreign or duplicate member")
            seen.add(graph)
        owners[owner["graph"]] = (owner, sorted(graphs))
    require(seen == members.keys(), "missing catalog member")
    return owners


def build(watch, catalog, pins):
    members = repositories(watch)
    revision = watch["catalog_revision"]
    owners = catalog_sets(catalog, members, revision)
    fields(pins, "catalog_revision snapshots")
    require(number(pins["catalog_revision"]) == revision, "stale snapshot catalog")
    vector = {}
    for pin in rows(pins["snapshots"]):
        fields(pin, "owner graphs tx available")
        route(pin["owner"])
        key = pin["owner"]["graph"]
        require(pin["available"] is True and key in owners and key not in vector,
                "missing, foreign or duplicate snapshot")
        owner, graphs = owners[key]
        require(pin["owner"] == owner and sorted(map(token, rows(pin["graphs"]))) == graphs,
                "snapshot route or membership mismatch")
        vector[key] = dict(owner=owner, tx=number(pin["tx"], 0),
                           members=[members[g] for g in graphs])
    require(vector.keys() == owners.keys(), "incomplete snapshot vector")
    return dict(dataset="github-repositories", version=1, generation=watch["generation"],
                catalog_revision=revision, owners=[vector[k] for k in sorted(vector)])


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("watch")
    parser.add_argument("catalog")
    parser.add_argument("pins")
    parser.add_argument("--check", metavar="MANIFEST")
    args = parser.parse_args()
    try:
        result = canonical(build(load(args.watch), load(args.catalog), load(args.pins)))
        if args.check is not None:
            require(canonical(load(args.check, 8 * LIMIT)) == result, "manifest mismatch")
        else:
            print(result)
    except (OSError, ValueError, RecursionError) as exc:
        print(f"dataset refused: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
