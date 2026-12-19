from __future__ import annotations

from unittest.mock import patch

import pytest
from botocore.exceptions import ClientError
from click.testing import CliRunner
from lib.cli.admin import admin, admin_exec, admin_login, admin_ssh_proxy, delete_ignoring_failures
from lib.ssm_plugin import BUNDLED_DIR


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


def test_removed_commands_are_gone():
    assert not {"gotty", "mount-efs", "unmount-efs"} & set(admin.commands)


@pytest.mark.parametrize("command", [admin_login, admin_exec, admin_ssh_proxy])
@patch("lib.cli.admin.AdminInstance.instance")
@patch("lib.ssh.shutil.which", return_value=None)
def test_ssm_without_aws_cli_says_how_to_install(_which, mock_instance, command):
    result = CliRunner().invoke(command, [])
    assert result.exit_code != 0
    assert "AWS CLI" in result.output
    mock_instance.assert_not_called()


@pytest.mark.parametrize(
    "args, use_ssm, use_mosh",
    [([], True, False), (["--direct"], False, False), (["--mosh"], False, True), (["--direct", "--mosh"], False, True)],
)
@patch("lib.cli.admin.find_aws_cli", return_value="/usr/bin/aws")
@patch("lib.cli.admin.run_remote_shell")
@patch("lib.cli.admin.AdminInstance.instance")
def test_login_uses_session_manager_unless_direct_or_mosh(mock_instance, mock_shell, _aws, args, use_ssm, use_mosh):
    result = CliRunner().invoke(admin_login, args, env={"CE_ADMIN_SSH_KEY": None})
    assert result.exit_code == 0, result.output
    mock_shell.assert_called_once_with(
        mock_instance.return_value, use_mosh=use_mosh, identity_file=None, use_ssm=use_ssm
    )


@pytest.mark.parametrize("args, use_ssm", [(["--", "ls", "-l"], True), (["--direct", "--", "ls", "-l"], False)])
@patch("lib.cli.admin.find_aws_cli", return_value="/usr/bin/aws")
@patch("lib.cli.admin.exec_remote_to_stdout")
@patch("lib.cli.admin.AdminInstance.instance")
def test_exec_uses_session_manager_unless_direct(mock_instance, mock_exec, _aws, args, use_ssm, tmp_path):
    key = tmp_path / "key"
    key.write_text("private")
    result = CliRunner().invoke(admin_exec, ["--identity-file", str(key)] + args)
    assert result.exit_code == 0, result.output
    mock_exec.assert_called_once_with(mock_instance.return_value, ("ls", "-l"), identity_file=str(key), use_ssm=use_ssm)


def test_exec_has_no_short_identity_flag():
    result = CliRunner().invoke(admin_exec, ["-i", "key", "uptime"])
    assert result.exit_code != 0


@patch.dict("lib.cli.admin.os.environ", {"PATH": "/usr/bin"})
@patch("lib.cli.admin.os.execvp")
@patch("lib.cli.admin.push_public_key")
@patch("lib.cli.admin.public_key_for", return_value="ssh-ed25519 AAAA")
@patch("lib.cli.admin.find_aws_cli", return_value="/usr/bin/aws")
@patch("lib.cli.admin.AdminInstance.instance")
def test_ssh_proxy_pushes_the_key_then_becomes_the_tunnel(mock_instance, _aws, _key, mock_push, mock_execvp):
    instance = mock_instance.return_value
    instance.instance.instance_id = "i-0123"
    instance.instance.meta.client.meta.region_name = "us-east-1"
    result = CliRunner().invoke(admin_ssh_proxy, ["2222"], env={"CE_ADMIN_SSH_KEY": None})
    assert result.exit_code == 0, result.output
    assert not result.stdout
    mock_push.assert_called_once_with(instance, "ssh-ed25519 AAAA")
    argv = mock_execvp.call_args.args[1]
    assert mock_execvp.call_args.args[0] == argv[0] == "env"
    assert argv[1] == f"PATH={BUNDLED_DIR}:/usr/bin"
    assert "portNumber=2222" in argv
    assert argv[argv.index("--target") + 1] == "i-0123"
