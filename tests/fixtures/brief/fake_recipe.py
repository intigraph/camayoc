"""Offline pin recipe: records executions and prints synthetic evidence."""
import json
from pathlib import Path
import sys

counter = Path(sys.argv[1])
counter.write_text(counter.read_text() + sys.argv[2] + '\n' if counter.exists() else sys.argv[2] + '\n')
print(sys.argv[3] if len(sys.argv) > 3 else json.dumps({
    'pinSha': 'a' * 40, 'artifactSha256': 'b' * 64,
    'stagingPath': '/synthetic/staging', 'rehearsalRun': 'synthetic-run',
}))
