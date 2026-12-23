"""Portable half of the Python recipe probe: check a body, run it, check its result.

The same file runs in a Camayoc subprocess and under Pyodide in a browser
worker. It is the first layer only. A language-level check on CPython is not a
security boundary, so the host must add an operating-system or worker boundary
(child.py and browser/worker.js).
"""
import ast
import json
import re

MAX_SOURCE = 64 * 1024
MAX_FACTS = 10_000
MAX_RESULT = 1024 * 1024

# Names, not modules: `import json` would expose json.codecs.open.
IMPORTS = {
    'collections': {'Counter', 'defaultdict'},
    'datetime': {'date', 'datetime', 'timedelta', 'timezone'},
    'decimal': {'Decimal'},
    'functools': {'reduce'},
    'hashlib': {'sha256'},
    'itertools': {'accumulate', 'chain', 'combinations', 'groupby', 'islice', 'product'},
    'json': {'dumps', 'loads'},
    'math': {'ceil', 'floor', 'gcd', 'isclose', 'log', 'sqrt'},
    're': {'compile', 'escape', 'findall', 'finditer', 'fullmatch', 'match', 'search',
           'split', 'sub', 'IGNORECASE', 'MULTILINE'},
}
BUILTINS = """abs all any bool bytes chr dict divmod enumerate filter float frozenset int
isinstance iter len list map max min next ord pow range repr reversed round set sorted str
sum tuple zip Exception IndexError KeyError TypeError ValueError ZeroDivisionError""".split()
# No format/format_map: a format string reads attributes the tree does not show.
# No now/today: the result must depend on the arguments alone.
ATTRIBUTES = set("""add append astimezone capitalize casefold clear combine copy count
date day days decode difference difference_update digest discard elements encode end
endswith extend find findall finditer fromisoformat fullmatch get group groupdict groups
hexdigest hour index insert intersection isalnum isalpha isdecimal isdigit isdisjoint
islower isoformat isspace issubset issuperset isupper items join keys lower lstrip match
minute month most_common partition pop popitem quantize remove removeprefix removesuffix
replace reverse rfind rpartition rsplit rstrip search second seconds setdefault sort span
split splitlines start startswith strip sub subtract swapcase symmetric_difference time
timestamp title total_seconds translate union update upper utc values weekday year
zfill""".split())
NODES = (
    ast.Module, ast.FunctionDef, ast.arguments, ast.arg, ast.Return, ast.Assign,
    ast.AugAssign, ast.AnnAssign, ast.For, ast.While, ast.If, ast.Raise, ast.Try,
    ast.ExceptHandler, ast.Assert, ast.Expr, ast.Pass, ast.Break, ast.Continue,
    ast.ImportFrom, ast.alias, ast.BoolOp, ast.NamedExpr, ast.BinOp, ast.UnaryOp,
    ast.Lambda, ast.IfExp, ast.Dict, ast.Set, ast.ListComp, ast.SetComp, ast.DictComp,
    ast.GeneratorExp, ast.comprehension, ast.Compare, ast.Call, ast.keyword,
    ast.FormattedValue, ast.JoinedStr, ast.Constant, ast.Attribute, ast.Subscript,
    ast.Starred, ast.Name, ast.List, ast.Tuple, ast.Slice, ast.expr_context, ast.boolop,
    ast.operator, ast.unaryop, ast.cmpop,
)
TOP_LEVEL = (ast.FunctionDef, ast.ImportFrom, ast.Assign, ast.AnnAssign)

SIGNATURE = ast.dump(ast.parse('def recipe(params, pendant): pass').body[0].args)

IRI = r'<[A-Za-z][A-Za-z0-9+.-]*:[^\x00-\x20<>"{}|^`\\]*>'
LITERAL = r'"(?:[^"\\\n\r]|\\[tbnrf"\'\\]|\\u[0-9A-Fa-f]{4}|\\U[0-9A-Fa-f]{8})*"'
OBJECT = re.compile(rf'{IRI}|{LITERAL}(?:\^\^{IRI}|@[A-Za-z]+(?:-[A-Za-z0-9]+)*)?')
IRI = re.compile(IRI)
COMMAND = re.compile(r'[a-z][a-z0-9]*\.[a-z][a-z0-9-]*')


class Refused(ValueError):
    """The body, or what it returned, is outside the contract."""


