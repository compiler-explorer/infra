from __future__ import annotations

import sys
from collections.abc import Sequence
from typing import TextIO

import click

from lib.discovery import LINUX_DISCOVERY_PATH, copy_discovery_to_prod, upload_discovery
from lib.env import Environment
from lib.instance import RunnerInstance
from lib.runner_startup import start_and_wait_for_ssh, wait_for_startup_service
from lib.ssh import exec_remote_to_stdout, run_remote_shell

from .cli import cli

EXPECTED_REMOTE_COMPILERS = {"gpu", "winprod"}


@cli.group()
def runner():
    """Runner machine manipulation commands."""


@runner.command(name="login")
def runner_login():
    """Log in to the runner machine."""
    instance = RunnerInstance.instance()
    run_remote_shell(instance)


@runner.command(name="exec")
@click.argument("remote_cmd", required=True, nargs=-1)
def runner_exec(remote_cmd: Sequence[str]):
    """Execute REMOTE_CMD on the builder instance."""
    instance = RunnerInstance.instance()
    exec_remote_to_stdout(instance, remote_cmd)


@runner.command(name="pull")
def runner_pull():
    """Execute git pull on the builder instance."""
    instance = RunnerInstance.instance()
    exec_remote_to_stdout(instance, ["bash", "-c", "cd /infra && sudo git pull"])


@runner.command(name="discovery")
def runner_discovery():
    """Execute compiler discovery on the builder instance."""
    instance = RunnerInstance.instance()
    exec_remote_to_stdout(instance, ["bash", "-c", "cd /infra && sudo /infra/init/do-discovery.sh"])


@runner.command(name="uploaddiscovery")
@click.argument(
    "environment", required=True, type=click.Choice([env.value for env in Environment if env != Environment.RUNNER])
)
@click.argument("version", required=True)
@click.option(
    "--skip-remote-checks",
    default="",
    help="Skip checks for remote compilers type REMOTE (comma separated)",
    metavar="REMOTE",
)
def runner_uploaddiscovery(environment: str, version: str, skip_remote_checks: str):
    """Execute compiler discovery on the builder instance."""
    upload_discovery(
        RunnerInstance.instance(),
        LINUX_DISCOVERY_PATH,
        environment,
        version,
        lambda contents: runner_check_discovery_json_contents(contents, skip_remote_checks),
    )


def runner_check_discovery_json_contents(contents: str, skip_remote_checks: str):
    # The idiomatic thing to do here is to pass a list[str]; but the GH action that runs this makes that tricky.
    # So rather than a bunch of complex bash gymnastics in `compiler-discovery.yml`, we split here
    skipped = {x.strip() for x in skip_remote_checks.split(",") if x.strip()}
    for required_endpoint in EXPECTED_REMOTE_COMPILERS:
        if f"/{required_endpoint}/api" not in contents:
            if required_endpoint in skipped:
                print(f"Discovery check for {required_endpoint} instance compilers would have failed")
                continue
            raise RuntimeError(f"Discovery does not contain {required_endpoint} instance compilers")
    print("Discovery json looks fine")


@runner.command(name="check_discovery_json")
@click.option(
    "--skip-remote-checks",
    default="",
    help="Skip checks for remote compilers type REMOTE (comma separated)",
    metavar="REMOTE",
)
@click.argument("file", required=True, type=click.File(encoding="utf-8"))
def runner_check_discovery_json(file: TextIO, skip_remote_checks: str):
    """Check if a discovery json file contains all the right ingredients."""
    runner_check_discovery_json_contents(file.read(), skip_remote_checks)


@runner.command(name="safeforprod")
@click.argument("environment", required=True, type=click.Choice([env.value for env in Environment if not env.is_prod]))
@click.argument("version", required=True)
def runner_safeforprod(environment: str, version: str):
    """Mark discovery file as safe to use on production."""
    if not copy_discovery_to_prod(environment, version):
        print(f"❌ Discovery file not found for {environment}/{version}")
        sys.exit(1)


@runner.command(name="start")
def runner_start():
    """Start the runner instance."""
    instance = RunnerInstance.instance()
    start_and_wait_for_ssh(instance, "runner")
    wait_for_startup_service(instance)
    print("Runner started OK")


@runner.command(name="stop")
def runner_stop():
    """Stop the runner instance."""
    RunnerInstance.instance().stop()


@runner.command(name="status")
def runner_status():
    """Get the runner status (running or otherwise)."""
    print(f"Runner status: {RunnerInstance.instance().status()}")
