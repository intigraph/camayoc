"""A stand-in for the curator, for throwaway stores only.

The real curator belongs to the Rikuy deployment. This one lets the connector's
tests go through a whole decision: the shipped curator half checks the handoff,
and this file adds what only a curator may have, a publisher with the guards of
Rikuy's ``publicationPlan``. It refuses any store that isn't on loopback, and
nothing outside ``tests/`` can load it.
"""
import importlib.util
import json
import sys
import urllib.parse
import urllib.request
from pathlib import Path

from camayoc_cli import memory

import test_connector_core  # noqa: F401  (puts connector/core on the path)

card = sys.modules["card"]
CONNECTOR = "urn:x:connector"
_spec = importlib.util.spec_from_file_location(
    "decision_proposals", Path(__file__).resolve().parents[1] / "connector/curator/decision_proposals.py")
decision_proposals = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = decision_proposals
_spec.loader.exec_module(decision_proposals)


def publication(boundary: dict, request: dict, previous: dict | None) -> str:
    """One conditional update, the same guards as Rikuy's curator ``publicationPlan``.

    It writes only the request graph, and only when the item is still open at the
    revision the card shows and the request is still at the revision we read.
    """
    def term(iri):
        return memory.iri_ref(iri)

    def number(n):
        return f'"{n}"^^<{card.XSD_INTEGER}>'

    def only(s, p, o, var):
        return (f"{term(s)} {term(p)} {o} . FILTER NOT EXISTS {{ {term(s)} {term(p)} ?{var} . "
                f"FILTER (!sameTerm(?{var}, {o})) }}")

    graph, head = term(boundary["requestGraph"]), card.NS + "currentRevision"
    manifest = card.NS + "requestManifest"
    removed = f"{term(previous['id'])} {term(head)} {number(previous['revision'])} ." if previous else ""
    if previous:
        guard = (f"GRAPH {graph} {{ {only(request['id'], head, number(previous['revision']), 'otherHead')} "
                 f"{only(card.revision_iri(previous), manifest, card._dumps(card._dumps(previous)), 'otherManifest')} }}")
    else:
        guard = f"FILTER NOT EXISTS {{ GRAPH {graph} {{ {term(request['id'])} {term(head)} ?head . }} }}"
    status = only(request["seed"], boundary["statusPredicate"], term(boundary["openStatus"]), "otherStatus")
    revision = only(request["seed"], boundary["revisionPredicate"], number(request["itemRevision"]), "otherRevision")
    return f"""DELETE {{ GRAPH {graph} {{ {removed} }} }}
INSERT {{ GRAPH {graph} {{ {term(request['id'])} {term(head)} {number(request['revision'])} .
  {term(card.revision_iri(request))} {term(manifest)} {card._dumps(card._dumps(request))} . }} }}
WHERE {{
  GRAPH {term(boundary['itemGraph'])} {{ {revision} {status} }}
  {guard}
  FILTER NOT EXISTS {{ GRAPH {graph} {{ {term(card.revision_iri(request))} ?occupiedPredicate ?occupiedValue . }} }}
}}"""


class ScratchCurator:
    """The curator behind an in-process transport, on a throwaway store.

    It runs the real curator half (``connector/curator``) with a loopback publisher.
    ``handoffs`` and ``replies`` keep what crossed the transport.
    """

    def __init__(self, base, config, client_factory):
        if urllib.parse.urlsplit(base).hostname != "127.0.0.1":
            raise ValueError("the scratch curator writes only to a loopback store")
        self.base, self.handoffs, self.replies, self.sent = base, [], [], 0
        self.desk = card.CardDesk(config, client_factory)
        self.service = decision_proposals.DecisionProposals(self.desk, self.publish, connector=CONNECTOR)

    def publish(self, request, previous):
        self.send(publication(self.desk.config.boundary, request, previous))

    def send(self, update):
        self.sent += 1
        req = urllib.request.Request(self.base + "/update", data=update.encode(), method="POST",
                                     headers={"Content-Type": "application/sparql-update"})
        with urllib.request.urlopen(req, timeout=15) as resp:
            resp.read()

    # -- the transport the connector's half uses ----------------------------------------

    def check(self):
        pass

    def post(self, body):
        self.handoffs.append(json.loads(body))
        status, reply = self.service.post(CONNECTOR, body)
        self.replies.append((status, json.loads(reply)))
        return status, reply
