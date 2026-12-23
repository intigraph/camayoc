"""Decision cards: how a proposed decision gets the operator's signature.

The connector never signs. It publishes a proposed decision as a standard Rikuy
request (https://github.com/intigraph/rikuy, docs/deck/contract.md), which the
operator's Brief shows as a card. The operator's passkey tap goes from the card
to Quipu's ``/attest/challenge`` and ``/attest/commit``. This module calls
neither route. It only reads ``/attest/receipt`` to tell whether a decision is
signed, and never stores "signed" as a flag that a writer could set.

What ties a signature to a decision: the request ID is a hash of the decision's
IRI and every stored field. The signed proposal names that request ID, so a
decision edited after the tap hashes to another ID and reads as unsigned.

Configuration is one JSON file (``CONNECTOR_CARD_FILE``)::

  {"boundary": {"requestGraph", "answerGraph", "itemGraph", "itemPrefix",
                "revisionPredicate", "statusPredicate", "openStatus"},
   "operators": {"<operator identity>": {"signer", "audience", "origin", "rpId", "actor"}},
   "lifetimeSeconds": 604800}

``boundary`` and each operator have the exact fields of the Rikuy deployment that
serves the cards.
"""
from __future__ import annotations

import hashlib
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from camayoc_cli import definitions, memory, quipu

NS = "https://intigraph.github.io/rikuy/ns#"
RDF_TYPE = "http://www.w3.org/1999/02/22-rdf-syntax-ns#type"
XSD_INTEGER = "http://www.w3.org/2001/XMLSchema#integer"
APPROVE, REJECT = "Approve", "Reject"
OPTIONS = [APPROVE, REJECT]
ACTIONS = ["choose", "later", "comment"]
MAX_TITLE = 4096
MAX_MANIFEST = 16384
MAX_INT = 2 ** 53 - 1
MAX_ANSWERS = 20
#: Republish a card this long before its deadline: Quipu's signing challenge
#: lives up to five minutes and must end before the card does.
MARGIN_SECONDS = 900
LIFETIME_SECONDS = 7 * 86400
BOUNDARY = ("requestGraph", "answerGraph", "itemGraph", "itemPrefix",
            "revisionPredicate", "statusPredicate", "openStatus")
OPERATOR = ("signer", "audience", "origin", "rpId", "actor")
_IRI = re.compile(r'^(?:https?://|urn:)[^\s<>"{}|\\^`\x00-\x20\x7f]+$')
_HEX = re.compile(r"^[0-9a-f]{64}$")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_ITEM = re.compile(r"^[A-Za-z0-9_.-]{1,256}$")


class CardError(Exception):
    """The card can't be published or read. The message is for the operator."""


class Unknown(CardError):
    """The evidence is missing, partial or contradictory. Never read as unsigned or signed."""


def _dumps(value) -> str:
    """The bytes JavaScript's JSON.stringify and Quipu's canonical JSON produce."""
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= MAX_INT


# ---- configuration ------------------------------------------------------------------

@dataclass(frozen=True)
class CardConfig:
    boundary: dict
    operators: dict
    lifetime: int = LIFETIME_SECONDS

    def __post_init__(self):
        b = self.boundary
        if not isinstance(b, dict) or set(b) != set(BOUNDARY):
            raise ValueError(f"card boundary needs exactly: {', '.join(BOUNDARY)}")
        if any(not isinstance(v, str) or not _IRI.match(v) for v in b.values()):
            raise ValueError("every card boundary value must be an IRI")
        if len({b["requestGraph"], b["answerGraph"], b["itemGraph"]}) != 3 or not b["itemPrefix"].endswith("/"):
            raise ValueError("the request, answer and item graphs must differ and itemPrefix must end in /")
        if not isinstance(self.operators, dict) or not self.operators:
            raise ValueError("the card configuration names no operator")
        for who in self.operators.values():
            if not isinstance(who, dict) or set(who) != set(OPERATOR) or \
                    any(not isinstance(v, str) or not v for v in who.values()):
                raise ValueError(f"each card operator needs exactly: {', '.join(OPERATOR)}")
        if not _int(self.lifetime) or self.lifetime <= MARGIN_SECONDS:
            raise ValueError(f"lifetimeSeconds must be over {MARGIN_SECONDS}")

    @classmethod
    def load(cls, path) -> "CardConfig":
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise ValueError("the card configuration file is missing or not JSON") from None
        if not isinstance(data, dict) or not {"boundary", "operators"} <= set(data) <= \
                {"boundary", "operators", "lifetimeSeconds"}:
            raise ValueError("the card configuration needs boundary and operators, and may set lifetimeSeconds")
        return cls(data["boundary"], data["operators"], data.get("lifetimeSeconds", LIFETIME_SECONDS))


