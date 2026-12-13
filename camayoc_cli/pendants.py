"""Read-only command adapters and pendant materialization for public domains."""
from __future__ import annotations

import http.client
import json
from urllib.parse import urlsplit

from . import memory, quipu


def _post(url, payload, headers):
    """One JSON POST to the configured host, without redirects or ambient auth."""
    target = urlsplit(url)
    if target.username is not None or target.fragment or not target.hostname:
        raise ValueError('invalid endpoint')
    if target.scheme == 'https':
        transport = http.client.HTTPSConnection
    elif target.scheme == 'http' and target.hostname in ('127.0.0.1', '::1'):
        transport = http.client.HTTPConnection
    else:
        raise ValueError('HTTPS or loopback required')
    conn = transport(target.hostname, target.port, timeout=15)
    try:
        path = target.path or '/'
        if target.query:
            path += '?' + target.query
        conn.request('POST', path, json.dumps(payload), {'Content-Type': 'application/json', **headers})
        response = conn.getresponse()
        if not 200 <= response.status < 300:
            raise ValueError('endpoint refused')
        body = response.read(4_194_305)
        if len(body) > 4_194_304:
            raise ValueError('response too large')
        return json.loads(body) if body else None, response.getheader('Mcp-Session-Id')
    finally:
        conn.close()


def _mcp(url, tool, arguments):
    """Streamable HTTP with JSON responses, one initialized session per call."""
    from .mcp import PROTOCOL
    headers = {'Accept': 'application/json, text/event-stream'}

    def request(method, params, mid):
        message = {'jsonrpc': '2.0', 'method': method, 'params': params}
        if mid is not None:
            message['id'] = mid
        reply, session = _post(url, message, headers)
        if method == 'initialize' and session:
            headers['Mcp-Session-Id'] = session
        if mid is None:
            return
        if not isinstance(reply, dict) or reply.get('id') != mid or reply.get('jsonrpc') != '2.0' or 'error' in reply:
            raise ValueError('MCP request failed')
        return reply['result']

    info = request('initialize', {'protocolVersion': PROTOCOL, 'capabilities': {},
                                  'clientInfo': {'name': 'camayoc', 'version': '1'}}, 1)
    if info['protocolVersion'] != PROTOCOL or 'tools' not in info['capabilities']:
        raise ValueError('MCP tool protocol unavailable')
    headers['MCP-Protocol-Version'] = PROTOCOL
    request('notifications/initialized', {}, None)
    result = request('tools/call', {'name': tool, 'arguments': arguments}, 2)
    if result.get('isError') or not isinstance(result.get('content'), list):
        raise ValueError('MCP tool refused')
    return result


def _neighbours(client, query, limit):
    hits = client.search(query, limit=limit, verbose=True)
    seeds = sorted({row['entity'] for row in hits['results'][:limit]})
    if not seeds:
        return {'search': hits, 'neighbours': []}
    values = ' '.join(memory.iri_ref(seed) for seed in seeds)
    rows = client.query(
        'SELECT DISTINCT ?s ?o WHERE { VALUES ?seed { ' + values + ' } '
        '{ ?seed ?p ?o . BIND(?seed AS ?s) } UNION { ?s ?p ?seed . BIND(?seed AS ?o) } '
        'FILTER(isIRI(?s) && isIRI(?o)) } ORDER BY ?s ?o LIMIT 1001', require_complete=True)
    if len(rows) > 1000:
        raise ValueError('neighbourhood exceeds bound')
    edges = {node: set() for node in seeds}
    for row in rows:
        edges.setdefault(row['s'], set()).add(row['o'])
        edges.setdefault(row['o'], set())
    # Directed PageRank with uniform teleportation and dangling mass.
    n = len(edges)
    ranks = dict.fromkeys(edges, 1 / n)
    for _ in range(50):
        dangling = sum(ranks[k] for k in edges if not edges[k])
        updated = dict.fromkeys(edges, (0.15 + 0.85 * dangling) / n)
        for node, targets in edges.items():
            for target in targets:
                updated[target] += 0.85 * ranks[node] / len(targets)
        ranks = updated
    ordered = sorted(edges.keys() - set(seeds), key=lambda k: (-ranks[k], k))
    return {'search': hits, 'neighbours': [{'entity': k, 'pagerank': ranks[k]} for k in ordered[:limit]]}


def call(command, arguments, config):
    """A host must explicitly enable each outbound command."""
    try:
        if config.get('enabled') is not True:
            raise ValueError('command disabled')
        recipe = command['recipe'] if command['runsVia'] == 'pendant' else command
        kind = recipe.get('kind') if command['runsVia'] == 'pendant' else command['runsVia']
        args = {k: v for k, v in arguments.items() if v is not None}
        if kind == 'http':
            result, _ = _post(config['url'], args, {})
        elif kind in ('mcp', 'bobbin-bundle'):
            result = _mcp(config['url'], recipe['tool'], args)
        elif kind == 'stored-query':
            result = quipu.Client().ask(recipe['query'], args)
        elif kind == 'construct':
            result = quipu.Client().construct(recipe['sparql'])
        elif kind == 'search-neighbours':
            limit = recipe.get('limit', 10)
            if not 1 <= limit <= 50:
                raise ValueError('invalid limit')
            result = _neighbours(quipu.Client(), args['query'], limit)
        elif kind == 'memory-recall':
            return memory.recall(recipe['entity'], args)
        else:
            raise ValueError('unsupported recipe')
        return memory.Outcome(0, [json.dumps(result, sort_keys=True)], {'result': result})
    except (KeyError, ValueError, TypeError, AttributeError, OSError, http.client.HTTPException, quipu.QuipuError):
        return memory.Outcome(2, ['REFUSED: check command configuration, parameters and service availability'])
