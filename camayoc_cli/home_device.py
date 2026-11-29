"""Optional host recipe helpers for SmartCast, Plex sessions and macOS speech.

Invoked only by explicitly installed host-local external-cli argv recipes.
"""
from __future__ import annotations
import argparse
import functools
import http.server
import json
import os
from pathlib import Path
import ssl
import subprocess
import tempfile
import threading
import urllib.request


def request(url, headers, body=None, insecure=False):
    req = urllib.request.Request(url, headers=headers, data=None if body is None else json.dumps(body).encode(),
                                 method='GET' if body is None else 'PUT')
    context = ssl._create_unverified_context() if insecure else None
    with urllib.request.urlopen(req, timeout=15, context=context) as response:
        return json.load(response)


def tv_input(host, value):
    # Host and port are local config, never interpolated into a shell.
    if any(c in host for c in '/?#@'):
        raise ValueError('expected host:port')
    url = 'https://' + host + '/menu_native/dynamic/tv_settings/devices/current_input'
    headers = {'AUTH': os.environ['TV_TOKEN'], 'Content-Type': 'application/json'}
    current = request(url, headers, insecure=True)['ITEMS'][0]
    previous = current['VALUE']
    print(json.dumps({'previous_input': previous}), flush=True)
    result = request(url, headers, {'REQUEST':'MODIFY', 'VALUE':value, 'HASHVAL':current['HASHVAL']}, insecure=True)
    if result.get('STATUS', {}).get('RESULT') != 'SUCCESS':
        raise ValueError('TV refused input change')
    return previous


def sessions():
    print(json.dumps(request(os.environ['PLEX_URL'].rstrip('/')+'/status/sessions',
                             {'X-Plex-Token':os.environ['PLEX_TOKEN'], 'Accept':'application/json'})))


def speak(text, device, host, catt, say, afconvert):
    if any(c in host for c in '/?#@:'):
        raise ValueError('expected reachable LAN host name')
    with tempfile.TemporaryDirectory() as folder:
        source, clip = str(Path(folder)/'speech.aiff'), str(Path(folder)/'speech.m4a')
        subprocess.run([say, '-o', source, '--', text], check=True, timeout=30)
        subprocess.run([afconvert, '-f', 'm4af', '-d', 'aac', source, clip], check=True, timeout=30)
        handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=folder)
        server = http.server.ThreadingHTTPServer(('', 0), handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            subprocess.run([catt, '-d', device, 'cast', f'http://{host}:{server.server_port}/speech.m4a'], check=True, timeout=60)
            # Keep the clip available while the receiver fetches/plays it.
            threading.Event().wait(45)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='verb', required=True)
    tv = sub.add_parser('tv-input')
    tv.add_argument('host')
    tv.add_argument('input')
    sub.add_parser('sessions')
    speech = sub.add_parser('speak')
    for key in ('text', 'device', 'host', 'catt', 'say', 'afconvert'):
        speech.add_argument(key)
    args = vars(parser.parse_args())
    verb = args.pop('verb')
    try:
        {'tv-input':tv_input, 'sessions':sessions, 'speak':speak}[verb](**args)
    except Exception:
        # Network libraries may include secret headers in error objects.
        print('home helper failed; inspect host-local device state')
        return 2
    return 0

if __name__ == '__main__':
    raise SystemExit(main())
