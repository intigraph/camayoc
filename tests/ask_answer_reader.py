"""Reference reader for ask_signed_answers_v1. Consumers port these checks; none is optional."""
import json
import re

R = "https://intigraph.github.io/rikuy/ns#"
S = "https://schema.org/"
CAP = 501
HEX = "[0-9a-f]{64}"


class Unknown(Exception):
    pass


def need(ok, reason):
    if not ok:
        raise Unknown(reason)


def condition(expect, graph, subject, predicate):
    found = [e for e in expect if (e["graph"], e["s"], e["p"]) == (graph, subject, predicate)]
    need(len(found) == 1 and found[0]["o"], "wrong_ask")
    return found[0]["o"]


def signed_revision(ask, row, trust):
    """The Ask revision this decision was signed at, or Unknown."""
    need(row.get("attestation"), "not_attested")
    need(re.fullmatch("urn:quipu:attest:" + HEX, row["attestation"])
         and re.fullmatch("urn:rikuy:operation:" + HEX, row["decision"]), "malformed")
    need((row["signer"], row["actor"]) in trust["signers"]
         and row["attest_graph"] == trust["answers"], "not_authorized")
    try:
        expect, manifest = json.loads(row["expect"]), json.loads(row["manifest"])
        version = condition(expect, trust["project"], ask, S + "version")
        status = condition(expect, trust["project"], ask, S + "actionStatus")
        request = condition(expect, trust["requests"], row["request"], R + "currentRevision")
        need(version["kind"] == "int" and status == {"kind": "iri", "value": trust["open_status"]}, "wrong_ask")
        need(request == {"kind": "int", "value": row["request_revision"]}
             and (manifest["id"], manifest["revision"]) == (row["request"], row["request_revision"]), "wrong_request")
        need(manifest["seed"] == ask and manifest["itemRevision"] == version["value"], "wrong_ask")
        need(row["action"] in manifest["actions"], "undeclared_action")
        if row["action"] == "choose":
            need(row.get("option") in manifest["options"], "undeclared_option")
        else:
            need(row["action"] == "later" and row.get("option") is None, "undeclared_action")
    except (KeyError, TypeError, ValueError):
        raise Unknown("malformed") from None
    return version["value"]


def one(ask, rows, trust, seen):
    need(rows, "not_covered")
    need(len({r["ask_revision"] for r in rows}) == 1, "revision_ambiguous")
    current = rows[0]["ask_revision"]
    need(seen == current, "revision_moved")
    decided = [r for r in rows if r.get("decision")]
    need(len({r["decision"] for r in decided}) == len(decided), "conflicting")
    found = [dict(action=r["action"], option=r.get("option"), signed_revision=signed_revision(ask, r, trust),
                  recorded_at=r["recorded_at"], attestation=r["attestation"]) for r in decided]
    need(all(f["signed_revision"] <= current for f in found), "revision_moved")
    now = [f for f in found if f["signed_revision"] == current]
    chosen = [f for f in now if f["action"] == "choose"]
    need(len(chosen) < 2, "conflicting")
    if chosen:
        need(all(f["recorded_at"] < chosen[0]["recorded_at"] for f in now if f is not chosen[0]), "conflicting")
        return dict(state="answered", reason=None, answer=chosen[0], history=[f for f in found if f is not chosen[0]])
    return dict(state="unanswered", reason="later" if now else None, answer=None, history=found)


def read(response, sent_sparql, asks, trust, seen, answers_graph_verified):
    """One result per Ask. `trust` and `sent_sparql` come from the consumer, never from the response."""
    whole = None
    if not answers_graph_verified:
        whole = "graph_not_verified"
    elif not response or response.get("error") or response.get("query") != "ask_signed_answers_v1" \
            or response.get("sparql") != sent_sparql:
        whole = "query_not_admitted"
    elif response.get("truncated") is not False or response.get("count") != len(response["rows"]) \
            or len(response["rows"]) >= CAP:
        whole = "incomplete"
    out = {}
    for ask in asks:
        try:
            need(whole is None, whole)
            out[ask] = one(ask, [r for r in response["rows"] if r["ask"] == ask], trust, seen.get(ask))
        except Unknown as why:
            out[ask] = dict(state="unknown", reason=str(why), answer=None, history=[])
    return out
