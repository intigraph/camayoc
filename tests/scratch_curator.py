"""A stand-in for the curator, for throwaway stores only.

The real curator belongs to the Rikuy deployment. This one lets the connector's
tests go through a whole decision, so it does what the connector asks of a
curator: check the handoff against the store itself, then publish under the
guards of Rikuy's ``publicationPlan``. It refuses any store that isn't on
loopback, and nothing outside ``tests/`` can load it.
"""
import sys
import time
import urllib.parse
import urllib.request

from camayoc_cli import memory

import test_connector_core  # noqa: F401  (puts connector/core on the path)

card = sys.modules["card"]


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
    """Takes the connector's handoffs. ``handoffs`` keeps them for the tests."""

    def __init__(self, base, config, client_factory):
        if urllib.parse.urlsplit(base).hostname != "127.0.0.1":
            raise ValueError("the scratch curator writes only to a loopback store")
        self.base, self.desk, self.handoffs = base, card.CardDesk(config, client_factory), []

    def send(self, update):
        req = urllib.request.Request(self.base + "/update", data=update.encode(), method="POST",
                                     headers={"Content-Type": "application/sparql-update"})
        with urllib.request.urlopen(req, timeout=15) as resp:
            resp.read()

    def __call__(self, handoff):
        self.handoffs.append(handoff)
        iri = handoff["decision"]
        fields, _ = self.desk.decision(iri)
        seed, item_revision = self.desk.item(handoff["seed"])
        if handoff["request"] != card.request_id(iri, fields) or fields["decidedIn"] != [seed] or \
                handoff["itemRevision"] != item_revision:
            raise ValueError("the handoff does not match the store")
        previous = self.desk._head(iri, fields)
        if previous and previous["itemRevision"] == item_revision and \
                self.desk._settled(previous, self.desk.operator(fields["by"][0]))["status"] == "proposed":
            return
        self.send(publication(self.desk.config.boundary, card.build_request(
            iri, fields, revision=previous["revision"] + 1 if previous else 1,
            item_revision=item_revision, expires_at=int(time.time()) + 7 * 86400), previous))
