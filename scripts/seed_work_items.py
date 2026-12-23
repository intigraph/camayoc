"""Canonical exact-subject Seeds work-item reader (read-only).

The caller supplies ONE deployment-selected protected board. Candidate feeds and
legacy metadata cannot choose authority, override native state, or make a failed
read look like absence. Only the board's fixed, positively proved operations-log
sibling can supply a moved record. No tracker process or local fallback is used.
"""
from __future__ import annotations

import datetime as dt
import seed_reads
import json
import re
from dataclasses import dataclass
from urllib.parse import quote, unquote

SCHEMA = 'https://schema.org/'
SEEDS = 'https://seeds.local/ontology/'
ITEM = 'https://seeds.local/item/'
PRINCIPAL = 'https://seeds.local/principal/'
RDF = 'http://www.w3.org/1999/02/22-rdf-syntax-ns#'
RDFS = 'http://www.w3.org/2000/01/rdf-schema#'
QUECHUA = 'https://scbrown.github.io/quechua/ns#'
PREFIXES = {'schema': SCHEMA, 'seeds': SEEDS, 'rdf': RDF, 'rdfs': RDFS, 'quechua': QUECHUA}
REVIEW_STATES = {'in_review', 'awaiting_acceptance'}
STATES = {'open', 'in_progress', 'blocked', 'deferred', 'closed'} | REVIEW_STATES
MAX_ROWS = 128
MAX_BYTES = 256 * 1024
PROPERTIES = {RDF+'type', RDFS+'label', SCHEMA+'name', SCHEMA+'identifier',
              SCHEMA+'description', SCHEMA+'keywords', SCHEMA+'dateCreated',
              SCHEMA+'dateModified', SCHEMA+'version', SCHEMA+'agent', SCHEMA+'about',
              SEEDS+'status', SEEDS+'priority', SEEDS+'issueType', QUECHUA+'blockedOn',
              SCHEMA+'endTime', SCHEMA+'result'}


class NativeUnknown(ValueError):
    """Unproved native authority; callers must not consult stale legacy state."""


class NativeMissing(NativeUnknown):
    """A complete, untruncated live read returned NO facts for the subject.

    Still UNKNOWN (an archived, unarchived or never-created seed all look like
    this); only a separate positive archive proof may resolve it.
    """


def iri(value: str) -> str:
    if not isinstance(value, str):
        raise NativeUnknown('IRI is not text')
    prefix, separator, suffix = value.partition(':')
    return PREFIXES[prefix]+suffix if separator and prefix in PREFIXES else value


def lexical(value) -> str:
    if isinstance(value, dict) and set(value) <= {'value', 'datatype', 'language', 'lang'}:
        value = value.get('value')
    if isinstance(value, str):
        return value
    raise NativeUnknown('literal has an unsupported representation')


def instant(value: str) -> dt.datetime:
    try:
        value = re.sub(r'\.(\d+)', lambda m: '.'+(m.group(1)+'000000')[:6], value, count=1)
        parsed = dt.datetime.fromisoformat(value.replace('Z', '+00:00'))
        if parsed.tzinfo is None:
            raise ValueError('timezone absent')
        return parsed.astimezone(dt.timezone.utc)
    except (TypeError, ValueError) as exc:
        raise NativeUnknown('native timestamp is not an offset instant') from exc


def item_iri(item_id: str) -> str:
    if not isinstance(item_id, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,127}', item_id):
        raise NativeUnknown('native identifier is not an exact bounded item ID')
    return ITEM+quote(item_id, safe='')


@dataclass(frozen=True)
class Board:
    graph: str
    prefix: str

    def __post_init__(self):
        if (not isinstance(self.graph, str) or not self.graph.startswith(('https://', 'urn:'))
                or any(c in self.graph for c in '<>"{}\\\n\r\t ')
                or not isinstance(self.prefix,str)
                or not re.fullmatch(r'[a-z][a-z0-9_]{0,63}', self.prefix)):
            raise NativeUnknown('board graph and prefix must be explicit safe deployment authority')

    @property
    def operations_graph(self) -> str:
        """The fixed Seeds operations-log sibling, never chosen by a candidate."""
        return self.graph + '#operations-log'

    def subject(self, item_id: str) -> str:
        if not item_id.startswith(self.prefix+'-'):
            raise NativeUnknown('item is outside the selected board prefix')
        return item_iri(item_id)

    @property
    def archive_graph(self) -> str:
        """Seeds' board archive side graph (seeds vocab::archive_graph).

        The archive moves closed seeds past an age cutoff, with their comments,
        out of the live project graph under unchanged IRIs; they are immutable.
        """
        return self.graph + ('-seeds-archive' if '#' in self.graph else '#seeds-archive')


