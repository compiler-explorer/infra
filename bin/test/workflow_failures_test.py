from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import Mock, patch

import pytest
import requests
from click.testing import CliRunner
from lib.cli.workflows import report_failures
from lib.workflow_failures import failed_bot_runs, failure_message, post_alert

_SINCE = datetime(2026, 12, 25, 14, tzinfo=UTC)
_UNTIL = datetime(2026, 12, 26, 14, tzinfo=UTC)


def _run(title: str, conclusion: str = "failure", actor: str = "Bot", updated: str = "2026-12-26T09:23:15Z") -> dict:
    return {
        "display_title": title,
        "conclusion": conclusion,
        "actor": {"type": actor},
        "updated_at": updated,
        "html_url": f"https://github.com/{title}",
    }


def _page(runs: list[dict], next_url: str | None = None) -> Mock:
    return Mock(json=lambda: {"workflow_runs": runs}, links={"next": {"url": next_url}} if next_url else {})


def test_failed_bot_runs_reads_every_page_and_keeps_only_bad_bot_runs_that_ended_in_the_window():
    first = [
        _run("failed"),
        _run("passed", conclusion="success"),
        _run("by a person", actor="User"),
        _run("reported yesterday", updated="2026-12-25T13:59:59Z"),
        _run("for tomorrow", updated="2026-12-26T14:00:00Z"),
    ]
    second = [_run("timed out", conclusion="cancelled", updated="2026-12-25T14:00:00Z")]
    with patch("lib.workflow_failures.requests.get", side_effect=[_page(first, "https://page2"), _page(second)]) as get:
        runs = failed_bot_runs("token", "infra", _SINCE, _UNTIL)
    assert [run["display_title"] for run in runs] == ["failed", "timed out"]
    assert get.call_args_list[0].kwargs["params"]["created"] == ">=2026-12-22T14:00:00Z"
    assert get.call_args_list[1].args == ("https://page2",)


def test_failure_message():
    assert failure_message([_run("racket")]) == (
        "1 scheduled workflow run failed in the last day:\n- [racket](<https://github.com/racket>): failure"
    )
    lines = failure_message([_run("racket")] * 12).splitlines()
    assert lines[0] == "12 scheduled workflow runs failed in the last day:"
    assert len(lines) == 12
    assert lines[-1] == "and 2 more"


def test_failure_message_fits_in_a_discord_message():
    run = _run("x" * 500, conclusion="startup_failure")
    run["html_url"] = "https://github.com/compiler-explorer/compiler-workflows/actions/runs/520002476420"
    assert len(failure_message([run] * 500)) <= 2000


@pytest.mark.parametrize(
    "runs, args, printed, posts",
    [
        ([], [], "Nothing failed", 0),
        ([_run("racket")], ["--dry-run"], "racket", 0),
        ([_run("racket")], [], "racket", 1),
    ],
)
def test_report_failures(runs, args, printed, posts):
    with (
        patch("lib.cli.workflows.get_github_app_token"),
        patch("lib.cli.workflows.failed_bot_runs", side_effect=[runs, []]),
        patch("lib.cli.workflows.post_alert") as post,
    ):
        result = CliRunner().invoke(report_failures, args)
    assert result.exit_code == 0
    assert printed in result.output
    assert post.call_count == posts


@pytest.mark.parametrize("result", [requests.ConnectionError("https://secret"), Mock(ok=False, status_code=404)])
def test_post_alert_failure_does_not_show_the_webhook(result):
    with (
        patch("lib.workflow_failures.ssm_client") as ssm,
        patch("lib.workflow_failures.requests.post", side_effect=[result]),
        pytest.raises(RuntimeError, match="Couldn't post to Discord") as error,
    ):
        ssm.get_parameter.return_value = {"Parameter": {"Value": "https://secret"}}
        post_alert("hello")
    assert "secret" not in str(error.value)
