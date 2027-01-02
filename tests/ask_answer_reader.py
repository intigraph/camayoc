"""Reference reader for ask_signed_answers_v1. Consumers port these checks; none is optional."""
import json
import re

R = "https://intigraph.github.io/rikuy/ns#"
A = "http://aegis.gastown.local/ontology/"
S = "https://schema.org/"
TYPE = "http://www.w3.org/1999/02/22-rdf-syntax-ns#type"
CAP = 501
HEX = "[0-9a-f]{64}"
INTS = {"ask_revision", "request_revision", "recorded_at"}
DETAILS = {"decision_type", "seed", "request", "request_revision", "action", "attestation_type", "signer", "actor",
           "attest_graph", "recorded_at", "expect", "manifest"}


class Unknown(Exception):
    pass


def need(ok, reason):
    if not ok:
        raise Unknown(reason)


def is_int(value):
    return type(value) is int  # bool and float compare equal to an int and are not one


def refuse(value):
    raise ValueError(value)


def members(pairs):
    found = dict(pairs)
    return found if len(found) == len(pairs) else refuse("the same key twice")


def parse(text):
    """Strict JSON. A parser that keeps one of two equal keys would hide evidence that contradicts itself."""
    return json.loads(text, object_pairs_hook=members, parse_constant=refuse, parse_float=refuse)


def strings(value):
    need(isinstance(value, list) and value and all(isinstance(v, str) for v in value), "malformed")
    return value


def checked(row):
    """`row` with every column of the right type. A row holds a whole decision or no part of one."""
    need(all(is_int(v) if k in INTS else isinstance(v, str) for k, v in row.items()), "malformed")
    need("ask_revision" in row and ("decision" in row or set(row) == {"ask", "ask_revision"}), "malformed")
    return row


def condition(expect, reason, graph, subject, predicate):
    """The value the signature expected there; None when it expected nothing there."""
    found = [e["o"] for e in expect if (e["graph"], e["s"], e["p"]) == (graph, subject, predicate)]
    need(len(found) == 1, reason)
    return found[0]


def signed_revision(ask, row, trust):
    """The Ask revision this decision was signed at, or Unknown."""
    need(row.get("attestation"), "not_attested")
    need(re.fullmatch("urn:quipu:attest:" + HEX, row["attestation"])
         and re.fullmatch("urn:rikuy:operation:" + HEX, row["decision"]), "malformed")
    need(DETAILS <= set(row) and (row["decision_type"], row["attestation_type"], row["seed"])
         == (R + "Decision", A + "AttestedWrite", ask), "malformed")
    need((row["signer"], row["actor"]) in trust["signers"]
         and row["attest_graph"] == trust["answers"], "not_authorized")
    try:
        expect, manifest = parse(row["expect"]), parse(row["manifest"])
        version = condition(expect, "wrong_ask", trust["project"], ask, S + "version")
        status = condition(expect, "wrong_ask", trust["project"], ask, S + "actionStatus")
        request = condition(expect, "wrong_request", trust["requests"], row["request"], R + "currentRevision")
        revision_node = f"{row['request']}#revision-{row['request_revision']}"
        need(condition(expect, "wrong_decision", trust["answers"], row["decision"], TYPE) is None
             and condition(expect, "wrong_decision", trust["answers"], revision_node, R + "decided") is None, "wrong_decision")
        need(all(is_int(v) for v in (manifest["revision"], manifest["itemRevision"])), "malformed")
        need(version["kind"] == "int" and is_int(version["value"])
             and status == {"kind": "iri", "value": trust["open_status"]}, "wrong_ask")
        need(request == {"kind": "int", "value": row["request_revision"]} and is_int(request["value"])
             and (manifest["id"], manifest["revision"]) == (row["request"], row["request_revision"]), "wrong_request")
        need(manifest["seed"] == ask and manifest["itemRevision"] == version["value"], "wrong_ask")
        actions, options = strings(manifest["actions"]), strings(manifest["options"])
    except (KeyError, TypeError, ValueError, RecursionError):
        raise Unknown("malformed") from None
    need(row["action"] in actions, "undeclared_action")
    if row["action"] == "choose":
        need(row.get("option") in options, "undeclared_option")
    else:
        need(row["action"] == "later" and "option" not in row, "undeclared_action")
    return version["value"]


