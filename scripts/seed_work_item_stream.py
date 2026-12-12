"""Persistent transport for native metadata ingress, using existing durable custody.

No new enrollment, cursor bootstrap, scheduler or production activation here.
"""
from __future__ import annotations

import fcntl
import json
import math
import sqlite3
import sys
import time

import planes
import seed_change_custody as custody
import seed_change_stream
import seed_work_item_sync as sync
import seed_work_items as native
import sync_work_items as driver


def inputs(args):
    if getattr(args, 'initial_tx', None) is not None:
        raise custody.CustodyUnknown('stream cannot initialize or reset custody')
    if not args.state.is_file() or args.state.suffix != '.sqlite3':
        raise custody.CustodyUnknown('stream needs existing native custody; no bootstrap')
    raw = sys.stdin.buffer.read(4097)
    if len(raw) > 4096:
        raise native.NativeUnknown('authority projection exceeds budget')
    reader = native.from_authority(lambda *args: None, json.loads(raw), server=planes.SERVER)
    with args.stream_identity.open('rb') as file:
        raw = file.read(4097)
    if len(raw) > 4096:
        raise custody.CustodyUnknown('stream identity exceeds budget')
    return reader, json.loads(raw)


def bind(args):
    reader, identity = inputs(args)
    with args.state.with_suffix('.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        journal = custody.Journal(args.state, reader.board, server=planes.SERVER)
        try:
            journal.bind_stream_source(identity, args.expected_stream_cursor)
            print(json.dumps({'status': 'BOUND', 'cursor': journal.cursor}))
        finally:
            journal.db.close()
    return 0


def run(args):
    reader, identity = inputs(args)
    with args.state.with_suffix('.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        journal = custody.Journal(args.state, reader.board, server=planes.SERVER)
        stream = None
        try:
            journal.verify_stream_source(identity)
            last_success, previous_attempt = None, 0
            receipt_path = args.state.with_suffix('.receipt.json')
            if receipt_path.exists():
                previous = json.loads(receipt_path.read_text())
                previous_attempt = previous['attempted_at']
                last_success = previous.get('last_success_at')
                for value in (previous_attempt, last_success):
                    if value is not None and (type(value) not in (int, float)
                                             or not math.isfinite(value) or value < 0):
                        raise custody.CustodyUnknown('prior receipt clock unproved')
            headers = {'X-Quipu-Client': 'camayoc-ingress',
                       **planes.provenance_headers('camayoc-ingress')}
            token = planes.auth_token()
            if token:
                headers['Authorization'] = 'Bearer ' + token
            stream = seed_change_stream.Subscription(planes.SERVER, reader.board.graph,
                                                    journal.cursor, identity, headers)
            get = sync.server_get(planes.SERVER)
            def process_start():
                # aegis-moy: a quipu restart forgets in-flight write_ids.
                return sync.receiving_process_start(get)
            def post(endpoint, body, **kwargs):
                return planes._post(endpoint, body, client='camayoc-ingress', operation='reconcile', **kwargs)
            while True:
                # Commit candidates without waiting for the next effect tick.
                # Backpressure remains one complete transaction and MAX_PENDING:
                # at full custody the transaction is held (intake paused, prior
                # cursor kept) and the loop still reaches the drain tick below.
                stream.retain_one(journal)
                now = time.time()
                if now < previous_attempt + driver.INTERVAL:
                    continue
                if stream.connected and stream.source_verified:
                    receipt = sync.tick(reader, journal, post, changes=None,
                                        plane=planes.plane_for('observed'), actor=args.actor, completion=True,
                                        process_start=process_start)
                else:
                    receipt = {'status':'UNKNOWN','writes':0,'requests':0,'verified':0,
                               'backlog':-1,'retired_effects':-1,'indeterminate':-1,'moved_verified':0}
                    try:
                        receipt.update(cursor=journal.cursor,backlog=journal.backlog_count(),
                                       retired_effects=journal.retired_count(),indeterminate=journal.prepared_count())
                    except (sqlite3.Error,custody.CustodyUnknown) as exc:
                        receipt['custody_error']=type(exc).__name__
                receipt.update(stream_connected=int(stream.connected), stream_errors=stream.errors,
                               stream_source_verified=int(stream.source_verified),
                               stream_admission_paused=int(stream.paused),
                               stream_admission_paused_seconds=round(stream.paused_seconds, 3))
                if not stream.connected or not stream.source_verified:
                    receipt.update(status='UNKNOWN', feed_error='StreamUnverified')
                if receipt['status'] == 'OK':
                    last_success = now
                driver.save(receipt_path, {'attempted_at': now, 'last_success_at': last_success, **receipt})
                code = driver.publish_native_receipt(args, receipt, now, last_success, reader.board.graph)
                if code and receipt['status'] == 'OK':
                    return code  # A failed status publication is not success.
                previous_attempt = now  # Preserve the existing per-minute effect budget.
        finally:
            if stream is not None:
                stream.close()
            journal.db.close()
