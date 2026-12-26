"""Tests for the blue-green deployment sequence."""

from __future__ import annotations

import unittest
from unittest.mock import MagicMock, call, patch

import lib.cli  # noqa: F401 (must import before blue_green_deploy to avoid circular import)
import requests
from botocore.exceptions import ClientError
from lib.blue_green_deploy import BlueGreenDeployment
from lib.compiler_routing import CompilerRoutingError
from lib.deployment_utils import RouterCacheClearResult
from lib.env import Config, Environment


class TestRouterCacheOrdering(unittest.TestCase):
    """The router cache clear has to come after everything it invalidates.

    A router caches the resolved queue URL (active colour substituted) and the routing row
    with no TTL, so clearing before the active colour is written to SSM, or before the
    routing table is updated, refills the cache with the values the clear was meant to drop.
    """

    def setUp(self):
        with patch("lib.blue_green_deploy.is_running_on_admin_node", return_value=False):
            self.deployment = BlueGreenDeployment(Config(env=Environment.STAGING))
        self.manager = MagicMock()

    def _patch(self, name: str, **kwargs) -> MagicMock:
        patcher = patch(f"lib.blue_green_deploy.{name}", **kwargs)
        mock = patcher.start()
        self.addCleanup(patcher.stop)
        self.manager.attach_mock(mock, name)
        return mock

    def _patch_method(self, name: str, **kwargs) -> MagicMock:
        patcher = patch.object(BlueGreenDeployment, name, **kwargs)
        mock = patcher.start()
        self.addCleanup(patcher.stop)
        self.manager.attach_mock(mock, name)
        return mock

    def _called_names(self) -> list[str]:
        return [call[0] for call in self.manager.mock_calls]

    def test_deploy_clears_router_cache_after_switch_and_routing_update(self):
        self._patch_method("get_active_color", return_value="blue")
        self._patch_method("get_inactive_color", return_value="green")
        self._patch_method("get_asg_name", side_effect=lambda color: f"staging-{color}")
        self._patch_method("switch_target_group")
        self._patch("get_asg_info", return_value={"DesiredCapacity": 0, "Instances": []})
        self._patch("protect_asg_capacity", return_value=(0, 4))
        self._patch("scale_asg")
        self._patch("wait_for_instances_healthy", return_value=["i-new1"])
        self._patch("reset_asg_min_size")
        self._patch("restore_asg_capacity_protection")
        self._patch("get_instance_private_ip", return_value="10.0.0.1")
        self._patch("update_compiler_routing_table", return_value={"added": 1, "updated": 0, "deleted": 0})
        self._patch("clear_router_cache", return_value=RouterCacheClearResult(required=1, cleared=1))

        self.deployment.deploy(target_capacity=1, skip_confirmation=True, skip_compiler_check=True)

        called = self._called_names()
        self.assertIn("clear_router_cache", called)
        self.assertLess(called.index("switch_target_group"), called.index("clear_router_cache"))
        self.assertLess(called.index("update_compiler_routing_table"), called.index("clear_router_cache"))

    def test_deploy_clears_router_cache_even_if_routing_update_fails(self):
        """Step 6 swallows its own errors, so the clear must not be nested inside it."""
        self._patch_method("get_active_color", return_value="blue")
        self._patch_method("get_inactive_color", return_value="green")
        self._patch_method("get_asg_name", side_effect=lambda color: f"staging-{color}")
        self._patch_method("switch_target_group")
        self._patch("get_asg_info", return_value={"DesiredCapacity": 0, "Instances": []})
        self._patch("protect_asg_capacity", return_value=(0, 4))
        self._patch("scale_asg")
        self._patch("wait_for_instances_healthy", return_value=["i-new1"])
        self._patch("reset_asg_min_size")
        self._patch("restore_asg_capacity_protection")
        self._patch("get_instance_private_ip", return_value="10.0.0.1")
        routing = self._patch("update_compiler_routing_table")
        routing.side_effect = CompilerRoutingError("Compiler list is not a list of objects")
        clear = self._patch("clear_router_cache", return_value=RouterCacheClearResult(required=1, cleared=1))

        self.deployment.deploy(target_capacity=1, skip_confirmation=True, skip_compiler_check=True)

        clear.assert_called_once_with("staging")

    def test_rollback_clears_router_cache(self):
        """Rollback is the worst case: the routers still point at the bad colour."""
        self._patch_method("get_active_color", return_value="green")
        self._patch_method("get_inactive_color", return_value="blue")
        self._patch_method("get_asg_name", side_effect=lambda color: f"staging-{color}")
        self._patch_method("switch_target_group")
        self._patch("get_asg_info", return_value={"DesiredCapacity": 2, "Instances": []})
        clear = self._patch("clear_router_cache", return_value=RouterCacheClearResult(required=1, cleared=1))

        self.deployment.rollback()

        clear.assert_called_once_with("staging")
        called = self._called_names()
        self.assertLess(called.index("switch_target_group"), called.index("clear_router_cache"))


