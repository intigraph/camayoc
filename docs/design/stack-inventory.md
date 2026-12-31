# Stack inventory

Implementation status: source only. Camayoc tests its requirement producer and
stored query against the installed-software profile from Quechua v0.20.0.
This repository does not deploy the profile or report host data.

Use `vendor/quechua/installed-software/shapes.ttl` with the profile's
`vocabulary.ttl`. The adjacent `pin.json` records the upstream commit and
checksum of each file. The migration table `iri-map.json` is for verification
only. The wheel carries the shapes and the vocabulary beside the stored query,
but `cy init` does not load them.
Host identities, host types and host role predicates stay in their existing
namespace. The stack role predicate is `q:stackRole`. Member, requirement
and state identifiers keep their existing instance namespace.

A host can run an old release of a stack member for weeks without anyone being
told. This slice records what the stack requires and what each host has, so the
difference is one read: `stack_install_gap`. The questions it answers are in
`competency/stack-inventory.md`.

## Required state

`scripts/stack_requirements.py` prints one `StackMember` and one
`SoftwareRequirement` per member. It types no version. It reads:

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

A host needs a member when one of its `q:stackRole` values matches the
requirement's `requiredOnRole`. Which host has which role is deployment data and
does not belong in this repository. The map uses three roles:
`agent-workstation`, `graph-server` and `brief-server`.

## Installed state

Each (host, member) pair is a `HostProgramPair`, and its `installState` is a
Quipu fluent with policy `latest`. The report's fields are held in two places:

| Field | Where |
| --- | --- |
| host, member | the `HostProgramPair` |
| the PATH that was searched | `searchedPath` on the `InstallState` |
| version, path, on that PATH or not, order on it | the `InstalledCopy` nodes of the `InstallState` |
| observed at | `qp:asOf` on the fluent observation, from the host's clock |
| received at | `qp:recordedOn` on the fluent observation, set by Quipu from its own clock |
| reporter | `qp:writer` on the fluent observation, set by Quipu from the credential |

The fluent's value is the `InstallState` node, not a bare version. One value has
to carry every copy, or a duplicate and its path would be lost. Name the node by
a digest of the host, member, searched PATH and copies. An unchanged host then
reports the same value again, and a subscriber to the fluent hears only real
changes.

A program can be installed and still not run, because the job that calls it has a
PATH without the program's folder. A login shell on the same host finds it, so
nobody notices. Three rules keep that case apart from a missing program:

- `searchedPath` is required, also when nothing was found. It is the exact value
  of the PATH variable of the job, as one string: not shortened, expanded,
  sorted or cleaned. The same folders in another order are another value, because
  another copy can run.
- `onSearchedPath` is required on each copy.
- `pathOrder` is required on a copy that is on the PATH, and refused on a copy
  outside it. Outside copies do not count in the order.

The terms are new. Quechua has none for this: its `onPath` relates a record to an
`ExecutionPath`, which is something else.

A reporter does this for each member its host needs:

1. Find every copy of `executableName` along its own PATH, in order, and then in
   the usual install folders that are not on it. Run it from the scheduler, not
   from a login shell. Ask each copy for its version, and leave
   `schema:softwareVersion` out when a copy does not answer.
2. Write the `HostProgramPair` and `InstallState` to the inventory graph as an
   ordinary governed write. `copiesFound` counts all copies. When nothing is
   installed, write `copiesFound 0` and the `searchedPath`.
3. Append the observation with `POST /fluent/observations`, using property shape
   `q:InstallStateFluent`.

A copy outside the PATH looks like this:

```turtle
@prefix q: <https://w3id.org/intigraph/quechua/ns#> .
@prefix schema: <https://schema.org/> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .

<https://example.org/stack/state/4f1c> a q:InstallState ;
    rdfs:label "tool on box: 1 copy, none on PATH" ;
    q:searchedPath "/usr/local/bin:/usr/bin:/bin" ;
    q:copiesFound 1 ;
    q:installedCopy <https://example.org/stack/state/4f1c/1> .
<https://example.org/stack/state/4f1c/1> a q:InstalledCopy ;
    q:installedPath "/home/ci/.local/bin/tool" ;
    schema:softwareVersion "1.9.0" ;
    q:onSearchedPath false .
```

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
| gap | `off_path` | copies are installed, but none is on the searched PATH; one row for each |
| gap | `duplicate` | an extra copy on the searched PATH; one row for each |
| unknown | `not_reported` | no report both observed and received since `reported_since`; the last known state is shown |
| unknown | `version_unknown` | the version was not read, or is not three dotted numbers |
| unknown | `nothing_to_compare` | no requirement in force matches the role of any host |

Every row of a reported pair shows `searchedPath`. A row about a copy also shows
its `path`, its version when that was read, and `onPath`. A copy outside the PATH
beside one on it gives no row: it cannot run by name, so it is no duplicate and
does not change which copy is compared.

A missing or old report proves nothing about the host. After the interval every
result reads as `not_reported`, also `missing` and `off_path`. The row still
shows the last known state: `onPath` true or false for a copy, no `path` when none
was found, and no `reportedAt` when the host never reported.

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
be too long. A changed PATH, or any other copy added or removed, is a new state,
so the age can also be too short.

## Limits

- Versions compare as three numbers. A source build that reports a commit is
  `version_unknown`.
- `missing` means that the reporter found no copy on the searched PATH or in the
  other folders it looks in. The record does not name those other folders.
- Quipu keeps every fluent observation and has no roll-up. Choose the reporting
  interval with that in mind. With 104 pairs and 7,488 observations, the query
  took about 1 to 2 seconds on Quipu 0.19.28.
- Quipu refuses fluent records from anything but its native writer. The engine
  tests therefore use stand-in fluent terms, and one test drives the real writer
  over HTTP.
