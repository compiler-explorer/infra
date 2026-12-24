from __future__ import annotations

import json
import subprocess
from unittest.mock import patch

import pytest
import requests
from botocore.exceptions import ClientError, ReadTimeoutError
from click.testing import CliRunner
from lib.admin_run import (
    AdminRequest,
    announce,
    announcement,
    build_script,
    caller_name,
    request_for,
    start_command,
    wait_for_command,
)
from lib.cli.admin import admin_announce_run, admin_run, admin_run_result

_DISCORD_IDS = {"mattgodbolt": "1", "partouf": "2"}


@pytest.fixture(name="ssm")
def fixture_ssm():
    with patch("lib.admin_run.ssm_client") as ssm, patch("lib.admin_run.time.sleep"):
        ssm.list_command_invocations.return_value = {"CommandInvocations": [{"InstanceId": "i-1"}]}
        yield ssm


def _result(status: str = "Success", exit_code: int = 0, stdout: str = "up 3 days", stderr: str = "") -> dict:
    return {
        "Status": status,
        "StatusDetails": status,
        "ResponseCode": exit_code,
        "StandardOutputContent": stdout,
        "StandardErrorContent": stderr,
    }


@pytest.mark.parametrize("command", ["echo 'a  b' | wc -l && exit 3", 'echo "$HOME" $(id -u)', "echo one\necho two"])
def test_script_announces_and_runs_the_command_unchanged(command):
    # Print the arguments instead of using them, as runuser needs root and /home/ubuntu/infra is only on the node.
    script = build_script(AdminRequest(command, "partouf-agent", "cloud", "partouf", "a test")).replace(
        "cd /home/ubuntu/infra || exit 1\n", "", 1
    )
    stub = 'timeout() { shift; "$@"; }; runuser() { printf \'<%s>\' "$@"; echo; return 3; }\n'
    result = subprocess.run(["sh", "-c", stub + script], capture_output=True, text=True, check=False)
    assert result.returncode == 3
    assert result.stdout.startswith(f"+ {command}\n<-u><ubuntu>")
    announce = "<ce><admin><announce-run><--who=partouf-agent><--where=cloud><--approved-by=partouf><--reason=a test>"
    started = result.stdout.index(f"{announce}<--><{command}>\n")
    ran = result.stdout.index(f"<bash><-c><{command}>\n")
    finished = result.stdout.index(f"{announce}<--exit-code><3><--><{command}>\n")
    assert started < ran < finished


def test_start_command_targets_the_node_and_keeps_a_log():
    with patch("lib.admin_run._send_client") as client:
        client.send_command.return_value = {"Command": {"CommandId": "cmd-1"}}
        assert start_command("i-1", AdminRequest("uptime", "mattgodbolt-agent")) == "cmd-1"
    sent = client.send_command.call_args.kwargs
    assert sent["InstanceIds"] == ["i-1"]
    assert sent["Parameters"]["commands"] == [build_script(AdminRequest("uptime", "mattgodbolt-agent"))]
    assert sent["CloudWatchOutputConfig"] == {
        "CloudWatchLogGroupName": "/ce/admin-run",
        "CloudWatchOutputEnabled": True,
    }


@pytest.mark.parametrize("command", ["", "  ", "docker ps --format '{{.Names}}'"])
def test_start_command_refuses_what_it_cannot_run(command):
    with patch("lib.admin_run._send_client") as client, pytest.raises(ValueError):
        start_command("i-1", AdminRequest(command, "mattgodbolt-agent"))
    client.send_command.assert_not_called()


def test_start_command_refuses_braces_in_the_options():
    with patch("lib.admin_run._send_client") as client, pytest.raises(ValueError, match="expand"):
        start_command("i-1", AdminRequest("uptime", "partouf-agent", "cloud", "{{someone}}", "a test"))
    client.send_command.assert_not_called()


def test_start_command_warns_that_an_unanswered_command_may_be_running():
    with patch("lib.admin_run._send_client") as client, pytest.raises(RuntimeError, match="MAY BE RUNNING"):
        client.send_command.side_effect = ReadTimeoutError(endpoint_url="https://ssm")
        start_command("i-1", AdminRequest("uptime", "mattgodbolt-agent"))


