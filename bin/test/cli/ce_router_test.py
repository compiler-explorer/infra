from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch

import requests
from click.testing import CliRunner
from lib.cli.ce_router import (
    ce_router_healthcheck,
    ce_router_restart,
    compilation_path_patterns,
    enable,
    exec_all,
    format_healthcheck,
    format_installed_version,
    get_rule_path_patterns,
    is_healthy,
    latest_ce_router_release,
    version,
)
from lib.env import Config, Environment


class TestCERouterExecAll(unittest.TestCase):
    def setUp(self):
        self.runner = CliRunner()
        self.cfg = Config(env=Environment.STAGING)

    @patch("lib.cli.ce_router._get_ce_router_instances")
    @patch("lib.cli.ce_router.exec_remote_all")
    @patch("lib.cli.ce_router.are_you_sure")
    def test_exec_all_success(self, mock_are_you_sure, mock_exec_remote_all, mock_get_instances):
        mock_instance = MagicMock()
        mock_instance.instance.id = "i-12345"
        mock_instance.instance.private_ip_address = "10.0.1.100"
        mock_get_instances.return_value = [mock_instance]
        mock_are_you_sure.return_value = True

        result = self.runner.invoke(
            exec_all,
            ["uptime"],
            obj=self.cfg,
        )

        self.assertEqual(result.exit_code, 0)
        self.assertIn("Running 'uptime' on 1 CE Router instances", result.output)
        mock_exec_remote_all.assert_called_once_with([mock_instance], ("uptime",))

    @patch("lib.cli.ce_router._get_ce_router_instances")
    def test_exec_all_no_instances(self, mock_get_instances):
        mock_get_instances.return_value = []

        result = self.runner.invoke(
            exec_all,
            ["uptime"],
            obj=self.cfg,
        )

        self.assertEqual(result.exit_code, 0)
        self.assertIn("No CE Router instances found", result.output)

    @patch("lib.cli.ce_router._get_ce_router_instances")
    @patch("lib.cli.ce_router.are_you_sure")
    def test_exec_all_user_cancels(self, mock_are_you_sure, mock_get_instances):
        mock_instance = MagicMock()
        mock_get_instances.return_value = [mock_instance]
        mock_are_you_sure.return_value = False

        result = self.runner.invoke(
            exec_all,
            ["uptime"],
            obj=self.cfg,
        )

        self.assertEqual(result.exit_code, 0)
        self.assertNotIn("Running", result.output)

    @patch("lib.cli.ce_router._get_ce_router_instances")
    @patch("lib.cli.ce_router.exec_remote_all")
    @patch("lib.cli.ce_router.are_you_sure")
    def test_exec_all_with_multiple_args(self, mock_are_you_sure, mock_exec_remote_all, mock_get_instances):
        mock_instance = MagicMock()
        mock_get_instances.return_value = [mock_instance]
        mock_are_you_sure.return_value = True

        result = self.runner.invoke(
            exec_all,
            ["sudo", "systemctl", "status", "ce-router"],
            obj=self.cfg,
        )

        self.assertEqual(result.exit_code, 0)
        self.assertIn("sudo systemctl status ce-router", result.output)
        mock_exec_remote_all.assert_called_once_with([mock_instance], ("sudo", "systemctl", "status", "ce-router"))

    @patch("lib.cli.ce_router._get_ce_router_instances")
    @patch("lib.cli.ce_router.exec_remote_all")
    @patch("lib.cli.ce_router.are_you_sure")
    def test_exec_all_with_multiple_instances(self, mock_are_you_sure, mock_exec_remote_all, mock_get_instances):
        mock_instance1 = MagicMock()
        mock_instance1.instance.id = "i-12345"
        mock_instance1.instance.private_ip_address = "10.0.1.100"
        mock_instance2 = MagicMock()
        mock_instance2.instance.id = "i-67890"
        mock_instance2.instance.private_ip_address = "10.0.1.101"
        mock_get_instances.return_value = [mock_instance1, mock_instance2]
        mock_are_you_sure.return_value = True

        result = self.runner.invoke(
            exec_all,
            ["uptime"],
            obj=self.cfg,
        )

        self.assertEqual(result.exit_code, 0)
        self.assertIn("Running 'uptime' on 2 CE Router instances", result.output)
        mock_exec_remote_all.assert_called_once_with([mock_instance1, mock_instance2], ("uptime",))