class TestClangdCatalogue(unittest.TestCase):
    """The clangd hosts get their compiler list from whatever now serves prod."""

    def _publish(self, env: Environment, instance_ids: list[str], **kwargs):
        with patch("lib.blue_green_deploy.is_running_on_admin_node", return_value=False):
            deployment = BlueGreenDeployment(Config(env=env))
        with (
            patch("lib.blue_green_deploy.get_instance_private_ip", side_effect=[None, "172.30.0.9"]),
            patch("lib.blue_green_deploy.publish_catalogue", **kwargs) as publish,
        ):
            deployment.publish_clangd_catalogue(instance_ids)
        return publish

    def test_prod_asks_the_first_reachable_instance(self):
        self._publish(Environment.PROD, ["i-1", "i-2"]).assert_called_once_with("http://172.30.0.9")

    def test_other_environments_publish_nothing(self):
        self._publish(Environment.STAGING, ["i-1", "i-2"]).assert_not_called()

    def test_failures_do_not_fail_the_deploy(self):
        for error in (ValueError("empty"), requests.ConnectionError("down")):
            self._publish(Environment.PROD, ["i-1", "i-2"], side_effect=error).assert_called_once()

    def test_without_instances_nothing_is_published(self):
        self._publish(Environment.PROD, []).assert_not_called()

    def test_deploy_and_rollback_publish_after_the_switch(self):
        for action in ("deploy", "rollback"):
            with self.subTest(action), patch("lib.blue_green_deploy.is_running_on_admin_node", return_value=False):
                deployment = BlueGreenDeployment(Config(env=Environment.STAGING))
                calls = MagicMock()
                info = {"DesiredCapacity": 1 if action == "rollback" else 0, "Instances": [{"InstanceId": "i-1"}]}
                with (
                    patch.multiple(
                        deployment,
                        get_active_color=MagicMock(return_value="blue"),
                        get_inactive_color=MagicMock(return_value="green"),
                        get_asg_name=MagicMock(return_value="asg"),
                        switch_target_group=calls.switch,
                        publish_clangd_catalogue=calls.publish,
                        clear_router_caches=MagicMock(),
                        _display_discovery_status=MagicMock(),
                    ),
                    patch.multiple(
                        "lib.blue_green_deploy",
                        get_asg_info=MagicMock(return_value=info),
                        get_current_key=MagicMock(return_value="gh-100"),
                        protect_asg_capacity=MagicMock(return_value=(0, 4)),
                        restore_asg_capacity_protection=MagicMock(),
                        reset_asg_min_size=MagicMock(),
                        scale_asg=MagicMock(),
                        wait_for_instances_healthy=MagicMock(return_value=["i-1"]),
                        wait_for_http_health=MagicMock(return_value=["i-1"]),
                        get_instance_private_ip=MagicMock(return_value=None),
                        update_compiler_routing_table=MagicMock(return_value={"added": 0, "updated": 0, "deleted": 0}),
                    ),
                ):
                    if action == "deploy":
                        deployment.deploy(target_capacity=1, skip_confirmation=True, skip_compiler_check=True)
                    else:
                        deployment.rollback()
                self.assertEqual([c[0] for c in calls.mock_calls], ["switch", "publish"])
                calls.publish.assert_called_once_with(["i-1"])


