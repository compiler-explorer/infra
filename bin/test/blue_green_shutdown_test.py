"""Tests for shutting down a blue-green environment."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
from botocore.exceptions import ClientError
from click.testing import CliRunner
from lib.blue_green_deploy import BlueGreenDeployment
from lib.cli.blue_green import blue_green_shutdown
from lib.env import Config, Environment


@pytest.fixture(name="calls")
def fixture_calls():
    """Records the AWS-changing calls, in order. The load balancer has one rule, for staging."""
    manager = MagicMock()
    manager.elb.describe_listeners.return_value = {"Listeners": [{"Port": 443, "ListenerArn": "listener"}]}
    manager.elb.describe_rules.return_value = {
        "Rules": [{"RuleArn": "staging-rule", "Conditions": [{"Field": "path-pattern", "Values": ["/staging*"]}]}]
    }
    with (
        patch("lib.blue_green_deploy.elb_client", manager.elb),
        patch("lib.blue_green_deploy.ssm_client"),
        patch("lib.blue_green_deploy.is_running_on_admin_node", return_value=False),
        patch.object(BlueGreenDeployment, "get_active_color", return_value="blue"),
        patch("lib.cli.blue_green.get_asg_info", manager.get_asg_info),
        patch("lib.cli.blue_green.reset_asg_min_size", manager.reset_asg_min_size),
        patch("lib.cli.blue_green.scale_asg", manager.scale_asg),
    ):
        yield manager


def shut_down(env: Environment):
    return CliRunner().invoke(blue_green_shutdown, ["--skip-confirmation"], obj=Config(env=env))


def changes(calls: MagicMock) -> list[str]:
    return [c[0] for c in calls.mock_calls if c[0] in ("elb.modify_rule", "reset_asg_min_size", "scale_asg")]


def test_shutdown_stops_the_environment_then_answers_404(calls):
    calls.get_asg_info.return_value = {"DesiredCapacity": 1}

    assert shut_down(Environment.STAGING).exit_code == 0

    assert changes(calls) == ["reset_asg_min_size", "scale_asg", "elb.modify_rule"]
    rule = calls.elb.modify_rule.call_args.kwargs
    assert rule["RuleArn"] == "staging-rule"
    (action,) = rule["Actions"]
    assert action["Type"] == "fixed-response"
    assert action["FixedResponseConfig"]["StatusCode"] == "404"
    assert action["FixedResponseConfig"]["ContentType"] == "text/html"
    assert len(action["FixedResponseConfig"]["MessageBody"].encode()) <= 1024, "the load balancer's limit"


def test_shutdown_of_a_stopped_environment_still_sets_the_page(calls):
    calls.get_asg_info.return_value = {"DesiredCapacity": 0}

    assert shut_down(Environment.STAGING).exit_code == 0

    assert changes(calls) == ["elb.modify_rule"]


def test_a_shutdown_that_cannot_scale_down_keeps_serving(calls):
    calls.get_asg_info.return_value = {"DesiredCapacity": 1}
    calls.scale_asg.side_effect = ClientError({"Error": {"Code": "Throttling", "Message": "no"}}, "x")

    assert shut_down(Environment.STAGING).exit_code != 0

    assert "elb.modify_rule" not in changes(calls)


def test_a_failed_lookup_is_not_taken_for_a_stopped_environment(calls):
    calls.get_asg_info.return_value = None

    assert shut_down(Environment.STAGING).exit_code != 0

    assert changes(calls) == []


def test_shutdown_never_touches_prods_default_rule(calls):
    calls.get_asg_info.return_value = {"DesiredCapacity": 2}

    assert shut_down(Environment.PROD).exit_code == 0

    assert changes(calls) == ["reset_asg_min_size", "scale_asg"]
    calls.elb.modify_listener.assert_not_called()


def test_prod_cannot_be_replaced_by_a_page(calls):
    with pytest.raises(ValueError, match="default"):
        BlueGreenDeployment(Config(env=Environment.PROD)).serve_shut_down_page()
    calls.elb.modify_rule.assert_not_called()


def test_the_next_switch_sends_traffic_to_servers_again(calls):
    with patch.object(BlueGreenDeployment, "get_target_group_arn", return_value="green-group"):
        BlueGreenDeployment(Config(env=Environment.STAGING)).switch_target_group("green")

    calls.elb.modify_rule.assert_called_once_with(
        RuleArn="staging-rule", Actions=[{"Type": "forward", "TargetGroupArn": "green-group"}]
    )
