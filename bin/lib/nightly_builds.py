"""Decide which of compiler-workflows' daily builds need to run tonight.

Each daily build stores the source revision it last built in `.buildrevs/<name>`, and that revision
embeds the git commit ids it was built from. A build whose `repos:` all still have their head commit
in that revision would only report SKIPPED, so it isn't started. A build with no `repos:`, or any
head we can't find in its revision, is started as before.
"""

from __future__ import annotations

import os
import subprocess
import urllib.request
from dataclasses import dataclass

import yaml

from lib.user_agent import ce_user_agent

COMPILERS_YAML_URL = "https://raw.githubusercontent.com/compiler-explorer/compiler-workflows/main/compilers.yaml"
BUILD_REVISION_URL = "https://compiler-explorer.s3.amazonaws.com/opt/.buildrevs/{name}"
USER_AGENT = ce_user_agent("CE nightly builds")


@dataclass(frozen=True)
class DailyBuild:
    name: str
    repos: list[str]
    installs: bool


@dataclass(frozen=True)
class BuildPlan:
    build: DailyBuild
    needed: bool
    reason: str


def _fetch(url: str) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=30) as response:
        return response.read().decode()


def load_daily_builds() -> list[DailyBuild]:
    daily = yaml.safe_load(_fetch(COMPILERS_YAML_URL))["compilers"]["daily"]
    return [DailyBuild(entry["name"], entry.get("repos", []), bool(entry.get("install"))) for entry in daily]


def last_built_revision(name: str) -> str | None:
    """The revision of the last successful build, or None if there isn't one or it can't be read (so it builds)."""
    try:
        return _fetch(BUILD_REVISION_URL.format(name=name)).strip()
    except OSError:
        return None


def repo_head(repo_url: str) -> str | None:
    """The commit id at the head of a `repos:` entry: a repository URL, optionally ending /tree/<branch>."""
    repo, _, branch = repo_url.partition("/tree/")
    ref = f"refs/heads/{branch}" if branch else "HEAD"
    try:
        result = subprocess.run(
            ["git", "ls-remote", repo, ref],
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
        )
    except subprocess.TimeoutExpired:
        return None
    fields = result.stdout.split()
    return fields[0] if result.returncode == 0 and fields else None


def plan_build(build: DailyBuild, heads: dict[str, str | None], revision: str | None) -> BuildPlan:
    if not build.repos:
        return BuildPlan(build, True, "no repos listed")
    if revision is None:
        return BuildPlan(build, True, "no previous build")
    for repo in build.repos:
        head = heads[repo]
        if head is None:
            return BuildPlan(build, True, f"couldn't read the head of {repo}")
        if head not in revision:
            return BuildPlan(build, True, f"{repo} is at {head[:12]}, not in {revision}")
    return BuildPlan(build, False, f"unchanged since {revision}")


def plan_nightly_builds() -> list[BuildPlan]:
    plans = []
    for build in load_daily_builds():
        heads = {repo: repo_head(repo) for repo in build.repos}
        revision = last_built_revision(build.name) if build.repos else None
        plans.append(plan_build(build, heads, revision))
    return plans
