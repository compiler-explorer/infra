"""Finds the GitHub Actions runs that our bots started and that failed, and posts them to Discord."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import requests

from lib.amazon import ssm_client
from lib.github_app import GITHUB_API_URL, USER_AGENT

_WEBHOOK_PARAM = "/admin/discord_webhook_url"
# A run can wait a day for a runner, then take a while.
_LONGEST_RUN = timedelta(days=3)
# Discord refuses messages over 2,000 characters.
_MAX_LISTED = 10
_MAX_TITLE = 80


def failed_bot_runs(token: str, repo: str, since: datetime, until: datetime) -> list[dict[str, Any]]:
    """The runs in a compiler-explorer repository that a bot started, and that ended badly in [since, until)."""
    created = (since - _LONGEST_RUN).strftime("%Y-%m-%dT%H:%M:%SZ")
    url: str | None = f"{GITHUB_API_URL}/repos/compiler-explorer/{repo}/actions/runs"
    params: dict[str, Any] | None = {
        "event": "workflow_dispatch",
        "status": "completed",
        "created": f">={created}",
        "per_page": 100,
    }
    headers = {"Authorization": f"Bearer {token}", "User-Agent": USER_AGENT}
    failed = []
    while url:
        response = requests.get(url, params=params, headers=headers, timeout=30)
        response.raise_for_status()
        for run in response.json()["workflow_runs"]:
            if (
                run["actor"]["type"] == "Bot"
                and run["conclusion"] not in ("success", "skipped", "neutral")
                and since <= datetime.fromisoformat(run["updated_at"]) < until
            ):
                failed.append(run)
        # The next page's address already has the parameters in it
        url, params = response.links.get("next", {}).get("url"), None
    return failed


def failure_message(runs: list[dict[str, Any]]) -> str:
    count = "1 scheduled workflow run" if len(runs) == 1 else f"{len(runs)} scheduled workflow runs"
    lines = [f"{count} failed in the last day:"]
    # The angle brackets stop Discord from adding a preview of each link
    lines += [
        f"- [{run['display_title'][:_MAX_TITLE]}](<{run['html_url']}>): {run['conclusion']}"
        for run in runs[:_MAX_LISTED]
    ]
    if len(runs) > _MAX_LISTED:
        lines.append(f"and {len(runs) - _MAX_LISTED} more")
    return "\n".join(lines)


def post_alert(message: str) -> None:
    """Post to the Discord channel that gets our AWS alerts."""
    webhook = ssm_client.get_parameter(Name=_WEBHOOK_PARAM, WithDecryption=True)["Parameter"]["Value"]
    try:
        response = requests.post(
            webhook,
            json={"username": "CE scheduled jobs", "content": message, "allowed_mentions": {"parse": []}},
            timeout=30,
        )
    except requests.RequestException as e:
        # Only the type: the text of a requests error includes the webhook's secret address
        raise RuntimeError(f"Couldn't post to Discord: {type(e).__name__}") from None
    if not response.ok:
        raise RuntimeError(f"Couldn't post to Discord: HTTP {response.status_code}")
