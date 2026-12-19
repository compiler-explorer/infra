from __future__ import annotations

import contextlib
import functools
import logging
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path

import boto3
import paramiko
import requests
from botocore.exceptions import BotoCoreError, ClientError
from requests.exceptions import ConnectTimeout

from lib.ssm_plugin import BUNDLED_DIR

logger = logging.getLogger("ssh")


@functools.lru_cache
def running_on_ec2():
    logger.debug("Checking to see if running on ec2...")
    try:
        token_response = requests.put(
            "http://169.254.169.254/latest/api/token",
            headers={"X-aws-ec2-metadata-token-ttl-seconds": "21600"},
            timeout=2,
        )
        if not token_response.ok:
            logger.debug("Failed to get IMDSv2 token: not running on ec2")
            return False

        result = requests.get(
            "http://169.254.169.254/latest/dynamic/instance-identity/document",
            headers={"X-aws-ec2-metadata-token": token_response.text},
            timeout=2,
        )
        logger.debug("Result %s", result)
        if result.ok and result.json():
            logger.debug("Running on ec2")
            return True
        else:
            logger.debug("Not running on ec2")
    except ConnectTimeout:
        logger.debug("Timeout: not running on ec2")
    except OSError:
        logger.debug("OSError: not running on ec2")
    return False


def can_ssh_to(_instance) -> bool:
    # We now restrict all ingress to nodes from outside ec2
    return running_on_ec2()


def ssh_address_for(instance):
    if running_on_ec2():
        return instance.instance.private_ip_address
    if instance.instance.public_ip_address:
        return instance.instance.public_ip_address
    raise RuntimeError(f"No public address for {instance.instance}")


_SSH_COMMAND = [
    "ssh",
    "-oConnectTimeout=1",
    "-oUserKnownHostsFile=/dev/null",
    "-oStrictHostKeyChecking=no",
    "-oLogLevel=ERROR",
    # ConnectTimeout only covers the TCP connect and banner; these drop a session that goes quiet after.
    "-oServerAliveInterval=15",
    "-oServerAliveCountMax=4",
]

DEFAULT_SSH_USER = "ubuntu"


def ssh_user_for(instance) -> str:
    """The login user for an instance; Windows instances override this with an admin user."""
    return getattr(instance, "ssh_user", DEFAULT_SSH_USER)


def ssh_target_for(instance) -> str:
    return f"{ssh_user_for(instance)}@{ssh_address_for(instance)}"


AWS_CLI_INSTALL_HELP = """aws (the AWS CLI v2) not found. Connecting over Session Manager needs it.
Install it from: https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html"""

# Starting a Session Manager session takes a few seconds, well over the direct path's ConnectTimeout.
SSM_CONNECT_TIMEOUT = 30


def find_aws_cli() -> str:
    """Return the path to the aws CLI, or raise with install instructions if it is missing."""
    aws = shutil.which("aws")
    if not aws:
        raise RuntimeError(AWS_CLI_INSTALL_HELP)
    return aws


def ssm_proxy_args(
    aws: str, instance_id: str, region: str, path: str, port: str = "%p", plugin_dir: Path = BUNDLED_DIR
):
    """The command that tunnels to instance_id's port over Session Manager, as an argument list.

    The aws CLI finds session-manager-plugin on PATH, so the plugin `make ce` fetched goes first.
    """
    return [
        "env",
        f"PATH={plugin_dir}{os.pathsep}{path}",
        aws,
        "ssm",
        "start-session",
        "--target",
        instance_id,
        "--document-name",
        "AWS-StartSSHSession",
        "--parameters",
        f"portNumber={port}",
        "--region",
        region,
    ]


def ssm_proxy_command(aws: str, instance_id: str, region: str, path: str, plugin_dir: Path = BUNDLED_DIR) -> str:
    """The ssh ProxyCommand that tunnels to instance_id's port 22 over Session Manager."""
    return shlex.join(ssm_proxy_args(aws, instance_id, region, path, plugin_dir=plugin_dir))


def ssm_region_for(instance) -> str:
    """The region the instance was looked up in."""
    return instance.instance.meta.client.meta.region_name


def ssm_target_for(instance) -> str:
    """Session Manager addresses instances by id rather than IP."""
    user = ssh_user_for(instance)
    return f"{user}@{instance.instance.instance_id}"


NO_KEY_HELP = """No ssh key to connect with. Set CE_ADMIN_SSH_KEY, pass -i KEYFILE, or add your key to
your ssh agent (ssh-add)."""


def public_key_for(identity_file: str | None) -> str:
    """The public key to push for this connection: identity_file's, else the first key in the ssh agent."""
    if identity_file:
        public_file = Path(f"{identity_file}.pub")
        if public_file.is_file():
            return public_file.read_text(encoding="utf-8").strip()
        # ssh-keygen prompts on the terminal if the key has a passphrase.
        derived = subprocess.run(["ssh-keygen", "-y", "-f", identity_file], stdout=subprocess.PIPE, text=True)
        if derived.returncode != 0:
            raise RuntimeError(f"Couldn't read the public key from {identity_file}")
        return derived.stdout.strip()
    agent = subprocess.run(["ssh-add", "-L"], capture_output=True, text=True)
    keys = [line for line in agent.stdout.splitlines() if line.strip()] if agent.returncode == 0 else []
    if not keys:
        raise RuntimeError(NO_KEY_HELP)
    return keys[0]


