"""Whether a process still runs, for the suites that end processes with signals (POSIX)."""
import os
import subprocess
import time


def alive(pid):
    """Whether `pid` still runs. A zombie has ended."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    state = subprocess.run(['ps', '-o', 'stat=', '-p', str(pid)], capture_output=True, text=True).stdout
    return bool(state.strip()) and not state.strip().startswith('Z')


def gone(pid, seconds=8):
    deadline = time.monotonic() + seconds
    while alive(pid):
        if time.monotonic() > deadline:
            return False
        time.sleep(0.05)
    return True


def find(*parts):
    """The ids of running processes whose command line holds every one of `parts`."""
    listing = subprocess.run(['ps', '-axww', '-o', 'pid=,args='], capture_output=True, text=True, check=True).stdout
    rows = (line.split(None, 1) for line in listing.splitlines())
    return [int(row[0]) for row in rows
            if len(row) == 2 and all(p in row[1] for p in parts) and alive(int(row[0]))]
