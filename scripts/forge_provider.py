"""The forge reads camayoc's generic code needs, behind one provider interface.

Callers ask ``provider()`` for the configured forge and never name one.
CAMAYOC_FORGE selects it and defaults to github. A forge that is known but not
implemented, or not known at all, raises UnsupportedForge: its references must
not be answered by looking up the same owner/repo on another forge.

Each read returns None when the forge gave no usable answer.
"""
from __future__ import annotations

import json
import os
import subprocess

ENV = "CAMAYOC_FORGE"
DEFAULT = "github"


class UnsupportedForge(ValueError):
    """The configured forge has no implementation here."""


def run(argv: list[str]) -> str | None:
    try:
        out = subprocess.run(argv, capture_output=True, text=True, timeout=30, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return out.stdout if out.returncode == 0 else None


class Forge:
    def pull_request_merged(self, repo: str, number: str) -> bool | None:
        raise NotImplementedError

    def branch_ci_green(self, repo: str, branch: str) -> bool | None:
        """Did the branch's latest completed CI run succeed?"""
        raise NotImplementedError

    def latest_release(self, repo: str) -> dict | None:
        """The newest stable release as {tag, published_at, url}."""
        raise NotImplementedError

    def repository_url(self, repo: str) -> str:
        raise NotImplementedError


class GitHub(Forge):
    """Reads through the gh CLI, which holds the credential."""

    def pull_request_merged(self, repo, number):
        out = run(["gh", "api", f"repos/{repo}/pulls/{number}", "--jq", ".merged"])
        return None if out is None else out.strip() == "true"

    def branch_ci_green(self, repo, branch):
        out = run(["gh", "run", "list", "-R", repo, "-b", branch, "--status", "completed",
                   "-L", "1", "--json", "conclusion", "--jq", ".[0].conclusion"])
        return None if not out or not out.strip() else out.strip() == "success"

    def latest_release(self, repo):
        out = run(["gh", "release", "view", "-R", repo, "--json", "tagName,publishedAt,url"])
        try:
            data = json.loads(out or "")
            return {"tag": data["tagName"], "published_at": data["publishedAt"], "url": data["url"]}
        except (ValueError, KeyError, TypeError):
            return None

    def repository_url(self, repo):
        return f"https://github.com/{repo}"


# None marks a forge that is known but not implemented yet.
PROVIDERS: dict[str, type[Forge] | None] = {"github": GitHub, "forgejo": None, "gitlab": None}


def provider(name: str | None = None) -> Forge:
    name = os.environ.get(ENV, DEFAULT) if name is None else name
    implementation = PROVIDERS.get(name.strip().lower())
    if implementation is None:
        supported = ", ".join(sorted(k for k, v in PROVIDERS.items() if v))
        raise UnsupportedForge(f"{ENV}={name!r} is not supported (supported: {supported})")
    return implementation()
