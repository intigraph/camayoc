"""Opt-in Seeds reader routing. Central SPARQL and owner-local feeds are distinct."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
from urllib.parse import urlsplit


def iri(value):
    if not isinstance(value, str) or not re.fullmatch(r'(?:https?://|urn:)[^\s<>"{}|^\x60\\]+', value):
        raise ValueError('unsafe dataset IRI')
    return value


def owner(graph=None):
    raw = os.environ.get('CAMAYOC_SEEDS_OWNER')
    if raw is None:
        return None
    route = json.loads(raw)
    if (not isinstance(route, dict)
            or set(route) != {'graph', 'endpoint', 'credential_file', 'store_id', 'log_epoch'}
            or any(not isinstance(v, str) or not v.strip() for v in route.values())):
        raise ValueError('incomplete Seeds owner')
    endpoint = urlsplit(route['endpoint'])
    if (endpoint.scheme not in ('https', 'http') or not endpoint.hostname
            or endpoint.username is not None or endpoint.password is not None
            or endpoint.path not in ('', '/') or endpoint.query or endpoint.fragment):
        raise ValueError('expected owner origin')
    board = iri(route['graph'])
    if graph is not None and board != graph:
        raise ValueError('feed outside configured Seeds board')
    return route


def identity(route):
    return {key: route[key] for key in ('store_id', 'log_epoch')}


def complete(result):
    if (not isinstance(result, dict) or 'error' in result
            or result.get('status', 'OK') != 'OK'
            or result.get('outcome', 'complete') != 'complete'
            or result.get('state', 'OK') not in ('OK', 'COMPLETE')
            or result.get('complete', True) is not True
            or result.get('refused', False) is not False
            or result.get('partial', False) is not False
            or result.get('truncated', False) is not False):
        raise ValueError('Seeds read refused or incomplete')
    return result


def checked(result):
    complete(result)
    rows = result.get('rows')
    if (not isinstance(rows, list) or result.get('truncated') is not False
            or any(not isinstance(row, dict) for row in rows)
            or ('count' in result and (type(result['count']) is not int or result['count'] != len(rows)))):
        raise ValueError('unproved Seeds result')
    return result


def select_body(query, graph=None):
    """Only generated SELECTs with a fixed WHERE separator enter this adapter."""
    if graph is None:
        return {'query': query}
    if not owner():
        return {'query': query, 'graph': graph}
    head, separator, tail = query.partition(' WHERE ')
    if not separator or not head.startswith('SELECT ') or ' FROM ' in head:
        raise ValueError('unexpected dataset selector')
    return {'query': f'{head} FROM <{iri(graph)}> WHERE {tail}'}


def select(post, query, graph=None):
    route = owner()
    result = post('/query', select_body(query, graph))
    return checked(result) if route else complete(result)


def named(post, name, **params):
    """Execute the two board templates through the composed dispatcher."""
    route = owner()
    if not route:
        return complete(post('/ask', {'name': name, 'params': params}))
    required = {'camayoc_planned_actions': {'board', 'identifier'},
                'camayoc_effective_work_priority': {'project', 'inferred'}}
    if required.get(name) != set(params):
        raise ValueError('unsupported board query or parameters')
    if params.get('board', params.get('project')) != route['graph']:
        raise ValueError('board query differs from configured project')
    path = Path(__file__).resolve().parents[1] / 'queries' / (name + '.json')
    template = json.loads(path.read_text())['template']
    for key, value in params.items():
        if key == 'identifier':
            if not re.fullmatch(r'[A-Za-z0-9_.-]+', value):
                raise ValueError('invalid exact identifier')
        else:
            iri(value)
        template = template.replace('{' + key + '}', value)
    return checked(post('/query', {'query': template}))


def verify_page(page, route, cursor):
    complete(page)
    if (page.get('source') != identity(route) or type(page.get('since')) is not int
            or page['since'] != cursor):
        raise ValueError('owner or cursor changed')


def feed_request(route, home, path, headers):
    """Never send the central bearer to the feed owner or forward it on redirect."""
    from urllib.request import Request
    if not route:
        request = Request(home + path)
        for name, value in headers.items():
            request.add_unredirected_header(name, value)
        return request
    import quipu_auth
    token = quipu_auth.routing_module().credential(route['credential_file'])
    request = Request(route['endpoint'].rstrip('/') + path,
                      headers={k: v for k, v in headers.items() if k.lower() != 'authorization'})
    request.add_unredirected_header('Authorization', 'Bearer ' + token)
    return request


def main():
    """Run the effective priority template on the deployment-selected reader."""
    import argparse
    import planes

    parser = argparse.ArgumentParser(description=main.__doc__)
    parser.add_argument('--project', required=True)
    parser.add_argument('--inferred', required=True)
    args = parser.parse_args()

    def post(path, body):
        return planes._post(path, body, client='agent-adhoc')

    result = named(post, 'camayoc_effective_work_priority',
                   project=iri(args.project), inferred=iri(args.inferred))
    print(json.dumps(checked(result)))


if __name__ == '__main__':
    main()
