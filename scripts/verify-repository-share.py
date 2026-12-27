#!/usr/bin/env python3
"""Bounded readback; build policy and credentials stay on the trusted host.

For a recorded owner alias, REPOSITORY_SHARE_STACK_MAP must name the operator's
existing stack-owner map. Missing or invalid declarations refuse the alias.
Literal repository matches do not need a map or an identity API lookup.
"""

import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import resource
import subprocess
import sys
import tarfile
import tempfile
import time

spec = importlib.util.spec_from_file_location("publisher", Path(__file__).with_name("publish_repository_share.py"))
publisher = importlib.util.module_from_spec(spec)
spec.loader.exec_module(publisher)

# A non-literal receipt needs both the trusted stack migration map and GitHub's
# immutable numeric identity. Exact matches retain the existing offline contract.
REPOSITORY_ID = 1324782492

# The whole wait, reads included, ends within this time.
WAIT_SECONDS = 40 * 60
PAUSE_SECONDS = 30
READ_SECONDS = 45

# The producer's public status. It can only end the wait early with a failure;
# it never proves a pendant. Anything outside this contract is unknown.
STATUS_SCHEMA = "repository-share-status/v1"
STATUS_BYTES = 4096
STATUS_FIELDS = {"schema", "repository", "release_tag", "state", "queued_ahead", "failure_class", "updated_at"}
# These sentences are ours. Text from the status file is never printed.
FAILURE_CLASSES = {
    "content-rejected": "the receiver check refused the archive content; fix the content and release again",
    "source-mismatch": "the source is not what the release tag declares; fix the repository and release again",
    "unsupported-release": "the release has no supported archive publisher; release again from a current main",
    "policy-unavailable": "the publication policy could not be read; the producer's operator must act",
    "build-failed": "the archive build failed; the producer's operator has the details",
    "verification-failed": "the published files did not verify; inspect them and never overwrite them",
    "publication-failed": "the upload or its readback failed; the producer's operator must act",
    "publication-held": "an operator holds publication",
    "timeout": "the archive build ran out of time; the producer's operator must act",
    "interrupted": "the archive build stopped without a result; the producer's operator must act",
    "superseded": "a newer release came before this build started and gets the pendant instead",
    "operator-required": "an earlier attempt is retained; the producer's operator must act",
}


def declared_aliases(delivered, expected):
    selected = os.environ.get("REPOSITORY_SHARE_STACK_MAP")
    try:
        if not selected:
            raise ValueError("missing stack-owner map")
        raw = Path(selected).read_bytes()
        if len(raw) > 65536:
            raise ValueError("oversized stack-owner map")
        data = json.loads(raw)
        legacy, target = data["legacy_owner"], data["target_owner"]
        if (not all(isinstance(x, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]*", x)
                    for x in (legacy, target)) or legacy == target
                or not isinstance(data["repositories"], dict)):
            raise ValueError("invalid migration owners")
        canonical_owner = data["repositories"]["camayoc"]
        if canonical_owner not in (legacy, target):
            raise ValueError("invalid repository owner")
        aliases = {legacy + "/camayoc", target + "/camayoc"}
        if delivered not in aliases or expected not in aliases:
            raise ValueError("undeclared alias")
        return canonical_owner + "/camayoc"
    except (OSError, ValueError, KeyError, TypeError):
        raise ValueError("repository/source/tag/provenance mismatch: undeclared alias or unavailable stack-owner map") from None


def verify_repository_identity(delivered, expected):
    if not isinstance(delivered, str) or not isinstance(expected, str):
        raise ValueError("repository/source/tag/provenance mismatch: invalid repository")
    if delivered == expected:
        return
    canonical = declared_aliases(delivered, expected)
    for repository in sorted({delivered, expected}):
        try:
            result = subprocess.run(
                ["gh", "api", "repos/" + repository, "--jq", "{id,full_name}"],
                capture_output=True, text=True, timeout=20, check=True,
            )
            if len(result.stdout) > 65536:
                raise ValueError("oversized identity response")
            identity = json.loads(result.stdout)
        except (OSError, subprocess.SubprocessError, ValueError):
            raise ValueError("repository identity lookup unavailable; refusing verification") from None
        if (not isinstance(identity, dict) or type(identity.get("id")) is not int
                or identity["id"] != REPOSITORY_ID or identity.get("full_name") != canonical):
            raise ValueError("repository/source/tag/provenance mismatch: repository id or alias changed")


