"""Tests for ssh helpers."""

import shlex
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from botocore.exceptions import ClientError
from lib.ssh import (
    DEFAULT_SSH_USER,
    SSM_CONNECT_TIMEOUT,
    exec_remote,
    exec_remote_to_stdout,
    find_aws_cli,
    public_key_for,
    push_public_key,
    remote_shell_command,
    run_remote_shell,
    ssh_target_for,
    ssh_user_for,
    ssm_proxy_args,
    ssm_proxy_command,
    ssm_ssh_command,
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


@patch("lib.ssh.ssh_address_for", return_value="10.0.0.1")
def test_remote_shell_command_direct_has_no_proxy(_address):
    args = shlex.split(remote_shell_command(FakeInstance()))
    assert args[-1] == "ubuntu@10.0.0.1"
    assert "-oConnectTimeout=1" in args
    assert not any(arg.startswith("-oProxyCommand") for arg in args)


@patch("lib.ssh.shutil.which", return_value=None)
def test_find_aws_cli_explains_missing_aws_cli(_which):
    with pytest.raises(RuntimeError, match="AWS CLI"):
        find_aws_cli()


@patch("lib.ssh.shutil.which", return_value="/usr/bin/aws")
def test_find_aws_cli_returns_path(_which):
    assert find_aws_cli() == "/usr/bin/aws"


def test_ssm_proxy_args_takes_a_real_port():
    args = ssm_proxy_args("/usr/bin/aws", "i-123", "us-east-1", "/bin", "2222")
    assert "portNumber=2222" in args
    assert shlex.join(ssm_proxy_args("/usr/bin/aws", "i-123", "us-east-1", "/bin")) == ssm_proxy_command(
        "/usr/bin/aws", "i-123", "us-east-1", "/bin"
    )


AGENT_KEY = "ssh-ed25519 AAAAagent me@laptop"


def test_public_key_for_reads_the_pub_file(tmp_path):
    key = tmp_path / "id"
    key.write_text("private")
    (tmp_path / "id.pub").write_text("ssh-ed25519 AAAAfile me\n")
    assert public_key_for(str(key)) == "ssh-ed25519 AAAAfile me"


@patch("lib.ssh.subprocess.run")
def test_public_key_for_derives_it_without_a_pub_file(mock_run, tmp_path):
    key = tmp_path / "id"
    key.write_text("private")
    mock_run.return_value = subprocess.CompletedProcess([], 0, stdout="ssh-ed25519 AAAAderived\n")
    assert public_key_for(str(key)) == "ssh-ed25519 AAAAderived"
    assert mock_run.call_args.args[0] == ["ssh-keygen", "-y", "-f", str(key)]


@patch("lib.ssh.subprocess.run")
def test_public_key_for_reports_an_unreadable_key(mock_run, tmp_path):
    mock_run.return_value = subprocess.CompletedProcess([], 1, stdout="")
    with pytest.raises(RuntimeError, match="Couldn't read the public key"):
        public_key_for(str(tmp_path / "id"))


@patch("lib.ssh.subprocess.run")
def test_public_key_for_takes_the_first_agent_key(mock_run):
    mock_run.return_value = subprocess.CompletedProcess([], 0, stdout=f"{AGENT_KEY}\nssh-rsa AAAAother x\n")
    assert public_key_for(None) == AGENT_KEY
    assert mock_run.call_args.args[0] == ["ssh-add", "-L"]


@pytest.mark.parametrize("returncode, stdout", [(1, "The agent has no identities.\n"), (2, ""), (0, "")])
@patch("lib.ssh.subprocess.run")
def test_public_key_for_without_any_key_says_what_to_do(mock_run, returncode, stdout):
    mock_run.return_value = subprocess.CompletedProcess([], returncode, stdout=stdout)
    with pytest.raises(RuntimeError, match="CE_ADMIN_SSH_KEY"):
        public_key_for(None)


@patch("lib.ssh.boto3.client")
def test_push_public_key_sends_it_for_the_login_user(mock_client):
    assert push_public_key(FakeSsmInstance(), AGENT_KEY)
    mock_client.assert_called_once_with("ec2-instance-connect", region_name="us-east-1")
    mock_client.return_value.send_ssh_public_key.assert_called_once_with(
        InstanceId="i-0123456789abcdef0", InstanceOSUser="ubuntu", SSHPublicKey=AGENT_KEY
    )


@patch("lib.ssh.boto3.client")
def test_refused_push_warns_and_carries_on(mock_client, capsys):
    mock_client.return_value.send_ssh_public_key.side_effect = ClientError(
        {"Error": {"Code": "AccessDeniedException", "Message": "nope"}}, "SendSSHPublicKey"
    )
    assert not push_public_key(FakeSsmInstance(), AGENT_KEY)
    captured = capsys.readouterr()
    assert "AccessDeniedException" in captured.err
    assert not captured.out


def _check_ssm_ssh_base(args: list[str]):
    assert args[0] == "ssh"
    assert f"-oConnectTimeout={SSM_CONNECT_TIMEOUT}" in args
    assert "-oConnectTimeout=1" not in args
    assert "-oIdentitiesOnly=yes" in args
    proxy = [arg for arg in args if arg.startswith("-oProxyCommand=")]
    assert proxy == [
        "-oProxyCommand=" + ssm_proxy_command("/usr/bin/aws", "i-0123456789abcdef0", "us-east-1", "/usr/bin")
    ]


@patch.dict("lib.ssh.os.environ", {"PATH": "/usr/bin"})
@patch("lib.ssh.push_public_key")
@patch("lib.ssh.public_key_for", return_value="ssh-ed25519 AAAAfile")
@patch("lib.ssh.find_aws_cli", return_value="/usr/bin/aws")
def test_ssm_ssh_command_with_a_key_file_pushes_and_uses_it(_aws, mock_key, mock_push):
    instance = FakeSsmInstance()
    with ssm_ssh_command(instance, "/keys/my key") as args:
        _check_ssm_ssh_base(args)
        assert args[args.index("-i") + 1] == "/keys/my key"
    mock_key.assert_called_once_with("/keys/my key")
    mock_push.assert_called_once_with(instance, "ssh-ed25519 AAAAfile")


@patch.dict("lib.ssh.os.environ", {"PATH": "/usr/bin"})
@patch("lib.ssh.push_public_key")
@patch("lib.ssh.public_key_for", return_value=AGENT_KEY)
@patch("lib.ssh.find_aws_cli", return_value="/usr/bin/aws")
def test_ssm_ssh_command_with_the_agent_offers_only_the_pushed_key(_aws, _key, _push):
    with ssm_ssh_command(FakeSsmInstance()) as args:
        _check_ssm_ssh_base(args)
        key_file = Path(args[args.index("-i") + 1])
        assert key_file.read_text() == f"{AGENT_KEY}\n"
    assert not key_file.exists()


@patch.dict("lib.ssh.os.environ", {"PATH": "/usr/bin"})
@patch("lib.ssh.subprocess.run")
@patch("lib.ssh.push_public_key")
@patch("lib.ssh.public_key_for", return_value=AGENT_KEY)
@patch("lib.ssh.find_aws_cli", return_value="/usr/bin/aws")
def test_run_remote_shell_over_ssm_targets_the_instance_id(_aws, _key, _push, mock_run):
    run_remote_shell(FakeSsmInstance(), use_ssm=True)
    args = mock_run.call_args.args[0]
    _check_ssm_ssh_base(args)
    assert args[-1] == "ubuntu@i-0123456789abcdef0"


def test_run_remote_shell_rejects_mosh_over_ssm():
    with pytest.raises(ValueError, match="mosh"):
        run_remote_shell(FakeSsmInstance(), use_mosh=True, use_ssm=True)


@patch.dict("lib.ssh.os.environ", {"PATH": "/usr/bin"})
@patch("lib.ssh._run_ssh_to_stdout", return_value=0)
@patch("lib.ssh.push_public_key")
@patch("lib.ssh.public_key_for", return_value=AGENT_KEY)
@patch("lib.ssh.find_aws_cli", return_value="/usr/bin/aws")
def test_exec_remote_to_stdout_over_ssm(_aws, _key, _push, mock_run):
    exec_remote_to_stdout(FakeSsmInstance(), ["echo", "hi there"], use_ssm=True)
    args = mock_run.call_args.args[0]
    _check_ssm_ssh_base(args)
    assert args[-2:] == ["ubuntu@i-0123456789abcdef0", "echo 'hi there'"]


@patch("lib.ssh.ssh_address_for", return_value="10.0.0.1")
@patch("lib.ssh._run_ssh_to_stdout", return_value=0)
def test_exec_remote_to_stdout_direct_with_a_key(mock_run, _address):
    exec_remote_to_stdout(FakeInstance(), ["uptime"], identity_file="/keys/k")
    args = mock_run.call_args.args[0]
    assert args[args.index("-i") + 1] == "/keys/k"
    assert args[-2:] == ["ubuntu@10.0.0.1", "uptime"]
    assert not any(arg.startswith("-oProxyCommand") for arg in args)


@patch("lib.ssh.ssh_address_for", return_value="10.0.0.1")
@patch("lib.ssh._run_ssh_to_stdout", return_value=255)
def test_exec_remote_to_stdout_failure_raises(_run, _address):
    with pytest.raises(RuntimeError, match="status 255"):
        exec_remote_to_stdout(FakeInstance(), ["false"])
