"""Declaration-driven CLI and MCP routing, with host-local private stores."""
from __future__ import annotations
import argparse
import contextlib
import io
import json
import os
from pathlib import Path
import re
import sys
try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10
    tomllib = None
from . import memory
from . import local_graph as adapter

DATA = Path(__file__).with_name('data')


# Host-local declarations are opt-in: this variable, or `declarations` in
# ~/.config/camayoc/interfaces.toml, names one or more generated declaration
# directories. There is deliberately no default directory.
ENV_DECLARATIONS = 'CAMAYOC_INTERFACE_DECLARATIONS'
RESERVED = ('record', 'recall', 'grant')


class DeclarationError(ValueError):
    """A declaration was refused while building the interface catalog or parser."""

    def report(self) -> int:
        message = ''.join(c if c.isprintable() else '?' for c in str(self))
        print(f'camayoc: {message}', file=sys.stderr)
        return 1


def tool_name(command_name):
    return command_name.replace('.', '_').replace('-', '_')


def declarations_dirs():
    """The configured host-local declaration directories, in order; empty when none is set.

    The config value is one path string or a list of path strings; the
    environment variable is one path or several joined with os.pathsep.
    """
    value = os.environ.get(ENV_DECLARATIONS)
    if value:
        values = value.split(os.pathsep)
    else:
        config = Path.home() / '.config/camayoc/interfaces.toml'
        if tomllib is None or not config.is_file():
            return []
        value = tomllib.loads(config.read_text()).get('declarations')
        if value is None:
            return []
        values = [value] if isinstance(value, str) else value
        if (not isinstance(values, list) or not values
                or not all(isinstance(v, str) and v for v in values)):
            raise DeclarationError(f'declarations in {config} must be a path string or a list of path strings')
    folders = []
    for value in values:
        folder = Path(value).expanduser()
        if not folder.is_absolute():
            raise DeclarationError(f'host-local interface declarations path must be absolute: {value!r}')
        if not folder.is_dir():
            raise DeclarationError(f'host-local interface declarations not found: {folder}')
        if folder in folders:
            raise DeclarationError(f'host-local interface declarations listed twice: {folder}')
        folders.append(folder)
    return folders


def read(folder):
    """Read one generated declaration directory and check its tools match its commands."""
    domains = json.loads((folder / 'interfaces.json').read_text())
    tools = json.loads((folder / 'interface-mcp-tools.json').read_text())['tools']
    if not isinstance(domains, dict) or not isinstance(tools, list):
        raise DeclarationError(f'malformed interface declarations in {folder}')
    expected = []
    for name, domain in domains.items():
        if (not re.fullmatch('[a-z][a-z0-9]*', name) or not isinstance(domain, dict)
                or domain.get('name') != name):
            raise DeclarationError(f'invalid interface domain {name!r}')
        for command in domain['commands']:
            if not re.fullmatch(name + r'\.[a-z][a-z0-9-]*', command['name']):
                raise DeclarationError(f'invalid interface command name {command["name"]!r}')
            expected.append(tool_name(command['name']))
    if expected != [t.get('name') for t in tools] or len(expected) != len(set(expected)):
        raise DeclarationError(f'interface tools do not match declarations in {folder}')
    return domains, tools


def catalog():
    """Packaged declarations plus any configured host-local ones: (domains, tools, sources)."""
    domains, tools = read(DATA)
    sources = dict.fromkeys(domains, DATA)
    folders = declarations_dirs()
    if folders:
        base = {t['name'] for t in json.loads((DATA / 'mcp-tools.json').read_text())['tools']}
    for folder in folders:
        local, local_tools = read(folder)
        # A command name starts with its domain, so a repeated domain is a
        # repeated command; refuse it naming both folders rather than shadow it.
        for name in local:
            if name in RESERVED or sources.get(name) == DATA:
                raise DeclarationError(f'host-local interface {name!r} duplicates a packaged or built-in name')
            if name in sources:
                raise DeclarationError(f'host-local interface {name!r} is declared in both '
                                       f'{sources[name]} and {folder}')
        for tool in local_tools:
            if tool['name'] in base:
                raise DeclarationError(f"host-local interface tool {tool['name']!r} duplicates a built-in MCP tool")
        domains.update(local)
        tools = tools + local_tools
        sources.update(dict.fromkeys(local, folder))
    return domains, tools, sources


def definitions():
    from . import recipes
    domains = catalog()[0]
    for domain in domains.values():
        for command in domain['commands']:
            if 'recipe' in command:
                (kind, body), = command['recipe'].items()
                command['recipe'] = recipes.pin(command, kind, body)
    return domains


def enabled():
    """An existing host-local interface config is the explicit MCP opt-in."""
    folder = Path.home() / '.config/camayoc/interfaces'
    return {name for name in definitions() if (folder / (name + '.toml')).is_file()}


def add_caller_options(parser):
    """Accept caller context before the verb, apart from every declared parameter."""
    # Dotted dests cannot collide with a declared parameter name.
    parser.add_argument('--caller-reaction', dest='caller.reaction', metavar='LABEL',
                        help='attribution only: label of the reaction making this call (needs --caller-event)')
    parser.add_argument('--caller-event', dest='caller.event', metavar='EVENT_ID',
                        help='attribution only: event ID of the firing (needs --caller-reaction)')
    parser.add_argument('--caller-attempt', dest='caller.attempt', metavar='UUID4',
                        help='attribution only: canonical lowercase UUIDv4 the caller made for this one attempt '
                             '(needs --caller-reaction and --caller-event)')


def split_caller(values):
    """Separate parsed caller options from command arguments: (arguments, caller or None)."""
    values = dict(values)
    pair = (values.pop('caller.reaction', None), values.pop('caller.event', None))
    attempt = values.pop('caller.attempt', None)
    # An attempt without its pair stays visible here, so the call refuses it.
    if attempt is not None:
        return values, (*pair, attempt)
    return values, None if pair == (None, None) else pair


def add_parsers(sub):
    for name, domain in definitions().items():
        if name in sub.choices:
            raise DeclarationError(f'interface {name!r} conflicts with a built-in command')
        domain_parser = sub.add_parser(name, help=f'{name}: declared interface commands')
        add_caller_options(domain_parser)
        verbs = domain_parser.add_subparsers(dest='interface_verb', required=True)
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
    sources = catalog()[2]
    declaration = definitions()[name]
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


def call(name, arguments, caller=None):
    from . import grant
    arguments = grant.observe(name, arguments)
    domain_name, verb = name.split('.', 1)
    try:
        declaration = definitions()[domain_name]
        command = next(c for c in declaration['commands'] if c['name'] == name)
        if command['runsVia'] in ('external-cli', 'quipu'):
            from . import external_cli
            config = Path.home() / '.config/camayoc/interfaces' / (domain_name + '.toml')
            return external_cli.call(declaration, command, arguments, config, caller)
        if caller is not None:
            raise adapter.Refused('caller context needs a command that writes receipts')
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
            values[key] = value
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
