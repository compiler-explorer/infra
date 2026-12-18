from __future__ import annotations

from unittest.mock import patch

import pytest
from botocore.exceptions import ClientError
from click.testing import CliRunner
from lib.cli.admin import admin, admin_login, admin_mount_efs, delete_ignoring_failures, sshfs_command


def _raiser(code: str):
    def delete(**_kwargs):
        raise ClientError({"Error": {"Code": code, "Message": "boom"}}, "DeleteSnapshot")

    return delete


def test_success_counts_no_failures():
    assert delete_ignoring_failures("snap-1", lambda **_kwargs: None) == 0


def test_already_gone_errors_are_tolerated():
    assert delete_ignoring_failures("ami-1", _raiser("InvalidAMIID.Unavailable")) == 0
    assert delete_ignoring_failures("ami-1", _raiser("InvalidAMIID.NotFound")) == 0
    assert delete_ignoring_failures("snap-1", _raiser("InvalidSnapshot.NotFound")) == 0


def test_other_errors_are_counted_and_reported(capsys):
    assert delete_ignoring_failures("snap-1", _raiser("UnauthorizedOperation")) == 1
    assert "Failed to remove snap-1" in capsys.readouterr().err


def test_in_use_is_a_failure_by_default(capsys):
    assert delete_ignoring_failures("snap-1", _raiser("InvalidSnapshot.InUse")) == 1
    assert "Failed to remove snap-1" in capsys.readouterr().err


def test_in_use_is_benign_when_tolerated(capsys):
    assert delete_ignoring_failures("snap-1", _raiser("InvalidSnapshot.InUse"), in_use_ok=True) == 0
    output = capsys.readouterr()
    assert "orphan sweep will retry" in output.out
    assert not output.err


def test_non_client_errors_propagate():
    def delete(**_kwargs):
        raise ValueError("not an AWS error")

    with pytest.raises(ValueError):
        delete_ignoring_failures("snap-1", delete)


def test_sshfs_command_direct():
    assert sshfs_command("ubuntu@1.2.3.4:/efs", "/efs", False, "/home/me", {"SSH_AUTH_SOCK": "/s"}) == [
        "sshfs",
        "ubuntu@1.2.3.4:/efs",
        "/efs",
        "-o",
        "ro,reconnect,ServerAliveInterval=120,ServerAliveCountMax=3",
    ]


def test_sshfs_command_over_ssm_adds_proxy_command():
    command = sshfs_command("ubuntu@i-1:/efs", "/efs", False, "/home/me", {}, proxy_command="aws ssm start-session")
    assert command[-2:] == ["-o", "ProxyCommand=aws ssm start-session"]


def test_sshfs_command_sudo_direct_preserves_only_agent():
    environ = {"SSH_AUTH_SOCK": "/s", "AWS_PROFILE": "ce"}
    command = sshfs_command("ubuntu@1.2.3.4:/efs", "/efs", True, "/home/me", environ)
    assert command[:3] == ["sudo", "--preserve-env=SSH_AUTH_SOCK", "sshfs"]
    assert "UserKnownHostsFile=/home/me/.ssh/known_hosts" in command[6]


def test_sshfs_command_sudo_over_ssm_preserves_aws_settings():
    environ = {"SSH_AUTH_SOCK": "/s", "AWS_PROFILE": "ce", "AWS_REGION": "us-east-1", "PATH": "/bin"}
    command = sshfs_command("ubuntu@i-1:/efs", "/efs", True, "/home/me", environ, proxy_command="aws ssm")
    assert command[:3] == ["sudo", "--preserve-env=SSH_AUTH_SOCK,AWS_PROFILE,AWS_REGION", "sshfs"]
    assert command[-2:] == ["-o", "ProxyCommand=aws ssm"]


def test_sshfs_command_sudo_without_agent_has_no_preserve():
    command = sshfs_command("ubuntu@1.2.3.4:/efs", "/efs", True, "/home/me", {})
    assert command[:2] == ["sudo", "sshfs"]


def test_login_rejects_ssm_with_mosh():
    result = CliRunner().invoke(admin_login, ["--ssm", "--mosh"])
    assert result.exit_code != 0
    assert "--mosh cannot run over Session Manager" in result.output


def test_gotty_is_gone():
    assert "gotty" not in admin.commands


@pytest.mark.parametrize("command", [admin_login, admin_mount_efs])
@patch("lib.cli.admin.AdminInstance.instance")
@patch("lib.ssh.shutil.which", side_effect=lambda name: None if name == "session-manager-plugin" else f"/bin/{name}")
def test_ssm_without_plugin_says_how_to_install(_which, mock_instance, command):
    result = CliRunner().invoke(command, ["--ssm"])
    assert result.exit_code != 0
    assert "session-manager-plugin not found" in result.output
    mock_instance.assert_not_called()
