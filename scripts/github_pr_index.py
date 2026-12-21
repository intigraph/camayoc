"""Graph-local open PR projection. Never rewrite the activity or its PR."""
import hashlib
import re
from datetime import datetime
from urllib.parse import urlencode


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
    """Single-event interface for backfill."""
    row = (repo, pr, activity, state)
    return batch_updates(ns, graph, [row], [row])


def batch_updates(ns, graph, winners, members):
    """One replacement per slot. Prove every acknowledgement against stored facts."""
    g = f"GRAPH {iri(graph)}"
    prefix = f"PREFIX g: {iri(ns)} PREFIX xsd: <http://www.w3.org/2001/XMLSchema#>"
    fields = ("PR", "Number", "At", "Kind", "Head", "Draft")
    remove = " ".join(f"?slot g:githubOpen{k} ?prev{k} ." for k in fields)

    def branch(row, ack):
        repo, pr, activity, state = row
        if state not in ("open", "closed"):
            raise ValueError("invalid PR state")
        r, p, a = map(iri, (repo, pr, activity))
        key = hashlib.sha256(f"{repo}\0{pr}".encode()).hexdigest()
        slot = iri(ns + "github.pr-index." + key)
        evidence = (f'{{ {a} g:inGitHubRepository {r} }} {{ {a} g:aboutGitHubEntity {p} }} '
                    f'{{ {a} g:githubState "{state}" }} {{ {a} g:occurredAt ?at }}')
        old = f"{{ {slot} g:githubLatestPRActivity ?old }} {{ ?old g:occurredAt ?then }}"
        newer = ("xsd:dateTime(?at) > xsd:dateTime(?then) || "
                 f"(xsd:dateTime(?at) = xsd:dateTime(?then) && STR({a}) > STR(?old))")
        bindings = f"BIND({r} AS ?repo) BIND({a} AS ?activity)"
        if ack:
            return f"""{{ {r} g:githubPendingPRActivity {a} . {evidence} {old}
                          FILTER (!({newer})) {bindings} }}"""
        previous = " ".join(f"OPTIONAL {{ {slot} g:githubOpen{k} ?prev{k} . }}" for k in fields)
        if state == "open":
            bindings += f" BIND({slot} AS ?open) BIND({p} AS ?pr)"
        return f"""{{ {evidence} {{ {p} g:githubNumber ?number }} {{ {a} g:githubEventKind ?kind }}
            OPTIONAL {{ {a} g:commitSha ?head }} OPTIONAL {{ {a} g:githubDraft ?draft }}
            OPTIONAL {{ {old} {previous} }}
            FILTER (STRSTARTS(?kind, "pull_request.") && (!BOUND(?old) || {newer}))
            {bindings} BIND({slot} AS ?slot) }}"""

    advance = " UNION ".join(branch(row, False) for row in winners)
    acknowledge = " UNION ".join(branch(row, True) for row in members)
    yield f"""{prefix}
        DELETE {{ {g} {{ ?slot g:githubLatestPRActivity ?old . ?repo g:githubOpenPRSlot ?slot . {remove} }} }}
        INSERT {{ {g} {{ ?slot g:githubLatestPRActivity ?activity . ?repo g:githubOpenPRSlot ?open .
            ?open g:githubOpenPR ?pr ; g:githubOpenNumber ?number ;
            g:githubOpenAt ?at ; g:githubOpenKind ?kind ;
            g:githubOpenHead ?head ; g:githubOpenDraft ?draft . }} }}
        WHERE {{ {g} {{ {advance} }} }}"""
    yield f"""{prefix}
        DELETE {{ {g} {{ ?repo g:githubPendingPRActivity ?activity }} }}
        WHERE {{ {g} {{ {acknowledge} }} }}"""


def _instant(stamp):
    # Compare whole seconds across offsets without rounding fractional seconds.
    whole, fraction, zone = re.fullmatch(r"(.{19})(?:\.(\d+))?(Z|[+-]\d\d:\d\d)", stamp).groups()
    return datetime.fromisoformat(whole + zone.replace("Z", "+00:00")), (fraction or "").rstrip("0")


def maintain(post, ns, body):
    """Complete every member of a batch, including after receipt reconciliation."""
    times = {ns + n["name"]: n["properties"]["occurredAt"] for n in body["nodes"]
             if n["type"] == "GitHubActivity"}
    rows = [(ns+r, ns+p, ns+a, state) for r, p, a, state in events(body)]
    graph = body["graph"]

    def finish(members):
        winners = {}
        for row in members:
            activity = row[2]
            rank = (_instant(times[activity]), activity)
            if row[:2] not in winners or rank > winners[row[:2]][0]:
                winners[row[:2]] = rank, row
        advance, acknowledge = batch_updates(ns, graph, [r for _, r in winners.values()], members)
        requests = [dict(actor=body["actor"], source=body["source"], update=u)
                    for u in (advance, acknowledge)]
        if any(len(urlencode(req)) > 256 * 1024 for req in requests):
            if len(members) == 1:
                raise ValueError("oversized PR index update")
            half = len(members) // 2
            finish(members[:half])
            finish(members[half:])
            return
        limit = 8 * len(winners)
        for request, max_add, max_drop in ((requests[0], limit, limit), (requests[1], 0, len(members))):
            result = post("/update", request, form=True)
            if ("error" in result or result.get("truncated") or result.get("conforms") is False or any(
                    type(result.get(k)) is not int or not 0 <= result[k] <= bound
                    for k, bound in (("asserted", max_add), ("retracted", max_drop)))):
                raise RuntimeError("unconfirmed PR index update")
        if result["retracted"] != len(members):
            pending = " UNION ".join(f"{{ {iri(r)} {iri(ns+'githubPendingPRActivity')} {iri(a)} }}"
                                     for r, _, a, _ in members)
            check = post("/query", {"query": f"ASK {{ GRAPH {iri(graph)} {{ {pending} }} }}"})
            if check.get("result") is not False or check.get("truncated") or "error" in check:
                raise RuntimeError("unconfirmed PR index acknowledgement")

    for start in range(0, len(rows), 50):
        finish(rows[start:start+50])
