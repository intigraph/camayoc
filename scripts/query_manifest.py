"""Resolve stored-query plane defaults using the publisher's routing table."""
import json
import sys
from pathlib import Path

import planes

COST_QUERIES = {
    'camayoc_' + name for name in (
        'work_item_token_cost', 'principal_consumption_by_provider',
        'work_per_token', 'sessions_without_usage', 'provider_burn_window',
        'decision_cost', 'work_item_usage_records',
    )
}


def resolve(manifest):
    """Return a copy with the configured observed plane as the cost-read default."""
    result = json.loads(json.dumps(manifest))
    if result['name'] in COST_QUERIES:
        for param in result['params']:
            if param['name'] == 'records':
                param.update(required=False, default=planes.plane_for('observed'))
    return result


if __name__ == '__main__':
    print(json.dumps(resolve(json.loads(Path(sys.argv[1]).read_text()))))
