"""Running a command on the admin node through Systems Manager. See docs/admin_run.md."""

from __future__ import annotations

import json
import os
import shlex
import time
from dataclasses import dataclass

import requests
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from lib.amazon import LazyObjectWrapper, boto3, ssm_client

LOG_GROUP = "/ce/admin-run"
# A channel of its own, so that alerts stay easy to see in theirs.
_DISCORD_WEBHOOK_PARAM = "/admin/admin_run_discord_webhook_url"
# JSON, from AWS user name to Discord user id. Kept out of this public repository.
_DISCORD_IDS_PARAM = "/admin/discord_user_ids"
# Discord refuses messages over 2,000 characters.
_MAX_ANNOUNCED_COMMAND = 1500
_MAX_ANNOUNCED_REASON = 200
_MAX_ANNOUNCED_NAME = 64
# Pinged about every agent's commands, so that naming someone else can't hide one.
_ALWAYS_PINGED = "mattgodbolt"
# Each person's AI agent has an AWS user named after them: see terraform/agents.tf.
_AGENT_SUFFIX = "-agent"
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


@dataclass(frozen=True)
class AdminRequest:
    command: str
    who: str
    # Where an agent is running: "cloud" or "local".
    where: str | None = None
    approved_by: str | None = None
    reason: str | None = None


def _as_ubuntu(*args: str) -> str:
    return shlex.join(["runuser", "-u", "ubuntu", "--", "env", "-i", *_ENVIRONMENT, *args])


def build_script(request: AdminRequest) -> str:
    """The script that Systems Manager runs as root: log and announce the command, then run it as ubuntu."""
    log = shlex.join(["printf", "%s\\n", f"+ {request.command}"])
    # The time limit stops a slow announcement from holding up an urgent command.
    details = [f"--who={request.who}"]
    if request.where:
        details.append(f"--where={request.where}")
    if request.approved_by:
        details.append(f"--approved-by={request.approved_by}")
    if request.reason:
        details.append(f"--reason={request.reason}")
    announce = "timeout 30 " + _as_ubuntu("ce", "admin", "announce-run", *details)
    # An agent's command only runs once people have been told about it. A person's always runs.
    otherwise = " || exit 1" if request.who.endswith(_AGENT_SUFFIX) else ""
    run = _as_ubuntu("bash", "-c", request.command)
    quoted = shlex.quote(request.command)
    return "\n".join([
        f"cd {_INFRA} || exit 1",
        log,
        f"post=$({announce} -- {quoted} </dev/null){otherwise}",
        f"{run} </dev/null",
        "code=$?",
        f'{announce} --exit-code "$code" --post "$post" -- {quoted} </dev/null',
        'exit "$code"',
    ])


def caller_name() -> str:
    """Who the current AWS credentials belong to, such as mattgodbolt-agent or an SSO user name."""
    arn = boto3.client("sts").get_caller_identity()["Arn"]
    return arn.rsplit("/", 1)[-1]


def request_for(command: str, approved_by: str | None, reason: str | None) -> AdminRequest:
    """Describe a command for Discord. An AI agent must say who approved it and why it's needed."""
    who = caller_name()
    if not who.endswith(_AGENT_SUFFIX):
        return AdminRequest(command, who, approved_by=approved_by, reason=reason)
    if not approved_by or not reason:
        raise ValueError(f"{who} has to give --approved-by and --reason")
    if approved_by.endswith(_AGENT_SUFFIX):
        raise ValueError("Only a person can approve a command")
    # Claude Code sets this variable in its cloud sessions.
    where = "cloud" if os.environ.get("CLAUDE_CODE_REMOTE") == "true" else "local"
    return AdminRequest(command, who, where, approved_by, reason)


def _discord_name(user: str, discord_ids: dict[str, str]) -> str:
    return f"<@{discord_ids[user]}>" if user in discord_ids else f"**{user[:_MAX_ANNOUNCED_NAME]}**"


