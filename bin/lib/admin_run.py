"""Running a command on the admin node through Systems Manager. See docs/admin_run.md."""

from __future__ import annotations

import shlex
import time

import requests
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from lib.amazon import LazyObjectWrapper, boto3, ssm_client

LOG_GROUP = "/ce/admin-run"
# A channel of its own, so that alerts stay easy to see in theirs.
_DISCORD_WEBHOOK_PARAM = "/admin/admin_run_discord_webhook_url"
# Discord refuses messages over 2,000 characters.
_MAX_ANNOUNCED_COMMAND = 1800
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


def _as_ubuntu(*args: str) -> str:
    return shlex.join(["runuser", "-u", "ubuntu", "--", "env", "-i", *_ENVIRONMENT, *args])


def build_script(command: str, who: str) -> str:
    """The script that Systems Manager runs as root: log and announce the command, then run it as ubuntu."""
    log = shlex.join(["printf", "%s\\n", f"+ {command}"])
    # The time limit stops a slow announcement from holding up an urgent command.
    announce = "timeout 30 " + _as_ubuntu("ce", "admin", "announce-run", "--who", who)
    run = _as_ubuntu("bash", "-c", command)
    quoted = shlex.quote(command)
    return "\n".join([
        f"cd {_INFRA} || exit 1",
        log,
        f"{announce} -- {quoted} </dev/null",
        f"{run} </dev/null",
        "code=$?",
        f'{announce} --exit-code "$code" -- {quoted} </dev/null',
        'exit "$code"',
    ])


def caller_name() -> str:
    """Who the current AWS credentials belong to, such as molty or an SSO user name."""
    arn = boto3.client("sts").get_caller_identity()["Arn"]
    return arn.rsplit("/", 1)[-1]


def announcement(who: str, command: str, exit_code: int | None) -> str:
    """The Discord message for a command that is starting, or has finished if there is an exit code."""
    if exit_code is None:
        status = "is running this on the admin node"
    elif exit_code == 0:
        status = "ran this on the admin node, and it worked"
    else:
        status = f"ran this on the admin node, and it FAILED with exit code {exit_code}"
    # A zero-width space after each backtick stops the command from closing the code block.
    command = command.replace("`", "`\u200b")
    if len(command) > _MAX_ANNOUNCED_COMMAND:
        command = command[:_MAX_ANNOUNCED_COMMAND] + "... (cut short)"
    return f"**{who}** {status}:\n```\n{command}\n```"


def post_announcement(message: str) -> None:
    """Post to Discord. A failure is reported but not raised, so that it can't stop an urgent command."""
    try:
        webhook = ssm_client.get_parameter(Name=_DISCORD_WEBHOOK_PARAM, WithDecryption=True)["Parameter"]["Value"]
        response = requests.post(
            webhook,
            json={"username": "ce admin run", "content": message, "allowed_mentions": {"parse": []}},
            timeout=10,
        )
        problem = None if response.ok else f"HTTP {response.status_code}"
    except (requests.RequestException, BotoCoreError, ClientError) as e:
        # Only the type: the text of a requests error includes the webhook's secret address.
        problem = type(e).__name__
    if problem:
        print(f"Couldn't announce this on Discord: {problem}")


def start_command(instance_id: str, command: str, who: str) -> str:
    """Start command on the admin node, and return its Systems Manager id."""
    if not command.strip():
        raise ValueError("There is no command to run")
    if "{{" in command:
        raise ValueError("Systems Manager would try to expand '{{', so the command can't contain it")
    try:
        response = _send_client.send_command(
            InstanceIds=[instance_id],
            DocumentName="AWS-RunShellScript",
            Parameters={"commands": [build_script(command, who)], "executionTimeout": [str(TIMEOUT_SECONDS)]},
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
