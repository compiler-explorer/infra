"""Tests for ssh helpers."""

import shlex
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from lib.ssh import (
    DEFAULT_SSH_USER,
    SSM_CONNECT_TIMEOUT,
    exec_remote,
    find_aws_cli,
    remote_shell_command,
    run_remote_shell,
    ssh_target_for,
    ssh_user_for,
    ssm_proxy_command,
)
from lib.ssm_plugin import BUNDLED_DIR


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


class FakeEc2Instance:
    def __init__(self):
        self.instance_id = "i-0123456789abcdef0"
        self.meta = SimpleNamespace(client=SimpleNamespace(meta=SimpleNamespace(region_name="us-east-1")))


class FakeSsmInstance(FakeInstance):
    def __init__(self):
        super().__init__()
        self.instance = FakeEc2Instance()


def test_ssm_proxy_command():
    command = ssm_proxy_command("/usr/bin/aws", "i-123", "us-east-1", "/usr/bin:/bin", plugin_dir=Path("/repo/.smp"))
    assert shlex.split(command) == [
        "env",
        "PATH=/repo/.smp:/usr/bin:/bin",
        "/usr/bin/aws",
        "ssm",
        "start-session",
        "--target",
        "i-123",
        "--document-name",
        "AWS-StartSSHSession",
        "--parameters",
        "portNumber=%p",
        "--region",
        "us-east-1",
    ]


def test_ssm_proxy_command_defaults_to_bundled_plugin():
    args = shlex.split(ssm_proxy_command("/usr/bin/aws", "i-123", "us-east-1", "/bin"))
    assert args[1] == f"PATH={BUNDLED_DIR}:/bin"


def test_ssm_proxy_command_with_home_sets_it_for_aws():
    args = shlex.split(ssm_proxy_command("/opt/aws cli/aws", "i-123", "us-east-1", "/bin", home="/home/me"))
    assert args[2:4] == ["HOME=/home/me", "/opt/aws cli/aws"]


@patch.dict("lib.ssh.os.environ", {"PATH": "/usr/bin"})
@patch("lib.ssh.find_aws_cli", return_value="/usr/bin/aws")
def test_remote_shell_command_over_ssm(_aws):
    args = shlex.split(remote_shell_command(FakeSsmInstance(), identity_file="/keys/my key", use_ssm=True))
    assert args[0] == "ssh"
    assert args[-1] == "ubuntu@i-0123456789abcdef0"
    assert args[args.index("-i") + 1] == "/keys/my key"
    assert f"-oConnectTimeout={SSM_CONNECT_TIMEOUT}" in args
    assert "-oConnectTimeout=1" not in args
    proxy = [arg for arg in args if arg.startswith("-oProxyCommand=")]
    assert len(proxy) == 1
    assert shlex.split(proxy[0].removeprefix("-oProxyCommand=")) == shlex.split(
        ssm_proxy_command("/usr/bin/aws", "i-0123456789abcdef0", "us-east-1", "/usr/bin")
    )


@patch("lib.ssh.ssh_address_for", return_value="10.0.0.1")
def test_remote_shell_command_direct_has_no_proxy(_address):
    args = shlex.split(remote_shell_command(FakeInstance()))
    assert args[-1] == "ubuntu@10.0.0.1"
    assert "-oConnectTimeout=1" in args
    assert not any(arg.startswith("-oProxyCommand") for arg in args)


def test_remote_shell_command_rejects_mosh_over_ssm():
    with pytest.raises(ValueError, match="mosh"):
        remote_shell_command(FakeSsmInstance(), use_mosh=True, use_ssm=True)


@patch("lib.ssh.shutil.which", return_value=None)
def test_find_aws_cli_explains_missing_aws_cli(_which):
    with pytest.raises(RuntimeError, match="AWS CLI"):
        find_aws_cli()


@patch("lib.ssh.shutil.which", return_value="/usr/bin/aws")
def test_find_aws_cli_returns_path(_which):
    assert find_aws_cli() == "/usr/bin/aws"
