"""Report stable release tags that have no matching tag-producer journal record.

The governed tag producer creates each stable tag with one create-only ref
request and journals that request first. A tag on the forge with no verified
record for the same name and target was created some other way. This check
reads the forge's tags (``git ls-remote``) and a journal directory, both given
by the caller, and never creates, moves or deletes a tag.

Exit status: 0 when every enforced tag is journaled, 1 when any enforced tag
is not, 2 when the inputs cannot be read. A provenance finding is not a
content finding: it does not say the tag points at the wrong commit.
"""
# arming: operator- or schedule-invoked read-only audit; no tag writes.
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys


STABLE = re.compile(r"v((?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2})")
OID = re.compile(r"[0-9a-f]{40}")


class Unreadable(Exception):
    """An input could not be read; no provenance judgment is made."""


def version(tag):
    match = STABLE.fullmatch(tag)
    return tuple(map(int, match.group(1).split("."))) if match else None


def parse_ls_remote(text):
    """Map each stable tag to (target commit, annotated) from ls-remote output."""
    refs, peeled = {}, {}
    for line in text.splitlines():
        if not line.strip():
            continue
        oid, sep, ref = line.partition("\t")
        if not sep or not OID.fullmatch(oid) or not ref.startswith("refs/tags/"):
            raise Unreadable("unexpected ls-remote line")
        name = ref[len("refs/tags/"):]
        table = refs
        if name.endswith("^{}"):
            name, table = name[:-3], peeled
        if version(name) is None:
            continue
        if name in table:
            raise Unreadable("duplicate tag " + name)
        table[name] = oid
    if set(peeled) - set(refs):
        raise Unreadable("peeled tag without its ref")
    return {name: (peeled.get(name, oid), name in peeled) for name, oid in refs.items()}


def integrity(record):
    body = {key: value for key, value in record.items() if key != "integrity"}
    data = json.dumps(body, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(data).hexdigest()


def read_journal(directory, tag):
    """Return the journal record for tag, None when absent."""
    path = Path(directory) / (tag + ".json")
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise Unreadable("journal record unreadable: " + tag) from exc
    try:
        record = json.loads(text)
    except ValueError:
        return dict(_malformed=True)
    return record if isinstance(record, dict) else dict(_malformed=True)


def classify(tag, target, annotated, record):
    if annotated:
        # The producer only creates lightweight refs. An annotated tag was
        # made by `git tag -a` (or another tool) and pushed some other way.
        return "annotated"
    if record is None:
        return "unjournaled"
    if record.get("_malformed") or record.get("integrity") != integrity(record):
        return "journal-invalid"
    request = record.get("request")
    if (record.get("tag") != tag or not isinstance(request, dict)
            or request.get("ref") != "refs/tags/" + tag):
        return "journal-invalid"
    if request.get("sha") != target or record.get("source") != target:
        return "target-mismatch"
    if record.get("phase") != "verified":
        return "journal-pending"
    return "journaled"


def audit(tags, journal, enforce_from=None):
    floor = version(enforce_from) if enforce_from else None
    rows = []
    for tag in sorted(tags, key=version):
        target, annotated = tags[tag]
        status = classify(tag, target, annotated, read_journal(journal, tag))
        enforced = floor is None or version(tag) >= floor
        rows.append(dict(tag=tag, target=target, status=status, enforced=enforced))
    return rows


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--journal", required=True, type=Path,
                        help="tag-producer journal directory for this repository")
    parser.add_argument("--remote", default="origin", help="git remote to read tags from")
    parser.add_argument("--enforce-from", metavar="vX.Y.Z",
                        help="only tags at or above this version fail the check; "
                             "older tags are still reported")
    args = parser.parse_args(argv)
    if args.enforce_from and version(args.enforce_from) is None:
        parser.error("--enforce-from must be a stable vX.Y.Z tag")
    try:
        if not args.journal.is_dir():
            raise Unreadable("journal directory missing")
        listing = subprocess.run(["git", "ls-remote", "--tags", args.remote, "v*"],
                                 capture_output=True, text=True, timeout=60, check=True)
        rows = audit(parse_ls_remote(listing.stdout), args.journal, args.enforce_from)
    except (Unreadable, subprocess.SubprocessError, OSError) as exc:
        print(json.dumps(dict(state="UNKNOWN", reason=str(exc))))
        return 2
    failing = [row for row in rows if row["enforced"] and row["status"] != "journaled"]
    print(json.dumps(dict(state="ALERT" if failing else "OK", tags=rows), indent=2))
    return 1 if failing else 0


if __name__ == "__main__":
    sys.exit(main())
