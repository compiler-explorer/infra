"""Blue-green deployment management for Compiler Explorer."""

from __future__ import annotations

import logging
import signal
import sys
from typing import Any

import requests
from botocore.exceptions import BotoCoreError, ClientError

from lib.amazon import elb_client, get_current_key, set_current_key, ssm_client
from lib.aws_utils import (
    get_asg_info,
    get_instance_private_ip,
    get_target_health_counts,
    protect_asg_capacity,
    reset_asg_min_size,
    restore_asg_capacity_protection,
    scale_asg,
)
from lib.builds_core import (
    check_compiler_discovery,
    get_release_without_discovery_check,
    set_version_for_deployment,
)
from lib.ce_utils import is_running_on_admin_node
from lib.compiler_routing import CompilerRoutingError, update_compiler_routing_table
from lib.deployment_utils import (
    check_instance_health,
    clear_router_cache,
    print_target_group_diagnostics,
    router_cache_clear_command,
    wait_for_compiler_registration,
    wait_for_http_health,
    wait_for_instances_healthy,
)
from lib.discovery import copy_discovery, discovery_exists
from lib.env import Config
from lib.lsp_catalogue import publish_catalogue

LOGGER = logging.getLogger(__name__)


# What a shut-down environment answers with. The load balancer allows 1024 bytes, so this loads the page CloudFront
# shows for a 503, which says that the environment in the address is offline.
SHUT_DOWN_PAGE = """<!doctype html>
<title>Compiler Explorer</title>
<noscript>This Compiler Explorer environment is currently offline.</noscript>
<script>
fetch('/admin/503.html').then(r => r.text()).then(page => {
    document.open();
    document.write(page);
    document.close();
});
</script>
"""


class DeploymentCancelledException(Exception):
    """Exception raised when a deployment is cancelled by the user."""

    pass


