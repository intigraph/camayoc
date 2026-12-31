"""Synthetic frozen entry point with a small file store."""
import json
import os
from pathlib import Path
import sys
from unittest.mock import Mock

from camayoc_cli import cli, desktop, memory


def trace(event):
    with Path('events').open('a') as stream:
        print(event, file=stream)


def load():
    return json.loads(database.read_text()) if database.exists() else {}


def record(entity, values, **kwargs):
    trace('record')
    rows = load()
    if values['topic'] in rows:
        raise AssertionError('Duplicate topic')
    row = {'iri': f"urn:test:{entity}:{values['topic']}", 'entity': entity, 'topic': values['topic'],
           'body': values.get('chose') or values.get('prefers'), 'person': values.get('person')}
    database.write_text(json.dumps({**rows, row['topic']: row}))
    return memory.Outcome(0, [], {'iri': row['iri'], 'status': 'recorded'})


def recall(entity, filters, **kwargs):
    trace('recall')
    rows = [row for row in load().values() if row['entity'] == entity
            and all(row[name] == value for name, value in filters.items() if value)]
    return memory.Outcome(0, [row['body'] for row in rows], {'rows': rows})


sys.executable = str(Path(__file__).resolve())
sys.frozen = True
if sys.argv[1:] == ['desktop-mcp']:
    assert Path.home() == Path.cwd() / 'Zoë 記憶'
    assert os.environ['PATH'] == '/usr/bin:/bin'
    assert 'QUIPU_SERVER' not in os.environ
    database = desktop.state_directory() / 'store.db'
    trace('restart' if database.exists() else 'first launch')
    desktop.initialize.run = Mock()
    desktop.quipu.Client = Mock()
    memory.add_topic = Mock(return_value=memory.Outcome(0))
    memory.record_or_queue = record
    memory.recall = recall

sys.exit(cli.main())
