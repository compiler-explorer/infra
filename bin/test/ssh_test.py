"""Tests for ssh helpers."""

import shlex
import subprocess
from unittest.mock import patch

import pytest
from lib.ssh import (
    DEFAULT_SSH_USER,
    exec_remote,
    exec_remote_to_stdout,
    run_remote_shell,
    ssh_target_for,
    ssh_user_for,
)


class FakeInstance:
    def __init__(self, ssh_user: str | None = None):
        if ssh_user is not None:
            self.ssh_user = ssh_user


def test_ssh_user_for_defaults_to_ubuntu():
    assert ssh_user_for(FakeInstance()) == DEFAULT_SSH_USER


def test_ssh_user_for_uses_instance_override():
    assert ssh_user_for(FakeInstance(ssh_user="Administrator")) == "Administrator"


@patch("lib.ssh.ssh_address_for")
def test_ssh_target_for_combines_user_and_address(mock_address):
    mock_address.return_value = "10.0.0.1"
    assert ssh_target_for(FakeInstance()) == "ubuntu@10.0.0.1"


@patch("lib.ssh.ssh_address_for")
def test_ssh_target_for_uses_override(mock_address):
    mock_address.return_value = "10.0.0.2"
    assert ssh_target_for(FakeInstance(ssh_user="Administrator")) == "Administrator@10.0.0.2"


class FakeProcess:
    """Stands in for subprocess.Popen: the first communicate() either times out or returns."""

    def __init__(self, hang: bool, returncode: int = 0, stdout: str = "hello\n"):
        self.hang = hang
        self.returncode = returncode
        self.stdout = stdout
        self.killed = False
        self.timeouts: list[float | None] = []

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def communicate(self, timeout=None):
        self.timeouts.append(timeout)
        if self.hang and not self.killed:
            raise subprocess.TimeoutExpired(cmd="ssh", timeout=timeout)
        return self.stdout, ""

    def wait(self):
        return self.returncode

    def kill(self):
        self.killed = True


@patch("lib.ssh.ssh_target_for", return_value="ubuntu@10.0.0.1")
@patch("lib.ssh.subprocess.Popen")
def test_exec_remote_passes_timeout_and_returns_output(mock_popen, _target):
    process = FakeProcess(hang=False)
    mock_popen.return_value = process
    assert exec_remote(FakeInstance(), ["echo", "hello"], timeout=30) == "hello\n"
    assert process.timeouts == [30]
    ssh_args = mock_popen.call_args.kwargs["args"]
    assert "-oServerAliveInterval=15" in ssh_args
    assert "-oServerAliveCountMax=4" in ssh_args


@patch("lib.ssh.ssh_target_for", return_value="ubuntu@10.0.0.1")
@patch("lib.ssh.subprocess.Popen")
def test_exec_remote_timeout_kills_ssh_and_raises(mock_popen, _target):
    process = FakeProcess(hang=True)
    mock_popen.return_value = process
    with pytest.raises(RuntimeError, match="timed out after 30s"):
        exec_remote(FakeInstance(), ["echo", "hello"], timeout=30)
    assert process.killed


@patch("lib.ssh.ssh_target_for", return_value="ubuntu@10.0.0.1")
@patch("lib.ssh.subprocess.Popen")
def test_exec_remote_timeout_with_ignore_errors_returns_empty(mock_popen, _target):
    process = FakeProcess(hang=True)
    mock_popen.return_value = process
    assert not exec_remote(FakeInstance(), ["Test-Path", "x"], ignore_errors=True, timeout=30)
    assert process.killed


@pytest.mark.parametrize("use_mosh", [False, True])
@patch("lib.ssh.os.system")
@patch("lib.ssh.ssh_address_for", return_value="10.0.0.1")
def test_run_remote_shell_passes_identity_file(_mock_address, mock_system, use_mosh):
    run_remote_shell(FakeInstance(), use_mosh=use_mosh, identity_file="/keys/my key")

    args = shlex.split(mock_system.call_args.args[0])
    if use_mosh:
        assert args[0] == "mosh"
        args = shlex.split(args[1].removeprefix("--ssh=")) + args[2:]
    assert args[args.index("-i") + 1] == "/keys/my key"
    assert args[-1] == "ubuntu@10.0.0.1"


@patch("lib.ssh.os.system")
@patch("lib.ssh.ssh_address_for", return_value="10.0.0.1")
def test_run_remote_shell_without_identity_file(_mock_address, mock_system):
    run_remote_shell(FakeInstance())

    assert "-i" not in shlex.split(mock_system.call_args.args[0])


@patch("lib.ssh.ssh_target_for", return_value="ubuntu@10.0.0.1")
@patch("lib.ssh.subprocess.Popen")
def test_exec_remote_to_stdout_passes_identity_file(mock_popen, _target):
    mock_popen.return_value = FakeProcess(hang=False)
    exec_remote_to_stdout(FakeInstance(), ["echo", "a b"], identity_file="/keys/my key")

    args = mock_popen.call_args.kwargs["args"]
    assert args[-4:] == ["-i", "/keys/my key", "ubuntu@10.0.0.1", "echo 'a b'"]


@patch("lib.ssh.ssh_target_for", return_value="ubuntu@10.0.0.1")
@patch("lib.ssh.subprocess.Popen")
def test_exec_remote_to_stdout_without_identity_file(mock_popen, _target):
    mock_popen.return_value = FakeProcess(hang=False)
    exec_remote_to_stdout(FakeInstance(), ["uptime"])

    args = mock_popen.call_args.kwargs["args"]
    assert "-i" not in args
    assert args[-2:] == ["ubuntu@10.0.0.1", "uptime"]


@patch("lib.ssh.ssh_target_for", return_value="ubuntu@10.0.0.1")
@patch("lib.ssh.subprocess.Popen")
def test_exec_remote_to_stdout_raises_on_failure(mock_popen, _target):
    mock_popen.return_value = FakeProcess(hang=False, returncode=255)
    with pytest.raises(RuntimeError, match="failed with status 255"):
        exec_remote_to_stdout(FakeInstance(), ["uptime"])
