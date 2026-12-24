#!/usr/bin/env python3
"""Emit what the stack requires of each member, as Turtle on stdout.

Reads the reviewed member map (mappings/stack-members.json), the installer's
pins from a git checkout of its repository, and each member's latest release
from the configured forge. No version is typed here or in the map.

The output is deterministic: a requirement is named by a digest of its content
and dated by its sources, so running this again with nothing changed emits the
same triples. All or nothing: if one member's release or pin cannot be read,
nothing is printed and the exit status is 1, because a member left out would
drop out of stack_install_gap without a trace.

This only prints. Loading the output is a governed write into the inventory
graph (docs/design/stack-inventory.md).

    python3 scripts/stack_requirements.py --pins ../tambo --pins-ref origin/main
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tomllib
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import forge_provider  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
MEMBERS = ROOT / "mappings" / "stack-members.json"
INSTANCE_NS = os.environ.get("CAMAYOC_STACK_NS", "https://camayoc.local/stack/")
VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")
PREFIXES = """@prefix aegis: <http://aegis.gastown.local/ontology/> .
@prefix prov: <http://www.w3.org/ns/prov#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .
"""


class SourceError(RuntimeError):
    """A required version could not be read from its source."""


def utc(instant: str) -> str:
    """One spelling for every instant, so equal times compare equal as text."""
    parsed = datetime.fromisoformat(instant.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise SourceError(f"instant without a timezone: {instant!r}")
    return parsed.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def git(checkout: Path, *args: str) -> str | None:
    out = subprocess.run(["git", "-C", str(checkout), *args], capture_output=True, text=True, check=False)
    return out.stdout if out.returncode == 0 else None


def pinned_version(text: str | None, table: str | None) -> str | None:
    if text is None:
        return None
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        return None
    return (data.get(table) or {}).get("version") if table else data.get("version")


def read_pin(checkout: Path, ref: str, pin: dict) -> dict:
    """The pinned version, and the commit that set the pin to it.

    The pin file changes whenever any tool in it moves, so its newest commit
    does not date this pin. Walk back to where this version starts.
    """
    file, table = pin["file"], pin.get("table")
    if (git(checkout, "rev-parse", "--is-shallow-repository") or "").strip() != "false":
        raise SourceError(f"{checkout} is not a full git checkout; a pin cannot be dated without history")
    log = git(checkout, "log", "--first-parent", "--format=%H %cI", ref, "--", file)
    history = [line.split(" ", 1) for line in (log or "").splitlines()]
    if not history:
        raise SourceError(f"no history for {file} at {ref}")
    version = pinned_version(git(checkout, "show", f"{ref}:{file}"), table)
    if not version or not VERSION.fullmatch(version):
        raise SourceError(f"{file} {table or ''} has no x.y.z version at {ref}")
    set_by = None
    for commit, date in history:
        if pinned_version(git(checkout, "show", f"{commit}:{file}"), table) != version:
            break
        set_by = {"version": version, "commit": commit, "at": utc(date), "file": file}
    if set_by is None:
        raise SourceError(f"{file} at {ref} does not match its newest commit")
    return set_by


def read_release(forge: forge_provider.Forge, repo: str, tag: str) -> dict:
    release = forge.latest_release(repo)
    if release is None:
        raise SourceError(f"{repo}: the forge gave no latest release")
    match = re.fullmatch(re.escape(tag).replace(re.escape("{version}"), f"({VERSION.pattern})"), release["tag"])
    if not match:
        raise SourceError(f"{repo}: latest release tag {release['tag']!r} does not match {tag!r}")
    return {"version": match[1], "at": utc(release["published_at"]), "url": release["url"]}


def requirement(name: str, member: dict, release: dict, pin: dict | None, reviewed_at: str,
                pin_repository_url: str) -> dict:
    sources = [release["url"]]
    if pin:
        sources.append(f"{pin_repository_url}/blob/{pin['commit']}/{pin['file']}")
    record = {
        "member": name,
        "program": member["program"],
        "released": release["version"],
        "pin": pin["version"] if pin else None,
        "roles": sorted(member["roles"]),
        "required_from": pin["at"] if pin else release["at"],
        "sourced_at": max(release["at"], utc(reviewed_at), *([pin["at"]] if pin else [])),
        "sources": sorted(sources),
    }
    record["digest"] = hashlib.sha256(json.dumps(record, sort_keys=True).encode()).hexdigest()
    return record


def collect(members: dict, checkout: Path, ref: str, forge: forge_provider.Forge) -> list[dict]:
    url = forge.repository_url(members["pin_repository"])

    def one(item):
        name, member = item
        release = read_release(forge, member["repo"], member["tag"])
        pin = read_pin(checkout, ref, member["pin"]) if "pin" in member else None
        return requirement(name, member, release, pin, members["reviewed_at"], url)

    with ThreadPoolExecutor(max_workers=4) as pool:
        return list(pool.map(one, sorted(members["members"].items())))


def turtle(records: list[dict], ns: str = INSTANCE_NS) -> str:
    q = json.dumps  # a Turtle string literal takes the same escapes
    blocks = [PREFIXES]
    for r in records:
        member = f"<{ns}member/{r['member']}>"
        required = r["pin"] or r["released"]
        lines = [
            f"{member} a aegis:StackMember ;",
            f"    rdfs:label {q(r['member'])} ;",
            f"    aegis:memberProgram {q(r['program'])} .",
            "",
            f"<{ns}requirement/{r['member']}/{r['digest'][:32]}> a aegis:StackRequirement ;",
            f"    rdfs:label {q(r['member'] + ' required at ' + required)} ;",
            '    aegis:sourceKind "observed" ;',
            f"    aegis:requirementFor {member} ;",
            f"    aegis:releasedVersion {q(r['released'])} ;",
        ]
        if r["pin"]:
            lines.append(f"    aegis:reviewedPin {q(r['pin'])} ;")
        lines += [
            f"    aegis:requiredFrom {q(r['required_from'])}^^xsd:dateTime ;",
            f"    aegis:sourcedAt {q(r['sourced_at'])}^^xsd:dateTime ;",
            f"    aegis:requiredOnRole {' , '.join(q(role) for role in r['roles'])} ;",
            f"    prov:wasDerivedFrom {' , '.join(f'<{s}>' for s in r['sources'])} .",
        ]
        blocks.append("\n".join(lines) + "\n")
    return "\n".join(blocks)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--pins", type=Path, required=True, help="git checkout of the repository that holds the pins")
    parser.add_argument("--pins-ref", default="origin/main", help="ref to read the pins at (default: origin/main)")
    parser.add_argument("--members", type=Path, default=MEMBERS, help="reviewed member map")
    args = parser.parse_args()
    try:
        records = collect(json.loads(args.members.read_text()), args.pins, args.pins_ref, forge_provider.provider())
    except (SourceError, forge_provider.UnsupportedForge) as error:
        print(f"stack requirements not emitted: {error}", file=sys.stderr)
        return 1
    print(turtle(records), end="")
    return 0


if __name__ == "__main__":
    sys.exit(main())
