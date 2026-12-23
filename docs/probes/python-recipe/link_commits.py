"""Link each commit to the work item its message names. Abstain when none is known."""
from re import escape, search

TYPE = '<http://www.w3.org/1999/02/22-rdf-syntax-ns#type>'
LABEL = '<http://www.w3.org/2000/01/rdf-schema#label>'
IDENTIFIER = '<http://purl.org/dc/terms/identifier>'


def recipe(params, pendant):
    ns = params['namespace']
    items = {o.strip('"'): s for s, p, o in pendant if p == IDENTIFIER}
    commits = {s for s, p, o in pendant if p == TYPE and o == f'<{ns}GitCommit>'}
    pattern = r'\b' + escape(params['project']) + r'-[a-z0-9]+\b'
    propose, effects = [], []
    for s, p, o in pendant:
        if p != LABEL or s not in commits:
            continue
        found = search(pattern, o)
        if found and found.group(0) in items:
            propose.append((s, f'<{ns}implements>', items[found.group(0)]))
        else:
            effects.append({'command': 'example.report-unlinked', 'arguments': {'commit': s}})
    return {'propose': propose, 'effects': effects}
