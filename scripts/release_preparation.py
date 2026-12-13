"""Check release eligibility from the fetched tag, main and GitHub PR evidence.

The producer checks both plugin manifests even when a release also updates
the wheel and documentation. This proof does not authenticate the tag creator;
it refuses annotated tags, which the producer never makes, and
scripts/release_tag_provenance.py reports tags with no producer journal record.
"""
# arming: CI release preparation, before either artifact workflow
import json
import os
import re
import subprocess


VERSION = re.compile(r"(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}")
MANIFESTS = (".claude-plugin/plugin.json", ".claude-plugin/marketplace.json")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def oid(value):
    require(isinstance(value, str) and re.fullmatch("[0-9a-f]{40}", value), "invalid object id")
    return value


def unique(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs), "duplicate JSON key")
    return result


def reject_number(value):
    raise ValueError("unexpected non-integer number")


def git(*args):
    return subprocess.check_output(["git", *args], timeout=30).decode().rstrip("\n")


def api(path):
    response = subprocess.check_output(
        ["gh", "api", "repos/" + os.environ["GITHUB_REPOSITORY"] + "/" + path], timeout=30
    )
    return json.loads(response, object_pairs_hook=unique, parse_constant=reject_number)


def manifest(revision, path):
    entry = git("ls-tree", revision, "--", path)
    require(re.fullmatch(r"100644 blob [0-9a-f]{40}\t" + re.escape(path), entry),
            "expected regular plugin manifest")
    data = json.loads(git("show", revision + ":" + path), object_pairs_hook=unique,
                      parse_constant=reject_number, parse_float=reject_number)
    plugin = data
    if path == MANIFESTS[1]:
        plugins = data["plugins"]
        require(isinstance(plugins, list) and len(plugins) == 1, "expected one marketplace plugin")
        plugin = plugins[0]
    require(plugin["name"] == "camayoc", "wrong plugin")
    version = plugin.pop("version")
    require(isinstance(version, str) and VERSION.fullmatch(version), "invalid plugin version")
    return version, json.dumps(data, sort_keys=True)


def verify_versions(parent, revision, tag):
    previous = set()
    for path in MANIFESTS:
        before, old = manifest(parent, path)
        after, new = manifest(revision, path)
        require(old == new, "manifest changed outside the version field")
        require("v" + after == tag, "manifest disagrees with tag")
        require(tuple(map(int, before.split("."))) < tuple(map(int, after.split("."))),
                "release version did not increase")
        previous.add(before)
    require(len(previous) == 1, "previous plugin versions disagree")


def verify(tag, event):
    require(tag.startswith("v") and VERSION.fullmatch(tag[1:]), "stable tag required")
    revision = oid(git("rev-parse", "refs/tags/" + tag + "^{commit}"))
    # The governed producer creates lightweight refs only; an annotated tag
    # was cut by hand or by another tool, outside its checks and journal.
    # Read the forge's ref: a checkout may rewrite the local tag as lightweight.
    ref = api("git/ref/tags/" + tag)
    require(ref["ref"] == "refs/tags/" + tag and ref["object"]["type"] == "commit"
            and ref["object"]["sha"] == revision,
            "release tag must be the producer's lightweight ref to the commit")
    if event == "push":
        require(os.environ["GITHUB_REF"] == "refs/tags/" + tag and
                os.environ["GITHUB_SHA"] == revision, "tag moved since push")
    else:
        require(event == "workflow_dispatch", "unexpected release trigger")
    git("merge-base", "--is-ancestor", revision, "refs/remotes/origin/main")
    parents = git("show", "-s", "--format=%P", revision).split()
    require(len(parents) == 1, "expected a squash commit")
    parent = oid(parents[0])

    # Two results already prove ambiguity. Never choose the first association.
    matches = api(f"commits/{revision}/pulls?per_page=2")
    require(isinstance(matches, list) and len(matches) == 1, "expected one associated PR")
    number = matches[0]["number"]
    require(type(number) is int and number > 0, "invalid PR number")
    pr = api(f"pulls/{number}")
    require(pr["number"] == number and pr["merged"] is True and pr["state"] == "closed"
            and pr["merge_commit_sha"] == revision and pr["base"]["ref"] == "main"
            and pr["base"]["sha"] == parent
            and pr["base"]["repo"]["full_name"] == os.environ["GITHUB_REPOSITORY"],
            "tag target must be the exact PR merge on main")
    head = oid(pr["head"]["sha"])
    reviewed = api("git/commits/" + head)
    require(reviewed["sha"] == head and oid(reviewed["tree"]["sha"]) ==
            oid(git("rev-parse", revision + "^{tree}")), "PR tree differs from release")
    verify_versions(parent, revision, tag)
    return revision


if __name__ == "__main__":
    verified = verify(os.environ["RELEASE_TAG"], os.environ["GITHUB_EVENT_NAME"])
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
        print("revision=" + verified, file=output)