@dataclass(frozen=True)
class Record:
    id: str
    action: str
    graph: str
    version: int
    status: str
    owner: str | None
    created: str
    modified: str
    title: str
    description: str
    labels: tuple[str, ...]
    kind: str
    priority: int
    about: tuple[str, ...]
    blocked_on: tuple[str, ...]
    closed_at: str | None = None
    close_reason: str | None = None

    def tracker_record(self) -> dict:
        return {'id':self.id,'title':self.title,'description':self.description,
                'status':self.status,'assignee':self.owner,'created_at':self.created,
                'updated_at':self.modified,'labels':list(self.labels),'issue_type':self.kind,
                'priority':self.priority,'native_iri':self.action,'source_graph':self.graph,
                'source_version':self.version,'native_about':list(self.about),
                'blocked_on':list(self.blocked_on)}

    def closure_record(self) -> dict:
        """Explicit current-closure projection; never infer a close from modification.

        Older records without a close time remain usable as metadata, but cannot
        supply lifecycle evidence. This proves the hydrated record is closed;
        it is not an event feed or proof of intermediate close/reopen transitions.
        """
        if self.status != 'closed' or self.closed_at is None:
            raise NativeUnknown('native closure requires closed status and stored close time')
        def position(value):
            # instant() compares at Python's microsecond precision. Native
            # timestamps retain nanoseconds: keep the remaining digits too.
            stamp = instant(value)
            fraction = re.search(r'\.(\d+)', value)
            digits = fraction.group(1) if fraction else ''
            if len(digits) > 9:
                raise NativeUnknown('native closure timestamp exceeds nanosecond precision')
            return stamp, int((digits + '0'*9)[:9]) % 1000
        when = position(self.closed_at)
        if not position(self.created) <= when <= position(self.modified):
            raise NativeUnknown('native close time is outside the record history')
        return {**self.tracker_record(), 'closed_at': self.closed_at,
                'close_reason': self.close_reason}


