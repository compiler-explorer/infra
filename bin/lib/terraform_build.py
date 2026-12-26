"""Planning and applying the main Terraform root in CodeBuild. See terraform/README.md."""

from __future__ import annotations

import time
import uuid

from lib.amazon import codebuild_client, logs_client

PLAN_PROJECT = "ce-terraform-plan"
APPLY_PROJECT = "ce-terraform"
POLL_SECONDS = 5
_LOG_SECONDS = 60
# The last line that terraform/codebuild.sh prints.
END_MARKER = "[end of ce-terraform output]"


def start_build(plan_id: str | None) -> str:
    """Start applying a saved plan, or making a new one if there is no plan id. Returns the build's id."""
    if plan_id:
        project = {
            "projectName": APPLY_PROJECT,
            "environmentVariablesOverride": [{"name": "PLAN_ID", "value": plan_id, "type": "PLAINTEXT"}],
        }
    else:
        project = {"projectName": PLAN_PROJECT}
    # The token stops a retried request from starting a second build.
    response = codebuild_client.start_build(**project, idempotencyToken=str(uuid.uuid4()))
    return response["build"]["id"]


def wait_for_build(build_id: str) -> dict:
    while True:
        build = codebuild_client.batch_get_builds(ids=[build_id])["builds"][0]
        if build["buildComplete"]:
            return build
        time.sleep(POLL_SECONDS)


def _log_lines(logs: dict) -> list[str]:
    lines: list[str] = []
    token: dict[str, str] = {}
    while True:
        page = logs_client.get_log_events(
            logGroupName=logs["groupName"], logStreamName=logs["streamName"], startFromHead=True, **token
        )
        lines.extend(event["message"] for event in page["events"])
        # The last page gives back the token that asked for it.
        if token.get("nextToken") == page["nextForwardToken"]:
            return lines
        token = {"nextToken": page["nextForwardToken"]}


def build_output(build: dict) -> str:
    """What the build printed, without CodeBuild's own progress lines."""
    lines: list[str] = []
    # The end of the log can arrive after the build has finished.
    for _ in range(_LOG_SECONDS // POLL_SECONDS):
        if build["logs"].get("streamName"):
            lines = [line for line in _log_lines(build["logs"]) if not line.startswith("[Container] ")]
        if any(line.startswith(END_MARKER) for line in lines):
            return "".join(line for line in lines if not line.startswith(END_MARKER))
        time.sleep(POLL_SECONDS)
    return "".join([*lines, "WARNING: this output is INCOMPLETE. Don't approve a plan from it.\n"])