def check(source):
    """Return the parsed body, or refuse it. Every rule is an allow list."""
    if len(source.encode()) > MAX_SOURCE:
        raise Refused('source is too large')
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError, RecursionError, MemoryError) as exc:
        raise Refused(f'source does not parse: {type(exc).__name__}') from None

    def refuse(node, why):
        raise Refused(f'line {getattr(node, "lineno", 0)}: {why}')

    def name(node, value):
        if value and value.startswith('_') and value != '_':
            refuse(node, f'private name {value}')

    for node in ast.walk(tree):
        if not isinstance(node, NODES):
            refuse(node, f'{type(node).__name__} is not allowed')
        if isinstance(node, ast.ImportFrom):
            allowed = IMPORTS.get(node.module, ()) if not node.level else ()
            for item in node.names:
                if item.name not in allowed:
                    refuse(node, f'import of {node.module}.{item.name} is not allowed')
                name(node, item.asname)
        elif isinstance(node, ast.Attribute) and node.attr not in ATTRIBUTES:
            refuse(node, f'attribute {node.attr} is not allowed')
        elif isinstance(node, ast.Name):
            name(node, node.id)
        elif isinstance(node, (ast.FunctionDef, ast.ExceptHandler)):
            name(node, node.name)
            if getattr(node, 'decorator_list', None):
                refuse(node, 'decorators are not allowed')
        elif isinstance(node, (ast.arg, ast.keyword)):
            name(node, node.arg)
    for index, node in enumerate(tree.body):
        docstring = index == 0 and isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
        if not docstring and not isinstance(node, TOP_LEVEL):
            refuse(node, 'only imports, assignments and functions at top level')
    entry = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'recipe']
    # Not ast.unparse: Python 3.14 imports it lazily, which confinement kills.
    if len(entry) != 1 or ast.dump(entry[0].args) != SIGNATURE:
        raise Refused('expected one function: recipe(params, pendant)')
    return tree


def checked_result(value, declaration):
    """Accept only facts and effects the declaration already covers."""
    if not isinstance(value, dict) or set(value) != {'propose', 'effects'} \
            or not all(isinstance(v, list) for v in value.values()):
        raise Refused('expected {"propose": [...], "effects": [...]}')
    if len(value['propose']) + len(value['effects']) > MAX_FACTS:
        raise Refused('too many facts or effects')
    if declaration['reach'] == 'read' and (value['propose'] or value['effects']):
        raise Refused('a read command proposes nothing')
    facts = set()
    for fact in value['propose']:
        if not isinstance(fact, (list, tuple)) or len(fact) != 3 \
                or not all(isinstance(term, str) for term in fact) \
                or not IRI.fullmatch(fact[0]) or not IRI.fullmatch(fact[1]) \
                or not OBJECT.fullmatch(fact[2]):
            raise Refused('a proposed fact is three N-Triples terms, no blank nodes')
        facts.add(tuple(fact))
    effects = set()
    for effect in value['effects']:
        if not isinstance(effect, dict) or set(effect) != {'command', 'arguments'} \
                or not isinstance(effect['command'], str) or not COMMAND.fullmatch(effect['command']) \
                or not isinstance(effect['arguments'], dict) \
                or not all(isinstance(x, str) for pair in effect['arguments'].items() for x in pair):
            raise Refused('an effect names a command and its string arguments')
        if effect['command'] not in declaration['effects']:
            raise Refused(f'undeclared effect {effect["command"]}')
        effects.add(canonical(effect))
    result = {'propose': sorted(map(list, facts)), 'effects': [json.loads(e) for e in sorted(effects)]}
    if len(canonical(result)) > MAX_RESULT:
        raise Refused('result is too large')
    return result


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'))


def preload():
    """Import every allowed module, so nothing is opened after confinement."""
    import builtins
    modules = {module: __import__(module) for module in IMPORTS}

    def importer(module, *_):
        return modules[module]
    return {**{key: getattr(builtins, key) for key in BUILTINS}, '__import__': importer}


def execute(request, builtins=None):
    """Run one request and return a canonical JSON outcome."""
    try:
        code = compile(check(request['source']), 'recipe', 'exec')
        scope = {'__builtins__': dict(builtins or preload()), '__name__': 'recipe'}
        exec(code, scope)
        # Plain copies: the body can change them, and no one else will see it.
        pendant = tuple(tuple(fact) for fact in request['pendant'])
        value = scope['recipe'](dict(request['params']), pendant)
        return canonical({'status': 'ok', **checked_result(value, request['declaration'])})
    except Refused as exc:
        return canonical({'status': 'refused', 'reason': str(exc)})
    except Exception as exc:
        return canonical({'status': 'failed', 'reason': type(exc).__name__})
