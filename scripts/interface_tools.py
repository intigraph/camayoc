#!/usr/bin/env python3
"""Generate interface CLI definitions, MCP tools, shapes and capability nodes."""
from __future__ import annotations
import argparse
import hashlib
import json
from pathlib import Path
import sys
import tomllib

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from camayoc_cli import quipu, recipes

PIN = 'b132da422abcf7d5ad08319bf7c0ce23254e6299fe4de12bf3de979b11d2558d'
Q = recipes.Q


def generate(root=ROOT, *, bundles=None, data=None):
    """Generate surfaces from root/interfaces; data defaults to the package data dir."""
    from rdflib import Graph, Namespace, URIRef, Literal, RDF, RDFS, XSD, BNode
    from pyshacl import validate
    profile = ROOT / 'vendor/quechua/capability.shapes.ttl'
    data = Path(data) if data is not None else root / 'camayoc_cli/data'
    if hashlib.sha256(profile.read_bytes()).hexdigest() != PIN:
        raise ValueError('capability profile checksum differs from pinned upstream')
    domains, tools, outputs = {}, [], {}
    for path in sorted((root / 'interfaces').glob('*.toml')):
        d = tomllib.loads(path.read_text())
        name = d['name']
        if name != path.stem or name in domains:
            raise ValueError('domain name must match its unique filename')
        g, shapes = Graph(), Graph()
        q, sh = Namespace(Q), Namespace('http://www.w3.org/ns/shacl#')
        for c in d['commands']:
            if not c['name'].startswith(name + '.'):
                raise ValueError('command must belong to its domain')
            node = URIRef('urn:camayoc:command:' + c['name'])
            g.add((node, RDF.type, q.Command))
            for key in ('commandName', 'reach', 'runsVia'):
                g.add((node, q[key], Literal(c['name'] if key == 'commandName' else c[key])))
            if c['runsVia'] in ('external-cli', 'quipu'):
                (kind, body), = c['recipe'].items()
                plan = URIRef(recipes.pin(c, kind, body)['iri'])
                g.add((plan, RDF.type, q.Recipe))
                g.add((plan, q.implementsCommand, node))
                g.add((plan, q.reach, Literal(c['reach'])))
                if c['reach'] != 'read':
                    g.add((plan, q.governedAt, Literal('tool_layer')))
                g.add((plan, q.bodyKind, Literal(kind)))
                g.add((plan, q.recipeBody, Literal(recipes.canonical(body))))
                g.add((plan, q.recipeSha256, Literal(recipes.digest(kind, body))))
                g.add((plan, URIRef('http://www.w3.org/ns/prov#wasDerivedFrom'),
                       URIRef('urn:camayoc:interfaces:' + path.name)))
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
                          'annotations': {'readOnlyHint': c['reach'] == 'read', 'destructiveHint': c.get('irreversible', False), 'openWorldHint': c['runsVia'] == 'external-cli'},
                          '_meta': {k: c[k] for k in ('reach', 'runsVia', 'records', 'irreversible', 'undoneBy', 'tested') if k in c}})
        conforms, report, text = validate(g, shacl_graph=Graph().parse(profile).parse(ROOT / 'camayoc_cli/data/recipes.shapes.ttl'))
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
        if bundles is not None:
            bundles[name] = stable(g)
        for plan in list(g.subjects(RDF.type, q.Recipe)):
            g.remove((plan, None, None))
        outputs[root / f'interfaces/{name}.commands.ttl'] = stable(g)
        outputs[data / f'{name}.shapes.ttl'] = stable(shapes)
        domains[name] = d
    outputs[data / 'interfaces.json'] = json.dumps(domains, indent=2) + '\n'
    outputs[data / 'interface-mcp-tools.json'] = json.dumps({'tools': tools}, indent=2, sort_keys=True) + '\n'
    return outputs


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument('--check', action='store_true')
    mode.add_argument('--install', metavar='DOMAIN', help='submit the checked command and recipe graph through Quipu shapes')
    ap.add_argument('--actor')
    ap.add_argument('--extension', type=Path, metavar='ROOT',
                    help='generate host-local declarations from ROOT/interfaces/*.toml into ROOT/declarations')
    args = ap.parse_args()
    root = (args.extension or ROOT).expanduser().resolve()
    if args.install is not None and not args.actor:
        ap.error('--install requires --actor')
    try:
        bundles = {}
        if args.extension:
            outputs = generate(root, bundles=bundles, data=root / 'declarations')
            packaged = json.loads((ROOT / 'camayoc_cli/data/interfaces.json').read_text())
            if set(bundles) & (set(packaged) | {'record', 'recall', 'grant'}):
                raise ValueError('extension domain duplicates a packaged or built-in name')
        else:
            outputs = generate(bundles=bundles)
        for path, data in outputs.items():
            if args.check or args.install is not None:
                if not path.exists() or path.read_text() != data:
                    raise ValueError(f'generated interface drift: {path.relative_to(root)}')
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(data)
        if args.install is not None:
            if args.install not in bundles:
                raise ValueError('unknown interface')
            bundle = bundles[args.install]
            result = quipu.Client().knot(bundle, 'urn:camayoc:interfaces:' + args.install,
                                         args.actor, 'interfaces/' + args.install + '.toml')
            if result.get('conforms') is not True:
                raise ValueError('unconfirmed command graph write')
    except (ValueError, KeyError, quipu.QuipuError) as exc:
        print(f'REFUSED: {exc}', file=sys.stderr)
        return 1
    return 0

if __name__ == '__main__':
    sys.exit(main())