class TestCompilationPathPatterns(unittest.TestCase):
    def test_prod_patterns_are_unprefixed(self):
        self.assertEqual(
            compilation_path_patterns("prod"),
            ["/api/compiler/*/compile", "/api/compiler/*/cmake", "/api/compiler/*/build/*", "/api/job/*"],
        )

    def test_non_prod_patterns_are_prefixed(self):
        self.assertEqual(
            compilation_path_patterns("beta"),
            [
                "/beta/api/compiler/*/compile",
                "/beta/api/compiler/*/cmake",
                "/beta/api/compiler/*/build/*",
                "/beta/api/job/*",
            ],
        )

    def test_patterns_fit_alb_limits(self):
        for env in ("prod", "staging", "beta"):
            patterns = compilation_path_patterns(env)
            self.assertLessEqual(len(patterns), 5, f"{env} exceeds the ALB match evaluations per rule limit")
            wildcards = sum(pattern.count("*") for pattern in patterns)
            self.assertLessEqual(wildcards, 5, f"{env} exceeds the ALB wildcards per rule limit")
            for pattern in patterns:
                self.assertLessEqual(len(pattern), 128, f"{pattern} exceeds the ALB path pattern length limit")

    def test_get_rule_path_patterns(self):
        rule = {
            "Conditions": [
                {"Field": "host-header", "Values": ["godbolt.org"]},
                {"Field": "path-pattern", "Values": ["/api/compiler/*/compile", "/api/compiler/*/cmake"]},
            ]
        }
        self.assertEqual(get_rule_path_patterns(rule), ["/api/compiler/*/compile", "/api/compiler/*/cmake"])

    def test_get_rule_path_patterns_without_conditions(self):
        self.assertEqual(get_rule_path_patterns({}), [])


class TestCERouterEnable(unittest.TestCase):
    def setUp(self):
        self.runner = CliRunner()
        self.cfg = Config(env=Environment.PROD)
        self.alb_client = MagicMock()

    def _invoke(self, rule_conditions):
        rule = {"RuleArn": "rule-arn", "Priority": "70", "Conditions": rule_conditions}
        with (
            patch("lib.cli.ce_router._get_alb_client", return_value=self.alb_client),
            patch(
                "lib.cli.ce_router._find_ce_router_target_groups",
                return_value={"prod": {"arn": "tg-arn", "name": "ce-router-prod"}},
            ),
            patch("lib.cli.ce_router._find_compiler_explorer_listener", return_value="listener-arn"),
            patch("lib.cli.ce_router._find_or_create_ce_router_rules", return_value={"prod": rule}),
        ):
            return self.runner.invoke(enable, ["-e", "prod", "--skip-confirmation"], obj=self.cfg)

    def test_enable_sets_all_patterns(self):
        result = self._invoke([{"Field": "path-pattern", "Values": ["/killswitch-disabled-prod-*"]}])

        self.assertEqual(result.exit_code, 0)
        self.alb_client.modify_rule.assert_called_once_with(
            RuleArn="rule-arn",
            Conditions=[
                {
                    "Field": "path-pattern",
                    "Values": [
                        "/api/compiler/*/compile",
                        "/api/compiler/*/cmake",
                        "/api/compiler/*/build/*",
                        "/api/job/*",
                    ],
                }
            ],
        )

    def test_enable_updates_rule_missing_build_pattern(self):
        result = self._invoke([
            {"Field": "path-pattern", "Values": ["/api/compiler/*/compile", "/api/compiler/*/cmake"]}
        ])

        self.assertEqual(result.exit_code, 0)
        self.assertIn("Updating ce-router ALB path patterns", result.output)
        self.alb_client.modify_rule.assert_called_once()

    def test_enable_leaves_up_to_date_rule_alone(self):
        result = self._invoke([{"Field": "path-pattern", "Values": compilation_path_patterns("prod")}])

        self.assertEqual(result.exit_code, 0)
        self.assertIn("already enabled", result.output)
        self.alb_client.modify_rule.assert_not_called()


