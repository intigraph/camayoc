#!/usr/bin/env python3
"""Generate interface CLI definitions, MCP tools, shapes and capability nodes."""
from __future__ import annotations
import argparse
import hashlib
import json
import re
from pathlib import Path
import sys
import tomllib

ROOT = Path(__file__).resolve().parents[1]
PIN = 'b132da422abcf7d5ad08319bf7c0ce23254e6299fe4de12bf3de979b11d2558d'
Q = 'https://scbrown.github.io/quechua/ns#'


def validate_adapter(domain, command):
    via = command['runsVia']
    if not command.get('records'):
        raise ValueError('declare what the command records')
    if 'kinds' in domain and via != 'local-graph':
        raise ValueError('local graph domains cannot invoke external adapters')
    if via in ('external-cli', 'local-graph'):
        return
    if via not in ('stored-query', 'http', 'mcp', 'pendant'):
        raise ValueError('unknown command adapter')
    if domain.get('private') is not False or 'graph' in domain or 'kinds' in domain:
        raise ValueError('outbound adapters require an explicitly public domain')
    if command['reach'] != 'read' or command['records'] != 'none':
        raise ValueError('outbound commands support read and records = "none" only')
    recipe = command['recipe'] if via == 'pendant' else command
    kind = recipe['kind'] if via == 'pendant' else via
    required = {'stored-query': 'query', 'mcp': 'tool', 'bobbin-bundle': 'tool',
                'memory-recall': 'entity', 'construct': 'sparql'}
    if via == 'pendant' and kind not in ('stored-query', 'bobbin-bundle', 'memory-recall',
                                         'construct', 'search-neighbours'):
        raise ValueError('unknown pendant recipe')
    if kind in required and not isinstance(recipe.get(required[kind]), str):
        raise ValueError('missing recipe field ' + required[kind])
    params = command.get('parameters', {})
    if kind == 'construct' and (params or not re.match(r'(?i)^\s*CONSTRUCT\b', recipe['sparql'])):
        raise ValueError('expected a fixed CONSTRUCT query')
    if kind == 'search-neighbours' and set(params) != {'query'}:
        raise ValueError('search-neighbours takes query')