class BlueGreenDeployment:
    """Manages blue-green deployments for Compiler Explorer environments."""

    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.env = cfg.env.value
        self.running_on_admin_node = is_running_on_admin_node()

        self._in_deployment = False

    def _cleanup_on_signal(self, signum, frame):
        """Turn SIGINT/SIGTERM into SystemExit, so that deploy()'s finally block does the cleanup."""
        if self._in_deployment:
            LOGGER.warning(f"\n\nDeployment interrupted by signal {signum}!")
        sys.exit(1)

    def _update_ssm_parameters(self, color: str, target_group_arn: str) -> None:
        """Update SSM parameters for active color and target group."""
        ssm_client.put_parameter(Name=f"/compiler-explorer/{self.env}/active-color", Value=color, Overwrite=True)
        ssm_client.put_parameter(
            Name=f"/compiler-explorer/{self.env}/active-target-group-arn", Value=target_group_arn, Overwrite=True
        )

    def get_active_color(self) -> str:
        """Get currently active color (blue/green) from Parameter Store."""
        param_name = f"/compiler-explorer/{self.env}/active-color"
        try:
            response = ssm_client.get_parameter(Name=param_name)
            return response["Parameter"]["Value"]
        except ClientError as e:
            if e.response["Error"]["Code"] == "ParameterNotFound":
                LOGGER.warning(f"No active color parameter found for {self.env}, defaulting to 'blue'")
                return "blue"
            raise

    def get_inactive_color(self) -> str:
        """Get the inactive color based on current active color."""
        active = self.get_active_color()
        return "green" if active == "blue" else "blue"

    def get_target_group_arn(self, color: str) -> str:
        """Get target group ARN for the specified color."""
        # Construct target group name: Environment-Color (e.g., Beta-Blue, Prod-Green)
        tg_name = f"{self.env.capitalize()}-{color.capitalize()}"

        # List all target groups and find the matching one
        response = elb_client.describe_target_groups()
        for tg in response["TargetGroups"]:
            if tg["TargetGroupName"] == tg_name:
                return tg["TargetGroupArn"]

        raise ValueError(f"Target group {tg_name} not found")

    def get_asg_name(self, color: str) -> str:
        """Get ASG name for the specified color."""
        return f"{self.env}-{color}"

    def get_listener_rule_arn(self) -> str | None:
        """Get the ALB listener rule ARN for this environment."""
        # Get listeners for the load balancer
        listeners = elb_client.describe_listeners(LoadBalancerArn=self._get_load_balancer_arn())

        # Find HTTPS listener
        https_listeners = [listener for listener in listeners["Listeners"] if listener["Port"] == 443]
        if not https_listeners:
            return None

        # For production, we return the listener ARN itself (to modify default action)
        if not self.cfg.env.path_pattern:
            return https_listeners[0]["ListenerArn"]

        # For other environments, find the specific rule for their path pattern
        target_pattern = self.cfg.env.path_pattern
        # Check rules for path pattern matching
        for listener in https_listeners:
            rules = elb_client.describe_rules(ListenerArn=listener["ListenerArn"])
            for rule in rules["Rules"]:
                conditions = rule.get("Conditions", [])
                for condition in conditions:
                    if condition.get("Field") == "path-pattern" and target_pattern in condition.get("Values", []):
                        return rule["RuleArn"]

        return None

    def _get_load_balancer_arn(self) -> str:
        """Get the main load balancer ARN."""
        # This is the main ALB for Compiler Explorer
        response = elb_client.describe_load_balancers(Names=["GccExplorerApp"])
        return response["LoadBalancers"][0]["LoadBalancerArn"]

    def switch_target_group(self, new_color: str) -> None:
        """Switch the ALB to point to the new color's target group."""
        rule_or_listener_arn = self.get_listener_rule_arn()
        if not rule_or_listener_arn:
            raise ValueError(f"No listener rule/listener found for environment {self.env}")

        new_tg_arn = self.get_target_group_arn(new_color)

        print(f"Switching {self.env} to {new_color} target group")

        if self.env == "prod":
            # For production, modify both HTTP and HTTPS listeners' default actions
            listeners = elb_client.describe_listeners(LoadBalancerArn=self._get_load_balancer_arn())

            for listener in listeners["Listeners"]:
                if listener["Port"] in [80, 443]:
                    LOGGER.debug(f"  Updating {listener['Protocol']} listener on port {listener['Port']}")
                    elb_client.modify_listener(
                        ListenerArn=listener["ListenerArn"],
                        DefaultActions=[{"Type": "forward", "TargetGroupArn": new_tg_arn}],
                    )
        else:
            # For beta (and other environments with rules), modify the rule
            elb_client.modify_rule(
                RuleArn=rule_or_listener_arn, Actions=[{"Type": "forward", "TargetGroupArn": new_tg_arn}]
            )

        # Update SSM parameters
        self._update_ssm_parameters(new_color, new_tg_arn)

    def serve_shut_down_page(self) -> None:
        """Have the load balancer answer for this environment itself, until the next deploy or switch.

        With no servers behind it, the load balancer would answer 503, which sets off the site-wide
        5xx alarm whenever somebody crawls the pages of an environment we shut down on purpose.
        """
        if not self.cfg.env.path_pattern:
            raise ValueError(f"{self.env} is the load balancer's default, so it can't be replaced by a page")
        rule_arn = self.get_listener_rule_arn()
        if not rule_arn:
            raise ValueError(f"No listener rule found for environment {self.env}")

        print(f"Answering requests for {self.env} with the offline page and a 404")
        elb_client.modify_rule(
            RuleArn=rule_arn,
            Actions=[
                {
                    "Type": "fixed-response",
                    "FixedResponseConfig": {
                        "StatusCode": "404",
                        "ContentType": "text/html",
                        "MessageBody": SHUT_DOWN_PAGE,
                    },
                }
            ],
        )

    def get_current_capacity(self) -> int:
        """Get the current capacity of the active ASG."""
        active_color = self.get_active_color()
        asg_name = self.get_asg_name(active_color)

        asg_info = get_asg_info(asg_name)
        return asg_info["DesiredCapacity"] if asg_info else 0

    def _display_discovery_status(self, version: str) -> None:
        """Display discovery status for the target version across environments."""
        envs = ["prod", "staging", "beta"]
        if self.env not in envs:
            envs.append(self.env)
        print(f"\nDiscovery status for {version}:")
        for env in envs:
            exists = discovery_exists(env, version)
            label = "found" if exists else "not found"
            padded_env = f"{env}:"
            print(f"  {padded_env:10s} {label}")

    def _copy_and_check_discovery(self, source_env: str, version: str, branch: str | None):
        """Copy discovery from source environment and return release."""
        print(f"Attempting to copy discovery from {source_env} to {self.env} for version {version}...")
        try:
            if copy_discovery(source_env, self.env, version):
                print("Retrying discovery check...")
                try:
                    release = check_compiler_discovery(self.cfg, version, branch)
                    if release:
                        return release
                except RuntimeError:
                    pass
                LOGGER.warning("Discovery copy succeeded but check still failed. Continuing anyway.")
            else:
                LOGGER.warning(f"No discovery file found in {source_env} for this version.")
                LOGGER.warning("Falling back to continuing without discovery.")

            release = get_release_without_discovery_check(self.cfg, version, branch)
            if not release:
                raise RuntimeError(f"Version {version} not found") from None
            return release
        except (ClientError, OSError) as copy_error:
            LOGGER.error(f"Failed to copy discovery file: {copy_error}")
            LOGGER.error("Deployment cancelled due to discovery copy failure.")
            raise DeploymentCancelledException("Discovery copy failed") from copy_error

    def _discovery_suggestion(self, version: str) -> str:
        """The command that would produce a discovery this deployment could use."""
        sources = self.cfg.env.discovery_sources
        source = sources[0].value if sources else self.env
        if self.cfg.env.is_windows:
            return f"ce workflows run-win-discovery {version} --environment {source}"
        return f"ce workflows run-discovery {version} --environment {source}"

    def _handle_prod_missing_discovery(self, error: RuntimeError, version: str, branch: str | None):
        """Handle missing discovery by checking the environments it can be promoted from."""
        sources = self.cfg.env.discovery_sources
        available = [env.value for env in sources if discovery_exists(env.value, version)]
        source_env = available[0] if available else None

        LOGGER.warning("%s", error)

        if source_env:
            preferred = sources[0].value
            recommended = " (recommended)" if source_env == preferred else f" ({preferred} is not available)"
            print(f"{source_env.capitalize()} discovery IS available for this version.")
            print("Options:")
            print(f"  1. Copy discovery from {source_env}{recommended}")
            print("  2. Continue without discovery")
            print("  3. Cancel deployment")
        else:
            described = " or ".join(env.value for env in sources) or "any other environment"
            print(f"WARNING: No discovery found in {described} for this version either.")
            print(f"You may need to run discovery first: {self._discovery_suggestion(version)}")
            print("Options:")
            print("  1. Continue without discovery (risky)")
            print("  2. Cancel deployment")

        while True:
            if source_env:
                response = input("Choose option (1/2/3): ").strip()
                if response == "1":
                    return self._copy_and_check_discovery(source_env, version, branch)
                elif response == "2":
                    LOGGER.warning("Continuing without discovery...")
                    release = get_release_without_discovery_check(self.cfg, version, branch)
                    if not release:
                        raise RuntimeError(f"Version {version} not found") from None
                    return release
                elif response == "3":
                    print("Deployment cancelled.")
                    raise DeploymentCancelledException("Deployment cancelled by user") from None
                else:
                    LOGGER.error("Invalid option. Please choose 1, 2, or 3.")
            else:
                response = input("Choose option (1/2): ").strip()
                if response == "1":
                    LOGGER.warning("Continuing without discovery...")
                    release = get_release_without_discovery_check(self.cfg, version, branch)
                    if not release:
                        raise RuntimeError(f"Version {version} not found") from None
                    return release
                elif response == "2":
                    print("Deployment cancelled.")
                    raise DeploymentCancelledException("Deployment cancelled by user") from None
                else:
                    LOGGER.error("Invalid option. Please choose 1 or 2.")

    def deploy(
        self,
        target_capacity: int | None = None,
        skip_confirmation: bool = False,
        version: str | None = None,
        branch: str | None = None,
        ignore_hash_mismatch: bool = False,
        promote_discovery: bool = False,
        skip_compiler_check: bool = False,
        compiler_timeout: int = 600,
    ) -> None:
        """Perform a blue-green deployment with optional version setting."""
        active_color = self.get_active_color()
        inactive_color = self.get_inactive_color()

        print(f"\nStarting blue-green deployment for {self.env}")
        print(f"Active: {active_color}, Deploying to: {inactive_color}")

        # Determine target capacity
        if target_capacity is None:
            target_capacity = self.get_current_capacity()
            if target_capacity == 0:
                target_capacity = max(1, self.cfg.env.min_instances)  # Use environment's minimum instances

        active_asg = self.get_asg_name(active_color)
        inactive_asg = self.get_asg_name(inactive_color)

        # Check if inactive ASG already has instances running
        inactive_asg_info = get_asg_info(inactive_asg)
        if inactive_asg_info and inactive_asg_info["DesiredCapacity"] > 0:
            LOGGER.warning(
                f"\nThe {inactive_color} ASG already has {inactive_asg_info['DesiredCapacity']} instance(s) running!"
            )
            LOGGER.warning("This means you'll be switching to existing instances rather than deploying fresh ones.")
            print("\nIf you want to:")
            print(
                f"  • Switch traffic to existing {inactive_color} instances → use 'ce --env {self.env} blue-green switch {inactive_color}'"
            )
            print(f"  • Roll back to {inactive_color} → use 'ce --env {self.env} blue-green rollback'")
            print(f"  • Deploy fresh instances → run 'ce --env {self.env} blue-green cleanup' first, then deploy")

            if skip_confirmation:
                LOGGER.error("\nDeployment cancelled (--skip-confirmation prevents deploying to existing instances).")
                LOGGER.error("Use one of the commands above instead.")
                raise DeploymentCancelledException(
                    "Deployment cancelled: existing instances found with --skip-confirmation"
                )
            else:
                response = (
                    input(
                        f"\nDo you want to continue with deployment to existing {inactive_color} instances? (yes/no): "
                    )
                    .strip()
                    .lower()
                )
                if response not in ["yes", "y"]:
                    print("Deployment cancelled.")
                    raise DeploymentCancelledException("Deployment cancelled by user")

        active_original_min = None
        active_original_max = None
        deployment_succeeded = False
        original_version_key = None
        version_was_changed = False
        # Once the inactive ASG has been scaled up, a failed deployment scales it back to 0.
        inactive_scaled_up = False
        # Set before the switch starts rather than after it returns: a switch that fails
        # partway may already be sending traffic to the new colour, which must then not be
        # scaled down or have the version rolled back under it.
        traffic_switch_started = False

        self._in_deployment = True
        old_sigint = signal.signal(signal.SIGINT, self._cleanup_on_signal)
        old_sigterm = signal.signal(signal.SIGTERM, self._cleanup_on_signal)

        try:
            # Step 0: Protect active ASG from scaling during deployment
            print(f"\nStep 0: Protecting active {active_color} ASG from scaling during deployment")
            protection_result = protect_asg_capacity(active_asg)
            if protection_result:
                active_original_min, active_original_max = protection_result

            # Step 0.5: Set version after ASG is protected but before scaling
            if version:
                # Get current version first for potential rollback
                original_version_key = get_current_key(self.cfg)

                print(f"\nStep 0.5: Setting build version to {version}")
                print(f"         (Current version: {original_version_key})")
                self._display_discovery_status(version)

                # Check if version exists and has discovery
                try:
                    release = check_compiler_discovery(self.cfg, version, branch)
                    if not release:
                        raise RuntimeError(f"Version {version} not found")
                except RuntimeError as e:
                    # Discovery hasn't run - offer to promote one where that is possible
                    if self.cfg.env.discovery_sources:
                        source = self.cfg.env.discovery_sources[0].value
                        if promote_discovery and copy_discovery(source, self.env, version):
                            release = check_compiler_discovery(self.cfg, version, branch)
                            if not release:
                                raise RuntimeError(f"Version {version} not found") from None
                        elif skip_confirmation:
                            LOGGER.warning(f"{e}")
                            LOGGER.error(
                                "--skip-confirmation cannot be used for production deployments without discovery."
                            )
                            LOGGER.error("Production deployments require either:")
                            LOGGER.error("  1. Existing discovery file for the version")
                            LOGGER.error(f"  2. --promote-discovery, to copy an existing discovery from {source}")
                            print("Deployment cancelled.")
                            raise DeploymentCancelledException(
                                "Production deployments require manual confirmation"
                            ) from None
                        else:
                            release = self._handle_prod_missing_discovery(e, version, branch)
                    elif skip_confirmation:
                        # For non-prod environments, skip_confirmation is allowed
                        LOGGER.warning("%s", e)
                        LOGGER.warning("Proceeding anyway due to --skip-confirmation")
                        release = get_release_without_discovery_check(self.cfg, version, branch)
                        if not release:
                            raise RuntimeError(f"Version {version} not found") from None
                    else:
                        LOGGER.warning("%s", e)
                        response = input("Are you sure you want to continue? (yes/no): ").strip().lower()
                        if response not in ["yes", "y"]:
                            print("Version setting cancelled.")
                            raise DeploymentCancelledException("Version setting cancelled by user") from None
                        release = get_release_without_discovery_check(self.cfg, version, branch)
                        if not release:
                            raise RuntimeError(f"Version {version} not found") from None

                if not set_version_for_deployment(self.cfg, release, ignore_hash_mismatch=ignore_hash_mismatch):
                    raise RuntimeError(f"Failed to set version {version}")

                version_was_changed = True

                print(f"✓ Version {version} set successfully")
            # Step 1: Scale up inactive ASG with min size protection
            print(f"\nStep 1: Scaling up {inactive_asg} to {target_capacity} instances")
            print("         Setting minimum size to prevent autoscaling interference during deployment")
            inactive_scaled_up = True
            scale_asg(inactive_asg, target_capacity, set_min_size=True)

            # Step 2: Wait for instances to be in service (running)
            print(f"\nStep 2: Waiting for instances in {inactive_asg} to be in service")
            instances = wait_for_instances_healthy(inactive_asg)

            if len(instances) != target_capacity:
                raise RuntimeError(f"Expected {target_capacity} instances, but only {len(instances)} are healthy")

            # Step 3: Verify instances are healthy
            # For blue-green deployments, we can't rely on ALB target group health since
            # the inactive color isn't receiving traffic. We must use HTTP health checks.
            if self.running_on_admin_node:
                print("\nStep 3: Checking HTTP health endpoints")
                # Windows instances run compiler discovery on startup, which routinely
                # takes well over 5 minutes; give them longer before giving up.
                http_timeout = 600 if self.cfg.env.is_windows else 300
                try:
                    wait_for_http_health(instances, timeout=http_timeout)
                    print("✅ All instances are responding to health checks!")
                except TimeoutError:
                    LOGGER.error("HTTP health checks timed out after %d seconds", http_timeout)
                    LOGGER.error("This indicates instances are not properly responding to health checks")

                    # Try to get more info about what's wrong
                    tg_arn = self.get_target_group_arn(inactive_color)
                    print_target_group_diagnostics(tg_arn, instances)

                    raise RuntimeError("Instances are not passing health checks. Deployment aborted.") from None
            else:
                LOGGER.warning("\nStep 3: Cannot verify instance health (not running on admin node)")
                LOGGER.warning("Unable to verify instances are actually healthy!")
                LOGGER.warning("Please manually verify instances are responding to health checks before proceeding.")

            # Additional confirmation when not on admin node
            if not self.running_on_admin_node and not skip_confirmation:
                LOGGER.warning(f"\nAbout to switch traffic to {inactive_color} without HTTP health verification!")
                LOGGER.warning("Since you're not running on the admin node, HTTP health checks were skipped.")
                LOGGER.warning(
                    f"Please ensure the {inactive_color} instances are responding properly before continuing."
                )

                response = input("\nDo you want to proceed with the traffic switch? (yes/no): ").strip().lower()
                if response not in ["yes", "y"]:
                    print("Deployment cancelled. Traffic remains on current instances.")
                    # Cleanup will happen in finally block
                    raise DeploymentCancelledException("Deployment cancelled by user")

            # Step 3.5: Check compiler registration (unless skipped)
            if not skip_compiler_check:
                print("\nStep 3.5: Checking compiler registration and discovery")
                try:
                    wait_for_compiler_registration(instances, self.env, timeout=compiler_timeout)
                    print("✅ All instances have completed compiler registration!")
                except TimeoutError:
                    LOGGER.error("Compiler registration check timed out")
                    LOGGER.error("Instances may not be ready to handle compilation requests")

                    if skip_confirmation:
                        LOGGER.error("Deployment aborted due to compiler registration timeout")
                        raise RuntimeError("Compiler registration timeout") from None
                    else:
                        LOGGER.warning("Do you want to proceed anyway? Instances may not be fully ready.")
                        response = input("Continue with deployment? (yes/no): ").strip().lower()
                        if response not in ["yes", "y"]:
                            print("Deployment cancelled due to compiler registration issues.")
                            raise DeploymentCancelledException("Deployment cancelled by user") from None
            else:
                print("\nStep 3.5: Skipping compiler registration check (--skip-compiler-check)")

            # Step 4: Switch traffic to new color
            print(f"\nStep 4: Switching traffic to {inactive_color}")
            traffic_switch_started = True
            self.switch_target_group(inactive_color)

            # Step 5: Reset minimum size to 1 to ensure ASG always has at least one instance
            # This ensures the active ASG is always ready, regardless of environment defaults
            min_size_after_deploy = max(1, self.cfg.env.min_instances)
            print(
                f"\nStep 5: Resetting minimum size of {inactive_asg} to {min_size_after_deploy} (ensuring at least 1)"
            )
            reset_asg_min_size(inactive_asg, min_size=min_size_after_deploy)

            # Step 6: Update compiler routing table
            print(f"\nStep 6: Updating compiler routing table for {self.env}")
            try:
                # Get private IPs of new instances to query directly (bypassing ALB propagation delay)
                instance_ips = []
                for instance_id in instances:
                    private_ip = get_instance_private_ip(instance_id)
                    if private_ip:
                        instance_ips.append(private_ip)

                if instance_ips:
                    print("  Querying compiler list directly from new instances (bypassing ALB)")
                    result = update_compiler_routing_table(self.env, instance_ips=instance_ips)
                else:
                    print("  Warning: No instance IPs found, falling back to public API")
                    result = update_compiler_routing_table(self.env)

                print(
                    f"  Compiler routing updated: {result['added']} added, {result['updated']} updated, {result['deleted']} deleted"
                )
            except (ClientError, CompilerRoutingError) as e:
                LOGGER.warning(f"Failed to update compiler routing table: {e}")
                LOGGER.warning("Deployment will continue, but compiler routing may be out of date")
                print(f"  ⚠️  Warning: Compiler routing update failed: {e}")

            # Step 6.5: Invalidate the router caches. Deliberately last, and outside Step 6's
            # try/except: the routers cache the resolved queue URL and the routing rows with
            # no TTL, so a clear that runs before the active colour (step 4) and the routing
            # table (step 6) are written only refills them with what it was meant to drop.
            print("\nStep 6.5: Clearing router cache")
            self.clear_router_caches()

            self.publish_lsp_catalogue()

            print(f"\n✅ Blue-green deployment complete! Now serving from {inactive_color}")
            print(f"Old {active_color} ASG remains running for rollback if needed")

            deployment_succeeded = True

        finally:
            # Each cleanup step runs even if an earlier one raises. No error is swallowed: a
            # later one carries the earlier one as its context. The signal handlers stay in
            # place until the end, so an interrupt during cleanup still runs the later steps.
            try:
                try:
                    # Always restore the old colour's original capacity settings, on success too. Its
                    # minimum keeps it running after the switch, so that `rollback` has instances to
                    # go back to: its scaling policy would otherwise scale it in once its queue goes
                    # quiet. `cleanup` is what scales it down.
                    if active_original_min is not None and active_original_max is not None:
                        print(f"\nStep 7: Restoring original capacity settings for {active_asg}")
                        restore_asg_capacity_protection(active_asg, active_original_min, active_original_max)
                finally:
                    if not deployment_succeeded:
                        if traffic_switch_started:
                            self._report_failure_after_switch(inactive_color)
                        else:
                            rollback_key = original_version_key if version_was_changed else None
                            self._clean_up_failed_deployment(inactive_asg, inactive_scaled_up, rollback_key)
            finally:
                signal.signal(signal.SIGINT, old_sigint)
                signal.signal(signal.SIGTERM, old_sigterm)
                self._in_deployment = False

    def _clean_up_failed_deployment(self, inactive_asg: str, scaled_up: bool, rollback_key: str | None) -> None:
        """Leave the colour that never received traffic, and the version, as they were before the deployment."""
        try:
            if scaled_up:
                # As `cleanup` does: a minimum of 0 alone leaves the instances that did start
                # running, and the ASG keeps launching the rest. It would also make the next
                # `deploy --skip-confirmation` refuse to run until someone ran `cleanup`.
                print(f"\nCleaning up: Scaling {inactive_asg} to 0 after failed deployment")
                scale_asg(inactive_asg, 0, set_min_size=True)
            else:
                print(f"\nCleaning up: Resetting minimum size of {inactive_asg} to 0 after failed deployment")
                reset_asg_min_size(inactive_asg, min_size=0)
        finally:
            if rollback_key:
                self._roll_back_version(rollback_key)

    def _roll_back_version(self, original_version_key: str) -> None:
        print(f"\nRolling back version to {original_version_key}")
        try:
            set_current_key(self.cfg, original_version_key)
            print("✓ Version rolled back successfully")
        except ClientError as e:
            LOGGER.error(f"Failed to rollback version: {e}")
            LOGGER.error(f"You may need to manually set version back to {original_version_key}")

    def _report_failure_after_switch(self, new_color: str) -> None:
        """Say what is left to do when a deployment stops after traffic began moving.

        Nothing is rolled back: the new colour may be serving, so scaling it down or moving
        the version pointer back would break the live site rather than undo the deployment.
        """
        LOGGER.error(f"\nDeployment stopped after traffic started moving to {new_color}.")
        LOGGER.error("Nothing has been rolled back. Check which colour is serving, then finish by hand:")
        LOGGER.error(f"  ce --env {self.env} blue-green status")
        LOGGER.error(f"  ce --env {self.env} compiler-routing update")
        LOGGER.error(f"  {router_cache_clear_command(self.env)}")
        LOGGER.error(f"or go back to the previous colour with: ce --env {self.env} blue-green rollback")

    def clear_router_caches(self) -> None:
        """Invalidate the ce-router caches, complaining loudly if any router was missed.

        Not fatal: by the time this runs traffic is already switched, and failing here would
        strip the min size from the now-live ASG and roll the version pointer back under it.
        A missed router is version skew rather than an outage until the old ASG scales in.
        """
        result = clear_router_cache(self.env)
        if result.not_applicable:
            print(f"  {result.not_applicable}")
            return

        if result.complete:
            print(f"✓ Router cache cleared on all {result.required} in-service routers")
            return

        if result.required:
            LOGGER.error("Router cache cleared on only %d of %d routers", result.cleared, result.required)
        for failure in result.failures:
            LOGGER.error("  %s", failure)
        print("")
        print("❌ ROUTER CACHE NOT CLEARED")
        print("   The routers that were missed keep routing to the old colour's queue, and")
        print("   nothing expires those entries: the routing cache has no TTL, so they stay")
        print("   stale until the process restarts. Requests still succeed while the old ASG")
        print("   runs, served by the previous deployment, and start timing out once it does")
        print("   not. Clear them by hand before scaling the old colour down:")
        print(f"     {router_cache_clear_command(self.env)}")
        print("")

    def publish_lsp_catalogue(self) -> None:
        """Give the LSP hosts the compiler list of the release now on prod.

        Not fatal: the LSP hosts keep working with the previous list.
        """
        if self.env != "prod":
            return
        print("\nPublishing the compiler list for the LSP hosts")
        try:
            publish_catalogue()
        except (BotoCoreError, ClientError, requests.RequestException, ValueError) as e:
            LOGGER.warning(f"Failed to publish the compiler list for the LSP hosts: {e}")
            print("  Run `ce lsp publish-catalogue` by hand, or clangd will not know about new compilers")

    def rollback(self) -> None:
        """Rollback to the previous color."""
        current_color = self.get_active_color()
        previous_color = self.get_inactive_color()

        print(f"\nRolling back from {current_color} to {previous_color}")

        # Check if previous ASG has capacity
        previous_asg = self.get_asg_name(previous_color)
        asg_info = get_asg_info(previous_asg)

        if not asg_info:
            raise ValueError(f"Previous ASG {previous_asg} not found")

        if asg_info["DesiredCapacity"] == 0:
            raise ValueError(f"Previous ASG {previous_asg} has no running instances for rollback")

        # Switch back
        self.switch_target_group(previous_color)

        # The routers are still pointed at the colour being rolled away from, whose workers
        # are still running -- without this, users keep hitting the bad deployment after the
        # rollback reports success. The compiler routing table needs no update: queue entries
        # are stored colour-agnostically, so a colour switch cannot invalidate them.
        print("\nClearing router cache")
        self.clear_router_caches()

        print(f"Rollback complete! Now serving from {previous_color}")

    def cleanup_inactive(self) -> None:
        """Scale down the inactive ASG to save resources."""
        inactive_color = self.get_inactive_color()
        inactive_asg = self.get_asg_name(inactive_color)

        print(f"\nScaling down inactive {inactive_color} ASG")
        # First reset minimum size to 0 to allow scaling down
        print(f"Resetting minimum size of {inactive_asg} to 0")
        reset_asg_min_size(inactive_asg, min_size=0)
        # Then scale down to 0 instances
        print(f"Scaling {inactive_asg} to 0 instances")
        scale_asg(inactive_asg, 0)
        print(f"{inactive_asg} scaled to 0")

    def status(self) -> dict[str, Any]:
        """Get the current status of blue-green deployment."""
        active_color = self.get_active_color()
        inactive_color = self.get_inactive_color()

        status: dict[str, Any] = {
            "environment": self.env,
            "active_color": active_color,
            "inactive_color": inactive_color,
            "asgs": {},
        }

        for color in ["blue", "green"]:
            asg_name = self.get_asg_name(color)
            asg_info = get_asg_info(asg_name)

            if asg_info:
                instance_ids = [i["InstanceId"] for i in asg_info["Instances"]]

                # Get target group health
                tg_healthy_count = 0
                tg_status = "unknown"

                # Initialize HTTP health variables
                http_health_results = {}
                http_healthy_count = 0
                http_skipped = False

                if instance_ids:
                    try:
                        tg_arn = self.get_target_group_arn(color)
                        counts = get_target_health_counts(tg_arn, instance_ids)
                        healthy_count = counts["healthy"]
                        unused_count = counts["unused"]
                        tg_healthy_count = healthy_count + unused_count  # Both are "ready"

                        if healthy_count == len(instance_ids):
                            tg_status = "all_healthy"
                        elif unused_count == len(instance_ids):
                            tg_status = "all_unused"  # Ready but not receiving traffic
                        elif (healthy_count + unused_count) == len(instance_ids):
                            tg_status = "mixed_ready"  # Some healthy, some unused
                        elif tg_healthy_count > 0:
                            tg_status = "partially_healthy"
                        else:
                            tg_status = "unhealthy"
                    except ClientError:
                        tg_status = "error"

                    # Get HTTP health checks for instances
                    for instance_id in instance_ids:
                        health_result = check_instance_health(instance_id, self.running_on_admin_node)
                        http_health_results[instance_id] = health_result
                        if health_result["status"] == "healthy":
                            http_healthy_count += 1
                        elif health_result["status"] == "skipped":
                            http_skipped = True

                status["asgs"][color] = {
                    "name": asg_name,
                    "desired": asg_info["DesiredCapacity"],
                    "min": asg_info["MinSize"],
                    "max": asg_info["MaxSize"],
                    "instances": len(asg_info["Instances"]),
                    "healthy_instances": len([i for i in asg_info["Instances"] if i["HealthStatus"] == "Healthy"]),
                    "target_group_healthy": tg_healthy_count,
                    "target_group_status": tg_status,
                    "http_health_results": http_health_results,
                    "http_healthy_count": http_healthy_count,
                    "http_skipped": http_skipped,
                }
            else:
                status["asgs"][color] = {"error": "ASG not found"}

        return status