class TestCERouterVersion(unittest.TestCase):
    def setUp(self):
        self.runner = CliRunner()
        self.cfg = Config(env=Environment.STAGING)

    @patch("lib.cli.ce_router._get_ce_router_instances")
    @patch("lib.cli.ce_router.exec_remote")
    def test_version_success(self, mock_exec_remote, mock_get_instances):
        mock_instance = MagicMock()
        mock_instance.instance.id = "i-12345"
        mock_instance.instance.private_ip_address = "10.0.1.100"
        mock_instance.__str__ = MagicMock(return_value="i-12345@10.0.1.100")
        mock_get_instances.return_value = [mock_instance]
        mock_exec_remote.return_value = "v1.2.3\n"

        result = self.runner.invoke(
            version,
            obj=self.cfg,
        )

        self.assertEqual(result.exit_code, 0)
        self.assertIn("CE Router versions for STAGING", result.output)
        self.assertIn("i-12345@10.0.1.100: v1.2.3", result.output)
        mock_exec_remote.assert_called_once_with(
            mock_instance, ["cat", "/infra/.deploy/ce-router-version"], ignore_errors=True
        )

    @patch("lib.cli.ce_router._get_ce_router_instances")
    def test_version_no_instances(self, mock_get_instances):
        mock_get_instances.return_value = []

        result = self.runner.invoke(
            version,
            obj=self.cfg,
        )

        self.assertEqual(result.exit_code, 0)
        self.assertIn("No CE Router instances found", result.output)

    @patch("lib.cli.ce_router._get_ce_router_instances")
    @patch("lib.cli.ce_router.exec_remote")
    def test_version_multiple_instances(self, mock_exec_remote, mock_get_instances):
        mock_instance1 = MagicMock()
        mock_instance1.instance.id = "i-12345"
        mock_instance1.instance.private_ip_address = "10.0.1.100"
        mock_instance1.__str__ = MagicMock(return_value="i-12345@10.0.1.100")
        mock_instance2 = MagicMock()
        mock_instance2.instance.id = "i-67890"
        mock_instance2.instance.private_ip_address = "10.0.1.101"
        mock_instance2.__str__ = MagicMock(return_value="i-67890@10.0.1.101")
        mock_get_instances.return_value = [mock_instance1, mock_instance2]
        mock_exec_remote.side_effect = ["v1.2.3\n", "v1.2.4\n"]

        result = self.runner.invoke(
            version,
            obj=self.cfg,
        )

        self.assertEqual(result.exit_code, 0)
        self.assertIn("CE Router versions for STAGING", result.output)
        self.assertIn("i-12345@10.0.1.100: v1.2.3", result.output)
        self.assertIn("i-67890@10.0.1.101: v1.2.4", result.output)

    @patch("lib.cli.ce_router._get_ce_router_instances")
    @patch("lib.cli.ce_router.exec_remote")
    def test_version_error_reading(self, mock_exec_remote, mock_get_instances):
        mock_instance = MagicMock()
        mock_instance.instance.id = "i-12345"
        mock_instance.instance.private_ip_address = "10.0.1.100"
        mock_instance.__str__ = MagicMock(return_value="i-12345@10.0.1.100")
        mock_get_instances.return_value = [mock_instance]
        mock_exec_remote.side_effect = RuntimeError("Connection failed")

        result = self.runner.invoke(
            version,
            obj=self.cfg,
        )

        self.assertEqual(result.exit_code, 0)
        self.assertIn("CE Router versions for STAGING", result.output)
        self.assertIn("i-12345@10.0.1.100: error reading version", result.output)

    @patch("lib.cli.ce_router._get_ce_router_instances")
    @patch("lib.cli.ce_router.exec_remote")
    def test_version_empty_file(self, mock_exec_remote, mock_get_instances):
        mock_instance = MagicMock()
        mock_instance.instance.id = "i-12345"
        mock_instance.instance.private_ip_address = "10.0.1.100"
        mock_instance.__str__ = MagicMock(return_value="i-12345@10.0.1.100")
        mock_get_instances.return_value = [mock_instance]
        mock_exec_remote.return_value = ""

        result = self.runner.invoke(
            version,
            obj=self.cfg,
        )

        self.assertEqual(result.exit_code, 0)
        self.assertIn("CE Router versions for STAGING", result.output)
        self.assertIn("i-12345@10.0.1.100: unknown", result.output)


