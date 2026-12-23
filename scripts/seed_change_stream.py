"""One bounded native change subscription; SQLite stays on its owner thread.

The deployment supplies an existing journal and independently verified store
identity. This transport never bootstraps, resets, polls, or projects RDF.
"""
from __future__ import annotations

import http.client
import json
import queue
import threading
import time
import urllib.parse
import urllib.request

import change_frames
import seed_reads
import seed_change_custody as custody


def admitted_page(page, identity):
    """Materialize only inside the existing native custody budget, never widen it."""
    if (not isinstance(identity, dict) or set(identity) != {'store_id', 'log_epoch'}
            or any(not isinstance(v, str) or not v for v in identity.values())
            or not isinstance(page, dict) or page.get('capture') != 'old_and_new_values'
            or not isinstance(page.get('source'), dict)
            or any(page['source'].get(k) != v for k, v in identity.items())):
        raise custody.CustodyUnknown('stream source identity or capture changed')
    records = page.get('records')
    if not isinstance(records, (list, change_frames.StagedRecords)):
        raise custody.CustodyUnknown('stream records malformed')
    if len(records) > custody.MAX_RECORDS:
        raise custody.CustodyUnknown('whole transaction exceeds native custody budget')
    rows, size = [], 0
    for row in records:
        size += len(json.dumps(row).encode())
        if size > custody.FEED_MAX_BYTES:
            raise custody.CustodyUnknown('whole transaction exceeds native custody budget')
        rows.append(row)
    out = {**page, 'records': rows}
    if len(json.dumps(out).encode()) > custody.FEED_MAX_BYTES:
        raise custody.CustodyUnknown('whole transaction exceeds native custody budget')
    return out


