"""The curator's half of the decision-proposal handoff (``connector/core/handoff.py``).

The designated curator calls ``DecisionProposals.post`` for one
``POST /v1/decision-proposals``. This file has no listener, no credential and no
write route. The curator brings all three:

- ``caller``: the service identity its own mutual TLS verified for this connection.
- ``publish(request, previous)``: its conditional publication, Rikuy's
  ``publicationPlan``. It must write only while the item is open at the request's
  item revision and the head and manifest are still ``previous``, and it returns
  only after the store has answered. It raises when it can't tell.

Nothing the connector says is trusted. The proposal, the operator, the item, the
current card and its answers are read again from the store, before and after the
publication. The curator alone chooses the request revision and the expiry.

A card that was answered, put off or has expired is never put up again here, and
neither is anything for a replaced proposal. That needs an explicit renewal, which
version 1 doesn't have.
"""
from __future__ import annotations

import json
import sys
import threading
import time
from pathlib import Path

for _path in (str(Path(__file__).resolve().parents[2]), str(Path(__file__).resolve().parents[1] / "core")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import card  # noqa: E402
import handoff as contract  # noqa: E402

LOCK_WAIT_S = 1.0
EXPIRY_S = 7 * 86400


class _Stop(Exception):
    """Ends the call with this outcome."""


class DecisionProposals:
    def __init__(self, desk: card.CardDesk, publish, *, connector: str, expiry: int = EXPIRY_S, clock=time.time):
        if not connector:
            raise ValueError("the one service identity that may call this is required")
        self.desk, self.publish, self.connector, self.expiry, self.clock = desk, publish, connector, expiry, clock
        # One attempt at a time in this process. The guards in `publish` hold across processes.
        self._one = threading.Lock()

    def post(self, caller: str | None, body: bytes) -> tuple[int, bytes]:
        """The HTTP status and JSON body for one request."""
        reply: dict = {}
        if caller != self.connector:
            outcome = "forbidden"
        else:
            try:
                outcome, reply = self._handle(contract.decode(body))
            except _Stop as stop:
                outcome = str(stop)
            except ValueError:
                outcome = "invalid"
        return contract.STATUS[outcome], json.dumps({"outcome": outcome, **reply}, ensure_ascii=False).encode()

    def _handle(self, handoff: dict) -> tuple[str, dict]:
        if not self._one.acquire(timeout=LOCK_WAIT_S):
            raise _Stop("unavailable")
        try:
            try:
                fields, previous = self._verify(handoff)
            except _Stop:
                raise
            except Exception:  # noqa: BLE001 - a read failed and nothing was sent
                raise _Stop("unavailable") from None
            if previous and previous["itemRevision"] == handoff["itemRevision"]:
                return "existing", self._reply(handoff, previous)
            request = card.build_request(
                handoff["decision"], fields, revision=previous["revision"] + 1 if previous else 1,
                item_revision=handoff["itemRevision"], expires_at=int(self.clock()) + self.expiry)
            answered = True
            try:
                self.publish(request, previous)
            except Exception:  # noqa: BLE001 - it may have landed; only the read below counts
                answered = False
            try:
                _, current = self._verify(handoff)
            except _Stop:
                # The card may be there, but it no longer fits the store.
                raise _Stop("conflict" if answered else "unknown") from None
            except Exception:  # noqa: BLE001
                raise _Stop("unknown") from None
            if current is None or current["itemRevision"] != handoff["itemRevision"]:
                # Answered: a guard refused it. Not answered: it may still land.
                raise _Stop("conflict" if answered else "unknown")
            return "created" if current == request else "existing", self._reply(handoff, current)
        finally:
            self._one.release()

    def _verify(self, handoff: dict) -> tuple[dict, dict | None]:
        """The stored proposal and its live card, once every part of the handoff fits the store."""
        try:
            fields, replaced, current, state = self.desk.look(handoff["decision"])
            self.desk.operator(fields["by"][0])
            seed, item_revision = self.desk.item(handoff["seed"])
        except card.NotProposed:
            raise _Stop("missing") from None
        except card.CardError:
            raise _Stop("conflict") from None
        if replaced or handoff["request"] != card.request_id(handoff["decision"], fields) or \
                fields["decidedIn"] != [handoff["seed"]] or \
                (seed, item_revision) != (handoff["seed"], handoff["itemRevision"]) or \
                state["status"] != "proposed":
            raise _Stop("conflict")
        if current and (current["expiresAt"] <= int(self.clock()) or current["itemRevision"] > item_revision):
            raise _Stop("conflict")
        return fields, current

    @staticmethod
    def _reply(handoff: dict, request: dict) -> dict:
        return {**handoff, "requestRevision": request["revision"], "expiresAt": request["expiresAt"]}