def announcement(request: AdminRequest, exit_code: int | None, discord_ids: dict[str, str]) -> dict:
    """The Discord message for a command that is starting, or has finished if there is an exit code.

    An agent's command pings its owner, its approver and _ALWAYS_PINGED, once each.
    """
    if exit_code is None:
        status = "is running this on the admin node"
    elif exit_code == 0:
        status = "ran this on the admin node, and it worked"
    else:
        status = f"ran this on the admin node, and it FAILED with exit code {exit_code}"
    who = _discord_name(request.who, discord_ids)
    owner = None
    pinged = set()
    if request.who.endswith(_AGENT_SUFFIX):
        owner = request.who.removesuffix(_AGENT_SUFFIX)
        owner_name = _discord_name(owner, discord_ids)
        who = f"{owner_name}'s agent ({request.where})"
        pinged = {owner, _ALWAYS_PINGED, request.approved_by}
    text = f"{who} {status}"
    if request.approved_by and request.approved_by == owner:
        text += ", with their approval"
    elif request.approved_by:
        approver = _discord_name(request.approved_by, discord_ids)
        text += f", approved by {approver}"
    always_pinged = _discord_name(_ALWAYS_PINGED, discord_ids)
    if pinged and always_pinged not in text:
        text += f" (cc {always_pinged})"
    if request.reason:
        text += f". Reason: {request.reason[:_MAX_ANNOUNCED_REASON]}"
    # Without backticks, the only code block is the command's.
    text = " ".join(text.replace("`", "'").split())
    # A zero-width space after each backtick stops the command from closing the code block.
    command = request.command.replace("`", "`\u200b")
    if len(command) > _MAX_ANNOUNCED_COMMAND:
        command = command[:_MAX_ANNOUNCED_COMMAND] + "... (cut short)"
    ping_ids = sorted({discord_ids[user] for user in pinged if user in discord_ids})
    # Only these people are pinged, whatever the reason and the command contain.
    return {"content": f"{text}\n```\n{command}\n```", "allowed_mentions": {"parse": [], "users": ping_ids}}


def _secret_parameter(name: str) -> str:
    return ssm_client.get_parameter(Name=name, WithDecryption=True)["Parameter"]["Value"]


def parse_discord_ids(text: str) -> dict[str, str]:
    """Check the stored Discord user ids. The errors never include the ids, as they reach a log."""
    try:
        ids = json.loads(text)
    except json.JSONDecodeError:
        ids = None
    if not isinstance(ids, dict):
        raise ValueError(f"{_DISCORD_IDS_PARAM} isn't a JSON object")
    if not all(isinstance(value, str) and value.isascii() and value.isdecimal() for value in ids.values()):
        raise ValueError(f"{_DISCORD_IDS_PARAM} needs a string of digits for every name")
    if _ALWAYS_PINGED not in ids:
        raise ValueError(f"{_DISCORD_IDS_PARAM} has no entry for {_ALWAYS_PINGED}")
    return ids


def announce(request: AdminRequest, exit_code: int | None, post: str | None) -> str:
    """Post to Discord, or edit an earlier post, given its id. Returns the post's id."""
    try:
        message = announcement(request, exit_code, parse_discord_ids(_secret_parameter(_DISCORD_IDS_PARAM)))
        webhook = _secret_parameter(_DISCORD_WEBHOOK_PARAM)
        if post:
            response = requests.patch(f"{webhook}/messages/{post}", json=message, timeout=10)
        else:
            # Without "wait", Discord doesn't return the post.
            response = requests.post(
                webhook, params={"wait": "true"}, json={"username": "ce admin run", **message}, timeout=10
            )
        if response.ok:
            return response.json()["id"]
        problem = f"HTTP {response.status_code}"
    except (requests.RequestException, BotoCoreError, ClientError) as e:
        # Only the type: the text of a requests error includes the webhook's secret address.
        problem = type(e).__name__
    except ValueError as e:
        problem = str(e)
    raise RuntimeError(f"Couldn't announce this on Discord: {problem}")


def start_command(instance_id: str, request: AdminRequest) -> str:
    """Start a command on the admin node, and return its Systems Manager id."""
    if not request.command.strip():
        raise ValueError("There is no command to run")
    script = build_script(request)
    if "{{" in script:
        raise ValueError("Systems Manager would try to expand '{{', so the command and options can't contain it")
    try:
        response = _send_client.send_command(
            InstanceIds=[instance_id],
            DocumentName="AWS-RunShellScript",
            Parameters={"commands": [script], "executionTimeout": [str(TIMEOUT_SECONDS)]},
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
