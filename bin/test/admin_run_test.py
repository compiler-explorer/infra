from __future__ import annotations

import io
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
    ask_for_approval,
    build_script,
    caller_name,
    start_command,
    wait_for_approval,
    wait_for_command,
)
from lib.cli.admin import admin_announce_run, admin_log, admin_run, admin_run_result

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
    script = build_script(AdminRequest(command, "partouf", "a test")).replace(
        "cd /home/ubuntu/infra || exit 1\n", "", 1
    )
    stub = 'timeout() { shift; "$@" >&2; echo 789; }; runuser() { printf \'<%s>\' "$@" >&2; echo >&2; return 3; }\n'
    result = subprocess.run(["sh", "-c", stub + script], capture_output=True, text=True, check=False)
    assert result.returncode == 3
    assert result.stdout.startswith(f"+ {command}\n")
    announce = "<ce><admin><announce-run><--who=partouf><--reason=a test>"
    started = result.stderr.index(f"{announce}<--><{command}>\n")
    ran = result.stderr.index(f"<bash><-c><{command}>\n")
    finished = result.stderr.index(f"{announce}<--exit-code><3><--post><789><--><{command}>\n")
    assert started < ran < finished


def test_a_command_runs_even_if_it_cannot_be_announced():
    script = build_script(AdminRequest("uptime", "partouf")).replace("cd /home/ubuntu/infra || exit 1\n", "", 1)
    stub = "timeout() { return 1; }; runuser() { echo ran; }\n"
    result = subprocess.run(["sh", "-c", stub + script], capture_output=True, text=True, check=False)
    assert "ran\n" in result.stdout
    assert result.returncode == 0


def test_start_command_targets_the_node_and_keeps_a_log():
    with patch("lib.admin_run._send_client") as client:
        client.send_command.return_value = {"Command": {"CommandId": "cmd-1"}}
        assert start_command("i-1", AdminRequest("uptime", "mattgodbolt")) == "cmd-1"
    sent = client.send_command.call_args.kwargs
    assert sent["InstanceIds"] == ["i-1"]
    assert sent["Parameters"]["commands"] == [build_script(AdminRequest("uptime", "mattgodbolt"))]
    assert sent["CloudWatchOutputConfig"] == {
        "CloudWatchLogGroupName": "/ce/admin-run",
        "CloudWatchOutputEnabled": True,
    }


@pytest.mark.parametrize("command", ["", "  ", "docker ps --format '{{.Names}}'"])
def test_start_command_refuses_what_it_cannot_run(command):
    with patch("lib.admin_run._send_client") as client, pytest.raises(ValueError):
        start_command("i-1", AdminRequest(command, "mattgodbolt"))
    client.send_command.assert_not_called()


def test_start_command_refuses_braces_in_the_options():
    with patch("lib.admin_run._send_client") as client, pytest.raises(ValueError, match="expand"):
        start_command("i-1", AdminRequest("uptime", "partouf", "{{why}}"))
    client.send_command.assert_not_called()


def test_start_command_warns_that_an_unanswered_command_may_be_running():
    with patch("lib.admin_run._send_client") as client, pytest.raises(RuntimeError, match="MAY BE RUNNING"):
        client.send_command.side_effect = ReadTimeoutError(endpoint_url="https://ssm")
        start_command("i-1", AdminRequest("uptime", "mattgodbolt"))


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
        patch("lib.cli.admin.caller_name", return_value="mattgodbolt"),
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
        patch("lib.cli.admin.caller_name", return_value="mattgodbolt"),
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


def test_announcement_names_people_without_a_ping():
    message = announcement(AdminRequest("echo '<@1>'", "partouf"), None, _DISCORD_IDS)
    assert message["content"].startswith("<@2> is running")
    assert message["allowed_mentions"] == {"parse": []}


