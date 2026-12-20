"""Offline partition of one full github_ingress.episode_for result, before elision."""

from __future__ import annotations

import base64
from copy import deepcopy
from dataclasses import dataclass
from typing import Collection

import github_ingress as ingress


@dataclass(frozen=True)
class Watch:
    """One authenticated, currently authorized watch binding."""
    node_id: str
    full_name: str


@dataclass(frozen=True)
class ForkReference:
    """Mapper entity names, scoped to this observation. No RDF assertions."""
    activity: str
    pull_request: str
    repository: str
    branch: str


@dataclass(frozen=True)
class Plan:
    watch: Watch
    episode: dict
    fork: ForkReference | None


class Refused(ValueError):
    """There is no complete single-member plan."""


def _identity(repo: dict) -> Watch:
    if not isinstance(repo, dict):
        raise Refused("missing repository")
    node_id, name = repo.get("node_id"), repo.get("full_name")
    if (not isinstance(node_id, str) or not node_id or not node_id.isprintable()
            or any(c.isspace() for c in node_id)
            or not isinstance(name, str) or not ingress._REPO.fullmatch(name)):
        raise Refused("incomplete repository identity")
    return Watch(node_id, name)


def _check_binding(repo: Watch, watches: Collection[Watch], *, required: bool) -> None:
    matches = [w for w in watches if w.node_id == repo.node_id
               or w.full_name.casefold() == repo.full_name.casefold()]
    if (required or matches) and matches != [repo]:
        raise Refused("missing, stale or ambiguous watch binding")


def _branch_name(node_id: str, ref: str) -> str:
    return "github.branch." + ingress._digest(node_id, ref)[:32]


def _fork(payload: dict, base: Watch, watches: Collection[Watch],
          activity: dict, subject: dict) -> ForkReference | None:
    pr = payload["pull_request"]
    if subject["type"] != "GitHubPullRequest" or subject["name"] != ingress.node_name(pr["node_id"]):
        raise Refused("wrong pull request")
    explicit = pr["base"].get("repo")
    if "repo" in pr["base"] and (not isinstance(explicit, dict) or _identity(explicit) != base):
        raise Refused("conflicting pull request base")
    head = pr["head"]
    repo = head.get("repo")
    if repo is None:  # Deleted fork. The mapper has no branch to reference.
        return None
    if not isinstance(repo, dict) or not isinstance(head.get("ref"), str) or not head["ref"].strip():
        raise Refused("incomplete head")
    owner = _identity(repo)
    _check_binding(owner, watches, required=False)
    base_id = payload["repository"].get("id")
    if base_id is not None and repo.get("id") is not None:
        if (base_id == repo["id"]) != (owner == base):
            raise Refused("conflicting database identity")
    if owner == base:
        return None
    branch = _branch_name(owner.node_id, "refs/heads/" + head["ref"])
    return ForkReference(activity["name"], subject["name"], ingress.node_name(owner.node_id),
                         branch)


def plan_delivery(body: dict, payload: dict, *, authenticated_id: str,
                  watches: Collection[Watch],
                  admitted_types: Collection[tuple[str, str]] = ()) -> Plan:
    """Use the original synthetic payload to check identities omitted by the mapper.

    admitted_types contains independent (entity name, class) evidence from the
    target post-state or explicitly admitted references. Never infer it from
    the foreign descriptions about to be removed.
    """
    base = _identity(payload.get("repository"))
    if authenticated_id != base.node_id:
        raise Refused("delivery identity differs from authenticated repository")
    _check_binding(base, watches, required=True)
    if body["graph"] != ingress.graph_iri() or set(body) != {
        "name", "graph", "group_id", "episode_body", "source", "actor", "nodes", "edges"
    }:
        raise Refused("expected one unmodified mapper envelope")
    if len(body["nodes"]) < 3:
        raise Refused("incomplete mapper delivery")
    nodes = {n["name"]: n for n in body["nodes"]}
    activity, subject, repository = body["nodes"][:3]
    if (len(nodes) != len(body["nodes"]) or activity["type"] != "GitHubActivity"
            or sum(n["type"] == "GitHubActivity" for n in nodes.values()) != 1
            or repository != ingress._repository(payload)):
        raise Refused("ambiguous or elided delivery")
    kind = activity["properties"]["githubEventKind"]
    fork = None
    foreign = {}
    if kind.startswith("pull_request."):
        fork = _fork(payload, base, watches, activity, subject)
        if fork:
            foreign = {fork.repository: "GitHubRepository", fork.branch: "GitHubBranch"}
            if len(foreign) != 2 or repository["name"] in foreign:
                raise Refused("colliding fork identity")
            for name, cls in foreign.items():
                if nodes.get(name, {}).get("type") != cls or (name, cls) not in admitted_types:
                    raise Refused("unproven foreign reference type")
            head = payload["pull_request"]["head"]
            if (nodes[fork.repository] != ingress._repository({"repository": head["repo"]})
                    or nodes[fork.branch]["properties"]["githubRef"] != "refs/heads/" + head["ref"]):
                raise Refused("conflicting fork descriptions")

    local = repository["name"]
    for name, node in nodes.items():
        if name in foreign or name == local:
            continue
        cls = node["type"]
        if cls == "GitHubRepository":
            raise Refused("unexpected repository")
        if cls == "GitHubBranch":
            ref = node["properties"]["githubRef"]
            if name != _branch_name(base.node_id, ref):
                raise Refused("branch does not belong to delivery repository")
    owners = {}
    edges = []
    about = []
    threads = {}
    thread_types = {"GitHubIssue", "GitHubPullRequest", "GitHubDiscussion"}
    for edge in body["edges"]:
        source, target = edge["source"], edge["target"]
        if source not in nodes or target not in nodes:
            raise Refused("unresolved endpoint")
        if edge["relation"] == "inGitHubRepository":
            if source in owners:
                raise Refused("ambiguous ownership")
            owners[source] = target
        elif edge["relation"] == "aboutGitHubEntity":
            about.append((source, target))
        elif edge["relation"] == "onGitHubThread":
            cls = nodes[source]["type"]
            allowed = {"GitHubPullRequest"} if cls == "GitHubReview" else thread_types
            if source in threads or nodes[target]["type"] not in allowed:
                raise Refused("unresolved thread class or ambiguous thread")
            threads[source] = target
        if source in foreign:
            if not (source == fork.branch and target == fork.repository
                    and edge["relation"] == "inGitHubRepository"):
                raise Refused("foreign mutation")
        else:
            edges.append(edge)
    expected = {name: local for name in nodes if name != local and name not in foreign}
    if fork:
        expected[fork.branch] = fork.repository
    if about != [(activity["name"], subject["name"])]:
        raise Refused("missing or ambiguous activity subject")
    if set(threads) != {name for name, n in nodes.items()
                        if n["type"] in {"GitHubComment", "GitHubReview"}}:
        raise Refused("missing or unexpected thread")
    if owners != expected:
        raise Refused("delivery spans repository owners")

    suffix = base64.urlsafe_b64encode(base.node_id.encode()).decode().rstrip("=")
    episode = dict(body, graph=ingress.graph_iri() + "/repo/" + suffix,
                   nodes=[n for name, n in nodes.items() if name not in foreign], edges=edges)
    return Plan(base, deepcopy(episode), fork)
