"""Synthetic frozen entry point with a single-decision file store."""
import json
import os
from pathlib import Path
import sys
from unittest.mock import Mock

from camayoc_cli import cli, desktop, memory


def trace(event):
    with Path('events').open('a') as stream:
        print(event, file=stream)


def record(entity, values, **kwargs):
    trace('record')
    with database.open('x') as stream:
        json.dump({values['topic']: values['chose']}, stream)
    return memory.Outcome(0)


def recall(entity, filters, **kwargs):
    trace('recall')
    return memory.Outcome(0, [json.loads(database.read_text())[filters['topic']]])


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
