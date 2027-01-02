"""Graph writer selection. Configuration contains credential references only."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
from urllib.parse import urlsplit


class RoutingError(RuntimeError):
    """Refuse an ambiguous destination before sending any write."""


def routes():
    path = os.environ.get('CAMAYOC_GRAPH_ROUTES')
    if not path:
        return {}
    try:
        table = json.loads(Path(path).read_text())
        if not isinstance(table, dict):
            raise ValueError()
        for graph, route in table.items():
            if not isinstance(graph, str) or not isinstance(route, dict):
                raise ValueError()
            if set(route) != {'endpoint', 'credential_file'}:
                raise ValueError()
            endpoint = urlsplit(route['endpoint'])
            if (endpoint.scheme not in ('http', 'https') or not endpoint.hostname
                    or endpoint.username or endpoint.password or endpoint.query or endpoint.fragment
                    or not isinstance(route['credential_file'], str) or not route['credential_file']):
                raise ValueError()
        return table
    except (OSError, ValueError, TypeError, KeyError):
        raise RoutingError('invalid graph routes configuration; expected graph -> endpoint and credential_file') from None


def destination(home, path, body):
    """Return endpoint and credential file; reads always stay at home.

    Unscoped SPARQL updates cannot be safely split between independent stores.
    Refuse rather than guessing targets from a regex or partially committing.
    An update whose caller names its one graph goes where that graph's writes go.
    """
    if path in ('/query', '/ask', '/resolve', '/health', '/search', '/search/nodes', '/search_nodes', '/stats',
                '/entity_history'):
        return home, None
    table = routes()
    if not table:
        return home, None
    if path == '/update' and not (body or {}).get('graph'):
        raise RoutingError('SPARQL updates require a single explicit graph write when graph routes are configured; no write sent')
    body = body or {}
    if 'graph' in body and 'graphs' in body:
        raise RoutingError('ambiguous graph batch refused before any write')
    graphs = body.get('graphs', [body.get('graph', 'urn:quipu:graph:root')])
    if not isinstance(graphs, list) or len(graphs) != 1 or not isinstance(graphs[0], str):
        raise RoutingError('mixed graph batch refused before any write; submit one graph per write')
    route = table.get(graphs[0])
    if route:
        return route['endpoint'].rstrip('/'), route['credential_file']
    return home, None


def credential(path):
    try:
        value = Path(path).expanduser().read_text().strip()
        if not value or not re.fullmatch(r'[A-Za-z0-9._~+/=-]+', value):
            raise ValueError()
        return value
    except (OSError, UnicodeError, ValueError):
        raise RoutingError('graph writer credential file is unreadable or malformed; no fallback') from None
