"""The decision-proposal handoff, version 1: what the connector and the curator say to each other.

One private ``POST /v1/decision-proposals`` carries one JSON object with exactly
four keys: ``decision``, ``request``, ``seed`` and ``itemRevision``. That tuple is
also the idempotency key. ``connector/curator`` holds the curator's half; this file
holds the format both halves use and the connector's half.

The connector's half never publishes. It sends one attempt over mutual TLS to the
one configured origin: no redirect, no proxy, no automatic retry. An answer is
never evidence of a card or of an approval, so the caller reads the card back.

**An attempt whose end is unknown is not sent again.** Before an attempt leaves,
its tuple is written to a journal on disk. The entry goes away only when the
curator gave a definite answer, when nothing was sent, or when the matching card
was read back. While it is there, the same tuple is refused. Once the board item
moves on, the old tuple is harmless: the curator publishes only at the item
revision the tuple names.

Configuration is one JSON file (``CONNECTOR_CURATOR_FILE``)::

  {"origin": "https://<curator host>", "authority": "<CA file>",
   "certificate": "<client certificate file>", "key": "<client key file>",
   "journal": "<existing directory>"}

It is read only when ``CONNECTOR_CURATOR_HANDOFF`` is ``on``. The default is off.
"""
from __future__ import annotations

import contextlib
import http.client
import json
import os
import re
import ssl
import urllib.parse
from dataclasses import dataclass
from pathlib import Path

PATH = "/v1/decision-proposals"
KEYS = ("decision", "request", "seed", "itemRevision")
REPLY = ("outcome", *KEYS, "requestRevision", "expiresAt")
#: Every answer there is. A 503 says whether the publication may have been sent.
OUTCOMES = {201: ("created",), 200: ("existing",), 400: ("invalid",), 403: ("forbidden",),
            404: ("missing",), 409: ("conflict",), 503: ("unavailable", "unknown")}
STATUS = {outcome: status for status, outcomes in OUTCOMES.items() for outcome in outcomes}
MAX_BODY = 8192
MAX_INT = 2 ** 53 - 1
TIMEOUT_S = 15.0
_IRI = re.compile(r'(?:https?://|urn:)[^\s<>"{}|\\^`\x00-\x20\x7f]{1,2000}')
_REQUEST = re.compile(r"urn:camayoc:decision-request:[0-9a-f]{64}")


class NotSent(Exception):
    """Nothing left the connector."""


class Refused(Exception):
    """The curator gave a definite answer, and it isn't a card."""


class Unresolved(Exception):
    """The handoff may have arrived, or may still arrive."""


def is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= MAX_INT


def _object(raw: bytes) -> dict:
    """One JSON object. A key that appears twice is refused, not resolved."""
    def pairs(items):
        out = dict(items)
        if len(out) != len(items):
            raise ValueError("a key appears twice")
        return out

    if len(raw) > MAX_BODY:
        raise ValueError("too long")
    data = json.loads(raw.decode("utf-8"), object_pairs_hook=pairs)
    if not isinstance(data, dict):
        raise ValueError("not an object")
    return data


def _check(handoff: dict) -> dict:
    if set(handoff) != set(KEYS):
        raise ValueError(f"a handoff has exactly: {', '.join(KEYS)}")
    if any(not isinstance(handoff[k], str) or not _IRI.fullmatch(handoff[k]) for k in ("decision", "seed")):
        raise ValueError("decision and seed must be IRIs")
    if not isinstance(handoff["request"], str) or not _REQUEST.fullmatch(handoff["request"]):
        raise ValueError("request is not a decision request ID")
    if not is_int(handoff["itemRevision"]):
        raise ValueError("itemRevision must be a positive safe integer")
    handoff["decision"].encode(), handoff["seed"].encode()  # a lone surrogate is a ValueError too
    return handoff


def encode(handoff: dict) -> bytes:
    return json.dumps(_check(handoff), ensure_ascii=False, separators=(",", ":")).encode()


def decode(raw: bytes) -> dict:
    """The handoff in a request body, or ValueError."""
    try:
        return _check(_object(raw))
    except RecursionError:
        raise ValueError("nested too deeply") from None


def read_reply(status: int, raw: bytes, handoff: dict) -> dict:
    """The curator's answer to ``handoff``: a success, Refused or Unresolved."""
    try:
        reply = _object(raw)
        outcome = reply["outcome"]
        if outcome not in OUTCOMES[status]:
            raise ValueError("the outcome does not fit the status")
        if status in (200, 201):
            if set(reply) != set(REPLY) or {k: reply[k] for k in KEYS} != handoff or \
                    not all(is_int(reply[k]) for k in ("itemRevision", "requestRevision", "expiresAt")):
                raise ValueError("the answer is for something else")
            return reply
        if set(reply) != {"outcome"}:
            raise ValueError("an error carries only its outcome")
    except (ValueError, KeyError, TypeError, RecursionError):
        raise Unresolved("the curator's answer could not be read") from None
    if outcome == "unknown":
        raise Unresolved("the curator does not know whether the card was published")
    raise Refused(outcome)


