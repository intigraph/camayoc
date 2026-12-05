"""Resolve query defaults for source bootstrap using the installed CLI helper."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from camayoc_cli.query_manifest import COST_QUERIES, planes, resolve

if __name__ == '__main__':
    print(json.dumps(resolve(json.loads(Path(sys.argv[1]).read_text()))))