def test_wait_prints_the_output_once_finished(ssm, capsys):
    ssm.list_command_invocations.side_effect = [
        {"CommandInvocations": []},
        {"CommandInvocations": [{"InstanceId": "i-1"}]},
    ]
    ssm.get_command_invocation.side_effect = [_result("InProgress", -1, ""), _result()]
    assert wait_for_command("cmd-1") == 0
    assert "up 3 days" in capsys.readouterr().out


@pytest.mark.parametrize("status, exit_code, expected", [("Failed", 3, 3), ("TimedOut", -1, 1), ("Cancelled", -1, 1)])
def test_wait_reports_a_failure(ssm, capsys, status, exit_code, expected):
    ssm.get_command_invocation.return_value = _result(status, exit_code)
    assert wait_for_command("cmd-1") == expected
    assert status in capsys.readouterr().out


def test_wait_gives_up_on_an_unknown_command(ssm):
    ssm.list_command_invocations.return_value = {"CommandInvocations": []}
    with pytest.raises(RuntimeError, match="cmd-1"):
        wait_for_command("cmd-1")


@pytest.mark.parametrize("output", [{"stdout": "x" * 24000}, {"stderr": "x" * 8000}])
def test_long_output_points_at_the_log(ssm, capsys, output):
    ssm.get_command_invocation.return_value = _result(**output)
    wait_for_command("cmd-1")
    assert "/ce/admin-run" in capsys.readouterr().out


def test_run_command_exits_with_the_commands_exit_code():
    with (
        patch("lib.cli.admin.AdminInstance.instance"),
        patch("lib.admin_run.caller_name", return_value="mattgodbolt"),
        patch("lib.cli.admin.start_command", return_value="cmd-1"),
        patch("lib.cli.admin.wait_for_command", return_value=3),
    ):
        result = CliRunner().invoke(admin_run, ["false"])
        assert result.exit_code == 3
        assert "run-result cmd-1" in result.output
        assert CliRunner().invoke(admin_run_result, ["cmd-1"]).exit_code == 3


def test_run_command_wants_one_quoted_command():
    assert CliRunner().invoke(admin_run, ["ls", "/tmp"]).exit_code == 2


def test_run_command_reports_a_refusal():
    error = ClientError({"Error": {"Code": "AccessDenied", "Message": "no"}}, "SendCommand")
    with (
        patch("lib.cli.admin.AdminInstance.instance"),
        patch("lib.admin_run.caller_name", return_value="mattgodbolt"),
        patch("lib.cli.admin.start_command", side_effect=error),
    ):
        result = CliRunner().invoke(admin_run, ["uptime"])
    assert result.exit_code == 1
    assert "AccessDenied" in result.output


@pytest.mark.parametrize(
    "arn, name",
    [
        ("arn:aws:iam::123:user/mattgodbolt-agent", "mattgodbolt-agent"),
        ("arn:aws:sts::123:assumed-role/AWSReservedSSO_AdministratorAccess_1/someone", "someone"),
    ],
)
def test_caller_name(arn, name):
    with patch("lib.admin_run.boto3") as boto3:
        boto3.client.return_value.get_caller_identity.return_value = {"Arn": arn}
        assert caller_name() == name


@pytest.mark.parametrize(
    "exit_code, expected", [(None, "is running"), (0, "it worked"), (3, "FAILED with exit code 3")]
)
def test_announcement_says_how_it_went(exit_code, expected):
    content = announcement(AdminRequest("uptime", "someone"), exit_code, _DISCORD_IDS)["content"]
    assert content.startswith("**someone** ")
    assert expected in content
    assert "\nuptime\n" in content


@pytest.mark.parametrize(
    "who, approver, exit_code, pinged",
    [
        ("mattgodbolt-agent", "mattgodbolt", None, ["1"]),
        ("mattgodbolt-agent", "partouf", None, ["1", "2"]),
        ("partouf-agent", "partouf", None, ["1", "2"]),
        ("partouf-agent", "mattgodbolt", 3, ["1", "2"]),
        ("partouf-agent", "partouf", 0, []),
        ("someone-agent", "someone", None, ["1"]),
    ],
)
def test_agents_commands_ping_the_owner_the_approver_and_always_matt(who, approver, exit_code, pinged):
    request = AdminRequest("echo @everyone '<@99>'", who, "cloud", approver, "a test")
    message = announcement(request, exit_code, _DISCORD_IDS)
    assert message["allowed_mentions"] == {"parse": [], "users": pinged}
    # Discord only pings someone whose id is also in the text.
    assert all(f"<@{user}>" in message["content"] for user in pinged)