# ---- the connector's half -------------------------------------------------------------

@dataclass(frozen=True)
class HandoffConfig:
    origin: str
    authority: str
    certificate: str
    key: str
    journal: str

    def __post_init__(self):
        if any(not isinstance(v, str) or not v for v in vars(self).values()):
            raise ValueError("every curator setting must be text")
        try:
            parts = urllib.parse.urlsplit(self.origin)
            valid = parts.scheme == "https" and parts.hostname and parts.port != 0 and "@" not in parts.netloc
        except ValueError:
            valid = False
        if not valid or self.origin != f"https://{parts.netloc}":
            raise ValueError("the curator origin must be https://<host>[:<port>] and nothing more")

    @classmethod
    def load(cls, path) -> "HandoffConfig":
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise ValueError("the curator configuration file is missing or not JSON") from None
        names = set(cls.__dataclass_fields__)
        if not isinstance(data, dict) or set(data) != names:
            raise ValueError(f"the curator configuration needs exactly: {', '.join(sorted(names))}")
        return cls(**data)


class Https:
    """One attempt over mutual TLS to the configured origin.

    ``http.client`` follows no redirect, reads no proxy setting and never sends a
    request a second time.
    """

    def __init__(self, config: HandoffConfig, timeout: float = TIMEOUT_S):
        parts = urllib.parse.urlsplit(config.origin)
        self.host, self.port, self.timeout = parts.hostname, parts.port or 443, timeout
        try:
            self.context = ssl.create_default_context(cafile=config.authority)
            self.context.minimum_version = ssl.TLSVersion.TLSv1_2
            self.context.load_cert_chain(config.certificate, config.key)
        except (OSError, ValueError):  # ssl.SSLError is an OSError
            raise ValueError("the curator's authority or the client certificate can't be loaded") from None

    def _connect(self) -> http.client.HTTPSConnection:
        conn = http.client.HTTPSConnection(self.host, self.port, timeout=self.timeout, context=self.context)
        try:
            conn.connect()
        except (OSError, ValueError):
            conn.close()
            raise NotSent("the curator can't be reached") from None
        return conn

    def check(self) -> None:
        """NotSent if the curator can't be reached. Sends no request."""
        self._connect().close()

    def post(self, body: bytes) -> tuple[int, bytes]:
        conn = self._connect()
        try:
            conn.request("POST", PATH, body=body, headers={"Content-Type": "application/json",
                                                           "Accept": "application/json"})
            resp = conn.getresponse()
            return resp.status, resp.read(MAX_BODY + 1)
        finally:
            conn.close()


class Journal:
    """The tuples that were sent and whose end is not known, one file each."""

    def __init__(self, directory):
        self.directory = Path(directory)

    def _file(self, handoff: dict) -> Path:
        # The request ID is a hash over the decision's IRI and its item, so these two name the tuple.
        return self.directory / f"{handoff['request'].rpartition(':')[2]}-{handoff['itemRevision']}.json"

    def _sync(self) -> None:
        fd = os.open(self.directory, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def check(self) -> None:
        if not self.directory.is_dir() or not os.access(self.directory, os.W_OK | os.X_OK):
            raise NotSent("the handoff journal can't be written")

    def open(self, handoff: dict) -> None:
        """Take the tuple for one attempt. Creating the file is what makes it exclusive."""
        try:
            fd = os.open(self._file(handoff), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            raise Unresolved("an earlier handoff of this decision has no known end, so it was not sent "
                             "again") from None
        except OSError:
            raise NotSent("the handoff journal can't be written") from None
        try:
            with os.fdopen(fd, "wb") as out:
                out.write(encode(handoff))
                out.flush()
                os.fsync(out.fileno())
            self._sync()
        except OSError:
            self.close(handoff)
            raise NotSent("the handoff journal can't be written") from None

    def close(self, handoff: dict) -> None:
        # A file that can't be removed only stops this tuple from being sent again.
        with contextlib.suppress(OSError):
            self._file(handoff).unlink()


class Curator:
    """Sends a handoff at most once until its end is known."""

    def __init__(self, transport, journal: Journal):
        self.transport, self.journal = transport, journal

    @classmethod
    def configured(cls, config: HandoffConfig) -> "Curator":
        return cls(Https(config), Journal(config.journal))

    def check(self) -> None:
        """NotSent if a handoff can't work right now. The caller has written nothing yet."""
        self.journal.check()
        self.transport.check()

    def send(self, handoff: dict) -> dict:
        try:
            body = encode(handoff)
        except ValueError:
            raise NotSent("the handoff is not valid") from None
        self.journal.open(handoff)
        try:
            status, raw = self.transport.post(body)
        except NotSent:
            self.journal.close(handoff)
            raise
        except Exception:  # noqa: BLE001 - whatever broke, the request may have arrived
            raise Unresolved("the curator's answer was lost") from None
        try:
            return read_reply(status, raw, handoff)
        except Refused:
            self.journal.close(handoff)
            raise

    def settle(self, handoff: dict) -> None:
        """The matching card was read back, so this tuple needs no more care."""
        self.journal.close(handoff)
