"""Decision cards: how a proposed decision gets the operator's signature.

The connector neither signs nor publishes. A decision becomes a card only through
the designated curator, the one publisher of Rikuy requests
(https://github.com/intigraph/rikuy, docs/deck/contract.md). The connector hands
the curator the proposed decision, its content-bound request ID and the open board
item with its exact revision. The curator validates that binding itself and
publishes under its own custody. Then the connector reads the card back.

The handoff (``handoff.py``) is off by default. Without it the connector refuses
every decision before it writes anything.

The operator's passkey tap goes from the card to Quipu's ``/attest/challenge`` and
``/attest/commit``. This module calls neither route. It only reads
``/attest/receipt`` to tell whether a decision is signed, and never stores
"signed" as a flag that a writer could set.

What ties a signature to a decision: the request ID is a hash of the decision's
IRI and every stored field. The signed proposal names that request ID, so a
decision edited after the tap hashes to another ID and reads as unsigned.

Configuration is one JSON file (``CONNECTOR_CARD_FILE``)::

  {"boundary": {"requestGraph", "answerGraph", "itemGraph", "itemPrefix",
                "revisionPredicate", "statusPredicate", "openStatus"},
   "operators": {"<operator identity>": {"signer", "audience", "origin", "rpId", "actor"}}}

It is only for reading: which graphs hold cards and answers, and whose signature
counts. ``boundary`` and each operator have the exact fields of the Rikuy deployment that
serves the cards.
"""
from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import handoff as contract
from camayoc_cli import definitions, memory, quipu

NS = "https://intigraph.github.io/rikuy/ns#"
RDF_TYPE = "http://www.w3.org/1999/02/22-rdf-syntax-ns#type"
XSD_INTEGER = "http://www.w3.org/2001/XMLSchema#integer"
APPROVE, REJECT = "Approve", "Reject"
OPTIONS = [APPROVE, REJECT]
ACTIONS = ["choose", "later", "comment"]
MAX_TITLE = 4096
MAX_MANIFEST = 16384
MAX_ANSWERS = 20
BOUNDARY = ("requestGraph", "answerGraph", "itemGraph", "itemPrefix",
            "revisionPredicate", "statusPredicate", "openStatus")
OPERATOR = ("signer", "audience", "origin", "rpId", "actor")
_IRI = re.compile(r'^(?:https?://|urn:)[^\s<>"{}|\\^`\x00-\x20\x7f]+$')
_HEX = re.compile(r"^[0-9a-f]{64}$")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_ITEM = re.compile(r"^[A-Za-z0-9_.-]{1,256}$")


class CardError(Exception):
    """The card can't be published or read. The message is for the operator."""


class NotProposed(CardError):
    """No proposed decision is stored under that IRI."""


class NotPublished(CardError):
    """The proposal is stored, and this attempt certainly gave it no usable card."""


class Unknown(CardError):
    """The evidence is missing, partial or contradictory. Never read as unsigned or signed."""


def _dumps(value) -> str:
    """The bytes JavaScript's JSON.stringify and Quipu's canonical JSON produce."""
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


_int = contract.is_int


# ---- configuration ------------------------------------------------------------------

@dataclass(frozen=True)
class CardConfig:
    boundary: dict
    operators: dict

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

    @classmethod
    def load(cls, path) -> "CardConfig":
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise ValueError("the card configuration file is missing or not JSON") from None
        if not isinstance(data, dict) or set(data) != {"boundary", "operators"}:
            raise ValueError("the card configuration needs exactly boundary and operators")
        return cls(data["boundary"], data["operators"])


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


# ---- the desk -----------------------------------------------------------------------

class CardDesk:
    """Hands proposed decisions to the curator and reads whether they were signed.

    ``curator`` is a ``handoff.Curator``. Its answer is not evidence. Only the card
    in the request graph is.
    """

    def __init__(self, config: CardConfig, client_factory, *, curator=None, clock=time.time):
        self.config, self.client_factory, self.curator, self.clock = config, client_factory, curator, clock
        self._handing = threading.Lock()  # one handoff at a time: the next one sees how the last one ended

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
            raise NotProposed("that IRI is not a decision proposed through this connector")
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
        """proposed, expired, deferred, rejected or approved. Raises Unknown rather than guess."""
        return self.read(iri)[1]

    def look(self, iri: str) -> tuple[dict[str, list[str]], bool, dict | None, dict]:
        """The stored fields, whether they were replaced, their current card and its status."""
        fields, replaced = self.decision(iri)
        who = self.operator(fields["by"][0])
        request = self._head(iri, fields)
        state = self._settled(request, who) if request else {"status": "proposed", "signed": False}
        return fields, replaced, request, state

    def read(self, iri: str) -> tuple[dict[str, list[str]], dict]:
        """The stored fields and the status of exactly those fields, from one read."""
        fields, replaced, request, state = self.look(iri)
        if request and state["status"] == "proposed" and request["expiresAt"] <= int(self.clock()):
            state = {"status": "expired", "signed": False}
        return fields, {"iri": iri, **state, "card": request["id"] if request else None, "superseded": replaced}

    # -- the handoff ------------------------------------------------------------------

    def hand_over(self, iri: str, seed: str, item_revision: int) -> dict:
        """Ask the curator for a card, then accept only the card that is really there."""
        with self._handing:
            return self._hand_over(iri, seed, item_revision)

    def _hand_over(self, iri: str, seed: str, item_revision: int) -> dict:
        fields, _, before, state = self.look(iri)
        if fields["decidedIn"] != [seed]:
            raise Unknown("the stored decision names its board item differently")
        handoff = {"decision": iri, "request": request_id(iri, fields), "seed": seed, "itemRevision": item_revision}
        if before:
            ended = state["status"] != "proposed"
            if not ended and before["expiresAt"] <= int(self.clock()):
                ended, state = True, {"status": "expired", "signed": False}
            if ended or before["itemRevision"] == item_revision:
                # An earlier handoff may have ended without an answer. This card is the answer.
                if before["itemRevision"] == item_revision:
                    self.curator.settle(handoff)
                return {**state, "card": before["id"], "published": False}
        answer = None
        try:
            answer = self.curator.send(handoff)
        except contract.NotSent as exc:
            raise NotPublished(f"{exc}, so nothing was sent") from None
        except contract.Refused as exc:
            raise NotPublished(f"the curator refused it ({exc})") from None
        except contract.Unresolved as exc:
            reason = str(exc)
        now, _, after, state = self.look(iri)
        if now != fields:
            raise Unknown("the stored decision changed during the handoff")
        if after is None or after["itemRevision"] != item_revision:
            raise Unknown("the curator reported a card that is not there" if answer else reason)
        if answer and (answer["requestRevision"], answer["expiresAt"]) != (after["revision"], after["expiresAt"]):
            raise Unknown("the curator's answer and the card do not match")
        if state["status"] == "proposed" and (after["expiresAt"] <= int(self.clock())
                                              or self.item(seed) != (seed, item_revision)):
            raise Unknown("the card can no longer be signed: it expired or its board item changed")
        self.curator.settle(handoff)
        return {**state, "card": after["id"], "published": True}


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
