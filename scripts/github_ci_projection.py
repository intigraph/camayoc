"""Offline CI projection over admitted GitHub deliveries. No drain registration."""

import json
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from itertools import groupby

import github_ingress


def instant(value):
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        raise ValueError("CI time needs an offset")
    return dt


def delivery(graph, namespace, event, payload, *, occurred_at=None, mapping=None, mapping_sha=None):
    """Map one redacted delivery using the existing admission and identity rules."""
    if not graph or not namespace or event not in ("workflow_run", "check_run"):
        raise ValueError("expected scoped CI delivery")
    body, _ = github_ingress.episode_for(event, payload, actor="projection",
                                         occurred_at=occurred_at, mapping=mapping, mapping_sha=mapping_sha)
    activity, entity, repo = body["nodes"][:3]
    p = activity["properties"]
    e = entity["properties"]
    obj = payload[event]
    attempt = p.get("githubRunAttempt")
    if event == "workflow_run" and (type(attempt) is not int or attempt < 1):
        raise ValueError("invalid attempt")
    updated = obj.get("updated_at")
    completed = obj.get("completed_at")
    if event == "workflow_run" and p["githubStatus"] == "completed":
        completed = completed or updated
    for stamp in (updated, completed):
        if stamp is not None:
            instant(stamp)
    return dict(graph=graph, repo=repo["properties"]["githubFullName"].lower(),
                repository=namespace + repo["name"], sha=p["commitSha"].lower(),
                a=namespace + activity["name"], e=namespace + entity["name"],
                etype=entity["type"], kind=p["githubEventKind"], name=e["githubName"],
                workflow_id=obj.get("workflow_id"), app_id=(obj.get("app") or {}).get("id"),
                attempt=attempt, base=p.get("githubBaseRef"), status=p["githubStatus"],
                conclusion=p.get("githubConclusion"), at=p["occurredAt"],
                ts=instant(p["occurredAt"]).timestamp(), updated=updated, completed=completed,
                url=e.get("githubUrl"), api_url=obj.get("url"), details_url=obj.get("details_url"))


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def compact(rows):
    """Union of sufficient witnesses for three independent reader orderings."""
    entities, triggers, workflows = {}, {}, {}
    keep = []
    # The consumer applies STR(?at) >= since before ranking. Scanning
    # backwards, save each change of winner for any possible cutoff.
    unique = {encode(r): r for r in rows}
    for raw in sorted(unique, key=lambda b: (unique[b]["at"], b), reverse=True):
        row = unique[raw]
        # Branch filtering precedes entity selection. Keep enough for both
        # filtered and unfiltered reads, even across changes of branch.
        key = row["etype"], row["e"], row["base"]
        order = row["ts"], row["a"], raw
        candidate = row["attempt"] or 0, order
        if key not in entities or candidate > entities[key]:
            entities[key] = candidate
            keep.append(raw)
        if row["etype"] == "GitHubCheckRun" and row["status"] == "completed" and row["conclusion"]:
            name = row["name"]
            if name not in triggers or order < triggers[name]:
                triggers[name] = order
                keep.append(raw)
        if row["kind"] == "workflow_run.completed":
            key = row["base"], row["name"]
            when = instant(row["at"])
            if key not in workflows or when > workflows[key][0]:
                workflows[key] = when, []
            if when == workflows[key][0]:
                workflows[key][1].append(raw)

    for _, tied in workflows.values():
        keep.extend(tied)
    return [unique[raw] for raw in sorted(set(keep))]


@dataclass
class Cost:
    events: int = 0
    input_bytes: int = 0
    writes: int = 0
    output_bytes: int = 0


def initialize(db):
    db.execute("""CREATE TABLE IF NOT EXISTS ci_checks_v2 (
        graph TEXT, repo TEXT, sha TEXT, etype TEXT, name TEXT,
        repository TEXT NOT NULL, payload BLOB NOT NULL,
        PRIMARY KEY(graph,repo,sha,etype,name)) WITHOUT ROWID""")


def apply_batch(db, rows):
    """Use a dedicated SQLite connection. Acknowledge only after return."""
    groups = defaultdict(list)
    cost = Cost()
    for row in rows:
        head = row["graph"], row["repo"], row["sha"]
        groups[head, row["etype"], row["name"]].append(row)
        cost.events += 1
        cost.input_bytes += len(encode(row))

    db.execute("BEGIN IMMEDIATE")
    try:
        identities = {}
        for (head, etype, name), incoming in groups.items():
            if head not in identities:
                existing = db.execute(
                    "SELECT repository FROM ci_checks_v2 WHERE graph=? AND repo=? AND sha=? LIMIT 1",
                    head).fetchone()
                identities[head] = existing[0] if existing else incoming[0]["repository"]
            if any(r["repository"] != identities[head] for r in incoming):
                raise ValueError("repository identity changed")
            key = (*head, etype, name)
            old = db.execute("""SELECT payload FROM ci_checks_v2
                                WHERE graph=? AND repo=? AND sha=? AND etype=? AND name=?""",
                             key).fetchone()
            prior = json.loads(old[0]) if old else []
            payload = encode(compact(prior + incoming))
            if not old or old[0] != payload:
                db.execute("""INSERT INTO ci_checks_v2 VALUES (?,?,?,?,?,?,?)
                              ON CONFLICT(graph,repo,sha,etype,name)
                              DO UPDATE SET payload=excluded.payload""",
                           (*key, identities[head], payload))
                cost.writes += 1
                cost.output_bytes += len(payload)
        db.commit()
    except BaseException:
        db.rollback()
        raise
    return cost


def read(db, graph, repo, sha=None, *, since=None):
    """Return CI rows for one head or a consistent repository snapshot."""
    sql = "SELECT sha, payload FROM ci_checks_v2 WHERE graph=? AND repo=?"
    args = (graph, repo.lower())
    if sha is not None:
        sql += " AND sha=?"
        args += (sha.lower(),)
    # An entity can change names. Resolve cross-name winners and restore
    # canonical head order before applying the reader's lexical window.
    cursor = db.execute(sql + " ORDER BY sha", args)
    result = []
    for _, group in groupby(cursor, key=lambda pair: pair[0]):
        rows = compact(row for _, blob in group for row in json.loads(blob))
        result.extend(row for row in rows if since is None or row["at"] >= since)
    return result


def default_branch_ci(rows, branch):
    """Mirror the stored query's strict later-than exclusion and DISTINCT."""
    completed = [r for r in rows if r["base"] == branch and r["kind"] == "workflow_run.completed"]
    latest = {}
    for r in completed:
        when = instant(r["at"])
        latest[r["name"]] = max(latest.get(r["name"], when), when)
    matches = {(r["name"], r["conclusion"], r["sha"], r["at"]) for r in completed
               if r["conclusion"] and instant(r["at"]) == latest[r["name"]]}
    return [dict(workflow=name, conclusion=result, head=head, at=at)
            for name, result, head, at in sorted(matches)]