def release_jobs_inventory(revision):
    """Read jobs inputs from the requested commit, independently of checkout bytes."""
    source = Path(__file__).resolve().parents[1]
    with tempfile.TemporaryDirectory(prefix="verify-jobs-source-") as temp:
        pack = Path(temp) / "packs/jobs"
        for name in publisher.JOBS_FILES:
            target = pack / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(subprocess.run(
                ["git", "-C", str(source), "show", revision + ":packs/jobs/" + name],
                check=True, capture_output=True,
            ).stdout)
        return publisher.jobs_inventory(Path(temp))


def verify(folder, tag, revision):
    if not re.fullmatch(r"v\d+\.\d+\.\d+(?:[.-][A-Za-z0-9.-]+)?", tag) or not re.fullmatch("[0-9a-f]{40}", revision):
        raise ValueError("invalid release identity")
    archive = folder / ("camayoc-" + tag + "-repository.pendant.tar.gz")
    sha = hashlib.sha256(archive.read_bytes()).hexdigest()
    if archive.with_name(archive.name + ".sha256").read_text() != sha + "  " + archive.name + "\n":
        raise ValueError("archive checksum mismatch")
    proof = json.loads(archive.with_name(archive.name + ".provenance.json").read_text())
    expected = {
        "schema": "quipu.repository-share-producer/v1",
        "source_repository": publisher.repository_identity(),
        "source_revision": revision,
        "release_tag": tag,
        "archive_sha256": sha,
        "destination": "outward",
    }
    if any(proof.get(k) != v for k, v in expected.items() if k != "source_repository"):
        raise ValueError("repository/source/tag/provenance mismatch")
    verify_repository_identity(proof.get("source_repository"), expected["source_repository"])
    for key in ("quipu_sha256", "quipu_server_sha256", "bobbin_sha256"):
        if not re.fullmatch("[0-9a-f]{64}", proof.get(key, "")):
            raise ValueError("missing engine/indexer digest")
    if not re.fullmatch("[0-9a-f]{40}", proof.get("engine_source_revision", "")):
        raise ValueError("missing engine source pin")
    with tempfile.TemporaryDirectory(prefix="verify-pendant-") as temp:
        stage = Path(temp)
        with tarfile.open(archive) as tar:
            members = tar.getmembers()
            if len(members) != len({m.name for m in members}) or any(
                not m.isfile() or m.name not in publisher.MEMBERS for m in members
            ):
                raise ValueError("unexpected, duplicate, or unsafe archive member")
            # Every member is a flat allowlisted regular file; no path, link or device extraction.
            for member in members:
                (stage / member.name).write_bytes(tar.extractfile(member).read())
        publisher.check_share(stage)
        if proof.get("jobs_pack") != release_jobs_inventory(revision):
            raise ValueError("jobs source inventory mismatch")
        if proof.get("member_sha256") != {p.name: publisher.digest(p) for p in stage.iterdir()}:
            raise ValueError("share member digest mismatch")
    return expected


def unique_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("duplicate status field")
    return fields


def parse_status(raw, repository, tag):
    """The (state, queued_ahead, failure_class) of a valid status, else None."""
    try:
        if len(raw) > STATUS_BYTES:
            return None
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_fields)
    except (ValueError, RecursionError):
        return None
    if (not isinstance(data, dict) or set(data) != STATUS_FIELDS or data["schema"] != STATUS_SCHEMA
            or data["repository"] != repository or data["release_tag"] != tag
            or not isinstance(data["updated_at"], str)
            or not re.fullmatch("[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", data["updated_at"])):
        return None
    state, ahead, failure = data["state"], data["queued_ahead"], data["failure_class"]
    if state == "queued":
        valid = type(ahead) is int and 0 <= ahead <= 99 and failure is None
    elif state == "failed":
        valid = ahead is None and isinstance(failure, str) and failure in FAILURE_CLASSES
    else:
        valid = state in ("building", "published") and ahead is None and failure is None
    return (state, ahead, failure) if valid else None