class Subscription:
    route = None

    def __init__(self, server, graph, cursor, identity, headers, *, carried=False):
        if (not isinstance(identity, dict) or set(identity) != {'store_id', 'log_epoch'}
                or any(not isinstance(v, str) or not v for v in identity.values())):
            raise custody.CustodyUnknown('explicit verified stream identity required')
        if type(cursor) is not int or not 0 <= cursor <= change_frames.MAX_CURSOR:
            raise custody.CustodyUnknown('existing durable cursor required')
        self.route = seed_reads.owner(graph)
        if self.route and identity != seed_reads.identity(self.route):
            raise custody.CustodyUnknown('wrong subscription owner')
        self.server, self.graph, self.cursor = server, graph, cursor
        self.identity, self.headers = dict(identity), dict(headers)
        self.pending = queue.Queue(maxsize=1)
        self.stop = threading.Event()
        self.connected = False
        # Identity confirmed by an admitted transaction on this connection.
        self.observed = False
        # A planned restart against the same, still-running server process that
        # last confirmed this identity: holds only until the first frame or
        # the first error, whichever comes first, and never comes back.
        self.carried = carried is True and not self.route
        self.errors = 0
        self.thread = threading.Thread(target=self._read, daemon=True)
        self.thread.start()

    def _read(self):
        backoff = 1
        while not self.stop.is_set():
            try:
                query = urllib.parse.urlencode({'since': self.cursor, 'graph': self.graph})
                req = seed_reads.feed_request(self.route, self.server, '/changes/stream?' + query,
                    headers={**self.headers, 'Accept': 'text/event-stream',
                             'Last-Event-ID': str(self.cursor)})
                with urllib.request.urlopen(req, timeout=45) as response:
                    if response.headers.get_content_type() != 'text/event-stream':
                        raise custody.CustodyUnknown('stream content type refused')
                    self.connected = True
                    for stream_id, raw in change_frames.frames(response, max_transaction_bytes=custody.FEED_MAX_BYTES):
                        try:
                            page = admitted_page(raw, self.identity)
                            if self.route:
                                seed_reads.verify_page(page, self.route, self.cursor)
                            self.observed = True
                            if (type(stream_id) is not int or stream_id <= self.cursor
                                    or page.get('next_tx') != stream_id):
                                raise custody.CustodyUnknown('stream transaction boundary refused')
                            done = threading.Event()
                            self.pending.put((stream_id, page, done), timeout=45)
                            while not done.wait(1):
                                if self.stop.is_set():
                                    return
                            if self.cursor != stream_id:
                                raise custody.CustodyUnknown('candidate custody not committed')
                            backoff = 1
                        finally:
                            if isinstance(raw.get('records'), change_frames.StagedRecords):
                                raw['records'].close()
                raise custody.CustodyUnknown('stream disconnected')
            except Exception:
                # Never retain transport exception text: it may contain authority.
                self.connected = False
                self.observed = self.carried = False
                self.errors += 1
                if self.stop.wait(backoff):
                    return
                backoff = min(60, backoff * 2)

    @property
    def source_carried(self):
        """Verified only by the carried prior state, not by a frame here."""
        return self.carried and not self.observed and self.connected and self.errors == 0

    probe_thread = None
    proof_cursor = None

    def _verify_idle_start(self):
        """Ask once for an empty page at our cursor, never consume it as data."""
        if self.probe_thread is not None or self.errors or not self.connected or self.source_verified:
            return
        # Socket timeouts bound individual reads only. Give a fast proof a
        # chance before the first receipt, but never wait again on a slow GET.
        self.probe_thread = threading.Thread(target=self._probe, args=(self.cursor,), daemon=True)
        self.probe_thread.start()
        self.probe_thread.join(timeout=1)

    def _probe(self, cursor):
        query = urllib.parse.urlencode(dict(since=cursor, graph=self.graph, limit=1,
                                            capture='old_and_new_values'))
        try:
            request = seed_reads.feed_request(self.route, self.server, '/changes?' + query, self.headers)
            with urllib.request.urlopen(request, timeout=10) as response:
                if (response.status != 200 or response.geturl() != request.full_url
                        or response.headers.get_content_type() != 'application/json'):
                    return
                raw = response.read(custody.FEED_MAX_BYTES + 1)
            if len(raw) > custody.FEED_MAX_BYTES:
                return
            page = admitted_page(json.loads(raw), self.identity)
            if self.route:
                seed_reads.verify_page(page, self.route, cursor)
            if (page['records'] == [] and page.get('truncated', False) is False
                    and custody.integer(page.get('since')) == cursor
                    and custody.integer(page.get('next_tx')) == cursor
                    and cursor <= custody.integer(page.get('watermark_tx')) <= change_frames.MAX_CURSOR):
                self.proof_cursor = cursor
        except (OSError, http.client.HTTPException, ValueError, RuntimeError):
            # The stream can still prove itself with a transaction.
            return

    @property
    def source_probed(self):
        # A disconnect during the GET also invalidates its result.
        return (self.proof_cursor == self.cursor and self.connected and not self.observed
                and self.errors == 0 and not self.stop.is_set())

    @property
    def source_verified(self):
        return self.connected and (self.observed or self.source_carried or self.source_probed)

    # A complete transaction that did not fit pending custody. While it is held
    # the reader stays blocked on its acknowledgement, so no later transaction
    # is read (backpressure) and this one is neither dropped nor reordered.
    held = None
    held_since = None  # time.monotonic() when the current hold began.

    @property
    def paused(self):
        return self.held is not None

    @property
    def paused_seconds(self):
        """How long admission has been paused; 0 while it is not."""
        if self.held is None or self.held_since is None:
            return 0
        return max(0, time.monotonic() - self.held_since)

    def retain_one(self, journal, timeout=1):
        if self.held is not None:
            stream_id, page, done = self.held
        else:
            try:
                stream_id, page, done = self.pending.get(timeout=timeout)
            except queue.Empty:
                self._verify_idle_start()
                return False
        release = True
        try:
            if journal.cursor != self.cursor:
                raise custody.CustodyUnknown('concurrent candidate cursor changed')
            # A transaction with more distinct items than all of custody can
            # never fit, however much drains: refuse it now, before any write,
            # rather than pausing until custody is empty and refusing then.
            _, items = custody.candidates(page, journal.board, journal.cursor)
            if len(items) > custody.MAX_PENDING:
                raise custody.CustodyFull('pending custody is full; keep prior cursor')
            try:
                journal.retain(page)
            except custody.CustodyFull:
                # Pause admission only while effect ticks can drain something;
                # a transaction larger than all of custody stays a refusal.
                if journal.next() is None:
                    raise
                if self.held is None:
                    self.held_since = time.monotonic()
                self.held, release = (stream_id, page, done), False
                time.sleep(timeout)  # Same pacing as an idle queue wait.
                return False
            if journal.cursor != stream_id:
                raise custody.CustodyUnknown('candidate transaction not retained')
            self.cursor = stream_id  # Only after atomic candidate+cursor commit.
            return True
        finally:
            if release:
                self.held = self.held_since = None
                done.set()

    def close(self):
        self.stop.set()
