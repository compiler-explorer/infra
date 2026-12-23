"""Starting a runner machine and waiting for it to boot."""

from __future__ import annotations

import time

from lib.instance import SingletonInstance
from lib.ssh import exec_remote

_ATTEMPTS = 60
_SECONDS_BETWEEN_ATTEMPTS = 5


def start_and_wait_for_ssh(instance: SingletonInstance, name: str, ssh_timeout: float | None = None) -> None:
    """Start the instance if it is stopped, and wait until commands can be run on it over SSH."""
    if instance.status() == "stopped":
        print(f"Starting {name} instance...")
        instance.start()
        for _ in range(_ATTEMPTS):
            if instance.status() == "running":
                break
            time.sleep(_SECONDS_BETWEEN_ATTEMPTS)
        else:
            raise RuntimeError(f"Unable to start instance, still in state: {instance.status()}")

    for _ in range(_ATTEMPTS):
        try:
            r = exec_remote(instance, ["echo", "hello"], timeout=ssh_timeout)
            if r.strip() == "hello":
                return
        except RuntimeError as e:
            print(f"Still waiting for SSH: got: {e}")
        time.sleep(_SECONDS_BETWEEN_ATTEMPTS)
    raise RuntimeError("Unable to get SSH access")


def wait_for_startup_service(instance: SingletonInstance) -> None:
    """Wait for a Linux runner's compiler-explorer service, which sets the machine up at boot and then exits."""
    for _ in range(_ATTEMPTS):
        try:
            r = exec_remote(instance, ["journalctl", "-b", "0", "-u", "compiler-explorer", "-r", "-n", "5", "-q"])
            if (
                "compiler-explorer.service: Deactivated successfully." in r  # 22.04
                or "compiler-explorer.service: Succeeded." in r  # 20.04
            ):
                return
        except RuntimeError:
            print("Waiting for startup to complete")
        time.sleep(_SECONDS_BETWEEN_ATTEMPTS)
    raise RuntimeError("compiler-explorer service did not exit cleanly")