def test_announcement_stays_in_one_code_block_and_within_discords_limit():
    content = announcement(AdminRequest("```" * 2000, "z" * 500, "```why\n" * 500), 1, _DISCORD_IDS)["content"]
    assert content.count("```") == 2
    assert len(content) <= 2000


@pytest.mark.parametrize("cloud, where", [("true", "cloud"), ("", "local")])
def test_asking_uses_the_agents_own_alias(monkeypatch, cloud, where):
    monkeypatch.setenv("CLAUDE_CODE_REMOTE", cloud)
    with patch("lib.admin_run._ask_client") as client:
        client.invoke.return_value = {"Payload": io.BytesIO(b'{"id": "req-1"}')}
        assert ask_for_approval(AdminRequest("uptime", "partouf-agent", "a test")) == "req-1"
    sent = client.invoke.call_args.kwargs
    assert (sent["FunctionName"], sent["Qualifier"]) == ("admin-approvals-request", "partouf-agent")
    assert json.loads(sent["Payload"]) == {"command": "uptime", "reason": "a test", "where": where}


@pytest.mark.parametrize("answer", [{"error": "too long"}, {"errorType": "Error", "errorMessage": "too long"}])
def test_asking_reports_a_refusal(answer):
    with patch("lib.admin_run._ask_client") as client, pytest.raises(RuntimeError, match="too long"):
        client.invoke.return_value = {"Payload": io.BytesIO(json.dumps(answer).encode())}
        ask_for_approval(AdminRequest("uptime", "partouf-agent", "a test"))


def _item(state: str, **extra: str) -> dict:
    item = {"state": {"S": state}, "expires_at": {"N": "1000"}}
    return {"Item": item | {name: {"S": value} for name, value in extra.items()}}


def test_waiting_for_approval_returns_the_command():
    with patch("lib.admin_run.dynamodb_client") as table, patch("lib.admin_run.time") as time:
        time.time.return_value = 900
        table.get_item.side_effect = [_item("pending"), _item("approved"), _item("approved", command_id="cmd-1")]
        assert wait_for_approval("req-1") == "cmd-1"


@pytest.mark.parametrize(
    "answer, now, problem",
    [
        ({}, 900, "no request req-1"),
        (_item("denied", decided_by="mattgodbolt"), 900, "mattgodbolt said no"),
        (_item("failed", decided_by="mattgodbolt"), 900, "MAY NOT HAVE STARTED"),
        (_item("pending"), 1100, "Nobody approved"),
    ],
)
def test_waiting_for_approval_gives_up(answer, now, problem):
    with (
        patch("lib.admin_run.dynamodb_client") as table,
        patch("lib.admin_run.time") as time,
        pytest.raises(RuntimeError, match=problem),
    ):
        time.time.return_value = now
        table.get_item.return_value = answer
        wait_for_approval("req-1")


def test_an_approved_command_that_never_started_is_not_reported_as_unapproved():
    with (
        patch("lib.admin_run.dynamodb_client") as table,
        patch("lib.admin_run.time") as time,
        pytest.raises(RuntimeError, match="MAY NOT HAVE STARTED"),
    ):
        time.time.side_effect = range(5000, 6000, 50)
        table.get_item.return_value = _item("approved")
        wait_for_approval("req-1")


def test_an_agent_only_asks():
    with (
        patch("lib.cli.admin.caller_name", return_value="mattgodbolt-agent"),
        patch("lib.cli.admin.start_command") as start,
        patch("lib.cli.admin.ask_for_approval", return_value="req-1") as ask,
        patch("lib.cli.admin.wait_for_approval", return_value="cmd-1"),
        patch("lib.cli.admin.wait_for_command", return_value=0),
    ):
        assert "--reason" in CliRunner().invoke(admin_run, ["uptime"]).output
        ask.assert_not_called()
        result = CliRunner().invoke(admin_run, ["uptime", "--reason", "a test"])
        assert result.exit_code == 0
        assert "run-result --request req-1" in result.output
        assert CliRunner().invoke(admin_run_result, ["--request", "req-1"]).exit_code == 0
    ask.assert_called_once_with(AdminRequest("uptime", "mattgodbolt-agent", "a test"))
    start.assert_not_called()


