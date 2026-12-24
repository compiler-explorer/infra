"""Running a command on the admin node through Systems Manager. See docs/admin_run.md."""

from __future__ import annotations

import shlex
import time

from botocore.config import Config
from botocore.exceptions import BotoCoreError

from lib.amazon import LazyObjectWrapper, boto3, ssm_client

LOG_GROUP = "/ce/admin-run"
POLL_SECONDS = 5
TIMEOUT_SECONDS = 12 * 60 * 60
_FINISHED = {"Success", "Failed", "TimedOut", "Cancelled"}
# How long a command that was just sent can take to show up.
_APPEAR_SECONDS = 60
# GetCommandInvocation returns at most this much of each stream.
_MAX_STDOUT = 24000
_MAX_STDERR = 8000
_INFRA = "/home/ubuntu/infra"
_ENVIRONMENT = [
    "HOME=/home/ubuntu",
    "USER=ubuntu",
    "LOGNAME=ubuntu",
    "SHELL=/bin/bash",
    "LANG=C.UTF-8",
    f"PATH={_INFRA}/.venv/bin:{_INFRA}/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:/snap/bin",
]

# SendCommand has no idempotency token, so a retry after a lost reply could run the command twice.
_send_client = LazyObjectWrapper(lambda: boto3.client("ssm", config=Config(retries={"total_max_attempts": 1})))


def build_script(command: str) -> str:
    """The script that Systems Manager runs as root: log the command, then run it as ubuntu."""
    run = shlex.join(["runuser", "-u", "ubuntu", "--", "env", "-i", *_ENVIRONMENT, "bash", "-c", command])
    announce = shlex.join(["printf", "%s\\n", f"+ {command}"])
    return f"cd {_INFRA} || exit 1\n{announce}\nexec {run} </dev/null"


def start_command(instance_id: str, command: str) -> str:
    """Start command on the admin node, and return its Systems Manager id."""
    if not command.strip():
        raise ValueError("There is no command to run")
    if "{{" in command:
        raise ValueError("Systems Manager would try to expand '{{', so the command can't contain it")
    try:
        response = _send_client.send_command(
            InstanceIds=[instance_id],
            DocumentName="AWS-RunShellScript",
            Parameters={"commands": [build_script(command)], "executionTimeout": [str(TIMEOUT_SECONDS)]},
            # How long to wait for the node to pick the command up.
            TimeoutSeconds=60,
            CloudWatchOutputConfig={"CloudWatchLogGroupName": LOG_GROUP, "CloudWatchOutputEnabled": True},
        )
    except BotoCoreError as e:
        raise RuntimeError(
            f"No answer from Systems Manager, so the command MAY BE RUNNING ({e}). Before trying again, look for it "
            f"with: aws ssm list-commands --instance-id {instance_id} --max-items 5"
        ) from e
    return response["Command"]["CommandId"]


def _finished_invocation(command_id: str) -> dict:
    for _ in range(_APPEAR_SECONDS // POLL_SECONDS):
        invocations = ssm_client.list_command_invocations(CommandId=command_id)["CommandInvocations"]
        if invocations:
            break
        time.sleep(POLL_SECONDS)
    else:
        raise RuntimeError(f"Systems Manager doesn't know of a command {command_id}")

    while True:
        result = ssm_client.get_command_invocation(CommandId=command_id, InstanceId=invocations[0]["InstanceId"])
        if result["Status"] in _FINISHED:
            return result
        time.sleep(POLL_SECONDS)


def wait_for_command(command_id: str) -> int:
    """Wait for a command to finish, print its output, and return its exit code."""
    result = _finished_invocation(command_id)
    stdout, stderr = result["StandardOutputContent"], result["StandardErrorContent"]
    for output in (stdout, stderr):
        if output:
            print(output)
    if len(stdout) >= _MAX_STDOUT or len(stderr) >= _MAX_STDERR:
        print(f"Output cut short; the rest is in the CloudWatch log group {LOG_GROUP}, streams {command_id}/...")
    if result["Status"] == "Success":
        return 0
    exit_code = result["ResponseCode"]
    print(f"The command did not succeed: {result['StatusDetails']}, exit code {exit_code}")
    # -1 when it never ran or was stopped.
    return exit_code if exit_code > 0 else 1
