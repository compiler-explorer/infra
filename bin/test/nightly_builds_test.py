from __future__ import annotations

import subprocess
import urllib.error
from email.message import Message
from unittest.mock import patch

from lib.nightly_builds import DailyBuild, last_built_revision, plan_build, repo_head

GCC = "https://github.com/lock3/gcc/tree/contract-labels"
TOOL = "https://github.com/ispc/ispc"
HEAD = "b018656f8c016d1880d57ee79266cdecf98f41fa"
OTHER = "0123456789abcdef0123456789abcdef01234567"


def test_plan_build_skips_when_every_head_is_in_the_revision():
    build = DailyBuild("gcc_contracts", [GCC, TOOL], installs=False)
    plan = plan_build(build, {GCC: HEAD, TOOL: OTHER}, f"gcc-{HEAD}-tool-{OTHER}")
    assert not plan.needed


def test_plan_build_builds_when_any_head_moved():
    build = DailyBuild("gcc_contracts", [GCC, TOOL], installs=False)
    plan = plan_build(build, {GCC: HEAD, TOOL: OTHER}, f"gcc-{HEAD}-binutils-2.44")
    assert plan.needed
    assert TOOL in plan.reason


def test_plan_build_builds_without_repos_or_history_or_head():
    assert plan_build(DailyBuild("gcc", [], installs=False), {}, None).needed
    assert plan_build(DailyBuild("ispc", [TOOL], installs=False), {TOOL: HEAD}, None).needed
    assert plan_build(DailyBuild("ispc", [TOOL], installs=False), {TOOL: None}, f"ispc-{HEAD}").needed


def test_repo_head_asks_for_the_branch_or_head():
    done = subprocess.CompletedProcess([], 0, stdout=f"{HEAD}\trefs/heads/contract-labels\n")
    with patch("subprocess.run", return_value=done) as run:
        assert repo_head(GCC) == HEAD
        assert run.call_args[0][0] == ["git", "ls-remote", "https://github.com/lock3/gcc", "refs/heads/contract-labels"]
        repo_head(TOOL)
        assert run.call_args[0][0] == ["git", "ls-remote", TOOL, "HEAD"]


def test_repo_head_of_a_missing_branch_is_none():
    with patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0, stdout="")):
        assert repo_head(GCC) is None


def test_last_built_revision_is_none_when_unreadable():
    missing = urllib.error.HTTPError("url", 404, "Not Found", Message(), None)
    with patch("urllib.request.urlopen", side_effect=missing):
        assert last_built_revision("aburi") is None