# ---- the request and the answer it admits -------------------------------------------

def revision_iri(request: dict) -> str:
    return f"{request['id']}#revision-{request['revision']}"


def request_id(iri: str, fields: dict[str, list[str]]) -> str:
    canonical = _dumps([iri, [[name, sorted(fields[name])] for name in sorted(fields)]])
    return "urn:camayoc:decision-request:" + _sha256(canonical)


def title(iri: str, fields: dict[str, list[str]]) -> str:
    """Everything the operator approves, in full. Nothing is cut."""
    lines = ["Approve this decision?", "", fields["chose"][0], ""]
    for name, label in (("rationale", "Why"), ("over", "Not chosen"), ("verbatim", "In your words"),
                        ("about", "About"), ("topic", "Topic"), ("door", "Door"),
                        ("doorOverride", "Door override"), ("by", "Decided by")):
        lines += [f"{label}: {value}" for value in sorted(fields.get(name, []))]
    return "\n".join([*lines, f"Record: {iri}"])


def build_request(iri: str, fields: dict[str, list[str]], *, revision: int, item_revision: int,
                  expires_at: int) -> dict:
    return {"id": request_id(iri, fields), "revision": revision, "seed": fields["decidedIn"][0],
            "itemRevision": item_revision, "title": title(iri, fields), "options": list(OPTIONS),
            "actions": list(ACTIONS), "expiresAt": expires_at}


def answer_proposal(request: dict, boundary: dict, signer: str, *, operation_id: str, action: str,
                    option: str | None, comment: str) -> dict:
    """The only signed content that counts as this answer, in Quipu's field order."""
    op, rev = f"urn:rikuy:operation:{operation_id}", revision_iri(request)

    def datum(s, p, kind, value):
        return {"s": s, "p": p, "o": {"kind": kind, "value": value}}

    def expect(graph, s, p, o):
        return {"graph": graph, "s": s, "p": p, "o": o}

    datums = [datum(op, RDF_TYPE, "iri", NS + ("Comment" if action == "comment" else "Decision")),
              datum(op, NS + "request", "iri", request["id"]),
              datum(op, NS + "revision", "int", request["revision"]),
              datum(op, NS + "seed", "iri", request["seed"]),
              datum(op, NS + "action", "str", action),
              datum(op, NS + "operationId", "str", operation_id)]
    if option is not None:
        datums.append(datum(op, NS + "optionLabel", "str", option))
    if comment:
        datums.append(datum(op, NS + "comment", "str", comment))
    if action != "comment":
        datums.append(datum(rev, NS + "decided", "iri", op))
    return {"signer": signer, "graph": boundary["answerGraph"], "datums": datums, "expect": [
        expect(boundary["requestGraph"], request["id"], NS + "currentRevision",
               {"kind": "int", "value": request["revision"]}),
        expect(boundary["answerGraph"], rev, NS + "decided", None),
        expect(boundary["itemGraph"], request["seed"], boundary["revisionPredicate"],
               {"kind": "int", "value": request["itemRevision"]}),
        expect(boundary["itemGraph"], request["seed"], boundary["statusPredicate"],
               {"kind": "iri", "value": boundary["openStatus"]}),
        expect(boundary["answerGraph"], op, RDF_TYPE, None)]}


