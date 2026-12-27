from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

_CRON_JOB = Path(__file__).parents[1] / "cron_job"


@pytest.fixture(name="run_job")
def fixture_run_job(tmp_path):
    """Runs a job with fake aws and curl commands. The fake curl saves what it was asked to post."""
    commands = tmp_path / "commands"
    commands.mkdir()

    def write_command(name: str, script: str) -> None:
        (commands / name).write_text(f"#!/bin/bash\n{script}\n")
        (commands / name).chmod(0o755)

    write_command(
        "aws",
        f"""case "$*" in
          *get-parameter*) echo https://webhook ;;
          *create-log-stream*) exit "${{LOGS_STATUS:-0}}" ;;
          *put-log-events*) cat >{tmp_path}/events; exit "${{LOGS_STATUS:-0}}" ;;
        esac""",
    )
    write_command("curl", f'cat >{tmp_path}/posted; cat "${{@: -1}}" >{tmp_path}/config; exit "${{CURL_STATUS:-0}}"')

    def run(command: str, **env: str) -> subprocess.CompletedProcess:
        full_env = {"PATH": f"{commands}:{os.environ['PATH']}", "HOME": str(tmp_path), **env}
        return subprocess.run([_CRON_JOB, command], env=full_env, capture_output=True, text=True, check=False)

    return run


def test_a_job_that_works_is_silent(run_job, tmp_path):
    result = run_job("echo out; echo err >&2")
    assert (result.returncode, result.stdout, result.stderr) == (0, "", "")
    assert not (tmp_path / "posted").exists()
    assert not list((tmp_path / "cron-logs").iterdir())


def test_a_job_that_fails_is_posted_without_its_output(run_job, tmp_path):
    result = run_job("echo a \"secret\" >&2; echo '`quoted`'; exit 3")
    assert (result.returncode, result.stdout, result.stderr) == (3, "", "")
    [log] = (tmp_path / "cron-logs").iterdir()
    assert log.read_text() == "a secret\n`quoted`\n"
    posted = json.loads((tmp_path / "posted").read_text())
    assert "failed with exit code 3" in posted["content"]
    assert "echo a \"secret\" >&2; echo '`quoted`'; exit 3" in posted["content"]
    assert str(log) in posted["content"]
    assert "\na secret" not in posted["content"]
    assert (tmp_path / "config").read_text() == 'url = "https://webhook"\n'


def test_the_output_of_a_failure_is_copied_without_signed_links(run_job, tmp_path):
    run_job(
        """echo "+ PRESIGNED_URL='https://bucket/file.tgz?X-Amz-Signature=secret&x=1'"; echo 'url: /f.tgz?sig=a (failed)'; echo 'what? why'; exit 2"""
    )
    [event] = json.loads((tmp_path / "events").read_text())
    title, *output = event["message"].splitlines()
    assert title.startswith("Cron job failed with exit code 2: echo ")
    assert output == ["+ PRESIGNED_URL='https://bucket/file.tgz?REMOVED'", "url: /f.tgz?REMOVED (failed)", "what? why"]
    assert "ce admin log" in json.loads((tmp_path / "posted").read_text())["content"]


def test_a_failure_is_posted_even_if_its_output_cannot_be_copied(run_job, tmp_path):
    result = run_job("exit 3", LOGS_STATUS="1")
    assert (result.returncode, result.stdout, result.stderr) == (3, "", "")
    assert "couldn't be copied to CloudWatch" in json.loads((tmp_path / "posted").read_text())["content"]


def test_a_failure_that_cannot_be_posted_is_printed_for_cron_to_mail(run_job):
    result = run_job("false", CURL_STATUS="22")
    assert result.returncode == 1
    assert result.stdout.startswith("Couldn't post this to Discord:\nA cron job on ")
