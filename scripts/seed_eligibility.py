"""Default-off counts of work-item text an advisory check COULD be asked about.

Measurement only: no model call, network request, label, refusal or tracker
write. The caller invokes `observe` after its acknowledgement has committed, so
nothing here can change delivery. State holds digests and integers, never text.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unicodedata

#: Same bound and encoding as seed_schedule.request, which this module does not
#: import because that would load the model client. A test holds them equal.
MAX_TEXT_STATE = 2048
#: Bound on every state file written here, as serialized bytes.
MAX_STATE_FILE = 2048
SCHEMA = 'seed-eligibility/v1'
#: Each observation adds one of created, text_changed, baseline, unchanged,
#: oversized, over_limit or hook_error. Only created and text_changed also add
#: eligible or blank. A first sighting above version 1 may be an old
#: item, so it is a baseline and never enters the eligible denominator.
COUNTERS = ('created', 'text_changed', 'baseline', 'unchanged',
            'eligible', 'oversized', 'blank', 'over_limit', 'hook_error')


class OverLimit(ValueError):
    """Serialized state exceeds MAX_STATE_FILE; nothing was written."""


def normalize(text):
    """NFC, LF line ends, no trailing whitespace on a line or at the end."""
    text = unicodedata.normalize('NFC', text).replace('\r\n', '\n').replace('\r', '\n')
    return '\n'.join(line.rstrip() for line in text.split('\n')).rstrip()


def text_digest(title, body):
    pair = json.dumps([normalize(title), normalize(body)], ensure_ascii=False)
    return hashlib.sha256(pair.encode()).hexdigest()


def text_class(title, body):
    """Whether the advisory check would accept this exact, untruncated text."""
    size = len(json.dumps({'title': title, 'body': body}, ensure_ascii=False).encode())
    if size > MAX_TEXT_STATE:
        return 'oversized'
    return 'eligible' if title.strip() else 'blank'


def write_state(path, value):
    """Replace one 0600 state file atomically, or write nothing at all."""
    raw = json.dumps(value, sort_keys=True, separators=(',', ':')).encode()
    if len(raw) > MAX_STATE_FILE:
        raise OverLimit('state exceeds its byte limit')
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix='.tmp-')  # created 0600
    try:
        with os.fdopen(fd, 'wb') as file:
            file.write(raw)
        os.replace(temporary, path)
    except BaseException:
        os.unlink(temporary)
        raise


def read_state(path):
    """The stored state, or None when absent. Anything malformed raises."""
    try:
        with path.open('rb') as file:
            raw = file.read(MAX_STATE_FILE + 1)
    except FileNotFoundError:
        return None
    value = json.loads(raw) if len(raw) <= MAX_STATE_FILE else None
    if not isinstance(value, dict) or value.get('schema') != SCHEMA:
        raise ValueError('eligibility state unproved')
    return value


class Counters:
    """One directory: `counters.json` plus one digest file per in-limit item.

    The caller's existing single-writer lock covers this directory too.
    """

    def __init__(self, directory):
        self.directory = Path(directory)

    def _item_path(self, item):
        return self.directory / (hashlib.sha256(item.encode()).hexdigest() + '.json')

    def _count(self, names):
        path = self.directory / 'counters.json'
        counts = (read_state(path) or {}).get('counts', {})
        counts = {name: counts.get(name, 0) for name in COUNTERS}
        if any(type(value) is not int or value < 0 for value in counts.values()):
            raise ValueError('eligibility counters unproved')
        for name in names:
            counts[name] += 1
        write_state(path, {'schema': SCHEMA, 'counts': counts})

    def _observe(self, item, envelope):
        record = json.loads(envelope['description'])
        title, body, version = record['title'], record['description'], envelope['version']
        classification = text_class(title, body)
        if classification == 'oversized':
            return ('oversized',)
        digest = text_digest(title, body)
        path = self._item_path(item)
        stored = read_state(path)
        digests = [] if stored is None else stored['digests']
        if digest in digests:
            return ('unchanged',)
        try:
            write_state(path, {'schema': SCHEMA, 'digests': [*digests, digest]})
        except OverLimit:
            return ('over_limit',)
        if stored is None and version != 1:
            return ('baseline',)
        return ('created' if stored is None else 'text_changed', classification)

    def observe(self, item, envelope):
        """Count one acknowledged delivery. Never raises an ordinary error.

        Oversized deliveries only increment a total, including on replay.
        For other text, an interruption after storing the digest can lose a count.
        """
        try:
            self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            try:
                names = self._observe(item, envelope)
            except Exception as exc:
                self._report(exc)
                names = ('hook_error',)
            self._count(names)
        except Exception as exc:
            self._report(exc)

    @staticmethod
    def _report(exc):
        # The type only: an exception's text can quote the item's own text.
        print('seed-eligibility: ' + type(exc).__name__, file=sys.stderr)
