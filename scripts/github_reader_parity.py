"""Rehearse GitHub stored SELECTs on synthetic named graphs in memory."""
from itertools import count
from pathlib import Path
import re

from pyoxigraph import Literal, NamedNode, RdfFormat, Store

import github_dataset_manifest as dataset

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests/fixtures/github/dataset"
READERS = {
    "default_branch_ci": {"repo": "demo/repo0", "branch": "main"},
    "open_pr_states": {"repo": "urn:repo:a"},
    "participating_threads": {"login": "reader"},
    "pr_current_state_v2": {"pr": "urn:pr:a"},
}
# Required parameters and types. The PR reader takes only an exact IRI, so the
# legacy repo and number lookup cannot stand in for it.
CONTRACT = {
    "default_branch_ci": {"repo": "text", "branch": "text"},
    "open_pr_states": {"repo": "iri"},
    "participating_threads": {"login": "text"},
    "pr_current_state_v2": {"pr": "iri"},
}


def queries():
    dataset.require(READERS.keys() == CONTRACT.keys(), "unexpected reader set")
    bodies = {}
    namespaces = set()
    defaults = set()
    for reader, params in READERS.items():
        name = "camayoc_github_" + reader
        spec = dataset.load(ROOT / "queries" / (name + ".json"))
        graph, = [p for p in spec["params"] if p["name"] == "githubGraph"]
        dataset.require(spec["name"] == name and graph["type"] == "iri" and
                        not graph["required"] and graph["default"] and
                        {p["name"]: p["type"] for p in spec["params"] if p["required"]}
                        == CONTRACT[reader] and params.keys() == CONTRACT[reader].keys(),
                        "unexpected reader contract")
        dataset.require(all(params.values()), "empty reader parameter")
        defaults.add(graph["default"])
        body = spec["template"]
        dataset.require("GRAPH <{githubGraph}>" in body and
                        not re.search(r"\b(SERVICE|FROM)\b|GRAPH\s+(?!<\{githubGraph\}>)", body, re.I),
                        "expected local dataset selection")
        namespaces.add(re.search(r"PREFIX aegis: <([^>]+)>", body)[1])
        for key, value in params.items():
            dataset.require("{" + key + "}" in body, "unused reader parameter")
            body = body.replace("{" + key + "}", value)
        dataset.require(set(re.findall(r"\{(\w+)\}", body)) == {"githubGraph"},
                        "unbound reader parameter")
        bodies[reader] = body
    dataset.require(len(namespaces) == 1, "inconsistent query namespaces")
    dataset.require(len(defaults) == 1, "inconsistent graph defaults")
    return namespaces.pop(), bodies


def evidence():
    return tuple(dataset.load(FIXTURES / (name + ".json"))
                 for name in ("watch", "catalog", "pins"))