def one(ask, rows, trust, seen):
    need(rows, "not_covered")
    rows = [checked(r) for r in rows]
    need(len({r["ask_revision"] for r in rows}) == 1, "revision_ambiguous")
    current = rows[0]["ask_revision"]
    need(seen == current, "revision_moved")
    decided = [r for r in rows if "decision" in r]
    need(len({r["decision"] for r in decided}) == len(decided), "conflicting")
    signed = [signed_revision(ask, r, trust) for r in decided]  # first: it proves that the columns below exist
    found = [dict(action=r["action"], option=r.get("option"), signed_revision=revision, recorded_at=r["recorded_at"],
                  attestation=r["attestation"]) for r, revision in zip(decided, signed)]
    need(all(f["signed_revision"] <= current for f in found), "revision_moved")
    now = [f for f in found if f["signed_revision"] == current]
    chosen = [f for f in now if f["action"] == "choose"]
    need(len(chosen) < 2, "conflicting")
    if chosen:
        need(all(f["recorded_at"] < chosen[0]["recorded_at"] for f in now if f is not chosen[0]), "conflicting")
        return dict(state="answered", reason=None, answer=chosen[0], history=[f for f in found if f is not chosen[0]])
    return dict(state="unanswered", reason="later" if now else None, answer=None, history=found)


def graph_pinned(listing, trust):
    """GET /graphs?graph=<answers> names exactly the configured graph, as it was created."""
    graphs = listing.get("graphs") if isinstance(listing, dict) else None
    if not isinstance(graphs, list) or len(graphs) != 1 or not isinstance(graphs[0], dict):
        return False
    graph = graphs[0]
    if not (is_int(listing.get("count")) and listing["count"] == 1 and is_int(graph.get("g"))):
        return False
    return (graph.get("iri"), graph.get("class"), graph.get("g"), graph.get("creation")) == (
        trust["answers"], "committed", trust["graph"]["g"], trust["graph"]["creation"])


def control_present(rows, trust):
    """The configured, already signed decision is in this response and passes every check."""
    control = trust["control"]
    rows = [r for r in rows if r["ask"] == control["ask"]]
    try:
        got = one(control["ask"], rows, trust, rows[0].get("ask_revision") if rows else None)
    except Unknown:
        return False
    return any(all(d[k] == control[k] for k in ("attestation", "option", "signed_revision"))
               for d in got["history"] + [got["answer"] or {}] if d)


def read(response, sent_sparql, asks, trust, seen, listing):
    """One result per Ask. `trust` and `sent_sparql` come from the consumer, never from the response.

    `response` is None after a timeout or any status other than 200. The call must include the control Ask.
    """
    whole, rows = None, response.get("rows") if isinstance(response, dict) else None
    if not all(trust["evidence"].get(k) for k in ("attested_only", "reader_scope")):
        whole = "not_admitted"
    elif not graph_pinned(listing, trust):
        whole = "graph_not_verified"
    elif not isinstance(response, dict) or response.get("error") or response.get("query") != "ask_signed_answers_v1" \
            or response.get("sparql") != sent_sparql:
        whole = "query_not_admitted"
    elif not isinstance(rows, list) or not all(isinstance(r, dict) and isinstance(r.get("ask"), str) for r in rows):
        whole = "malformed"
    elif response.get("truncated") is not False or not is_int(response.get("count")) \
            or response["count"] != len(rows) or len(rows) >= CAP:
        whole = "incomplete"
    elif not control_present(rows, trust):
        whole = "control_missing"
    out = {}
    for ask in asks:
        try:
            need(whole is None, whole)
            out[ask] = one(ask, [r for r in rows if r["ask"] == ask], trust, seen.get(ask))
        except Unknown as why:
            out[ask] = dict(state="unknown", reason=str(why), answer=None, history=[])
    return out
