from __future__ import annotations

import json
import sys
import time
from collections.abc import Sequence
from tempfile import NamedTemporaryFile

import boto3
import click

from lib.discovery import copy_discovery, s3_key_for_discovery
from lib.env import Environment
from lib.instance import WinRunnerInstance
from lib.ssh import exec_remote, exec_remote_to_stdout, get_remote_file, run_remote_shell

from .cli import cli

_S3_CONFIG = dict(ACL="public-read")

# Absolute paths through Win32-OpenSSH's sftp server are rooted at a leading slash.
DISCOVERY_REMOTE_PATH = "/C:/tmp/discovered-compilers.json"
INFRA_DIR = "C:/tmp/infra"

# Remote commands reach a PowerShell, because the image sets OpenSSH's DefaultShell to pwsh
# with -Command. exec_remote joins them with POSIX quoting, though, so an argument containing
# spaces or quotes arrives mangled: keep every argument a bare word.
STARTUP_COMPLETE_FILE = "C:/tmp/ce-startup-complete"
STARTUP_LOG = "C:/tmp/log/cestartup-svc.log"
STARTUP_SERVICE = "cestartup"

# Per call while waiting for the runner to boot, so a session that stalls is retried rather
# than hanging the loop: an ssh accepted early in boot can be cut off by Startup.ps1's
# firewall reset without the client noticing.
BOOT_SSH_TIMEOUT = 30

STARTUP_READY = "ready"
STARTUP_FAILED = "failed"
STARTUP_WAITING = "waiting"

# Windows discovers ~240 compilers across c, c++ and hlsl. Well under that means something
# failed to enumerate rather than a compiler or two having been retired.
MIN_EXPECTED_COMPILERS = 100


@cli.group(name="win-runner")
def win_runner():
    """Windows runner machine manipulation commands."""


@win_runner.command(name="login")
def win_runner_login():
    """Log in to the Windows runner machine."""
    run_remote_shell(WinRunnerInstance.instance())


@win_runner.command(name="exec")
@click.argument("remote_cmd", required=True, nargs=-1)
def win_runner_exec(remote_cmd: Sequence[str]):
    """Execute REMOTE_CMD on the Windows runner instance."""
    exec_remote_to_stdout(WinRunnerInstance.instance(), remote_cmd)


# No pull command, unlike the other runners: init/start.ps1 closes the firewall and removes DNS,
# so github is unreachable from then on. Restarting is what refreshes infra, via the clone in
# packer/Startup.ps1 -- which only works because that script resets the firewall first.


@win_runner.command(name="discovery")
def win_runner_discovery():
    """Execute compiler discovery on the Windows runner instance."""
    exec_remote_to_stdout(WinRunnerInstance.instance(), ["pwsh", "-File", f"{INFRA_DIR}/init/do-discovery.ps1"])


def startup_log_tail(instance, lines: int = 40) -> str:
    tail = exec_remote(
        instance, ["Get-Content", "-Tail", str(lines), STARTUP_LOG], ignore_errors=True, timeout=BOOT_SSH_TIMEOUT
    )
    return f" Last of {STARTUP_LOG}:\n{tail}"


def startup_state(ready_output: str, service_output: str) -> str:
    """Classify a runner's startup from a Test-Path and a Get-Service result."""
    if ready_output.strip() == "True":
        return STARTUP_READY
    # start.ps1 is what configures sshd, so being able to run this at all means the startup
    # service was running. Once it stops the script has finished, and with no file to show for
    # it, it finished badly -- no point waiting out the timeout.
    if "Stopped" in service_output:
        return STARTUP_FAILED
    return STARTUP_WAITING