def limit_status_size():
    """In the child only: the kernel refuses a status download over the limit."""
    resource.setrlimit(resource.RLIMIT_FSIZE, (STATUS_BYTES, STATUS_BYTES))


def wait(tag, revision, attempts=80, pause=time.sleep, run=subprocess.run, clock=time.monotonic):
    if not re.fullmatch(r"v\d+\.\d+\.\d+(?:[.-][A-Za-z0-9.-]+)?", tag) or not re.fullmatch("[0-9a-f]{40}", revision):
        raise ValueError("invalid release identity before lookup")
    end = clock() + WAIT_SECONDS
    repository = publisher.repository_identity()
    stem = "camayoc-" + tag + "-repository.pendant.tar.gz"
    names = (stem, stem + ".sha256", stem + ".provenance.json")
    status_name = "camayoc-" + tag + "-repository-share-status.json"
    last_read = "not attempted"
    last_state = "unknown"

    def download(folder, patterns, **options):
        left = end - clock()
        if left <= 0:
            raise subprocess.TimeoutExpired("gh", 0)
        return run(
            [
                "gh",
                "release",
                "download",
                tag,
                "--repo",
                repository,
                "--dir",
                folder,
                *(arg for name in patterns for arg in ("--pattern", name)),
            ],
            capture_output=True,
            text=True,
            timeout=min(READ_SECONDS, left),
            **options,
        )

    def verified_set():
        """Verify one fresh complete set; None while a file is absent."""
        nonlocal last_read
        with tempfile.TemporaryDirectory(prefix="repository-pendant-readback-") as temp:
            folder = Path(temp)
            try:
                result = download(temp, names)
                last_read = "exit=" + str(result.returncode)
                if result.returncode == 0:
                    # A download may succeed while the producer is still uploading.
                    # Only absence is retried; a complete set that fails any
                    # integrity check below is refused at once. Each attempt
                    # starts empty, so files from two reads are never combined.
                    absent = [name for name in names if not (folder / name).is_file()]
                    if not absent:
                        return verify(folder, tag, revision)
                    last_read = "absent: " + ", ".join(absent)
            except subprocess.TimeoutExpired:
                last_read = "read timeout"
        return None

    def producer_status():
        """One bounded read; absent, unreadable or invalid is None."""
        with tempfile.TemporaryDirectory(prefix="repository-share-status-") as temp:
            try:
                if download(temp, (status_name,), preexec_fn=limit_status_size).returncode != 0:
                    return None
                with (Path(temp) / status_name).open("rb") as source:
                    raw = source.read(STATUS_BYTES + 1)
            except (OSError, subprocess.SubprocessError, ValueError):
                return None
        return parse_status(raw, repository, tag)

    for number in range(attempts):
        proof = verified_set()
        if proof:
            return proof
        status = producer_status()
        if status:
            state, ahead, failure = status
            if state == "failed":
                # The files win over the status, also when they arrived between
                # the two reads.
                proof = verified_set()
                if proof:
                    return proof
                raise ValueError("repository pendant producer failed: " + failure + ": " + FAILURE_CLASSES[failure])
            shown = "queued, builds ahead: " + str(ahead) if state == "queued" else state
            if shown != last_state:
                last_state = shown
                print("repository pendant producer: " + shown, file=sys.stderr, flush=True)
        if number + 1 < attempts:
            if end - clock() <= PAUSE_SECONDS:
                break
            pause(PAUSE_SECONDS)
    raise ValueError("repository pendant unverified after bounded trusted-producer wait; last known producer state: "
                     + last_state + "; " + last_read)


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit("usage: verify-repository-share.py <release-tag> <exact-release-sha>")
    print(json.dumps(wait(sys.argv[1], sys.argv[2])))