class TestDeploymentFailureCleanup(unittest.TestCase):
    """What a failed deploy undoes depends on whether traffic had started to move."""

    def setUp(self):
        with patch("lib.blue_green_deploy.is_running_on_admin_node", return_value=False):
            self.deployment = BlueGreenDeployment(Config(env=Environment.STAGING))
        self.switch = self._patch_method("switch_target_group")
        self._patch_method("get_active_color", return_value="blue")
        self._patch_method("get_inactive_color", return_value="green")
        self._patch_method("get_asg_name", side_effect=lambda color: f"staging-{color}")
        self._patch("get_asg_info", return_value={"DesiredCapacity": 0, "Instances": []})
        self._patch("protect_asg_capacity", return_value=(0, 4))
        self.restore = self._patch("restore_asg_capacity_protection")
        self._patch_method("_display_discovery_status")
        self._patch("get_current_key", return_value="gh-100")
        self._patch("check_compiler_discovery", return_value=MagicMock())
        self._patch("set_version_for_deployment", return_value=True)
        self.wait = self._patch("wait_for_instances_healthy", return_value=["i-new1"])
        self._patch("get_instance_private_ip", return_value="10.0.0.1")
        self.routing = self._patch(
            "update_compiler_routing_table", return_value={"added": 0, "updated": 0, "deleted": 0}
        )
        self.clear = self._patch("clear_router_cache", return_value=RouterCacheClearResult(required=1, cleared=1))
        self.scale = self._patch("scale_asg")
        self.reset_min = self._patch("reset_asg_min_size")
        self.set_key = self._patch("set_current_key")

    def _patch(self, name: str, **kwargs) -> MagicMock:
        patcher = patch(f"lib.blue_green_deploy.{name}", **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def _patch_method(self, name: str, **kwargs) -> MagicMock:
        patcher = patch.object(BlueGreenDeployment, name, **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def _deploy(self) -> None:
        self.deployment.deploy(target_capacity=2, skip_confirmation=True, version="gh-101", skip_compiler_check=True)

    def test_failure_before_the_switch_scales_the_new_colour_to_zero_and_restores_the_version(self):
        self.wait.return_value = ["i-new1"]

        with self.assertRaisesRegex(RuntimeError, "only 1 are healthy"):
            self._deploy()

        self.scale.assert_called_with("staging-green", 0, set_min_size=True)
        self.set_key.assert_called_once_with(self.deployment.cfg, "gh-100")
        self.switch.assert_not_called()

    def test_failure_before_scaling_up_leaves_the_inactive_capacity_alone(self):
        self._patch("set_version_for_deployment", return_value=False)

        with self.assertRaisesRegex(RuntimeError, "Failed to set version"):
            self._deploy()

        self.scale.assert_not_called()
        self.reset_min.assert_called_once_with("staging-green", min_size=0)

    def test_interrupt_before_the_switch_cleans_up(self):
        self.wait.side_effect = SystemExit(1)

        with self.assertRaises(SystemExit):
            self._deploy()

        self.scale.assert_called_with("staging-green", 0, set_min_size=True)
        self.set_key.assert_called_once_with(self.deployment.cfg, "gh-100")

    def test_routing_update_failure_does_not_fail_the_deploy(self):
        self.wait.return_value = ["i-new1", "i-new2"]
        self.routing.side_effect = CompilerRoutingError("Failed to scan routing table")

        self._deploy()

        self.clear.assert_called_once_with("staging")
        self.set_key.assert_not_called()
        self.assertNotIn(call("staging-green", min_size=0), self.reset_min.mock_calls)

    def test_failure_after_the_switch_rolls_nothing_back(self):
        self.wait.return_value = ["i-new1", "i-new2"]
        self.routing.side_effect = KeyboardInterrupt

        with self.assertRaises(KeyboardInterrupt):
            self._deploy()

        self.set_key.assert_not_called()
        self.assertNotIn(call("staging-green", min_size=0), self.reset_min.mock_calls)
        self.assertNotIn(call("staging-green", 0, set_min_size=True), self.scale.mock_calls)

    def test_a_switch_that_fails_partway_rolls_nothing_back(self):
        """The ALB may already point at the new colour when the SSM write fails."""
        self.wait.return_value = ["i-new1", "i-new2"]
        self.switch.side_effect = ClientError({"Error": {"Code": "Throttling", "Message": "slow"}}, "PutParameter")

        with self.assertRaises(ClientError):
            self._deploy()

        self.set_key.assert_not_called()
        self.assertNotIn(call("staging-green", 0, set_min_size=True), self.scale.mock_calls)

    def test_success_keeps_the_old_colour_minimum_for_rollback(self):
        """The old colour must stay up until `cleanup`, so that `rollback` has instances to switch to."""
        self._patch("protect_asg_capacity", return_value=(2, 4))
        self.wait.return_value = ["i-new1", "i-new2"]

        self._deploy()

        self.restore.assert_called_once_with("staging-blue", 2, 4)
        self.assertNotIn(call("staging-blue", min_size=0), self.reset_min.mock_calls)

    def test_failure_before_the_switch_restores_the_old_colour_minimum(self):
        self._patch("protect_asg_capacity", return_value=(2, 4))
        self.wait.return_value = ["i-new1"]

        with self.assertRaises(RuntimeError):
            self._deploy()

        self.restore.assert_called_once_with("staging-blue", 2, 4)

    def test_a_failed_restore_still_cleans_up_and_is_raised(self):
        self.wait.return_value = ["i-new1"]
        self.restore.side_effect = ClientError({"Error": {"Code": "Throttling", "Message": "slow"}}, "UpdateASG")

        with self.assertRaises(ClientError):
            self._deploy()

        self.scale.assert_called_with("staging-green", 0, set_min_size=True)
        self.set_key.assert_called_once_with(self.deployment.cfg, "gh-100")
        self.assertFalse(self.deployment._in_deployment)

    def test_a_failed_scale_down_still_rolls_back_the_version_and_is_raised(self):
        self.wait.return_value = ["i-new1"]
        error = ClientError({"Error": {"Code": "Throttling", "Message": "slow"}}, "UpdateASG")
        self.scale.side_effect = [None, error]

        with self.assertRaises(ClientError):
            self._deploy()

        self.set_key.assert_called_once_with(self.deployment.cfg, "gh-100")
        self.assertFalse(self.deployment._in_deployment)


class TestRouterCacheReporting(unittest.TestCase):
    """A partial clear has to be loud: nothing else will ever fix those routers."""

    def setUp(self):
        with patch("lib.blue_green_deploy.is_running_on_admin_node", return_value=False):
            self.deployment = BlueGreenDeployment(Config(env=Environment.PROD))

    def _clear_with(self, result: RouterCacheClearResult) -> list[str]:
        with (
            patch("lib.blue_green_deploy.clear_router_cache", return_value=result),
            patch("builtins.print") as mock_print,
        ):
            self.deployment.clear_router_caches()
        return [str(call[0][0]) for call in mock_print.call_args_list if call[0]]

    def test_complete_clear_is_quiet(self):
        output = self._clear_with(RouterCacheClearResult(required=2, cleared=2))

        self.assertTrue(any("✓" in line for line in output))
        self.assertFalse(any("❌" in line for line in output))

    def test_partial_clear_reports_remediation(self):
        result = RouterCacheClearResult(required=2, cleared=1, failures=["i-router2 (10.0.0.2): HTTP 500"])

        output = self._clear_with(result)

        self.assertTrue(any("❌" in line for line in output))
        self.assertTrue(any("/admin/clear-cache" in line for line in output))

    def test_unreachable_routers_are_as_loud_as_a_partial_clear(self):
        """Deploying from the wrong host must not quietly leave every cache stale."""
        result = RouterCacheClearResult(failures=["not running on the admin node (this host is laptop)"])

        output = self._clear_with(result)

        self.assertTrue(any("❌" in line for line in output))
        self.assertTrue(any("/admin/clear-cache" in line for line in output))

    def test_partial_clear_does_not_raise(self):
        """Traffic is already switched by this point; failing here would strip the live ASG."""
        result = RouterCacheClearResult(required=2, cleared=0, failures=["i-router1: no private IP"])

        self._clear_with(result)

    def test_environment_without_routers_is_not_a_failure(self):
        output = self._clear_with(RouterCacheClearResult(not_applicable="No router ASG ce-router-gpu"))

        self.assertFalse(any("❌" in line for line in output))


if __name__ == "__main__":
    unittest.main()