def test_announce_posts_then_edits_and_never_shows_the_webhook_address(ssm, requests_mock):
    url = "https://discord.test/secret"
    parameters = {
        "/admin/admin_run_discord_webhook_url": url,
        "/admin/discord_user_ids": json.dumps(_DISCORD_IDS),
    }
    ssm.get_parameter.side_effect = lambda Name, WithDecryption: {"Parameter": {"Value": parameters[Name]}}
    request = AdminRequest("uptime", "partouf", "a test")
    requests_mock.post(url, exc=requests.ConnectionError(f"cannot reach {url}"))
    with pytest.raises(RuntimeError, match="ConnectionError$"):
        announce(request, None, None)
    requests_mock.post(url, status_code=404)
    with pytest.raises(RuntimeError, match="HTTP 404$"):
        announce(request, None, None)

    requests_mock.post(f"{url}?wait=true", json={"id": "789"})
    assert announce(request, None, None) == "789"
    requests_mock.patch(f"{url}/messages/789", json={"id": "789"})
    assert announce(request, 0, "789") == "789"
    assert "it worked" in requests_mock.last_request.json()["content"]


@pytest.mark.parametrize(
    "text, problem",
    [
        ("mattgodbolt: 12345", "JSON object"),
        ('["12345"]', "JSON object"),
        ('{"mattgodbolt": 12345}', "string of digits"),
        ('{"mattgodbolt": "1", "partouf": "@12345"}', "string of digits"),
        ('{"12345": "mattgodbolt"}', "string of digits"),
    ],
)
def test_bad_discord_ids_are_explained_but_never_shown(ssm, text, problem):
    ssm.get_parameter.return_value = {"Parameter": {"Value": text}}
    with pytest.raises(RuntimeError, match=problem) as error:
        announce(AdminRequest("uptime", "mattgodbolt"), None, None)
    assert "12345" not in str(error.value)


def test_announce_run_accepts_a_command_that_looks_like_an_option():
    with patch("lib.cli.admin.announce", return_value="789") as announced:
        result = CliRunner().invoke(admin_announce_run, ["--who", "mattgodbolt", "--exit-code", "0", "--", "--help"])
    assert result.exit_code == 0
    assert result.stdout == "789\n"
    announced.assert_called_once_with(AdminRequest("--help", "mattgodbolt"), 0, None)


def test_announce_run_fails_if_it_cannot_post():
    with patch("lib.cli.admin.announce", side_effect=RuntimeError("no Discord")):
        result = CliRunner().invoke(admin_announce_run, ["--who", "mattgodbolt", "--", "uptime"])
    assert result.exit_code == 1
    assert not result.stdout
    assert "no Discord" in result.stderr


@pytest.mark.parametrize(
    "options, tail_options",
    [([], ["--since=10m", "--follow"]), (["--no-follow", "--since", "2h"], ["--since=2h"])],
)
def test_log_becomes_the_aws_cli(options, tail_options):
    with (
        patch("lib.cli.admin.find_aws_cli", return_value="/bin/aws"),
        patch("lib.cli.admin.os.execvp") as execvp,
    ):
        assert CliRunner().invoke(admin_log, options).exit_code == 0
    tail = ["/bin/aws", "logs", "tail", "/ce/admin-run", "--region=us-east-1", "--format=short"]
    execvp.assert_called_once_with("/bin/aws", tail + tail_options)


def test_log_needs_the_aws_cli():
    with patch("lib.cli.admin.find_aws_cli", side_effect=RuntimeError("no aws")):
        result = CliRunner().invoke(admin_log)
    assert result.exit_code == 1
    assert "no aws" in result.output