class TestFormatHealthcheck(unittest.TestCase):
    """The router answers JSON, and a 200 does not by itself mean it can route."""

    def test_healthy_with_connected_websocket(self):
        body = '{"status": "healthy", "websocket": "connected"}'

        self.assertIn("HEALTHY", format_healthcheck(body))
        self.assertNotIn("websocket", format_healthcheck(body))

    def test_healthy_with_disconnected_websocket_is_called_out(self):
        body = '{"status": "healthy", "websocket": "disconnected"}'

        result = format_healthcheck(body)

        self.assertIn("HEALTHY", result)
        self.assertIn("disconnected", result)

    def test_unhealthy_reports_the_reason(self):
        body = '{"status": "unhealthy", "reason": "WebSocket connection failed"}'

        result = format_healthcheck(body)

        self.assertIn("UNHEALTHY", result)
        self.assertIn("WebSocket connection failed", result)

    def test_non_json_response(self):
        result = format_healthcheck("<html>502 Bad Gateway</html>")

        self.assertIn("UNHEALTHY", result)
        self.assertIn("502", result)

    def test_empty_response(self):
        result = format_healthcheck("")

        self.assertIn("UNHEALTHY", result)
        self.assertIn("(empty)", result)


class TestCERouterHealthcheck(unittest.TestCase):
    def setUp(self):
        self.runner = CliRunner()
        self.cfg = Config(env=Environment.STAGING)

    def _instance(self, state="running", instance_id="i-12345", ip="10.0.1.100"):
        instance = MagicMock()
        instance.instance.id = instance_id
        instance.instance.private_ip_address = ip
        instance.instance.state = {"Name": state}
        instance.__str__ = MagicMock(return_value=f"{instance_id}@{ip}")
        return instance

    @patch("lib.cli.ce_router._get_ce_router_instances")
    @patch("lib.cli.ce_router.exec_remote")
    def test_healthcheck_queries_each_instance(self, mock_exec_remote, mock_get_instances):
        mock_get_instances.return_value = [self._instance()]
        mock_exec_remote.return_value = '{"status": "healthy", "websocket": "connected"}'

        result = self.runner.invoke(ce_router_healthcheck, obj=self.cfg)

        self.assertEqual(result.exit_code, 0)
        self.assertIn("i-12345@10.0.1.100", result.output)
        self.assertIn("HEALTHY", result.output)
        # exec_remote needs the instance wrapper, not its id: passing the id raised
        # AttributeError in ssh_address_for and the command never worked.
        called_with = mock_exec_remote.call_args[0][0]
        self.assertEqual(called_with, mock_get_instances.return_value[0])
        self.assertEqual(
            mock_exec_remote.call_args[0][1], ["curl", "-s", "--max-time", "10", "http://10.0.1.100/healthcheck"]
        )

    @patch("lib.cli.ce_router._get_ce_router_instances")
    @patch("lib.cli.ce_router.exec_remote")
    def test_healthcheck_skips_instances_that_are_not_running(self, mock_exec_remote, mock_get_instances):
        mock_get_instances.return_value = [self._instance(state="stopped")]

        result = self.runner.invoke(ce_router_healthcheck, obj=self.cfg)

        self.assertEqual(result.exit_code, 0)
        self.assertIn("SKIPPED", result.output)
        mock_exec_remote.assert_not_called()

    @patch("lib.cli.ce_router._get_ce_router_instances")
    @patch("lib.cli.ce_router.exec_remote")
    def test_healthcheck_reports_an_unreachable_instance(self, mock_exec_remote, mock_get_instances):
        mock_get_instances.return_value = [self._instance()]
        mock_exec_remote.side_effect = RuntimeError("ssh failed")

        result = self.runner.invoke(ce_router_healthcheck, obj=self.cfg)

        self.assertEqual(result.exit_code, 0)
        self.assertIn("ERROR", result.output)

    @patch("lib.cli.ce_router._get_ce_router_instances")
    def test_healthcheck_no_instances(self, mock_get_instances):
        mock_get_instances.return_value = []

        result = self.runner.invoke(ce_router_healthcheck, obj=self.cfg)

        self.assertEqual(result.exit_code, 0)
        self.assertIn("No CE Router instances found", result.output)


