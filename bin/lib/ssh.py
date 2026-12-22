from __future__ import annotations

import contextlib
import functools
import logging
import os
import shlex
import shutil
import subprocess
import tempfile
import time
from collections.abc import Iterator
from pathlib import Path

import boto3
import click
import paramiko
import requests
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from requests.exceptions import ConnectTimeout

from lib.aws_sign_in import SIGNED_OUT_ERRORS, sign_in_help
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


def push_public_key(instance, public_key: str) -> None:
    """Authorise public_key for the next 60 seconds with EC2 Instance Connect.

    The node keeps no keys of its own for people, so a refused push means there is no way in.
    """
    instance_id = instance.instance.instance_id
    # A laptop that has just woken may not have a working network yet: fail soon enough to try again.
    config = Config(connect_timeout=10, read_timeout=10)
    # A new session each time: a shared one keeps using expired credentials for a minute or more after it fails to
    # refresh them, as it will if the network isn't back yet.
    client = boto3.Session().client("ec2-instance-connect", region_name=ssm_region_for(instance), config=config)
    try:
        client.send_ssh_public_key(
            InstanceId=instance_id, InstanceOSUser=ssh_user_for(instance), SSHPublicKey=public_key
        )
    except (ClientError, BotoCoreError) as e:
        raise RuntimeError(f"Couldn't send your key to {instance_id} with EC2 Instance Connect: {e}") from e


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


def remote_shell_command(instance) -> str:
    """The shell command line run_remote_shell runs."""
    return f"{shlex.join(_SSH_COMMAND)} {ssh_target_for(instance)}"


def run_remote_shell(instance):
    logger.debug("Running remote shell on %s", instance)
    os.system(remote_shell_command(instance))


def run_ssm_shell(instance, identity_file: str | None = None):
    """An interactive ssh shell on instance over Session Manager, with a freshly pushed key."""
    logger.debug("Running remote shell on %s over Session Manager", instance)
    with ssm_ssh_command(instance, identity_file) as ssh_command:
        subprocess.run(ssh_command + [ssm_target_for(instance)])


# ssh exits with this when the connection fails or drops; otherwise it passes on the remote command's status.
SSH_CONNECTION_FAILED = 255

RECONNECT_DELAY = 3

# tmux gets no chance to restore the terminal when its connection drops. In order: leave the alternate screen, turn off
# mouse reporting (four modes), focus reporting and bracketed paste, use normal cursor and keypad keys, show the cursor.
_RESTORE_TERMINAL = (
    "\x1b[?1049l\x1b[?1000l\x1b[?1002l\x1b[?1003l\x1b[?1006l\x1b[?1004l\x1b[?2004l\x1b[?1l\x1b>\x1b[?25h"
)

# The node has one tmux session, which people share, so this neither names it nor detaches anyone else from it.
_TMUX_ATTACH = "tmux has-session 2>/dev/null || tmux new-session -d; tmux attach-session"


def run_ssm_tmux(instance, identity_file: str | None = None) -> int:
    """Attach to instance's tmux session over Session Manager, reconnecting whenever the connection drops.

    Starts tmux if it isn't running. Returns once tmux itself exits, by detaching or ending the session.
    """
    connected_before = False
    last_message = ""
    while True:
        message = "Lost the connection; reconnecting (Ctrl-C to stop)..."
        try:
            with ssm_ssh_command(instance, identity_file) as ssh_command, tempfile.TemporaryDirectory() as temp_dir:
                connected = Path(temp_dir) / "connected"
                touch = shlex.join(["touch", str(connected)])
                # ssh uses the first value it is given for an option, so these go before the usual ones.
                options = [
                    "-t",
                    # Notice a dead connection within about 15 seconds; reconnecting is cheap here.
                    "-oServerAliveInterval=5",
                    "-oServerAliveCountMax=3",
                    # A connection shared with another ssh would neither reconnect nor run LocalCommand.
                    "-oControlPath=none",
                    # ssh runs this once it has logged in.
                    "-oPermitLocalCommand=yes",
                    f"-oLocalCommand={touch}",
                ]
                command = ssh_command[:1] + options + ssh_command[1:] + [ssm_target_for(instance), _TMUX_ATTACH]
                status = subprocess.run(command).returncode
                logged_in = connected.exists()
            connected_before = connected_before or logged_in
            if status != SSH_CONNECTION_FAILED or not connected_before:
                return status
            if logged_in:
                click.echo(_RESTORE_TERMINAL, nl=False)
                last_message = ""
        except RuntimeError as e:
            if not connected_before:
                raise
            cause = e.__cause__
            reason = sign_in_help(cause) if isinstance(cause, SIGNED_OUT_ERRORS) else str(e)
            message = f"{reason}\n\n{message}"
        # Once is enough for the same message: this can go on for hours.
        if message != last_message:
            click.echo(message, err=True)
            last_message = message
        time.sleep(RECONNECT_DELAY)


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


def exec_remote_to_stdout(instance, command):
    command = shlex.join(command)
    logger.debug("Running '%s' on %s", command, instance)
    status = _run_ssh_to_stdout(_SSH_COMMAND + [ssh_target_for(instance), command])
    if status != 0:
        raise RuntimeError(f"Remote command execution failed with status {status}")


def exec_ssm_to_stdout(instance, command, identity_file: str | None = None):
    """Run command on instance over Session Manager, with a freshly pushed key, output to our stdout."""
    command = shlex.join(command)
    logger.debug("Running '%s' on %s over Session Manager", command, instance)
    with ssm_ssh_command(instance, identity_file) as ssh_command:
        status = _run_ssh_to_stdout(ssh_command + [ssm_target_for(instance), command])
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
