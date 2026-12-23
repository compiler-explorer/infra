from __future__ import annotations

from collections.abc import Sequence

import click

from lib.discovery import LINUX_DISCOVERY_PATH, upload_discovery
from lib.instance import GpuRunnerInstance
from lib.runner_startup import start_and_wait_for_ssh, wait_for_startup_service
from lib.ssh import exec_remote_to_stdout, run_remote_shell

from .cli import cli


@cli.group(name="gpu-runner")
def gpu_runner():
    """GPU runner machine manipulation commands."""


@gpu_runner.command(name="login")
def gpu_runner_login():
    """Log in to the GPU runner machine."""
    run_remote_shell(GpuRunnerInstance.instance())


@gpu_runner.command(name="exec")
@click.argument("remote_cmd", required=True, nargs=-1)
def gpu_runner_exec(remote_cmd: Sequence[str]):
    """Execute REMOTE_CMD on the GPU runner instance."""
    exec_remote_to_stdout(GpuRunnerInstance.instance(), remote_cmd)


@gpu_runner.command(name="pull")
def gpu_runner_pull():
    """Execute git pull on the GPU runner instance."""
    exec_remote_to_stdout(GpuRunnerInstance.instance(), ["bash", "-c", "cd /infra && sudo git pull"])


@gpu_runner.command(name="discovery")
def gpu_runner_discovery():
    """Execute compiler discovery on the GPU runner instance."""
    exec_remote_to_stdout(GpuRunnerInstance.instance(), ["bash", "-c", "cd /infra && sudo /infra/init/do-discovery.sh"])


@gpu_runner.command(name="uploaddiscovery")
@click.argument("environment", required=True, type=click.Choice(["gpu"]))
@click.argument("version", required=True)
def gpu_runner_uploaddiscovery(environment: str, version: str):
    """Download discovery JSON from GPU runner and upload to S3."""
    upload_discovery(GpuRunnerInstance.instance(), LINUX_DISCOVERY_PATH, environment, version)


@gpu_runner.command(name="start")
def gpu_runner_start():
    """Start the GPU runner instance."""
    instance = GpuRunnerInstance.instance()
    start_and_wait_for_ssh(instance, "GPU runner")
    wait_for_startup_service(instance)
    print("GPU runner started OK")


@gpu_runner.command(name="stop")
def gpu_runner_stop():
    """Stop the GPU runner instance."""
    GpuRunnerInstance.instance().stop()


@gpu_runner.command(name="status")
def gpu_runner_status():
    """Get the GPU runner status (running or otherwise)."""
    print(f"GPU runner status: {GpuRunnerInstance.instance().status()}")