def test_an_agents_command_names_its_owner():
    message = announcement(AdminRequest("uptime", "partouf-agent", "local", "partouf", "a test"), None, _DISCORD_IDS)
    assert message["content"].startswith("<@2>'s agent (local) is running")


def test_a_persons_own_command_names_them_without_a_ping():
    message = announcement(AdminRequest("uptime", "partouf"), None, _DISCORD_IDS)
    assert message["content"].startswith("<@2> is running")
    assert message["allowed_mentions"]["users"] == []


def test_announcement_stays_in_one_code_block_and_within_discords_limit():
    request = AdminRequest("```" * 2000, "z" * 500 + "-agent", "cloud", "x" * 500, "```why\n" * 500)
    content = announcement(request, 1, _DISCORD_IDS)["content"]
    assert content.count("```") == 2
    assert len(content) <= 2000
    assert "<@1>" in content


@pytest.mark.parametrize("cloud, where", [("true", "cloud"), ("", "local")])
def test_request_says_where_the_agent_runs(monkeypatch, cloud, where):
    monkeypatch.setenv("CLAUDE_CODE_REMOTE", cloud)
    with patch("lib.admin_run.caller_name", return_value="mattgodbolt-agent"):
        assert request_for("uptime", "partouf", "a test") == AdminRequest(
            "uptime", "mattgodbolt-agent", where, "partouf", "a test"
        )


@pytest.mark.parametrize("approver, reason", [(None, "a test"), ("partouf", None)])
def test_agents_must_name_an_approver_and_a_reason(approver, reason):
    with (
        patch("lib.admin_run.caller_name", return_value="mattgodbolt-agent"),
        pytest.raises(ValueError, match="--approved-by"),
    ):
        request_for("uptime", approver, reason)


def test_an_agent_cannot_be_the_approver():
    with (
        patch("lib.admin_run.caller_name", return_value="mattgodbolt-agent"),
        pytest.raises(ValueError, match="Only a person"),
    ):
        request_for("uptime", "mattgodbolt-agent", "a test")


def test_people_need_neither():
    with patch("lib.admin_run.caller_name", return_value="partouf"):
        assert request_for("uptime", None, None) == AdminRequest("uptime", "partouf")


def test_announce_never_shows_the_webhook_address(ssm, requests_mock, capsys):
    url = "https://discord.test/secret"
    parameters = {
        "/admin/admin_run_discord_webhook_url": url,
        "/admin/discord_user_ids": json.dumps(_DISCORD_IDS),
    }
    ssm.get_parameter.side_effect = lambda Name, WithDecryption: {"Parameter": {"Value": parameters[Name]}}
    request = AdminRequest("uptime", "partouf-agent", "cloud", "partouf", "a test")
    requests_mock.post(url, exc=requests.ConnectionError(f"cannot reach {url}"))
    announce(request, None)
    requests_mock.post(url, status_code=404)
    announce(request, None)
    output = capsys.readouterr().out
    assert "ConnectionError" in output and "HTTP 404" in output
    assert "secret" not in output

    requests_mock.post(url, status_code=204)
    announce(request, None)
    assert not capsys.readouterr().out
    assert requests_mock.last_request.json()["allowed_mentions"]["users"] == ["1", "2"]


@pytest.mark.parametrize(
    "text, problem",
    [
        ("mattgodbolt: 12345", "JSON object"),
        ('["12345"]', "JSON object"),
        ('{"mattgodbolt": 12345}', "string of digits"),
        ('{"mattgodbolt": "1", "partouf": "@12345"}', "string of digits"),
        ('{"12345": "mattgodbolt"}', "string of digits"),
        ('{"partouf": "12345"}', "no entry for mattgodbolt"),
    ],
)
def test_bad_discord_ids_are_explained_but_never_shown(ssm, capsys, text, problem):
    ssm.get_parameter.return_value = {"Parameter": {"Value": text}}
    announce(AdminRequest("uptime", "mattgodbolt-agent"), None)
    output = capsys.readouterr().out
    assert problem in output
    assert "12345" not in output


def test_announce_run_accepts_a_command_that_looks_like_an_option():
    with patch("lib.cli.admin.announce") as announced:
        result = CliRunner().invoke(
            admin_announce_run, ["--who", "mattgodbolt-agent", "--exit-code", "0", "--", "--help"]
        )
    assert result.exit_code == 0
    announced.assert_called_once_with(AdminRequest("--help", "mattgodbolt-agent"), 0)