# A comment in the second repository refers to the first repository's PR.
# The third watched repository has an explicitly empty snapshot.
FACTS = {
    "demo/repo0": """
    <urn:repo:a> g:githubPRIndexReady true ; g:githubOpenPRSlot <urn:new> .
    <urn:new> g:githubOpenPR <urn:pr:a> ; g:githubOpenNumber 1 ;
        g:githubOpenKind "pull_request.synchronize" ; g:githubOpenHead "latest" ;
        g:githubOpenAt "2025-01-02T00:00:00Z" .
    <urn:repo:a> g:githubFullName "demo/repo0" .
    <urn:pr:a> a g:GitHubPullRequest ; g:inGitHubRepository <urn:repo:a> ; g:githubNumber 1 .
    <urn:old> g:aboutGitHubEntity <urn:pr:a> ; g:githubEventKind "pull_request.opened" ;
        g:occurredAt "2025-01-01T00:00:00Z" ; g:githubState "open" ; g:githubActorLogin "Reader" .
    <urn:new> g:aboutGitHubEntity <urn:pr:a> ; g:githubEventKind "pull_request.synchronize" ;
        g:occurredAt "2025-01-02T00:00:00Z" ; g:githubState "open" ; g:commitSha "latest" .
    <urn:run> g:githubName "build" .
    <urn:ci1> g:githubEventKind "workflow_run.completed" ; g:inGitHubRepository <urn:repo:a> ;
        g:aboutGitHubEntity <urn:run> ; g:githubBaseRef "main" ; g:githubConclusion "failure" ;
        g:commitSha "old" ; g:occurredAt "2025-01-01T00:00:00Z" .
    <urn:ci2> g:githubEventKind "workflow_run.completed" ; g:inGitHubRepository <urn:repo:a> ;
        g:aboutGitHubEntity <urn:run> ; g:githubBaseRef "main" ; g:githubConclusion "success" ;
        g:commitSha "latest" ; g:occurredAt "2025-01-02T00:00:00Z" .
    """,
    "demo/repo1": "",
    "demo/repo2": """
    <urn:repo:b> g:githubFullName "demo/repo2" .
    <urn:pr:b> a g:GitHubPullRequest ; g:inGitHubRepository <urn:repo:b> ; g:githubNumber 1 .
    <urn:event:b> g:aboutGitHubEntity <urn:pr:b> ; g:githubEventKind "pull_request.opened" ;
        g:githubState "open" ; g:occurredAt "2025-01-03T00:00:00Z" ; g:githubActorLogin "reader" .
    <urn:comment> g:onGitHubThread <urn:pr:a> ; g:inGitHubRepository <urn:repo:b> .
    <urn:mention> g:aboutGitHubEntity <urn:comment> ; g:githubMentions "reader" ;
        g:occurredAt "2025-01-04T00:00:00Z" .
    """,
}
DECOY = """
<urn:decoy> g:aboutGitHubEntity <urn:pr:a> ; g:githubEventKind "pull_request.closed" ;
    g:githubState "closed" ; g:githubActorLogin "reader" ; g:occurredAt "2099-01-01T00:00:00Z" .
"""


def members(manifest):
    return {m["full_name"]: NamedNode(m["graph"])
            for owner in manifest["owners"] for m in owner["members"]}


def fixture(manifest, namespace):
    graphs = members(manifest)
    original = NamedNode(dataset.ingress.graph_iri())
    store = Store()

    def add(graph, facts):
        store.add_graph(graph)
        store.load(input=f"@prefix g: <{namespace}> .\n" + facts,
                   format=RdfFormat.TURTLE, to_graph=graph)

    add(original, "".join(FACTS.values()))
    add(NamedNode(dataset.ROOT), DECOY)
    for name, facts in FACTS.items():
        add(graphs[name], facts)
    return store


def evaluate(store, body, graphs):
    dataset.require(bool(graphs), "empty named dataset")
    if len(graphs) == 1:
        body = body.replace("<{githubGraph}>", str(graphs[0]))
    else:
        # Simulate the proposed split only within the explicit in-memory dataset.
        # Independent blocks may join across owners, never within a single block.
        selectors = count()
        body = re.sub(r"<\{githubGraph\}>", lambda _: f"?member{next(selectors)}", body)
    result = store.query(body, default_graph=[], named_graphs=graphs)
    # Keep order, multiplicity, unbound columns and RDF term types.
    return [dict(zip((v.value for v in result.variables), row)) for row in result]


def compare(store, manifest, watch, catalog, pins):
    expected = dataset.build(watch, catalog, pins)
    dataset.require(dataset.canonical(expected) == dataset.canonical(manifest),
                    "stale or altered manifest")
    graphs = list(members(expected).values())
    original = NamedNode(dataset.ingress.graph_iri())
    dataset.require(all(store.contains_named_graph(g) for g in [original, *graphs]),
                    "missing graph")
    _, bodies = queries()
    return {name: (evaluate(store, body, [original]), evaluate(store, body, graphs))
            for name, body in bodies.items()}


def mismatches(results):
    """Readers without proof of parity.

    An empty baseline proves nothing. Neither does number -1, the open PR
    reader's answer for a graph without a complete index.
    """
    return [name for name, (before, after) in results.items()
            if not before or before != after
            or any(row.get("number") == Literal(-1) for row in before)]


def main():
    inputs = evidence()
    pinned = dataset.build(*inputs)
    store = fixture(pinned, queries()[0])
    results = compare(store, pinned, *inputs)
    failed = mismatches(results)
    for name, (before, after) in results.items():
        print(name, len(before), len(after), "check" if name in failed else "match")
    return int(bool(failed))


if __name__ == "__main__":
    raise SystemExit(main())
