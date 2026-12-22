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


@pytest.mark.parametrize("args, env", [([], {}), (["--no-tmux"], {"CE_ADMIN_TMUX": "1"})])
@patch("lib.cli.admin.find_aws_cli", return_value="/usr/bin/aws")
@patch("lib.cli.admin.run_ssm_shell")
@patch("lib.cli.admin.AdminInstance.instance")
def test_login_without_tmux_opens_a_plain_shell(mock_instance, mock_shell, _aws, args, env):
    result = CliRunner().invoke(admin_login, args, env={"CE_ADMIN_SSH_KEY": None, "CE_ADMIN_TMUX": None, **env})
    assert result.exit_code == 0, result.output
    mock_shell.assert_called_once_with(mock_instance.return_value, identity_file=None)


@pytest.mark.parametrize("args, env", [(["--tmux"], {}), ([], {"CE_ADMIN_TMUX": "1"})])
@patch("lib.cli.admin.find_aws_cli", return_value="/usr/bin/aws")
@patch("lib.cli.admin.run_ssm_tmux", return_value=3)
@patch("lib.cli.admin.AdminInstance.instance")
def test_login_attaches_to_tmux_and_passes_on_its_status(mock_instance, mock_tmux, _aws, args, env):
    result = CliRunner().invoke(admin_login, args, env={"CE_ADMIN_SSH_KEY": None, "CE_ADMIN_TMUX": None, **env})
    assert result.exit_code == 3, result.output
    mock_tmux.assert_called_once_with(mock_instance.return_value, identity_file=None)


@pytest.mark.parametrize(
    "command, flag", [(admin_login, "--direct"), (admin_login, "--mosh"), (admin_exec, "--direct")]
)
def test_direct_and_mosh_are_gone(command, flag):
    result = CliRunner().invoke(command, [flag])
    assert result.exit_code != 0
    assert "No such option" in result.output


@patch("lib.cli.admin.find_aws_cli", return_value="/usr/bin/aws")
@patch("lib.cli.admin.exec_ssm_to_stdout")
@patch("lib.cli.admin.AdminInstance.instance")
def test_exec_goes_through_session_manager(mock_instance, mock_exec, _aws, tmp_path):
    key = tmp_path / "key"
    key.write_text("private")
    result = CliRunner().invoke(admin_exec, ["--identity-file", str(key), "--", "ls", "-l"])
    assert result.exit_code == 0, result.output
    mock_exec.assert_called_once_with(mock_instance.return_value, ("ls", "-l"), identity_file=str(key))


@patch("lib.cli.admin.find_aws_cli", return_value="/usr/bin/aws")
@patch("lib.cli.admin.public_key_for", return_value="ssh-ed25519 AAAA")
@patch("lib.cli.admin.push_public_key", side_effect=RuntimeError("Couldn't send your key"))
@patch("lib.cli.admin.os.execvp")
@patch("lib.cli.admin.AdminInstance.instance")
def test_ssh_proxy_stops_on_a_refused_push(_instance, mock_execvp, _push, _key, _aws):
    result = CliRunner().invoke(admin_ssh_proxy, [], env={"CE_ADMIN_SSH_KEY": None})
    assert result.exit_code != 0
    assert "Couldn't send your key" in result.output
    mock_execvp.assert_not_called()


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