class Reader:
    def __init__(self, post, board: Board):
        self.post = post
        self.board = board
        self.cache = {}  # Only this evaluation/run; no retained stale authority.

    def get(self, item_id: str) -> Record:
        return self._read(item_id, self.board.graph)

    def get_moved(self, item_id: str) -> Record | None:
        """Follow a proven closed operations-log record, preserving board identity.

        Only after a complete missing live read. Positive destination authority
        and a final exact-version/primary-absence control must both hold. Missing
        destination means no move proof; partial/conflicting evidence is UNKNOWN.
        As with archive reads, the logical board/snapshot identity is unchanged.
        """
        try:
            record = self._read(item_id, self.board.operations_graph)
        except NativeMissing:
            return None
        if record.status != 'closed' or record.kind != 'ops':
            raise NativeUnknown('moved record is not a closed operation')
        record.closure_record()  # A complete final record, not a guessed close.
        subject = self.board.subject(item_id)
        query = (f'ASK {{ GRAPH <{self.board.operations_graph}> {{ <{subject}> '
                 f'a <{SCHEMA}Action> ; <{SEEDS}status> "closed" ; '
                 f'<{SEEDS}issueType> "ops" ; <{SCHEMA}version> {record.version} }} '
                 f'FILTER NOT EXISTS {{ GRAPH <{self.board.graph}> {{ <{subject}> ?p ?o }} }} '
                 f'FILTER NOT EXISTS {{ GRAPH <{self.board.archive_graph}> {{ <{subject}> ?ap ?ao }} }} }}')
        response = self.post('/query', {'query': query})
        if seed_reads.owner():
            seed_reads.complete(response)
        if (not isinstance(response, dict) or response.get('truncated', False) is not False
                or response.get('result') is not True):
            raise NativeUnknown('operations-log move control unproved')
        return record

    def get_archived(self, item_id: str) -> Record:
        """Read a seed from the board ARCHIVE graph (aegis-j3q2).

        Only for a seed that archived() has just POSITIVELY proven archived:
        the archive keeps closed seeds immutable under unchanged IRIs, so its
        record is the seed's final authoritative state. It must be closed; any
        other status is not an archived seed and stays NativeUnknown. An empty
        archive read is NativeUnknown, never NativeMissing: absence there is
        not a second chance at a drop.
        """
        try:
            record = self._read(item_id, self.board.archive_graph)
        except NativeMissing as exc:
            raise NativeUnknown('archived record missing from the archive graph') from exc
        if record.status != 'closed':
            raise NativeUnknown('archived record is not closed')
        return record

    def _read(self, item_id: str, graph: str) -> Record:
        subject = self.board.subject(item_id)
        key = (graph, subject)
        if key in self.cache:
            return self.cache[key]
        props = ', '.join('<'+p+'>' for p in sorted(PROPERTIES))
        query = (f'SELECT ?s ?p ?o WHERE {{ GRAPH <{graph}> {{ '
                 f'BIND(<{subject}> AS ?s) <{subject}> ?p ?o . FILTER(?p IN ({props})) '
                 f'}} }} LIMIT {MAX_ROWS+1}')
        try:
            # Prefix compaction is deployment-selected: the same predicate
            # may arrive as quechua:blockedOn or shapes:blockedOn. Request
            # full IRIs so namespace aliases cannot change native authority.
            response = self.post('/query', {'query':query, 'verbose':True})
            if seed_reads.owner():
                seed_reads.checked(response)
            if not isinstance(response, dict) or response.get('truncated') is not False:
                raise NativeUnknown('native read is partial')
            rows = response.get('rows')
            if rows == [] and len(json.dumps(response).encode()) <= MAX_BYTES:
                raise NativeMissing('native record missing from the live board graph')
            if (not isinstance(rows, list) or not 0 < len(rows) <= MAX_ROWS
                    or len(json.dumps(response).encode()) > MAX_BYTES):
                raise NativeUnknown('native record missing, malformed or exceeds read budget')
            values = {}
            for row in rows:
                if (not isinstance(row, dict) or iri(row.get('s')) != subject
                        or iri(row.get('p')) not in PROPERTIES or 'o' not in row):
                    raise NativeUnknown('native response is not the exact requested subject')
                values.setdefault(iri(row['p']), []).append(row['o'])
            record = self._record(item_id, subject, values)
        except NativeUnknown:
            raise
        except (OSError, RuntimeError, ValueError, TypeError, KeyError) as exc:
            raise NativeUnknown('native read failed; no legacy fallback') from exc
        self.cache[key] = record
        return record

    def archived(self, item_id: str) -> bool:
        """POSITIVE proof the seed was archived: True only on one exact answer.

        One bounded ASK: the subject has facts in the board archive graph AND
        none in the live graph (unarchive moves seeds back). An empty or failed
        live read alone is never absence; anything but an untruncated boolean
        true is False, and the caller keeps its NativeUnknown.
        """
        subject = self.board.subject(item_id)
        query = (f'ASK {{ GRAPH <{self.board.archive_graph}> {{ <{subject}> ?p ?o }} '
                 f'FILTER NOT EXISTS {{ GRAPH <{self.board.graph}> {{ <{subject}> ?q ?v }} }} }}')
        response = self.post('/query', {'query': query})
        if seed_reads.owner():
            seed_reads.complete(response)
        return (isinstance(response, dict) and response.get('truncated', False) is False
                and response.get('result') is True)

    def _record(self, item_id, subject, values):
        def one(prop, *, optional=False):
            found = values.get(prop, [])
            if optional and not found:
                return None
            if len(found) != 1:
                raise NativeUnknown('native field absent or conflicting: '+prop)
            return found[0]
        def text(prop, *, optional=False):
            value = one(prop, optional=optional)
            return lexical(value) if value is not None else None
        def integer(prop):
            raw = one(prop)
            if isinstance(raw, dict): raw = raw.get('value')
            if isinstance(raw, bool) or not re.fullmatch(r'\d+', str(raw)):
                raise NativeUnknown('native numeric field invalid')
            return int(raw)
        if SCHEMA+'Action' not in {iri(t) for t in values.get(RDF+'type', [])}:
            raise NativeUnknown('native record is not directly typed Action')
        if text(SCHEMA+'identifier') != item_id:
            raise NativeUnknown('native stored ID differs from requested ID')
        status = text(SEEDS+'status')
        if status not in STATES:
            raise NativeUnknown('native status is unknown or conflicting')
        modified, created = text(SCHEMA+'dateModified'), text(SCHEMA+'dateCreated')
        if instant(modified) < instant(created):
            raise NativeUnknown('native version dates conflict')
        version, priority = integer(SCHEMA+'version'), integer(SEEDS+'priority')
        if version < 1 or priority > 4:
            raise NativeUnknown('native version or priority outside domain')
        title = text(SCHEMA+'name')
        label = text(RDFS+'label', optional=True)
        if not title or (label is not None and label != title):
            raise NativeUnknown('native title absent or conflicting')
        owner = one(SCHEMA+'agent', optional=True)
        if owner is not None:
            owner = iri(owner)
            if not owner.startswith(PRINCIPAL) or not owner[len(PRINCIPAL):]:
                raise NativeUnknown('native owner is not an exact principal IRI')
            owner = unquote(owner[len(PRINCIPAL):])
        about = tuple(sorted({iri(v) for v in values.get(SCHEMA+'about', [])}))
        if any(not v.startswith(('http://','https://','urn:')) or any(c in v for c in '<>"{}\\\n\r\t ') for v in about):
            raise NativeUnknown('native about target is not an explicit safe IRI')
        blockers = []
        for value in values.get(QUECHUA+'blockedOn', []):
            target = iri(value)
            if not target.startswith(ITEM):
                raise NativeUnknown('native blocker is not an exact item IRI')
            blocker = unquote(target[len(ITEM):])
            if self.board.subject(blocker) != target:
                raise NativeUnknown('native blocker identity is ambiguous')
            blockers.append(blocker)
        # The BOARD graph is the record's identity even when read from the
        # archive or operations log: moved seeds keep their IRIs, and the projection snapshot
        # is keyed on (graph, id), so an archive-graph identity would fork a
        # second snapshot beside the stale one instead of replacing it.
        return Record(item_id,subject,self.board.graph,version,status,owner,created,modified,
                      title,text(SCHEMA+'description',optional=True) or '',
                      tuple(sorted({lexical(v) for v in values.get(SCHEMA+'keywords',[])})),
                      text(SEEDS+'issueType'),priority,about,tuple(sorted(set(blockers))),
                      text(SCHEMA+'endTime',optional=True),
                      text(SCHEMA+'result',optional=True))


