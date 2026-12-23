"""Parent half: what Camayoc would call. Not wired into any command."""
import json
import math
from pathlib import Path
import signal
import subprocess
import sys

CHILD = Path(__file__).with_name('child.py')


def run(source, params, pendant, declaration, timeout=2.0, memory=512 * 1024 * 1024):
    """Run one body. The parent never parses it; an odd ending is never `ok`."""
    request = json.dumps({
        'source': source, 'params': params, 'pendant': pendant, 'declaration': declaration,
        'memory': memory, 'seconds': math.ceil(timeout) + 1})
    try:
        # The environment is empty but for a fixed hash seed, so set order repeats.
        done = subprocess.run(
            [sys.executable, '-S', '-s', '-B', str(CHILD)], input=request.encode(),
            capture_output=True, timeout=timeout, env={'PYTHONHASHSEED': '0'}, cwd='/')
    except subprocess.TimeoutExpired:
        return {'status': 'timeout', 'reason': f'over {timeout}s'}
    if done.returncode < 0:
        return {'status': 'killed', 'reason': signal.Signals(-done.returncode).name}
    if done.returncode:
        return {'status': 'unavailable', 'reason': 'the child could not start or confine itself'}
    return json.loads(done.stdout)


if __name__ == '__main__':
    here = Path(__file__).parent
    case = json.loads((here / 'case.json').read_text())
    outcome = run((here / 'link_commits.py').read_text(), **case)
    print(json.dumps(outcome, sort_keys=True, separators=(',', ':')))
