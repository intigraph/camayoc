"""Resolve stored-query plane defaults using the publisher's routing table."""
import json

from . import planes

COST_QUERIES = {
    'camayoc_' + name for name in (
        'work_item_token_cost', 'work_item_spend_v1', 'principal_consumption_by_provider',
        'work_per_token', 'sessions_without_usage', 'provider_burn_window',
        'decision_cost', 'work_item_usage_records',
    )
}


def resolve(manifest, plane_ns=None):
    """Return a copy with the observed plane as the cost-read default.

    The plane namespace is `plane_ns` when given, else the configured one
    (CAMAYOC_PLANE_NS). Registration and drift checks must use the same one.
    """
    result = json.loads(json.dumps(manifest))
    if result['name'] in COST_QUERIES:
        records = (plane_ns + planes.ROUTES['observed']) if plane_ns else planes.plane_for('observed')
        for param in result['params']:
            if param['name'] == 'records':
                param.update(required=False, default=records)
    return result