def generate(root=ROOT, *, export=None):

    from rdflib import Graph, Namespace, URIRef, Literal, RDF, RDFS, XSD, BNode
    from pyshacl import validate
    profile = ROOT / 'vendor/quechua/capability.shapes.ttl'
    if hashlib.sha256(profile.read_bytes()).hexdigest() != PIN:
        raise ValueError('capability profile checksum differs from pinned upstream')
    domains, tools, outputs = {}, [], {}
    if export is None:
        sources = [(path.stem, path.read_text()) for path in sorted((root / 'interfaces').glob('*.toml'))]
    else:
        result = json.loads(export.read_text())
        if result.get('truncated') or result.get('partial') or not result['rows']:
            raise ValueError('incomplete Quipu declaration export')
        sources = sorted((row['domain'], row['toml']) for row in result['rows'])
    for stem, source in sources:
        d = tomllib.loads(source)
        name = d['name']
        if name != stem or name in domains or name in ('record', 'recall') or not re.fullmatch('[a-z][a-z0-9]*', name):
            raise ValueError('domain name must match its unique filename')
        g, shapes = Graph(), Graph()
        q, sh = Namespace(Q), Namespace('http://www.w3.org/ns/shacl#')
        seen = set()
        for c in d['commands']:
            if c['name'] in seen:
                raise ValueError('duplicate command')
            seen.add(c['name'])
            validate_adapter(d, c)
            if not re.fullmatch(name + r'\.[a-z][a-z0-9-]*', c['name']):
                raise ValueError('command must belong to its domain')
            node = URIRef('urn:camayoc:command:' + c['name'])
            g.add((node, RDF.type, q.Command))
            for key in ('commandName', 'reach', 'runsVia'):
                g.add((node, q[key], Literal(c['name'] if key == 'commandName' else c[key])))
            for question in c.get('questions', []):
                if question['kind'] not in ('answer', 'discovery', 'refusal'):
                    raise ValueError('unknown competency question kind')
                g.add((node, q.competencyQuestion, Literal(question['question'])))
            if 'irreversible' in c:
                g.add((node, q.irreversible, Literal(c['irreversible'])))
            if c.get('undoneBy'):
                undo = URIRef('urn:camayoc:command:' + c.get('undoCommand', c['undoneBy']))
                g.add((node, q.undoneBy, undo))
                if c.get('undoCommand'):
                    # Manual recovery is described, never exposed as an executable tool.
                    for predicate, value in ((RDF.type, q.Command),
                            (q.commandName, Literal(c['undoCommand'])),
                            (q.reach, Literal('act')), (q.runsVia, Literal('manual')),
                            (q.governedAt, Literal('tool_layer')),
                            (q.competencyQuestion, Literal('How is the pin undone?')),
                            (RDFS.comment, Literal(c['undoneBy'])), (q.undoneBy, node)):
                        g.add((undo, predicate, value))
            if c['reach'] != 'read':
                g.add((node, q.governedAt, Literal('tool_layer')))
            props, required = {}, []
            for p, spec in c.get('parameters', {}).items():
                typ = spec.get('type', 'string')
                props[p] = {'type': 'array', 'items': {'type': 'string'}} if spec.get('many') or spec.get('repeat') else {'type': typ}
                props[p]['description'] = spec['help']
                if 'pattern' in spec:
                    props[p]['pattern'] = spec['pattern']
                if spec.get('positional') and not spec.get('optional') and not spec.get('many'):
                    required.append(p)
            tools.append({'name': c['name'].replace('.', '_').replace('-', '_'), 'description': c['summary'] + (' (not yet tested on this device)' if c.get('tested') is False else ''),
                          'inputSchema': {'type': 'object', 'properties': props, 'required': required, 'additionalProperties': False},
                          'annotations': {'readOnlyHint': c['reach'] == 'read', 'destructiveHint': c.get('irreversible', False), 'openWorldHint': c['runsVia'] != 'local-graph'},
                          '_meta': {k: c[k] for k in ('reach', 'runsVia', 'records', 'irreversible', 'undoneBy', 'tested') if k in c}})
        conforms, report, text = validate(g, shacl_graph=Graph().parse(profile))
        if not conforms:
            raise ValueError(text)
        for k in d.get('kinds', {}).values():
            node = URIRef(d['namespace'] + k['class'] + 'Shape')
            shapes.add((node, RDF.type, sh.NodeShape))
            shapes.add((node, sh.targetClass, URIRef(d['namespace'] + k['class'])))
            for field, typ in k['fields'].items():
                prop = BNode()
                shapes.add((node, sh.property, prop))
                shapes.add((prop, sh.path, RDFS.label if field == 'label' else URIRef(d['namespace'] + field)))
                if field in k['required']:
                    shapes.add((prop, sh.minCount, Literal(1)))
                if typ == 'ref':
                    shapes.add((prop, sh.nodeKind, sh.IRI))
                else:
                    shapes.add((prop, sh.datatype, {'string': XSD.string, 'date': XSD.date, 'decimal': XSD.decimal, 'bool': XSD.boolean}[typ]))
        # Canonical N-Triples is valid Turtle and avoids random blank-node labels.
        from rdflib.compare import to_canonical_graph
        def stable(graph):
            return '\n'.join(sorted(to_canonical_graph(graph).serialize(format='nt').splitlines())) + '\n'
        outputs[root / f'interfaces/{name}.commands.ttl'] = stable(g)
        outputs[root / f'camayoc_cli/data/{name}.shapes.ttl'] = stable(shapes)
        domains[name] = d
    outputs[root / 'camayoc_cli/data/interfaces.json'] = json.dumps(domains, indent=2) + '\n'
    outputs[root / 'camayoc_cli/data/interface-mcp-tools.json'] = json.dumps({'tools': tools}, indent=2, sort_keys=True) + '\n'
    return outputs


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--check', action='store_true')
    ap.add_argument('--extension', type=Path, help='Generate from a private repository containing interfaces/*.toml')
    ap.add_argument('--quipu-export', type=Path, help='Reviewed Quipu query result with domain and toml columns')
    args = ap.parse_args()
    if args.quipu_export and not args.extension:
        ap.error('--quipu-export requires --extension')
    root = args.extension or ROOT
    try:
        for path, data in generate(root, export=args.quipu_export).items():
            if args.check:
                if not path.exists() or path.read_text() != data:
                    raise ValueError(f'generated interface drift: {path.relative_to(root)}')
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(data)
    except (ValueError, KeyError, TypeError, OSError) as exc:
        print(f'REFUSED: {exc}', file=sys.stderr)
        return 1
    return 0

if __name__ == '__main__':
    sys.exit(main())
