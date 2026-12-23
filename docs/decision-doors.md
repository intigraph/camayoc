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

Quipu 0.19.28 treats a missing value on a simple minimum count as
existing debt when an episode reuses a historical Decision. The logical
constraint allows an absent door so that links and descriptions can still
be added. Supplying a door later activates the reason check.

Merging does not load shapes. Upgrade writers first, then load the profiles
separately. To roll back, reload the previous shapes under their original
names and remove any separately loaded companion. Restore the prior CLI
to undo its local prompt. Existing records need no rewrite.
