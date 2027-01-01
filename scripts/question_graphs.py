#!/usr/bin/env python3
"""Which stored questions choose their own graph?

A stored question that contains GRAPH, FROM or SERVICE isn't held to the graph its
caller is limited to. So only a question reported here as ``clean`` belongs in the
connector's CONNECTOR_QUESTIONS.

    python3 scripts/question_graphs.py queries/              # a directory of question files
    python3 scripts/question_graphs.py catalog.json          # one question, a list, or {"queries": [...]}

It reads the files it is given and contacts nothing. Words inside comments, strings,
IRIs, prefixed names and variables don't count. ``graph from a variable`` and ``graph
from a parameter`` mark the questions whose reach isn't fixed in the template.

A parameter's value could add such a word too. So a parameter is safe only where Quipu
makes it safe:

* ``text`` only in a single-quoted string, short or long. Quipu escapes only the
  backslash and the single quote.
* ``iri`` only in ``<...>``, and declared before every ``text``. Quipu fills parameters
  in one after another in their declared order. A text value may contain the
  placeholder of a later IRI, and an IRI may contain a single quote, which then ends
  the text's string.
* ``int`` anywhere.

Any other type, a missing or double declaration, or a place that can't be told is
reported.

Exit status: 0 all clean, 1 some question is not, 2 a question couldn't be read.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

KEYWORDS = {"GRAPH", "FROM", "SERVICE"}
#: Longest match first, as SPARQL reads it. In a template an IRI can hold a {parameter}.
TOKEN = re.compile(r"""
    (?P<string>\"{3}(?:\\.|(?!\"{3}).)*\"{3} | '{3}(?:\\.|(?!'{3}).)*'{3}
              | "(?:\\.|[^"\\\n\r])*" | '(?:\\.|[^'\\\n\r])*')
  | (?P<iri><(?:[^<>"{}|^`\\\x00-\x20]|\{\w+\}|\\u[0-9A-Fa-f]{4}|\\U[0-9A-Fa-f]{8})*>)
  | (?P<comment>\#[^\n\r]*)
  | (?P<variable>[?$]\w+)
  | (?P<language>@[\w-]+)
  | (?P<name>(?:[^\W\d][\w.-]*)?:(?:[\w.:%-]|\\.)*)
  | (?P<number>\d+)
  | (?P<parameter>\{\w+\})
  | (?P<word>[^\W\d]\w*)
  | (?P<other>\S)
""", re.X | re.S)
PLACEHOLDER = re.compile(r"\{\w+\}")
#: Text before a placeholder that would take the value's first characters into an escape.
OPEN_ESCAPE = re.compile(r"\\(?:u[0-9A-Fa-f]{0,3}|U[0-9A-Fa-f]{0,7})?$")
SAFE_PLACE = {"text": "in single quotes", "iri": "in <...>"}


def _tokens(template: str):
    return [(m.lastgroup, m[0]) for m in TOKEN.finditer(template) if m.lastgroup != "comment"]


def _declared(params) -> tuple[dict, list[str]]:
    """The type of each parameter, and what is wrong with the declarations themselves."""
    types, out, text = {}, [], None
    for p in params:
        name, kind = p.get("name"), p.get("type")
        if not (isinstance(name, str) and re.fullmatch(r"\w+", name)):
            out.append(f"parameter name {name!r} can't be checked")
            continue
        if name in types:
            out.append(f"{{{name}}} is declared twice")
        types[name] = kind
        if kind == "text":
            text = text or name
        elif kind == "iri" and text:
            out.append(f"{{{name}}} is an iri declared after the text {{{text}}}")
    return types, out


def _misplaced(template: str, types: dict):
    """Each parameter in a place where Quipu doesn't make its value safe."""
    tokens = list(TOKEN.finditer(template))
    for m in PLACEHOLDER.finditer(template):
        kind = types.get(m[0][1:-1])
        if kind not in ("text", "iri", "int"):
            yield f"{m[0]} has no declared type" if kind is None else f"{m[0]} has the unknown type {kind!r}"
        elif OPEN_ESCAPE.search(template, 0, m.start()):
            yield f"{m[0]} follows a backslash"
        elif kind != "int":
            around = next((t for t in tokens if t.start() <= m.start() and m.end() <= t.end()), None)
            if around is None or not (around.lastgroup == "iri" if kind == "iri" else
                                      around.lastgroup == "string" and around[0][0] == "'"):
                yield f"{m[0]} is {kind} and not {SAFE_PLACE[kind]}"


def findings(template: str, params=()) -> list[str]:
    """What lets this template leave its caller's graph; empty when nothing does."""
    types, out = _declared(params)
    # A keyword may be spelled with \\uXXXX escapes, so read the template with and without them.
    decoded = re.sub(r"\\u([0-9A-Fa-f]{4})|\\U([0-9A-Fa-f]{8})",
                     lambda m: chr(min(int(m[1] or m[2], 16), 0x10FFFF)), template)
    for text in dict.fromkeys((template, decoded)):
        tokens = _tokens(text)
        found = []
        for i, (kind, token) in enumerate(tokens):
            if kind == "word" and token.upper() in KEYWORDS:
                rest = [t for t in tokens[i + 1:i + 3] if t[1].upper() not in ("NAMED", "SILENT")]
                kind, target = rest[0] if rest else ("other", "")
                why = (" (graph from a variable)" if kind == "variable" else
                       " (graph from a parameter)" if "{" in target and kind in ("iri", "parameter") else "")
                found.append(f"{token.upper()} {target}{why}")
        out += [f for f in dict.fromkeys([*found, *_misplaced(text, types)]) if f not in out]
    return out


def questions(path: Path) -> list[dict]:
    if path.is_dir():
        return [q for file in sorted(path.glob("*.json")) for q in questions(file)]
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, dict):
        data = data["queries"] if isinstance(data.get("queries"), list) else [data]
    for q in data:
        if not (isinstance(q, dict) and isinstance(q.get("name"), str) and q["name"].isprintable()
                and isinstance(q.get("template"), str)):
            raise ValueError(f"{path}: a question has no readable name or no template")
    return data


def main(argv: list[str]) -> int:
    if len(argv) != 1 or argv[0].startswith("-"):
        print(__doc__, file=sys.stderr)
        return 2
    try:
        catalog = questions(Path(argv[0]))
        if not catalog:
            raise ValueError(f"{argv[0]}: no questions found")
        report = [(q["name"], findings(q["template"], q.get("params") or [])) for q in catalog]
    except (OSError, ValueError, TypeError, AttributeError) as exc:
        print(f"UNKNOWN: {exc}", file=sys.stderr)
        return 2
    for name, found in report:
        print(f"{name}: {'; '.join(found) or 'clean'}")
    named = sum(bool(found) for _, found in report)
    print(f"{len(report)} questions, {len(report) - named} clean, {named} not")
    return 1 if named else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
