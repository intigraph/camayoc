"""Declaration-driven CLI and MCP routing, with host-local private stores."""
from __future__ import annotations
import argparse
import contextlib
import io
import json
import os
from pathlib import Path
import re
try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10
    tomllib = None
from . import memory
from . import local_graph as adapter

DATA = Path(__file__).with_name('data')


def catalog():
    domains, tools, sources = {}, [], {}
    folders = [DATA]
    extension = os.environ.get('CAMAYOC_INTERFACE_ROOT')
    if extension:
        root = Path(extension).expanduser()
        if not root.is_absolute():
            raise ValueError('CAMAYOC_INTERFACE_ROOT must be absolute')
        folders.append(root / 'camayoc_cli/data')
    for folder in folders:
        declarations = json.loads((folder / 'interfaces.json').read_text())
        generated = json.loads((folder / 'interface-mcp-tools.json').read_text())['tools']
        expected = []
        for name, domain in declarations.items():
            if name in domains or name in ('record', 'recall') or not re.fullmatch('[a-z][a-z0-9]*', name) or domain['name'] != name:
                raise ValueError('invalid or duplicate interface domain')
            for command in domain['commands']:
                if not re.fullmatch(name + r'\.[a-z][a-z0-9-]*', command['name']):
                    raise ValueError('invalid interface command name')
                expected.append(command['name'].replace('.', '_').replace('-', '_'))
            sources[name] = folder
        if expected != [t['name'] for t in generated] or len(expected) != len(set(expected)):
            raise ValueError('inconsistent interface tools')
        domains.update(declarations)
        tools.extend(generated)
    return domains, tools, sources


def definitions():
    return catalog()[0]


def enabled():
    """An existing host-local interface config is the explicit MCP opt-in."""
    folder = Path.home() / '.config/camayoc/interfaces'
    return {name for name in definitions() if (folder / (name + '.toml')).is_file()}


def add_parsers(sub):
    for name, domain in definitions().items():
        if name in sub.choices:
            raise ValueError('interface conflicts with a built-in command')
        verbs = sub.add_parser(name, help=f'{name}: declared interface commands').add_subparsers(dest='interface_verb', required=True)
        for command in domain['commands']:
            from . import grant
            bindings = grant.bound(command['name'])
            summary = command['summary'] + (' (not yet tested on this device)' if command.get('tested') is False else '')
            p = verbs.add_parser(command['name'].split('.')[1], help=summary, description=summary)
            for key, spec in command.get('parameters', {}).items():
                opts = {'help': spec['help']}
                if spec.get('many'):
                    opts['nargs'] = argparse.REMAINDER
                elif spec.get('optional'):
                    opts['nargs'] = '?'
                elif spec.get('positional') and key in bindings:
                    opts['nargs'] = '?'
                if spec.get('type') == 'boolean':
                    opts['action'] = 'store_true'
                    if key in bindings:
                        opts['default'] = argparse.SUPPRESS
                elif spec.get('repeat'):
                    opts['action'] = 'append'
                p.add_argument(key if spec.get('positional') else '--' + key.replace('_', '-'), **opts)


def resolve(name):
    if tomllib is None:
        raise adapter.Refused('interface commands need Python 3.11+ for the host-local TOML config')
    domains, _, sources = catalog()
    declaration = domains[name]
    config = Path.home() / '.config/camayoc/interfaces' / (name + '.toml')
    if not config.is_file():
        raise adapter.Refused(f'host-local config required: {config}')
    local = tomllib.loads(config.read_text())
    def check(value):
        if isinstance(value, dict):
            for v in value.values():
                check(v)
        elif isinstance(value, list):
            for v in value:
                check(v)
        elif isinstance(value, str) and re.search(r'https?://', value, re.I):
            raise adapter.Refused('HTTP(S) URL in private store config; local paths only')
    check(local)
    cfg = dict(declaration, domain=name, prefix=name, ns=declaration['namespace'])
    cfg['graph'] = local.get('graph', cfg['graph'])
    cfg['ns'] = local.get('namespace', cfg['ns'])
    repo = Path(local['repo']).expanduser().resolve()
    for key in ('data', 'db'):
        val = str((repo / local[key]).expanduser().resolve())
        check(val)
        cfg[key] = val
    # Public generated shapes are default; local shapes support existing stores.
    cfg['shapes'] = str((repo / local['shapes']).resolve()) if local.get('shapes') else str(sources[name] / f'{name}.shapes.ttl')
    cfg['field_map'] = local.get('field_map', {})
    cfg['kinds'] = json.loads(json.dumps(declaration['kinds']))
    for kind, defaults in local.get('defaults', {}).items():
        cfg['kinds'][kind]['defaults'] = defaults
    return adapter.Domain(repo, cfg)


def call(name, arguments):
    from . import grant
    arguments = grant.observe(name, arguments)
    domain_name, verb = name.split('.', 1)
    try:
        declaration = definitions()[domain_name]
        command = next(c for c in declaration['commands'] if c['name'] == name)
        if 'kinds' in declaration and command['runsVia'] != 'local-graph':
            raise adapter.Refused('local graph domains cannot invoke external adapters')
        if command['runsVia'] == 'external-cli':
            from . import external_cli
            config = Path.home() / '.config/camayoc/interfaces' / (domain_name + '.toml')
            return external_cli.call(declaration, command, arguments, config)
        specs = command.get('parameters', {})
        if set(arguments) - set(specs):
            raise adapter.Refused('unknown parameters')
        values = {}
        for key, spec in specs.items():
            value = arguments.get(key)
            if value is None:
                if spec.get('positional') and not spec.get('optional') and not spec.get('many'):
                    raise adapter.Refused(f'missing parameter {key}')
                value = [] if spec.get('many') else False if spec.get('type') == 'boolean' else None
            if value is not None:
                typ = list if spec.get('many') or spec.get('repeat') else bool if spec.get('type') == 'boolean' else str
                if not isinstance(value, typ) or isinstance(value, list) and not all(isinstance(v, str) for v in value):
                    raise adapter.Refused(f'invalid parameter {key}')
                if spec.get('pattern') and (not isinstance(value, str) or not re.fullmatch(spec['pattern'], value)):
                    raise adapter.Refused(f'invalid parameter {key}')
            values[key] = value
        if command['runsVia'] != 'local-graph':
            from . import pendants
            if (declaration.get('private') is not False or 'graph' in declaration or 'kinds' in declaration
                    or command['reach'] != 'read' or command['records'] != 'none'):
                raise adapter.Refused('outbound calls require public read commands')
            if tomllib is None:
                raise adapter.Refused('interface commands need Python 3.11+')
            config = Path.home() / '.config/camayoc/interfaces' / (domain_name + '.toml')
            local = tomllib.loads(config.read_text())
            if set(local) != {'commands'}:
                raise adapter.Refused('expected outbound command configuration only')
            return pendants.call(command, values, local['commands'][verb])
        dom = resolve(domain_name)
        args = argparse.Namespace(**values)
        if verb in declaration.get('views', {}):
            args.view = verb
            fn = adapter.cmd_view
        else:
            fn = getattr(adapter, 'cmd_' + verb.replace('-', '_'))
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            fn(dom, args)
        return memory.Outcome(0, stdout.getvalue().splitlines())
    except (adapter.Refused, ValueError, KeyError, OSError, __import__("subprocess").TimeoutExpired) as exc:
        return memory.Outcome(2, [f'REFUSED: {exc}'])
    except SystemExit as exc:
        return memory.Outcome(int(exc.code or 0), ['local graph doctor found problems'])
