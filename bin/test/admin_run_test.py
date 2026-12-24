from __future__ import annotations

import subprocess
from unittest.mock import patch

import pytest
from botocore.exceptions import ClientError, ReadTimeoutError
from click.testing import CliRunner
from lib.admin_run import build_script, start_command, wait_for_command
from lib.cli.admin import admin_run, admin_run_result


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
def test_script_logs_the_command_and_passes_it_to_bash_unchanged(command):
    # Print the arguments instead of using them, as runuser needs root and /home/ubuntu/infra is only on the node.
    script = build_script(command).replace("cd /home/ubuntu/infra || exit 1\nprintf", "printf", 1)
    script = script.replace("exec runuser", "printf '<%s>' runuser", 1)
    output = subprocess.run(["sh", "-c", script], capture_output=True, text=True, check=True).stdout
    assert output.startswith(f"+ {command}\n<runuser><-u><ubuntu>")
    assert output.endswith(f"<bash><-c><{command}>")


def test_start_command_targets_the_node_and_keeps_a_log():
    with patch("lib.admin_run._send_client") as client:
        client.send_command.return_value = {"Command": {"CommandId": "cmd-1"}}
        assert start_command("i-1", "uptime") == "cmd-1"
    sent = client.send_command.call_args.kwargs
    assert sent["InstanceIds"] == ["i-1"]
    assert sent["Parameters"]["commands"] == [build_script("uptime")]
    assert sent["CloudWatchOutputConfig"] == {
        "CloudWatchLogGroupName": "/ce/admin-run",
        "CloudWatchOutputEnabled": True,
    }


@pytest.mark.parametrize("command", ["", "  ", "docker ps --format '{{.Names}}'"])
def test_start_command_refuses_what_it_cannot_run(command):
    with patch("lib.admin_run._send_client") as client, pytest.raises(ValueError):
        start_command("i-1", command)
    client.send_command.assert_not_called()


def test_start_command_warns_that_an_unanswered_command_may_be_running():
    with patch("lib.admin_run._send_client") as client, pytest.raises(RuntimeError, match="MAY BE RUNNING"):
        client.send_command.side_effect = ReadTimeoutError(endpoint_url="https://ssm")
        start_command("i-1", "uptime")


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
    with patch("lib.cli.admin.AdminInstance.instance"), patch("lib.cli.admin.start_command", side_effect=error):
        result = CliRunner().invoke(admin_run, ["uptime"])
    assert result.exit_code == 1
    assert "AccessDenied" in result.output
