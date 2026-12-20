# Plan one synthetic GitHub delivery offline

Use `scripts/github_delivery_plan.py` with `scripts` on the Python path.
Give `plan_delivery` the full body returned by `github_ingress.episode_for`
and the same synthetic payload, before batching or repository elision.
Supply the authenticated repository node ID separately from the payload.
Pass only current authorized `Watch(node_id, full_name)` bindings.
Reauthorize a rename or transfer. The opaque ID keeps its
[member graph](design/github-repository-graphs.md#write-contract).

The plan has one base-owned episode. The mapper describes a fork branch
and its repository without a direct PR-to-head predicate. The plan keeps
their exact mapper names in `plan.fork`, linked to the local activity and PR,
and preserves any existing local edges. These references are planning
metadata. They confer no authority to write or delete foreign facts.

For a fork, supply `admitted_types` as pairs of mapper entity name and
class for the repository and branch, independently proven in the target
post-state or explicitly admitted reference graphs. Missing evidence
raises `Refused` without a partial plan. A null head repository supplies
no reference. A partial repository object fails identity checks.

This checks partition ownership and foreign type requirements only.
It does not execute ROOT SHACL, authorize a write or change live ingress.
Run the synthetic examples with
`python3 -m unittest discover -s tests -p test_github_delivery_plan.py`.