def check_discovery_json_contents(contents: str) -> None:
    """Sanity check a Windows discovery json before it goes anywhere near an environment."""
    try:
        compilers = json.loads(contents)
    except json.JSONDecodeError as e:
        raise RuntimeError(f"Discovery json is not valid json: {e}") from e

    # Builds made before Compiler Explorer wrote repeated values once have a bare list of compilers.
    if isinstance(compilers, dict):
        compilers = compilers.get("compilers")

    if not isinstance(compilers, list):
        raise RuntimeError("Discovery json does not have a list of compilers")

    num_compilers = len(compilers)
    if num_compilers < MIN_EXPECTED_COMPILERS:
        raise RuntimeError(
            f"Discovery json has only {num_compilers} compilers, expected at least {MIN_EXPECTED_COMPILERS}"
        )

    missing_exe = [c.get("id", "(no id)") for c in compilers if not c.get("exe")]
    if missing_exe:
        raise RuntimeError(f"Discovery json has compilers with no exe: {missing_exe[:5]}")

    print(f"Discovery json looks fine ({num_compilers} compilers)")


@win_runner.command(name="uploaddiscovery")
@click.argument("environment", required=True, type=click.Choice(["winprod", "winstaging"]))
@click.argument("version", required=True)
def win_runner_uploaddiscovery(environment: str, version: str):
    """Download discovery json from the Windows runner and upload it to S3."""
    with NamedTemporaryFile(suffix=".json") as temp_json_file:
        get_remote_file(WinRunnerInstance.instance(), DISCOVERY_REMOTE_PATH, temp_json_file.name)
        temp_json_file.seek(0)

        check_discovery_json_contents(temp_json_file.read().decode("utf-8"))
        temp_json_file.seek(0)

        boto3.client("s3").put_object(
            Bucket="compiler-explorer",
            Key=s3_key_for_discovery(environment, version),
            Body=temp_json_file,
            **_S3_CONFIG,
        )
    print(f"Uploaded discovery for {environment}/{version}")


@win_runner.command(name="promote")
@click.argument("version", required=True)
def win_runner_promote(version: str):
    """Copy a winstaging discovery to winprod, marking it safe for production."""
    if not copy_discovery(Environment.WINSTAGING.value, Environment.WINPROD.value, version):
        print(f"❌ Discovery file not found for winstaging/{version}")
        sys.exit(1)


@win_runner.command(name="start")
def win_runner_start():
    """Start the Windows runner instance."""
    instance = WinRunnerInstance.instance()
    if instance.status() == "stopped":
        print("Starting Windows runner instance...")
        instance.start()
        for _ in range(60):
            if instance.status() == "running":
                break
            time.sleep(5)
        else:
            raise RuntimeError(f"Unable to start instance, still in state: {instance.status()}")

    for _ in range(60):
        try:
            r = exec_remote(instance, ["echo", "hello"], timeout=BOOT_SSH_TIMEOUT)
            if r.strip() == "hello":
                break
        except RuntimeError as e:
            print(f"Still waiting for SSH: got: {e}")
        time.sleep(5)
    else:
        raise RuntimeError("Unable to get SSH access")

    # There is no journalctl here, so wait on the file init/start.ps1 writes when it finishes.
    for _ in range(60):
        state = startup_state(
            exec_remote(instance, ["Test-Path", STARTUP_COMPLETE_FILE], ignore_errors=True, timeout=BOOT_SSH_TIMEOUT),
            exec_remote(
                instance, ["Get-Service", "-Name", STARTUP_SERVICE], ignore_errors=True, timeout=BOOT_SSH_TIMEOUT
            ),
        )
        if state == STARTUP_READY:
            break
        if state == STARTUP_FAILED:
            raise RuntimeError(f"Startup failed on the Windows runner.{startup_log_tail(instance)}")
        print("Waiting for startup to complete")
        time.sleep(5)
    else:
        raise RuntimeError(f"Windows runner did not finish starting up.{startup_log_tail(instance)}")

    print("Windows runner started OK")


@win_runner.command(name="stop")
def win_runner_stop():
    """Stop the Windows runner instance."""
    WinRunnerInstance.instance().stop()


@win_runner.command(name="status")
def win_runner_status():
    """Get the Windows runner status (running or otherwise)."""
    print(f"Windows runner status: {WinRunnerInstance.instance().status()}")
