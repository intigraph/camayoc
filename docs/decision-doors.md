# Classifying a Decision

Before writing or queueing a Decision, `cy record decision` and MCP
`record_decision` require one choice. The prompt reads

> Not recorded. Choose --door two-way for reversible work. The team decides at the recommendation and records the assumption and rollback. Choose --door one-way for money, deletion, external sends, security posture, or the operator's presence or credentials. This requires the operator and does not grant approval. Otherwise give --door-override REASON with a nonblank reason. Choose exactly one.

In MCP supply either `door` or `doorOverride`. For raw Turtle and episodes,
set `door` to `two-way`, `one-way`, or `override`. Only `override` requires
and permits a nonblank `doorOverride` reason. The CLI and MCP write both
properties for an override. A one-way classification records that the operator is needed or
has ruled. Obtain evidence of consent separately.

## Store compatibility and rollout

Core and agent memory require exactly one door on creation.
Core also includes the w3id Quechua rule, available separately in
`governance/decision-doors.ttl` alongside the frozen governance artifact.
Use the predicates in the same namespace as the Decision class for the
original and w3id Quechua profiles.

Use Quipu v0.16.1 or newer to enforce the rule on the server. It is the
oldest tested version that refuses an invalid `/episode` write by default,
returns the prompt, and still accepts an episode that reuses a Decision
recorded before the rule. `/knot` refused every invalid shape on every version
below.

| Quipu tested | Invalid `/episode`, default settings | Episode reusing an old Decision |
|---|---|---|
| v0.14.1, v0.15.0 | written, no violation reported | accepted |
| v0.14.1, v0.15.0 with `validate_on_write = true` | refused, without the prompt text | refused |
| v0.16.0 | refused, with the prompt except as noted below | refused |
| v0.16.1, v0.16.6, v0.19.11, 0.19.28 | refused with the prompt | accepted |

Up to v0.16.0, an override without a reason, or a reason beside `two-way` or
`one-way`, is refused as `OR not satisfied` instead of with the prompt, on
`/knot` too.

On the versions that refuse reuse, a `/knot` write that repeats the type of an
old Decision is refused too. Give that Decision a door first, or write only the
new link or description through `/knot` without repeating the type.

The desktop extension bundles v0.14.1 with `validate_on_write = true`. It
records through `cy`, which asks for a door before it contacts the store and
can still supersede a Decision that has none.

From v0.16.1, a missing value on a simple minimum count is existing debt when
an episode reuses a historical Decision. The logical constraint allows an
absent door so that links and descriptions can still be added. Supplying a door
later activates the reason check.

Merging does not load shapes. Upgrade writers first, then load the profiles
separately. To roll back, reload the previous shapes under their original
names and remove any separately loaded companion. Restore the prior CLI
to undo its local prompt. Existing records need no rewrite.