def publication(boundary: dict, request: dict, previous: dict | None) -> str:
    """One conditional update, the same guards as Rikuy's curator ``publicationPlan``.

    It writes only the request graph, and only when the item is still open at the
    revision the card shows and the request is still at the revision we read.
    """
    def term(iri):
        return memory.iri_ref(iri)

    def number(n):
        return f'"{n}"^^<{XSD_INTEGER}>'

    def only(s, p, o, var):
        return (f"{term(s)} {term(p)} {o} . FILTER NOT EXISTS {{ {term(s)} {term(p)} ?{var} . "
                f"FILTER (!sameTerm(?{var}, {o})) }}")

    graph, head = term(boundary["requestGraph"]), NS + "currentRevision"
    manifest = NS + "requestManifest"
    removed = f"{term(previous['id'])} {term(head)} {number(previous['revision'])} ." if previous else ""
    if previous:
        guard = (f"GRAPH {graph} {{ {only(request['id'], head, number(previous['revision']), 'otherHead')} "
                 f"{only(revision_iri(previous), manifest, _dumps(_dumps(previous)), 'otherManifest')} }}")
    else:
        guard = f"FILTER NOT EXISTS {{ GRAPH {graph} {{ {term(request['id'])} {term(head)} ?head . }} }}"
    status = only(request["seed"], boundary["statusPredicate"], term(boundary["openStatus"]), "otherStatus")
    revision = only(request["seed"], boundary["revisionPredicate"], number(request["itemRevision"]), "otherRevision")
    return f"""DELETE {{ GRAPH {graph} {{ {removed} }} }}
INSERT {{ GRAPH {graph} {{ {term(request['id'])} {term(head)} {number(request['revision'])} .
  {term(revision_iri(request))} {term(manifest)} {_dumps(_dumps(request))} . }} }}
WHERE {{
  GRAPH {term(boundary['itemGraph'])} {{ {revision} {status} }}
  {guard}
  FILTER NOT EXISTS {{ GRAPH {graph} {{ {term(revision_iri(request))} ?occupiedPredicate ?occupiedValue . }} }}
}}"""


# ---- the desk -----------------------------------------------------------------------