HEALTHY_BODY = '{"status": "healthy", "websocket": "connected"}'
RECONNECTING_BODY = '{"status": "healthy", "websocket": "disconnected"}'
BAD_GATEWAY = "<html><head><title>502 Bad Gateway</title></head></html>"


class TestFormatInstalledVersion(unittest.TestCase):
    def test_matching_latest_is_shown_plainly(self):
        self.assertEqual(format_installed_version("0.8.0", "0.8.0"), "0.8.0")

    def test_stale_version_is_flagged(self):
        result = format_installed_version("0.7.0", "0.8.0")
        self.assertIn("0.7.0", result)
        self.assertIn("latest release is 0.8.0", result)

    def test_unknown_latest_is_noted(self):
        self.assertIn("could not check", format_installed_version("0.8.0", None))

    def test_missing_version_file(self):
        self.assertEqual(format_installed_version(None, "0.8.0"), "unknown")


class TestIsHealthy(unittest.TestCase):
    def test_healthy(self):
        self.assertTrue(is_healthy(HEALTHY_BODY))

    def test_unhealthy(self):
        self.assertFalse(is_healthy('{"status": "unhealthy"}'))

    def test_bad_gateway_while_installing(self):
        self.assertFalse(is_healthy(BAD_GATEWAY))

    def test_json_that_is_not_an_object(self):
        self.assertFalse(is_healthy("null"))


class TestLatestCERouterRelease(unittest.TestCase):
    @patch("lib.cli.ce_router.requests.get")
    def test_returns_tag_name(self, mock_get):
        mock_get.return_value.json.return_value = {"tag_name": "0.8.0"}
        self.assertEqual(latest_ce_router_release(), "0.8.0")

    @patch("lib.cli.ce_router.requests.get")
    def test_github_failure_returns_none(self, mock_get):
        mock_get.side_effect = requests.ConnectionError("rate limited")
        self.assertIsNone(latest_ce_router_release())


