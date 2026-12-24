# Stack inventory

Implementation status: source only. The vocabulary, shapes, requirement
producer and stored query are here and tested. No host reporter exists yet, and
nothing here loads the shapes, the requirements or a report into a Quipu store.

A host can run an old release of a stack member for weeks without anyone being
told. This slice records what the stack requires and what each host has, so the
difference is one read: `stack_install_gap`. The questions it answers are in
`competency/stack-inventory.md`.

## Required state

`scripts/stack_requirements.py` prints one `StackMember` and one
`StackRequirement` per member. It types no version. It reads:

- the reviewed map `mappings/stack-members.json`: the program to look for, the
  repository, the tag format, where the pin is, and the host roles that need the
  member;
- Tambo's reviewed pins, from a full git checkout. `requiredFrom` is the commit
  that set this member's pin to its present version, not the last commit that
  touched the file;
- the latest release, through the forge provider (`CAMAYOC_FORGE`).

The required version is the reviewed pin. A member with no pin is required at
its latest release. If any source cannot be read, the script prints nothing and
exits 1.

```bash
python3 scripts/stack_requirements.py --pins ../tambo > requirements.ttl
```

Records are never edited. A new release, pin or role list gives a new record,
and the one with the latest `sourcedAt` is in force. The same sources always
give the same bytes, so repeating a load adds nothing.

A host needs a member when one of its `aegis:stackRole` values matches the
requirement's `requiredOnRole`. Which host has which role is deployment data and
does not belong in this repository. The map uses three roles:
`agent-workstation`, `graph-server` and `brief-server`.

## Installed state

Each (host, member) pair is a `StackInstallation`, and its `installState` is a
Quipu fluent with policy `latest`. The report's fields are held in two places:

| Field | Where |
| --- | --- |
| host, member | the `StackInstallation` |
| version, path, order on PATH | the `InstalledCopy` nodes of the `InstallState` |
| observed at | `qp:asOf` on the fluent observation, from the host's clock |
| received at | `qp:recordedOn` on the fluent observation, set by Quipu from its own clock |
| reporter | `qp:writer` on the fluent observation, set by Quipu from the credential |

The fluent's value is the `InstallState` node, not a bare version. One value has
to carry every copy on PATH, or a duplicate and its path would be lost. Name the
node by a digest of the host, member and copies. An unchanged host then reports
the same value again, and a subscriber to the fluent hears only real changes.

A reporter does this for each member its host needs:

1. Find every copy of `memberProgram` along PATH, in order, and ask each for its
   version. Leave `installedVersion` out when a copy does not answer.
2. Write the `StackInstallation` and `InstallState` to the inventory graph as an
   ordinary governed write. When nothing is installed, write `copiesFound 0`.
3. Append the observation with `POST /fluent/observations`, using property shape
   `aegis:StackInstallStateFluent`.

The inventory graph must be a named graph of its own, because Quipu grants no
fluent writer access to ROOT. The store must have the `quipu-fluents-v1` shapes
loaded, and the reporter needs a named credential.

## Reading the gap

`stack_install_gap` takes `inventory` (the graph) and `reported_since` (now
minus the reporting interval).

The query needs Quipu 0.16.1 or later. Version 0.14.1 compares `xsd:dateTime`
values as text, so a report in another time zone can read as fresh when it is
stale.

| status | reason | meaning |
| --- | --- | --- |
| gap | `behind`, `ahead` | the copy that runs is older or newer than required |
| gap | `missing` | the host reported that no copy is installed |
| gap | `duplicate` | an extra copy on PATH; one row for each |
| unknown | `not_reported` | no report both observed and received since `reported_since`; the last known state is shown |
| unknown | `version_unknown` | the version was not read, or is not three dotted numbers |
| unknown | `nothing_to_compare` | no requirement in force matches the role of any host |

No rows means that every required pair reported in time and is current. A bad
`reported_since` makes every pair `not_reported`, so it cannot pass as current.

Both times must be inside the interval. A host whose clock is ahead could
otherwise send one report and then read as current for as long as its clock was
wrong. A recent receipt does not help an old observation either.

`since` is the start of the gap: the later of when the version became required
and when this state was first reported. Each report counts from the earlier of
its observation and its receipt, so a clock that is ahead cannot move the start
into the future, and a repeated report does not reset it. A lagging clock is not
corrected. The gap's age is now minus `since`. If a host returns to an earlier
state, `since` counts from the first time it was in that state, so the age can
be too long but not too short.

## Limits

- Versions compare as three numbers. A source build that reports a commit is
  `version_unknown`.
- Quipu keeps every fluent observation and has no roll-up. Choose the reporting
  interval with that in mind. With 104 pairs and 7,488 observations, the query
  took about 1 to 2 seconds on Quipu 0.19.28.
- Quipu refuses fluent records from anything but its native writer. The engine
  tests therefore use stand-in fluent terms, and one test drives the real writer
  over HTTP.
