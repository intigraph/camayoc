"""Private, one-request mTLS service. Nothing starts at import.

Pass a JSON file with address (IP literal), port, authority (one PEM CA),
certificate, key and connector (expected URI), plus the curator's desk and
conditional publisher to listen(). Use the returned server as a context
manager and call serve_forever(). No file means no server.
"""
import ipaddress
import json
import logging
import os
import re
import socket
import socketserver
import ssl
import stat
import threading
import time
from pathlib import Path

from .decision_proposals import DecisionProposals, contract

CONNECTIONS = 8
HANDSHAKE_SECONDS = 5
READ_SECONDS = 5
HEADER_LIMIT = 16384
LOG = logging.getLogger(__name__)


def _load_chain(tls, certificate, key):
    expected = Path(key).lstat()
    if not stat.S_ISREG(expected.st_mode):
        raise ValueError("the private key must be a regular file, not a symlink")
    fd = os.open(key, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        if not os.path.samestat(expected, info) or not stat.S_ISREG(info.st_mode):
            raise ValueError("the private key changed during startup")
        if info.st_uid not in (0, os.geteuid()) or info.st_mode & 0o077:
            raise ValueError("the private key must be owner-only and owned by the service or root")
        # OpenSSL takes a filename. Keep the checked inode open across its second open.
        tls.load_cert_chain(certificate, f"/dev/fd/{fd}")
    finally:
        os.close(fd)


def listen(settings=None, *, desk, publish):
    """Desk reads and publish must enforce their own deadlines and finish
    within five seconds combined, including the read after publication.
    The listener never interrupts an in-flight publication.
    """
    if not callable(publish):
        raise ValueError("a conditional publisher is required")
    if settings is None:
        return None
    config = json.loads(Path(settings).read_text(encoding="utf-8"))
    address = ipaddress.ip_address(config["address"])
    target = getattr(address, "ipv4_mapped", None) or address
    if int(target) == 0 or target.is_global or target.is_multicast:
        raise ValueError("a specific non-global unicast address is required")
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.minimum_version = ssl.TLSVersion.TLSv1_2
    tls.verify_mode = ssl.CERT_REQUIRED
    tls.load_verify_locations(cafile=config["authority"])
    if tls.cert_store_stats()["x509"] != 1 or tls.cert_store_stats()["x509_ca"] != 1:
        raise ValueError("exactly one client authority is required")
    _load_chain(tls, config["certificate"], config["key"])
    receiver = DecisionProposals(desk, publish, connector=config["connector"])
    return _Server(address, config["port"], tls, receiver)


class _Server(socketserver.ThreadingMixIn, socketserver.TCPServer):
    # Closed connections must not block a restart. A second live listener is still refused.
    allow_reuse_address = True

    def __init__(self, address, port, tls, receiver):
        self.address_family = socket.AF_INET6 if address.version == 6 else socket.AF_INET
        self.tls, self.receiver = tls, receiver
        self.slots = threading.BoundedSemaphore(CONNECTIONS)
        super().__init__((str(address), port), _Request)

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()

    def handle_error(self, request, client_address):
        # socketserver otherwise prints the peer address and exception.
        LOG.error("time=%d status=0 outcome=unknown caller=null", time.time())


class _Request(socketserver.BaseRequestHandler):
    def handle(self):
        caller = None
        status, outcome = 0, "handshake_failed"
        try:
            self.request.settimeout(HANDSHAKE_SECONDS)
            with self.server.tls.wrap_socket(self.request, server_side=True) as conn:
                names = (conn.getpeercert() or {}).get("subjectAltName", ())
                uris = [value for kind, value in names if kind == "URI"]
                caller = uris[0] if len(uris) == 1 else None
                outcome = "read_failed"
                status, body = self.respond(conn, caller)
                outcome = json.loads(body)["outcome"] if body else "rejected"
                conn.settimeout(READ_SECONDS)
                conn.sendall(f"HTTP/1.1 {status} \r\nConnection: close\r\nContent-Type: application/json\r\n"
                             f"Content-Length: {len(body)}\r\n\r\n".encode() + body)
        except OSError:
            if status:
                outcome = "reply_lost"
        finally:
            LOG.info("time=%d status=%d outcome=%s caller=%s", time.time(), status, outcome, json.dumps(caller))

    def respond(self, conn, caller):
        # One deadline across headers and body, including clients that drip bytes.
        deadline = time.monotonic() + READ_SECONDS

        def receive(size):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError
            conn.settimeout(remaining)
            chunk = conn.recv(size)
            if not chunk:
                raise ConnectionError
            return chunk

        data = bytearray()
        while b"\r\n\r\n" not in data:
            if len(data) >= HEADER_LIMIT:
                return 431, b""
            data.extend(receive(HEADER_LIMIT - len(data)))
        head, _, body = data.partition(b"\r\n\r\n")
        line, *headers = head.split(b"\r\n")
        parts = line.split(b" ")
        if len(parts) != 3 or parts[2] not in (b"HTTP/1.0", b"HTTP/1.1"):
            return 400, b""
        if parts[1] != contract.PATH.encode():
            return 404, b""
        if parts[0] != b"POST":
            return 405, b""
        length = None
        for header in headers:
            name, colon, value = header.partition(b":")
            if not colon or not re.fullmatch(rb"[A-Za-z0-9_-]+", name) or b"\n" in value or b"\r" in value:
                return 400, b""
            if name.lower() == b"transfer-encoding":
                return 400, b""
            if name.lower() == b"content-length":
                value = value.strip(b" \t")
                if length is not None or not value.isdigit():
                    return 400, b""
                if len(value) > 4 or int(value) > contract.MAX_BODY:
                    return 413, b""
                length = int(value)
        if length is None:
            return 411, b""
        while len(body) < length:
            body.extend(receive(length - len(body)))
        return self.server.receiver.post(caller, bytes(body[:length]))