class FakeRouterGroup:
    """Just enough of the ASG API, and of SSH to its routers, to follow a restart."""

    def __init__(self, instance_ids: list[str], desired: int, min_size: int):
        self.desired = desired
        self.min_sizes = [min_size]
        self.states = dict.fromkeys(instance_ids, "InService")
        self.events: list[tuple[str, str]] = []
        self.health: dict[str, list[str | Exception]] = {i: [HEALTHY_BODY] for i in instance_ids}
        self.versions = dict.fromkeys(instance_ids, "0.8.0\n")
        self.restart_error: Exception | None = None
        self.suspended: list[str] = []

    def suspend_processes(self, AutoScalingGroupName, ScalingProcesses):
        self.suspended += ScalingProcesses
        self.events.append(("suspend", ",".join(ScalingProcesses)))

    def resume_processes(self, AutoScalingGroupName, ScalingProcesses):
        self.suspended = [p for p in self.suspended if p not in ScalingProcesses]
        self.events.append(("resume", ",".join(ScalingProcesses)))

    def describe_auto_scaling_groups(self, AutoScalingGroupNames):
        instances = [{"InstanceId": i, "LifecycleState": s} for i, s in self.states.items()]
        return {
            "AutoScalingGroups": [
                {
                    "DesiredCapacity": self.desired,
                    "MinSize": self.min_sizes[-1],
                    "Instances": instances,
                    "SuspendedProcesses": [{"ProcessName": p} for p in self.suspended],
                }
            ]
        }

    def describe_auto_scaling_instances(self, InstanceIds):
        state = self.states[InstanceIds[0]]
        return {
            "AutoScalingInstances": [
                {"InstanceId": InstanceIds[0], "AutoScalingGroupName": "ce-router-staging", "LifecycleState": state}
            ]
        }

    def update_auto_scaling_group(self, AutoScalingGroupName, MinSize):
        self.min_sizes.append(MinSize)

    def enter_standby(self, InstanceIds, AutoScalingGroupName, ShouldDecrementDesiredCapacity):
        self.states[InstanceIds[0]] = "Standby"
        self.events.append(("standby", InstanceIds[0]))

    def exit_standby(self, InstanceIds, AutoScalingGroupName):
        self.states[InstanceIds[0]] = "InService"
        self.events.append(("in service", InstanceIds[0]))

    def exec_remote(self, instance, command, ignore_errors=False, timeout=None):
        instance_id = instance.instance.id
        if command[:2] == ["sudo", "systemctl"]:
            self.events.append(("restart", instance_id))
            if self.restart_error:
                raise self.restart_error
            return ""
        if command[0] == "cat":
            return self.versions[instance_id]
        answers = self.health[instance_id]
        answer = answers.pop(0) if len(answers) > 1 else answers[0]
        if isinstance(answer, Exception):
            raise answer
        return answer


