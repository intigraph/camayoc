"""Graph-local open PR projection. Never rewrite the activity or its PR."""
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
    return dict(body, edges=body["edges"] + pending) if pending else body


def iri(value):
    if not re.fullmatch(r'[a-zA-Z][a-zA-Z0-9+.-]*:[^\s<>"{}|^`\\]+', value):
        raise ValueError("invalid index IRI")
    return f"<{value}>"


def updates(ns, graph, repo, pr, activity, state):
    """Advance only on a strict win. Acknowledge only behind a proven fence."""
    if state not in ("open", "closed"):
        raise ValueError("invalid PR state")
    r, p, a = map(iri, (repo, pr, activity))
    g = f"GRAPH {iri(graph)}"
    prefix = f"PREFIX g: {iri(ns)} PREFIX xsd: <http://www.w3.org/2001/XMLSchema#>"
    candidate = (f'{a} g:inGitHubRepository {r} ; g:aboutGitHubEntity {p} ; '
                 f'g:githubState "{state}" ; g:occurredAt ?at .')
    old = (f"{p} g:githubLatestPRActivity ?old . "
           f"?old g:inGitHubRepository {r} ; g:occurredAt ?then .")
    newer = ("xsd:dateTime(?at) > xsd:dateTime(?then) || "
             f"(xsd:dateTime(?at) = xsd:dateTime(?then) && STR({a}) > STR(?old))")
    fields = ("PR", "Number", "At", "Kind", "Head", "Draft")
    remove = " ".join(f"?old g:githubOpen{k} ?prev{k} ." for k in fields)
    previous = " ".join(f"OPTIONAL {{ ?old g:githubOpen{k} ?prev{k} . }}" for k in fields)
    candidate += (f" {p} g:githubNumber ?number . {a} g:githubEventKind ?kind . "
                  f"OPTIONAL {{ {a} g:commitSha ?head }} OPTIONAL {{ {a} g:githubDraft ?draft }}")
    link = f"{r} g:githubOpenPRActivity {a} ." if state == "open" else ""
    if link:
        link += f""" {a} g:githubOpenPR {p} ; g:githubOpenNumber ?number ;
            g:githubOpenAt ?at ; g:githubOpenKind ?kind ;
            g:githubOpenHead ?head ; g:githubOpenDraft ?draft ."""
    yield f"""{prefix}
        DELETE {{ {g} {{ {p} g:githubLatestPRActivity ?old . {r} g:githubOpenPRActivity ?old . {remove} }} }}
        INSERT {{ {g} {{ {p} g:githubLatestPRActivity {a} . {link} }} }}
        WHERE {{ {g} {{ {candidate} OPTIONAL {{ {old} {previous} }} }}
                 FILTER (!BOUND(?old) || {newer}) }}"""
    pending = f"{r} g:githubPendingPRActivity {a} ."
    yield f"""{prefix}
        DELETE {{ {g} {{ {pending} }} }}
        WHERE {{ {g} {{ {pending} {candidate} {old} }} FILTER (!({newer})) }}"""