AUTHORITY_FILE = '/etc/camayoc/tracker-authority.json'


def from_authority(post, authority: dict, *, server: str) -> Reader:
    """Consume the protected selector's deployment projection, not a selector.

    The neutral wrapper supplies this directly; the service receives the same
    projection through reviewed IaC. Ambient backend/graph choices are ignored.
    """
    from urllib.parse import urlsplit
    fields = {'format','backend','server','graph','prefix'}
    if (not isinstance(authority,dict) or set(authority) != fields
            or authority['format'] != 'camayoc-tracker-authority-v1'
            or authority['backend'] != 'seeds'):
        raise NativeUnknown('native authority projection missing or is not Seeds')
    try:
        selected = authority['server'].rstrip('/')
        url = urlsplit(selected)
        if (url.scheme not in ('http','https') or not url.hostname or url.username
                or url.password or url.query or url.fragment or selected != server.rstrip('/')):
            raise ValueError('peer mismatch')
    except (AttributeError, TypeError, ValueError) as exc:
        raise NativeUnknown('native authority endpoint differs from selected transport') from exc
    return Reader(post, Board(authority['graph'],authority['prefix']))


def deployed_reader(post) -> Reader:
    """Root-owned projected authority. Missing configuration fails closed.

    There is no invocation/env path override or default board here. Tests and
    other explicit consumers use from_authority instead of weakening this path.
    """
    import os
    import stat
    from pathlib import Path
    import planes
    path=Path(AUTHORITY_FILE)
    try:
        info=path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022 or info.st_size > 4096:
            raise NativeUnknown('deployed authority is not a protected bounded regular file')
        with path.open() as handle:
            profile=json.load(handle)
    except (OSError, ValueError) as exc:
        raise NativeUnknown('deployed native authority is missing or unreadable') from exc
    return from_authority(post,profile,server=planes.SERVER)