class TestCERouterRestart(unittest.TestCase):
    def setUp(self):
        self.runner = CliRunner()
        self.cfg = Config(env=Environment.STAGING)
        self.instances = [self._instance("i-12345", "10.0.1.100"), self._instance("i-67890", "10.0.1.101")]
        self.elb_client = self._patch("lib.cli.ce_router.elb_client")
        self.elb_client.describe_target_groups.return_value = {"TargetGroups": [{"TargetGroupArn": "tg-arn"}]}
        self.healthy_count = self._patch("lib.cli.ce_router._healthy_router_count")
        self.healthy_count.return_value = 2
        self.sleep = self._patch("lib.cli.ce_router.time.sleep")
        self._patch("lib.cli.ce_router.latest_ce_router_release").return_value = "0.8.0"
        self.get_instances = self._patch("lib.cli.ce_router._get_ce_router_instances")

    def _patch(self, target: str) -> MagicMock:
        patcher = patch(target)
        self.addCleanup(patcher.stop)
        return patcher.start()

    @staticmethod
    def _instance(instance_id: str, ip: str) -> MagicMock:
        instance = MagicMock()
        instance.instance.id = instance_id
        instance.instance.private_ip_address = ip
        instance.configure_mock(**{"__str__.return_value": f"{instance_id}@{ip}"})
        return instance

    def _group(self, count: int, desired: int, min_size: int) -> FakeRouterGroup:
        self.get_instances.return_value = self.instances[:count]
        group = FakeRouterGroup([i.instance.id for i in self.instances[:count]], desired, min_size)
        self._patch("lib.cli.ce_router.as_client").configure_mock(**{
            name: getattr(group, name)
            for name in (
                "describe_auto_scaling_groups",
                "describe_auto_scaling_instances",
                "update_auto_scaling_group",
                "enter_standby",
                "exit_standby",
                "suspend_processes",
                "resume_processes",
            )
        })
        self._patch("lib.cli.ce_router.exec_remote").side_effect = group.exec_remote
        return group

    def _restart(self):
        return self.runner.invoke(ce_router_restart, ["--skip-confirmation"], obj=self.cfg)

    def test_restart_takes_each_router_out_of_service_in_turn(self):
        group = self._group(2, desired=2, min_size=1)

        result = self._restart()

        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(
            group.events,
            [
                ("suspend", "AlarmNotification"),
                ("standby", "i-12345"),
                ("restart", "i-12345"),
                ("in service", "i-12345"),
                ("standby", "i-67890"),
                ("restart", "i-67890"),
                ("in service", "i-67890"),
                ("resume", "AlarmNotification"),
            ],
        )
        self.assertEqual(group.min_sizes, [1])
        waiters = [c.args[0] for c in self.elb_client.get_waiter.call_args_list]
        self.assertEqual(waiters, ["target_deregistered", "target_in_service"] * 2)
        waits = self.elb_client.get_waiter.return_value.wait.call_args_list
        self.assertEqual([c.kwargs["Targets"][0]["Id"] for c in waits], ["i-12345"] * 2 + ["i-67890"] * 2)

    def test_restart_lowers_the_minimum_while_a_router_is_in_standby(self):
        group = self._group(1, desired=2, min_size=2)

        result = self._restart()

        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(group.min_sizes, [2, 1, 2])

    def test_restart_waits_for_the_websocket_before_returning_a_router(self):
        group = self._group(1, desired=1, min_size=0)
        group.health["i-12345"] = [BAD_GATEWAY, RECONNECTING_BODY, HEALTHY_BODY]

        result = self._restart()

        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("i-12345@10.0.1.100: ✅ HEALTHY, version 0.8.0", result.output)
        self.assertEqual(self.sleep.call_count, 2)

    def test_restart_flags_a_router_left_on_an_old_release(self):
        group = self._group(1, desired=1, min_size=0)
        group.versions["i-12345"] = "0.7.0\n"

        result = self._restart()

        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("latest release is 0.8.0", result.output)

    @patch("lib.cli.ce_router.RESTART_HEALTH_TIMEOUT_SECONDS", 0)
    def test_restart_stops_at_a_router_that_never_recovers(self):
        group = self._group(2, desired=2, min_size=2)
        group.health["i-12345"] = [RuntimeError("connection refused"), BAD_GATEWAY]

        result = self._restart()

        self.assertEqual(result.exit_code, 1, result.output)
        self.assertIn("UNHEALTHY", result.output)
        self.assertEqual(group.events[1:3], [("standby", "i-12345"), ("restart", "i-12345")])
        self.assertIn("exit-standby --instance-ids i-12345", result.output)
        self.assertEqual(group.min_sizes, [2, 1, 2])
        self.assertEqual(group.suspended, [])

    def test_restart_stops_when_the_restart_command_fails(self):
        group = self._group(2, desired=2, min_size=1)
        group.restart_error = RuntimeError("ssh: connection reset")

        result = self._restart()

        self.assertEqual(result.exit_code, 1, result.output)
        self.assertIn("ssh: connection reset", result.output)
        self.assertIn("exit-standby --instance-ids i-12345", result.output)
        self.assertEqual(group.states["i-67890"], "InService")

    def test_restart_skips_routers_that_are_not_in_service(self):
        group = self._group(2, desired=2, min_size=1)
        group.states["i-67890"] = "Terminating:Wait"

        result = self._restart()

        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Skipping i-67890@10.0.1.101: it is Terminating:Wait", result.output)
        self.assertNotIn(("standby", "i-67890"), group.events)

    def test_restart_refuses_to_take_out_the_last_healthy_router(self):
        group = self._group(2, desired=2, min_size=1)
        self.healthy_count.return_value = 1

        result = self._restart()

        self.assertEqual(result.exit_code, 1, result.output)
        self.assertIn("could leave none", result.output)
        self.assertNotIn(("standby", "i-12345"), group.events)
        self.assertEqual(group.suspended, [])
