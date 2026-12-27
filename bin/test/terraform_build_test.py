from __future__ import annotations

from unittest.mock import patch

import pytest
from click.testing import CliRunner
from lib.cli.terraform import terraform
from lib.terraform_build import END_MARKER, build_output, start_build, wait_for_build


@pytest.fixture(name="codebuild")
def fixture_codebuild():
    with patch("lib.terraform_build.codebuild_client") as client, patch("lib.terraform_build.time.sleep"):
        client.start_build.return_value = {"build": {"id": "ce-terraform:1"}}
        yield client


@pytest.mark.parametrize(
    "plan_id, expected",
    [
        (None, {"projectName": "ce-terraform-plan"}),
        (
            "1-abc",
            {
                "projectName": "ce-terraform",
                "environmentVariablesOverride": [{"name": "PLAN_ID", "value": "1-abc", "type": "PLAINTEXT"}],
            },
        ),
    ],
)
def test_start_build_overrides_nothing_but_the_plan_id(codebuild, plan_id, expected):
    assert start_build(plan_id) == "ce-terraform:1"
    sent = codebuild.start_build.call_args.kwargs
    assert sent.pop("idempotencyToken")
    assert sent == expected


def test_wait_for_build_polls_until_complete(codebuild):
    done = {"buildComplete": True, "buildStatus": "SUCCEEDED"}
    codebuild.batch_get_builds.side_effect = [{"builds": [{"buildComplete": False}]}, {"builds": [done]}]
    assert wait_for_build("ce-terraform:1") == done


def _page(token: str, *lines: str) -> dict:
    return {"events": [{"message": f"{line}\n"} for line in lines], "nextForwardToken": token}


def test_build_output_waits_for_the_end_and_drops_codebuilds_own_lines():
    first = _page("a", "[Container] Entering phase BUILD", "Plan: 1")
    with patch("lib.terraform_build.logs_client") as logs, patch("lib.terraform_build.time.sleep") as sleep:
        logs.get_log_events.side_effect = [first, _page("a"), first, _page("b", "to add", END_MARKER), _page("b")]
        assert build_output({"logs": {"groupName": "/ce/terraform", "streamName": "s"}}) == "Plan: 1\nto add\n"
    sleep.assert_called_once()


@pytest.mark.parametrize("logs", [{"groupName": "g"}, {"groupName": "g", "streamName": "s"}])
def test_build_output_warns_if_the_end_never_arrives(logs):
    with patch("lib.terraform_build.logs_client") as client, patch("lib.terraform_build.time.sleep"):
        client.get_log_events.return_value = _page("a", "Plan: 1")
        assert "INCOMPLETE" in build_output({"logs": logs})


@pytest.mark.parametrize("status, exit_code", [("SUCCEEDED", 0), ("FAILED", 1), ("STOPPED", 1)])
def test_command_shows_the_output_and_reports_failure(codebuild, status, exit_code):
    codebuild.batch_get_builds.return_value = {
        "builds": [{"buildComplete": True, "buildStatus": status, "logs": {"groupName": "g", "streamName": "s"}}]
    }
    with patch("lib.terraform_build.logs_client") as logs:
        logs.get_log_events.return_value = _page("a", "Plan: 1", END_MARKER)
        result = CliRunner().invoke(terraform, ["apply", "1-abc"])
    assert result.exit_code == exit_code
    assert "Plan: 1" in result.output
    assert status in result.output
