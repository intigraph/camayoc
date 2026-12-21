"""Graph-local open PR projection. Never rewrite the activity or its PR."""
import hashlib
import re


def events(body):
    edges = {(e["source"], e["relation"]): e["target"] for e in body["edges"]}
    for node in body["nodes"]:
        if node["type"] != "GitHubActivity":
            continue
        props = node["properties"]
        if props["githubEventKind"].startswith("pull_request."):
            name = node["name"]
            yield (edges[name, "inGitHubRepository"], edges[name, "aboutGitHubEntity"],
                   name, props["githubState"])


def marked(body):
    pending = [dict(source=repo, relation="githubPendingPRActivity", target=activity)
               for repo, _, activity, _ in events(body)]
    if not pending:
        return body
    # Keep the pre-index episode identity available for exact historical replay.
    name = "github:batch:" + hashlib.sha256(("pr-index-v1:" + body["name"]).encode()).hexdigest()
    return dict(body, name=name, edges=body["edges"] + pending)


def iri(value):
    if not re.fullmatch(r'[a-zA-Z][a-zA-Z0-9+.-]*:[^\s<>"{}|^`\\]+', value):
        raise ValueError("invalid index IRI")
    return f"<{value}>"


def updates(ns, graph, repo, pr, activity, state):
    """Advance only on a strict win. Acknowledge only behind a proven fence."""
    if state not in ("open", "closed"):
        raise ValueError("invalid PR state")
    r, p, a = map(iri, (repo, pr, activity))
    key = hashlib.sha256(f"{repo}\0{pr}".encode()).hexdigest()
    slot = iri(ns + "github.pr-index." + key)
    g = f"GRAPH {iri(graph)}"
    prefix = f"PREFIX g: {iri(ns)} PREFIX xsd: <http://www.w3.org/2001/XMLSchema#>"
    evidence = (f'{{ {a} g:inGitHubRepository {r} }} {{ {a} g:aboutGitHubEntity {p} }} '
                f'{{ {a} g:githubState "{state}" }} {{ {a} g:occurredAt ?at }}')
    old = (f"{{ {slot} g:githubLatestPRActivity ?old }} "
           f"{{ ?old g:occurredAt ?then }}")
    newer = ("xsd:dateTime(?at) > xsd:dateTime(?then) || "
             f"(xsd:dateTime(?at) = xsd:dateTime(?then) && STR({a}) > STR(?old))")
    fields = ("PR", "Number", "At", "Kind", "Head", "Draft")
    remove = " ".join(f"{slot} g:githubOpen{k} ?prev{k} ." for k in fields)
    previous = " ".join(f"OPTIONAL {{ {slot} g:githubOpen{k} ?prev{k} . }}" for k in fields)
    candidate = (f"{evidence} {{ {p} g:githubNumber ?number }} {{ {a} g:githubEventKind ?kind }} "
                  f"OPTIONAL {{ {a} g:commitSha ?head }} OPTIONAL {{ {a} g:githubDraft ?draft }}")
    link = f"{r} g:githubOpenPRSlot {slot} ." if state == "open" else ""
    if link:
        link += f""" {slot} g:githubOpenPR {p} ; g:githubOpenNumber ?number ;
            g:githubOpenAt ?at ; g:githubOpenKind ?kind ;
            g:githubOpenHead ?head ; g:githubOpenDraft ?draft ."""
    yield f"""{prefix}
        DELETE {{ {g} {{ {slot} g:githubLatestPRActivity ?old . {r} g:githubOpenPRSlot {slot} . {remove} }} }}
        INSERT {{ {g} {{ {slot} g:githubLatestPRActivity {a} . {link} }} }}
        WHERE {{ {g} {{ {candidate} OPTIONAL {{ {old} {previous} }} }}
                 FILTER (STRSTARTS(?kind, "pull_request.") && (!BOUND(?old) || {newer})) }}"""
    pending = f"{r} g:githubPendingPRActivity {a} ."
    yield f"""{prefix}
        DELETE {{ {g} {{ {pending} }} }}
        WHERE {{ {g} {{ {pending} {evidence} {old} }} FILTER (!({newer})) }}"""


def maintain(post, ns, body):
    """Complete every member of a batch, including after receipt reconciliation."""
    for repo, pr, activity, state in events(body):
        graph = body["graph"]
        advance, acknowledge = updates(ns, graph, ns + repo, ns + pr, ns + activity, state)
        for update, max_add, max_drop in ((advance, 8, 8), (acknowledge, 0, 1)):
            result = post("/update", dict(actor=body["actor"], source=body["source"],
                                          update=update), form=True)
            if ("error" in result or result.get("conforms") is False or any(
                    type(result.get(k)) is not int or not 0 <= result[k] <= limit
                    for k, limit in (("asserted", max_add), ("retracted", max_drop)))):
                raise RuntimeError("unconfirmed PR index update")
        if not result["retracted"]:
            # A replay can already be clean. A failed comparison must stay retryable.
            query = (f"ASK {{ GRAPH {iri(graph)} {{ {iri(ns+repo)} "
                     f"{iri(ns+'githubPendingPRActivity')} {iri(ns+activity)} }} }}")
            check = post("/query", {"query": query})
            if check.get("result") is not False or check.get("truncated") or "error" in check:
                raise RuntimeError("unconfirmed PR index acknowledgement")
