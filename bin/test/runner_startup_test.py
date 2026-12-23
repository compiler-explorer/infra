from __future__ import annotations

from unittest.mock import Mock, patch

import pytest
from lib.runner_startup import start_and_wait_for_ssh, wait_for_startup_service


@pytest.fixture(autouse=True)
def no_sleep():
    with patch("lib.runner_startup.time.sleep"):
        yield


@pytest.fixture(name="exec_remote")
def fixture_exec_remote():
    with patch("lib.runner_startup.exec_remote") as mock:
        yield mock


def test_start_waits_for_running_then_ssh(exec_remote):
    instance = Mock()
    instance.status.side_effect = ["stopped", "pending", "running"]
    exec_remote.side_effect = [RuntimeError("refused"), "hello\n"]
    start_and_wait_for_ssh(instance, "runner", ssh_timeout=30)
    instance.start.assert_called_once_with()
    assert exec_remote.call_count == 2
    exec_remote.assert_called_with(instance, ["echo", "hello"], timeout=30)


def test_start_leaves_a_running_instance_alone(exec_remote):
    instance = Mock()
    instance.status.return_value = "running"
    exec_remote.return_value = "hello\n"
    start_and_wait_for_ssh(instance, "runner")
    instance.start.assert_not_called()


def test_start_gives_up_without_ssh(exec_remote):
    exec_remote.side_effect = RuntimeError("refused")
    with pytest.raises(RuntimeError, match="Unable to get SSH access"):
        start_and_wait_for_ssh(Mock(), "runner")


def test_wait_for_startup_service_retries_until_it_has_exited(exec_remote):
    exec_remote.side_effect = [
        RuntimeError("refused"),
        "Started",
        "compiler-explorer.service: Deactivated successfully.",
    ]
    wait_for_startup_service(Mock())
    assert exec_remote.call_count == 3


def test_wait_for_startup_service_gives_up(exec_remote):
    exec_remote.return_value = "compiler-explorer.service: Failed with result"
    with pytest.raises(RuntimeError, match="did not exit cleanly"):
        wait_for_startup_service(Mock())
