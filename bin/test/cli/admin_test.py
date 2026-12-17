from __future__ import annotations

import subprocess
from unittest.mock import patch

import pytest
from botocore.exceptions import ClientError
from click.testing import CliRunner
from lib.cli.admin import admin, delete_ignoring_failures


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


@pytest.fixture(name="key_file")
def fixture_key_file(tmp_path):
    key_file = tmp_path / "admin key"
    key_file.touch()
    return str(key_file)


@pytest.fixture(name="runner")
def fixture_runner():
    # Unset the variable so a developer's own key can't affect the results.
    return CliRunner(env={"CE_ADMIN_SSH_KEY": None})


@pytest.fixture(name="admin_instance", autouse=True)
def fixture_admin_instance():
    with patch("lib.cli.admin.AdminInstance") as mock_admin:
        mock_admin.instance.return_value.address = "admin.example.com"
        yield mock_admin.instance.return_value


@pytest.fixture(name="mock_exec")
def fixture_mock_exec():
    with patch("lib.cli.admin.exec_remote_to_stdout") as mock_exec:
        yield mock_exec


@pytest.mark.parametrize(
    "args, expected_command",
    [
        (["/home/ubuntu/infra/bin/ce", "conan", "restart"], ("/home/ubuntu/infra/bin/ce", "conan", "restart")),
        (["--", "bash", "-c", "echo hi | bash"], ("bash", "-c", "echo hi | bash")),
        (["--", "grep", "-i", "x", "--identity-file", "y"], ("grep", "-i", "x", "--identity-file", "y")),
    ],
)
def test_exec_passes_command_through_without_key(runner, mock_exec, admin_instance, args, expected_command):
    result = runner.invoke(admin, ["exec", *args])
    assert result.exit_code == 0, result.output
    mock_exec.assert_called_once_with(admin_instance, expected_command, identity_file=None)


def test_exec_uses_key_from_environment(runner, mock_exec, admin_instance, key_file):
    result = runner.invoke(admin, ["exec", "--", "bash", "-c", "ls"], env={"CE_ADMIN_SSH_KEY": key_file})
    assert result.exit_code == 0, result.output
    mock_exec.assert_called_once_with(admin_instance, ("bash", "-c", "ls"), identity_file=key_file)


def test_exec_uses_key_from_option(runner, mock_exec, admin_instance, key_file):
    result = runner.invoke(admin, ["exec", "--identity-file", key_file, "uptime"])
    assert result.exit_code == 0, result.output
    mock_exec.assert_called_once_with(admin_instance, ("uptime",), identity_file=key_file)


def test_exec_rejects_unseparated_short_flag_rather_than_taking_it_as_the_key(runner, mock_exec, key_file):
    result = runner.invoke(admin, ["exec", "grep", "-i", key_file, "x"])
    assert result.exit_code != 0
    assert "No such option" in result.output
    mock_exec.assert_not_called()


def test_exec_rejects_missing_key_file(runner, mock_exec, tmp_path):
    result = runner.invoke(admin, ["exec", "uptime"], env={"CE_ADMIN_SSH_KEY": str(tmp_path / "missing")})
    assert result.exit_code != 0
    assert "does not exist" in result.output
    mock_exec.assert_not_called()


def test_login_uses_key_from_short_option(runner, admin_instance, key_file):
    with patch("lib.cli.admin.run_remote_shell") as mock_shell:
        result = runner.invoke(admin, ["login", "-i", key_file])
    assert result.exit_code == 0, result.output
    mock_shell.assert_called_once_with(admin_instance, use_mosh=False, identity_file=key_file)


def test_gotty_uses_key_from_environment(runner, mock_exec, key_file):
    result = runner.invoke(admin, ["gotty"], env={"CE_ADMIN_SSH_KEY": key_file})
    assert result.exit_code == 0, result.output
    assert mock_exec.call_args.kwargs["identity_file"] == key_file


def run_mount_efs(runner, args, env=None) -> str:
    """Runs mount-efs with every subprocess faked, returning the options it gave sshfs."""
    completed = subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr="")
    with patch("lib.cli.admin.subprocess.run", return_value=completed) as mock_run:
        result = runner.invoke(admin, ["mount-efs", *args], env=env)
    assert result.exit_code == 0, result.output
    sshfs_command = mock_run.call_args.args[0]
    assert "sshfs" in sshfs_command
    return sshfs_command[sshfs_command.index("-o") + 1]


@pytest.mark.parametrize("extra_args", [[], ["--use-sudo"]])
def test_mount_efs_adds_only_the_key_to_the_options(runner, tmp_path, key_file, extra_args):
    args = ["--local-path", str(tmp_path), *extra_args]
    without_key = run_mount_efs(runner, args)
    with_key = run_mount_efs(runner, args, env={"CE_ADMIN_SSH_KEY": key_file})
    assert "IdentityFile" not in without_key
    assert with_key == f'{without_key},IdentityFile="{key_file}"'


def test_mount_efs_makes_key_path_absolute(runner, tmp_path, key_file, monkeypatch):
    monkeypatch.chdir(tmp_path)
    options = run_mount_efs(runner, ["--local-path", str(tmp_path), "-i", "admin key"])
    assert options.endswith(f',IdentityFile="{key_file}"')
