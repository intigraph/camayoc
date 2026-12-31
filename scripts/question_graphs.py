#!/usr/bin/env python3
"""Which stored questions choose their own graph?

A stored question that contains GRAPH, FROM or SERVICE isn't held to the graph its
caller is limited to. So only a question reported here as ``clean`` belongs in the
connector's CONNECTOR_QUESTIONS.

    python3 scripts/question_graphs.py queries/              # a directory of question files
    python3 scripts/question_graphs.py catalog.json          # one question, a list, or {"queries": [...]}

It reads the files it is given and contacts nothing. Words inside comments, strings,
IRIs, prefixed names and variables don't count. ``graph from a variable`` and ``graph
from a parameter`` mark the questions whose reach isn't fixed in the template. It also
reports a parameter that isn't a number and stands outside a string or IRI, because its
value could add such a word.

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


def _tokens(template: str):
    return [(m.lastgroup, m[0]) for m in TOKEN.finditer(template) if m.lastgroup != "comment"]


def findings(template: str, params=()) -> list[str]:
    """What lets this template leave its caller's graph; empty when nothing does."""
    types = {p.get("name"): p.get("type") for p in params}
    # A keyword may be spelled with \\uXXXX escapes, so read the template with and without them.
    decoded = re.sub(r"\\u([0-9A-Fa-f]{4})|\\U([0-9A-Fa-f]{8})",
                     lambda m: chr(min(int(m[1] or m[2], 16), 0x10FFFF)), template)
    out = []
    for text in dict.fromkeys((template, decoded)):
        tokens = _tokens(text)
        for i, (kind, token) in enumerate(tokens):
            found = None
            if kind == "word" and token.upper() in KEYWORDS:
                rest = [t for t in tokens[i + 1:i + 3] if t[1].upper() not in ("NAMED", "SILENT")]
                kind, target = rest[0] if rest else ("other", "")
                why = (" (graph from a variable)" if kind == "variable" else
                       " (graph from a parameter)" if "{" in target and kind in ("iri", "parameter") else "")
                found = f"{token.upper()} {target}{why}"
            elif kind == "parameter" and token[1:-1] in types and types[token[1:-1]] != "int":
                found = f"{token} stands outside a string or IRI"
            if found and found not in out:
                out.append(found)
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
