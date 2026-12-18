from __future__ import annotations

import functools
import logging
import os
import shlex
import shutil
import subprocess

import paramiko
import requests
from requests.exceptions import ConnectTimeout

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


SSM_PLUGIN = "session-manager-plugin"
SSM_PLUGIN_INSTALL_HELP = f"""{SSM_PLUGIN} not found. Connecting over Session Manager needs it, and the AWS CLI v2.
Install it from:
  https://docs.aws.amazon.com/systems-manager/latest/userguide/session-manager-working-with-install-plugin.html
For example:
  Ubuntu/Debian: curl -o /tmp/session-manager-plugin.deb \\
                   https://s3.amazonaws.com/session-manager-downloads/plugin/latest/ubuntu_64bit/session-manager-plugin.deb
                 sudo dpkg -i /tmp/session-manager-plugin.deb
  macOS:         brew install --cask session-manager-plugin"""
AWS_CLI_INSTALL_HELP = """aws (the AWS CLI v2) not found. Connecting over Session Manager needs it.
Install it from: https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html"""

# Starting a Session Manager session takes a few seconds, well over the direct path's ConnectTimeout.
SSM_CONNECT_TIMEOUT = 30


def find_ssm_tools() -> str:
    """Return the path to the aws CLI, or raise with install instructions if it or the plugin is missing."""
    aws = shutil.which("aws")
    if not aws:
        raise RuntimeError(AWS_CLI_INSTALL_HELP)
    if not shutil.which(SSM_PLUGIN):
        raise RuntimeError(SSM_PLUGIN_INSTALL_HELP)
    return aws


def ssm_proxy_command(aws: str, instance_id: str, region: str, home: str | None = None) -> str:
    """The ssh ProxyCommand that tunnels to instance_id's port 22 over Session Manager.

    home sets HOME for the aws CLI, so it finds the caller's credentials when ssh runs under sudo.
    """
    command = [
        aws,
        "ssm",
        "start-session",
        "--target",
        instance_id,
        "--document-name",
        "AWS-StartSSHSession",
        "--parameters",
        "portNumber=%p",
        "--region",
        region,
    ]
    if home:
        command = ["env", f"HOME={home}"] + command
    return shlex.join(command)


def ssm_region_for(instance) -> str:
    """The region the instance was looked up in."""
    return instance.instance.meta.client.meta.region_name


def ssm_target_for(instance) -> str:
    """Session Manager addresses instances by id rather than IP."""
    return f"{ssh_user_for(instance)}@{instance.instance.instance_id}"


def ssm_ssh_command(instance, aws: str) -> list[str]:
    """The ssh command line (without target) that reaches instance over Session Manager."""
    proxy = ssm_proxy_command(aws, instance.instance.instance_id, ssm_region_for(instance))
    base = [arg for arg in _SSH_COMMAND if not arg.startswith("-oConnectTimeout=")]
    return base[:1] + [f"-oConnectTimeout={SSM_CONNECT_TIMEOUT}", f"-oProxyCommand={proxy}"] + base[1:]


def remote_shell_command(
    instance, use_mosh: bool = False, identity_file: str | None = None, use_ssm: bool = False
) -> str:
    """The shell command line run_remote_shell runs."""
    if use_ssm and use_mosh:
        raise ValueError("mosh cannot run over Session Manager; use one or the other")
    identity_args = ["-i", identity_file] if identity_file else []
    if use_ssm:
        ssh_command = shlex.join(ssm_ssh_command(instance, find_ssm_tools()) + identity_args)
        return f"{ssh_command} {shlex.quote(ssm_target_for(instance))}"
    ssh_command = shlex.join(_SSH_COMMAND + identity_args)
    if use_mosh:
        # Quoted as a whole, as the identity file path may itself need quoting.
        ssh_command = f"mosh --ssh={shlex.quote(ssh_command)}"
    return f"{ssh_command} {ssh_target_for(instance)}"


def run_remote_shell(instance, use_mosh: bool = False, identity_file: str | None = None, use_ssm: bool = False):
    logger.debug("Running remote shell on %s", instance)
    os.system(remote_shell_command(instance, use_mosh=use_mosh, identity_file=identity_file, use_ssm=use_ssm))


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
    ssh_command = _SSH_COMMAND + [ssh_target_for(instance), command]
    with subprocess.Popen(args=ssh_command, stdin=subprocess.DEVNULL) as ssh_process:
        ssh_process.wait()
    status = ssh_process.returncode
    if status != 0:
        raise RuntimeError(f"Remote command execution failed with status {status}")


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