def push_public_key(instance, public_key: str) -> bool:
    """Authorise public_key for the next 60 seconds with EC2 Instance Connect.

    A refused push is reported and the connection goes ahead, since the key may already be on the node.
    """
    instance_id = instance.instance.instance_id
    client = boto3.client("ec2-instance-connect", region_name=ssm_region_for(instance))
    try:
        client.send_ssh_public_key(
            InstanceId=instance_id, InstanceOSUser=ssh_user_for(instance), SSHPublicKey=public_key
        )
    except (ClientError, BotoCoreError) as e:
        print(
            f"warning: EC2 Instance Connect didn't take your key ({e}); trying the keys already on {instance_id}",
            file=sys.stderr,
        )
        return False
    return True


@contextlib.contextmanager
def ssm_ssh_command(instance, identity_file: str | None = None) -> Iterator[list[str]]:
    """The ssh command line (without target) that reaches instance over Session Manager.

    Pushes the key ssh will use with EC2 Instance Connect first. For a key from the agent, ssh is given
    that key's public half, so it offers exactly the key that was pushed.
    """
    aws = find_aws_cli()
    public_key = public_key_for(identity_file)
    push_public_key(instance, public_key)
    proxy = ssm_proxy_command(aws, instance.instance.instance_id, ssm_region_for(instance), os.environ["PATH"])
    base = [arg for arg in _SSH_COMMAND if not arg.startswith("-oConnectTimeout=")]
    command = base[:1] + [f"-oConnectTimeout={SSM_CONNECT_TIMEOUT}", f"-oProxyCommand={proxy}"] + base[1:]
    with tempfile.TemporaryDirectory(prefix="ce-ssh-") as temp_dir:
        if identity_file:
            key_file = identity_file
        else:
            key_file = os.path.join(temp_dir, "agent-key.pub")
            Path(key_file).write_text(f"{public_key}\n", encoding="utf-8")
        yield command + ["-oIdentitiesOnly=yes", "-i", key_file]


def remote_shell_command(instance, use_mosh: bool = False, identity_file: str | None = None) -> str:
    """The shell command line run_remote_shell runs on the direct path."""
    identity_args = ["-i", identity_file] if identity_file else []
    ssh_command = shlex.join(_SSH_COMMAND + identity_args)
    if use_mosh:
        # Quoted as a whole, as the identity file path may itself need quoting.
        ssh_command = f"mosh --ssh={shlex.quote(ssh_command)}"
    return f"{ssh_command} {ssh_target_for(instance)}"


def run_remote_shell(instance, use_mosh: bool = False, identity_file: str | None = None, use_ssm: bool = False):
    logger.debug("Running remote shell on %s", instance)
    if use_ssm:
        if use_mosh:
            raise ValueError("mosh cannot run over Session Manager")
        with ssm_ssh_command(instance, identity_file) as ssh_command:
            subprocess.run(ssh_command + [ssm_target_for(instance)])
        return
    os.system(remote_shell_command(instance, use_mosh=use_mosh, identity_file=identity_file))


def exec_remote(instance, command, ignore_errors: bool = False, timeout: float | None = None):
    """Run command on instance and return its stdout.

    A timeout kills ssh if it has not finished in that many seconds, which counts as a failure:
    a session can stall after connecting, e.g. while a booting machine resets its firewall.
    """
    command = shlex.join(command)
    logger.debug("Running '%s' on %s", command, instance)
    ssh_command = _SSH_COMMAND + [ssh_target_for(instance), command]
    with subprocess.Popen(
        args=ssh_command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8"
    ) as ssh_process:
        try:
            stdout_text, stderr_text = ssh_process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            ssh_process.kill()
            ssh_process.communicate()
            if ignore_errors:
                return ""
            logger.error("Execution of '%s' timed out after %ss", command, timeout)
            raise RuntimeError(f"Remote command execution timed out after {timeout}s") from None
    status = ssh_process.returncode
    if status != 0 and not ignore_errors:
        logger.error("Execution of '%s' failed with status %d", command, status)
        logger.warning("Standard error: %s", stderr_text)
        logger.warning("Standard out: %s", stdout_text)
        raise RuntimeError(f"Remote command execution failed with status {status}")
    return stdout_text


def exec_remote_to_stdout(instance, command, identity_file: str | None = None, use_ssm: bool = False):
    command = shlex.join(command)
    logger.debug("Running '%s' on %s", command, instance)
    if use_ssm:
        with ssm_ssh_command(instance, identity_file) as ssh_command:
            status = _run_ssh_to_stdout(ssh_command + [ssm_target_for(instance), command])
    else:
        identity_args = ["-i", identity_file] if identity_file else []
        status = _run_ssh_to_stdout(_SSH_COMMAND + identity_args + [ssh_target_for(instance), command])
    if status != 0:
        raise RuntimeError(f"Remote command execution failed with status {status}")


def _run_ssh_to_stdout(ssh_command: list[str]) -> int:
    with subprocess.Popen(args=ssh_command, stdin=subprocess.DEVNULL) as ssh_process:
        ssh_process.wait()
    return ssh_process.returncode


def get_remote_file(instance, remotepath, localpath):
    with ssh_client_for(instance) as client:
        sftpsession = client.open_sftp()
        sftpsession.get(remotepath, localpath)


def ssh_client_for(instance) -> paramiko.SSHClient:
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    client.connect(
        hostname=ssh_address_for(instance),
        username=ssh_user_for(instance),
        timeout=0.2,
        banner_timeout=0.2,
        auth_timeout=0.2,
    )
    return client


def exec_remote_all(instances, command):
    for instance in instances:
        result = exec_remote(instance, command)
        print(f"{instance}: {result or '(no output)'}")