class CardDesk:
    """Publishes cards for proposed decisions and reads whether they were signed."""

    def __init__(self, config: CardConfig, client_factory, *, token: str | None = None, clock=time.time):
        self.config, self.client_factory, self.token, self.clock = config, client_factory, token, clock

    # -- reads ------------------------------------------------------------------------

    def _rows(self, sparql: str) -> list[dict]:
        rows = self.client_factory().query(sparql, require_complete=True)
        return [{k: quipu.value(v) for k, v in row.items()} for row in rows]

    def item(self, target) -> tuple[str, int]:
        """The board item's IRI and revision, if it is open."""
        b = self.config.boundary
        text = str(target or "").strip()
        local = text[len(b["itemPrefix"]):] if text.startswith(b["itemPrefix"]) else text
        if not _ITEM.match(local):
            raise CardError("decidedIn must name one board item, because the card is bound to it")
        iri = b["itemPrefix"] + local
        rows = self._rows(f"SELECT ?p ?o WHERE {{ GRAPH {memory.iri_ref(b['itemGraph'])} {{ "
                          f"{memory.iri_ref(iri)} ?p ?o . FILTER(?p = {memory.iri_ref(b['revisionPredicate'])} "
                          f"|| ?p = {memory.iri_ref(b['statusPredicate'])}) }} }} LIMIT 5")
        revisions = [r["o"] for r in rows if r["p"] == b["revisionPredicate"]]
        states = [r["o"] for r in rows if r["p"] == b["statusPredicate"]]
        if not rows:
            raise CardError(f"board item {local} was not found")
        if len(revisions) != 1 or len(states) != 1 or not str(revisions[0]).isdigit() or \
                not _int(int(revisions[0])):
            raise Unknown(f"the state of board item {local} is ambiguous")
        if states[0] != b["openStatus"]:
            raise CardError(f"board item {local} is not open, so its card could not be signed")
        return iri, int(revisions[0])

    def decision(self, iri: str) -> tuple[dict[str, list[str]], bool]:
        """A proposed decision's stored fields, and whether a newer proposal replaced it."""
        rows = self._rows(f"SELECT ?p ?o WHERE {{ GRAPH {memory.iri_ref(memory.planes.plane_for('inferred'))} "
                          f"{{ {memory.iri_ref(iri)} ?p ?o }} }} LIMIT 200")
        facts: dict[str, list[str]] = {}
        for row in rows:
            facts.setdefault(row["p"], []).append(str(row["o"]))
        if facts.get(memory.WORK_STATUS) != ["proposed"]:
            raise CardError("that IRI is not a decision proposed through this connector")
        fields = {}
        for f in definitions.load()["entities"]["decision"]["fields"]:
            values = facts.get(definitions.expand(f["path"]))
            if values:
                fields[f["name"]] = values
        if any(len(fields.get(name, [])) != 1 for name in ("chose", "by", "about", "topic", "decidedIn")):
            raise Unknown("the stored decision is incomplete")
        return fields, memory.ns() + "supersededBy" in facts

    def _head(self, iri: str, fields: dict) -> dict | None:
        """The current request, only if it says exactly what the stored decision says."""
        b, rid = self.config.boundary, request_id(iri, fields)
        rows = self._rows(
            f"SELECT ?revision ?m WHERE {{ GRAPH {memory.iri_ref(b['requestGraph'])} {{ "
            f"{memory.iri_ref(rid)} <{NS}currentRevision> ?revision . ?r <{NS}requestManifest> ?m . "
            f'FILTER(?r = IRI(CONCAT("{rid}#revision-", STR(?revision)))) }} }} LIMIT 3')
        if not rows:
            return None
        if len(rows) != 1:
            raise Unknown("the card's current revision is ambiguous")
        try:
            found = json.loads(rows[0]["m"])
            expected = build_request(iri, fields, revision=int(rows[0]["revision"]),
                                     item_revision=found["itemRevision"], expires_at=found["expiresAt"])
        except (ValueError, KeyError, TypeError):
            raise Unknown("the published card is malformed") from None
        if not _int(found["itemRevision"]) or not _int(found["expiresAt"]) or _dumps(expected) != rows[0]["m"]:
            raise Unknown("the published card does not match the stored decision")
        return expected

    def _answer(self, row: dict, request: dict, who: dict) -> dict:
        """One answer, admitted only if Quipu verified it over the exact expected proposal."""
        prefix = "urn:quipu:attest:"
        nonce = row["receipt"][len(prefix):] if row["receipt"].startswith(prefix) else ""
        if not _HEX.match(nonce):
            raise Unknown("an answer carries no Quipu receipt")
        reply = self.client_factory()._request("/attest/receipt", {"nonce": nonce})
        receipt = reply.get("receipt") or {}
        challenge = receipt.get("challenge") or {}
        proposal = challenge.get("proposal") or {}
        if reply.get("found") is not True or reply.get("verified") is not True or \
                reply.get("receipt_iri") != row["receipt"] or not _int(reply.get("tx")):
            raise Unknown("Quipu did not verify the answer's signature")
        try:
            mine = {d["p"]: d["o"]["value"] for d in proposal["datums"] if d["s"] == row["answer"]}
            action, option = mine[NS + "action"], mine.get(NS + "optionLabel")
            expected = answer_proposal(request, self.config.boundary, who["signer"],
                                       operation_id=mine[NS + "operationId"], action=action,
                                       option=option, comment=mine.get(NS + "comment", ""))
            signed = {"domain": "quipu-attested-write-v1", "audience": who["audience"], "nonce": nonce,
                      "origin": who["origin"], "rp_id": who["rpId"], "actor": who["actor"],
                      "proposal": expected, "expires_at": challenge["expires_at"]}
            ok = (action in request["actions"] and (option in request["options"]) == (action == "choose")
                  and row["answer"] == f"urn:rikuy:operation:{mine[NS + 'operationId']}"
                  # Key order in the reply is not a contract. The hash below binds the exact bytes.
                  and challenge == signed
                  and receipt["content_hash"] == "sha256:" + _sha256(_dumps(signed))
                  and _int(receipt["recorded_at"]) and _int(challenge["expires_at"])
                  and receipt["recorded_at"] < challenge["expires_at"] <= request["expiresAt"])
        except (KeyError, TypeError):
            ok = False
        if not ok:
            raise Unknown("a signed answer does not match this card")
        return {"action": action, "option": option, "receipt": row["receipt"], "tx": reply["tx"],
                "actor": who["actor"], "recorded_at": receipt["recorded_at"]}

    def _settled(self, request: dict, who: dict) -> dict:
        b = self.config.boundary
        rows = self._rows(
            f"SELECT ?answer ?receipt WHERE {{ GRAPH {memory.iri_ref(b['answerGraph'])} {{ "
            f"?answer <{NS}request> {memory.iri_ref(request['id'])} ; <{NS}revision> {request['revision']} ; "
            f"<{memory.ns()}attestedBy> ?receipt }} }} LIMIT {MAX_ANSWERS + 1}")
        if len(rows) > MAX_ANSWERS:
            raise Unknown("too many answers to check")
        final = [a for a in (self._answer(row, request, who) for row in rows) if a["action"] != "comment"]
        if len(final) > 1:
            raise Unknown("the card has competing answers")
        if not final:
            return {"status": "proposed", "signed": False}
        answer = final[0]
        if answer["action"] == "later":
            return {"status": "deferred", "signed": False, "receipt": answer["receipt"]}
        return {"status": "approved" if answer["option"] == APPROVE else "rejected",
                "signed": answer["option"] == APPROVE,
                **{k: answer[k] for k in ("receipt", "tx", "actor", "recorded_at")}}

    def operator(self, identity: str) -> dict:
        for name, who in self.config.operators.items():
            if memory.to_iri(name) == memory.to_iri(identity):
                return who
        raise CardError("no signing key is configured for this operator, so nobody could sign the card")

    def status(self, iri: str) -> dict:
        """proposed, deferred, rejected or approved. Raises Unknown rather than guess."""
        fields, replaced = self.decision(iri)
        who = self.operator(fields["by"][0])
        request = self._head(iri, fields)
        out = self._settled(request, who) if request else {"status": "proposed", "signed": False}
        return {"iri": iri, **out, "card": request["id"] if request else None, "superseded": replaced}

    # -- the one write ----------------------------------------------------------------

    def _send(self, update: str, env) -> None:
        body = urllib.parse.urlencode({"update": update, "actor": memory.agent_name(env),
                                       "source": "camayoc:connector decision card"}).encode()
        headers = {"Content-Type": "application/x-www-form-urlencoded", "X-Quipu-Client": "camayoc-cy",
                   **quipu.provenance_headers(env)}
        token = self.token or quipu.token()
        if token:
            headers["Authorization"] = f"Bearer {token}"
        req = urllib.request.Request(quipu.server() + "/update", data=body, headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=15) as resp:
            resp.read()

    def publish(self, iri: str, env=None) -> dict:
        """Put the decision on the Brief. Safe to repeat: an open card is left alone."""
        fields, _ = self.decision(iri)
        who = self.operator(fields["by"][0])
        seed, item_revision = self.item(fields["decidedIn"][0])
        if seed != fields["decidedIn"][0]:
            raise Unknown("the stored decision names its board item differently")
        previous, now = self._head(iri, fields), int(self.clock())
        if previous:
            state = self._settled(previous, who)
            if state["status"] in ("approved", "rejected"):
                return {**state, "card": previous["id"], "published": False}
            if state["status"] == "proposed" and previous["itemRevision"] == item_revision and \
                    previous["expiresAt"] > now + MARGIN_SECONDS:
                return {**state, "card": previous["id"], "published": False}
        request = build_request(iri, fields, revision=previous["revision"] + 1 if previous else 1,
                                item_revision=item_revision, expires_at=now + self.config.lifetime)
        if len(request["title"].encode()) > MAX_TITLE or len(_dumps(request).encode()) > MAX_MANIFEST:
            raise CardError("the decision is too long to show in full on a card")
        # One send, no retry. The read-back decides, whatever the reply said.
        try:
            self._send(publication(self.config.boundary, request, previous), env)
        except (OSError, ValueError):
            pass
        if self._head(iri, fields) != request:
            raise Unknown("the card was not confirmed on the Brief")
        return {"status": "proposed", "signed": False, "card": request["id"], "published": True}


def check_text(arguments: dict) -> str | None:
    """Refuse, before anything is written, text a card could not show in full."""
    total = 0
    for name in ("chose", "rationale", "over", "verbatim", "doorOverride"):
        value = arguments.get(name)
        for text in value if isinstance(value, list) else [value]:
            if text is None:
                continue
            if not isinstance(text, str) or _CONTROL.search(text) or \
                    any(0xD800 <= ord(c) <= 0xDFFF for c in text):
                return f"{name} has characters a card cannot show"
            total += len(text.encode()) + 32
    if total > MAX_TITLE - 1200:
        return "the decision is too long to show in full on a card; shorten it"
    return None
