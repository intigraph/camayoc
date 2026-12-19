#!/usr/bin/env python3
"""Run every declared interface discovery question, or report it as NOT RUN."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

import competency
import jev

ROOT = Path(__file__).resolve().parents[1]


class CommandScorer(competency.JevScorer):
    """Keep the competency verdict contract, with command-shaped criteria."""
    method = 'jev-interface-command-choice-v1'
    INSTRUCTIONS = (
        'The state is a user request to an interface. Choose the declared command '
        'whose described behavior fulfills that request. The options describe '
        'commands, not knowledge-graph questions. If no command fulfills the '
        'request, choose none-of-these.'
    )
    NONE_TEXT = 'None of these declared commands fulfills the user request.'


def evaluate(domain, emit=print):
    """Use the normal Jev credential resolver; missing and failed differ."""
    commands = domain['commands']
    cases = [(command, question) for command in commands
             for question in command.get('questions', [])
             if question['kind'] == 'discovery']
    if not cases:
        return []
    suite = [competency.Question(c['name'], n, description(c), 'interfaces',
                                f"interfaces/{domain['name']}.toml", 1)
             for n, c in enumerate(commands, 1)]
    results = []
    try:
        key = jev.resolve_key()
        scorer = CommandScorer(jev.JevClient(api_key=key)) if key else None
    except jev.JevError:
        scorer = None
        credential_error = True
    else:
        credential_error = False
    for command, question in cases:
        result = {'command': command['name'], 'question': question['question'],
                  'expected': question.get('routes'), 'state': 'failed'}
        if result['expected'] != command['name']:
            result['reason'] = 'discovery route must name its declaring command'
        elif credential_error:
            result['reason'] = 'Jev credential refused locally'
        elif scorer is None:
            result.update(state='not_run', reason='Jev credential unavailable')
        else:
            try:
                verdict = competency.map_question(question['question'], suite, scorer)
                result['verdict'] = verdict
                if (verdict['outcome'] == competency.MAPPED
                        and verdict['competency_id'] == result['expected']
                        and verdict['confidence'] is not None
                        and verdict['confidence'] >= 0.75):
                    result['state'] = 'passed'
                else:
                    result['reason'] = 'declared route did not map at confidence >= 0.75'
            except (jev.JevError, ValueError, KeyError, TypeError):
                # Never echo provider errors or credential material.
                result['reason'] = 'Jev discovery evaluation failed'
        label = {'passed': 'PASS', 'failed': 'FAIL', 'not_run': 'NOT RUN'}[result['state']]
        emit(f"{label} discovery {result['command']}: {result['question']}"
             + (f" ({result['reason']})" if 'reason' in result else ''))
        results.append(result)
    return results


def description(command):
    """Use the same parameter help advertised by CLI and MCP for routing."""
    parameters = '; '.join(f"{name}: {spec['help']}"
                           for name, spec in command.get('parameters', {}).items())
    return command['summary'] + (f' Parameters: {parameters}' if parameters else '')


def main(argv=None):
    domains = json.loads((ROOT / 'camayoc_cli/data/interfaces.json').read_text())
    pre = argparse.ArgumentParser(add_help=False)
    pre.add_argument('--declarations', type=Path)
    known, _ = pre.parse_known_args(argv)
    if known.declarations:
        # Same reader and duplicate rule as the runtime loader.
        sys.path.insert(0, str(ROOT))
        from camayoc_cli import interfaces
        local, _ = interfaces.read(known.declarations)
        if set(local) & set(domains):
            raise SystemExit('REFUSED: host-local domain duplicates a packaged domain')
        domains.update(local)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--declarations', type=Path, metavar='DIR',
                        help='also evaluate a generated host-local declaration directory')
    parser.add_argument('--domain', choices=sorted(domains))
    parser.add_argument('--json', action='store_true', help='emit structured results')
    parser.add_argument('--require-run', action='store_true',
                        help='refuse acceptance if any question could not run')
    args = parser.parse_args(argv)
    results = []
    for name in sorted(domains):
        if args.domain is None or args.domain == name:
            results.extend(evaluate(domains[name], (lambda _: None) if args.json else print))
    if args.json:
        print(json.dumps(results, indent=2))
    if any(r['state'] == 'failed' for r in results):
        return 1
    if args.require_run and any(r['state'] == 'not_run' for r in results):
        return 2
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
