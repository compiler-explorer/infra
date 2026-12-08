"""Tests for environment properties."""

import pytest
from lib.env import Environment


@pytest.mark.parametrize(
    "env",
    [Environment.PROD, Environment.STAGING, Environment.BETA, Environment.GPU],
)
def test_discovery_is_required_for_serving_environments(env):
    assert env.discovery_required


@pytest.mark.parametrize("env", [Environment.WINPROD, Environment.WINSTAGING])
def test_discovery_is_required_for_windows_environments_it_is_produced_for(env):
    assert env.discovery_required


def test_discovery_is_not_required_for_wintest():
    """Nothing produces a discovery for wintest, which serves its own compiler set."""
    assert not Environment.WINTEST.discovery_required


EXECUTION_ONLY = [
    Environment.AARCH64PROD,
    Environment.AARCH64STAGING,
    Environment.PROFILEPROD,
    Environment.PROFILESTAGING,
]


@pytest.mark.parametrize("env", EXECUTION_ONLY)
def test_discovery_is_not_required_for_execution_only_environments(env):
    """The aarch64 and profile environments only run executables sent from other environments."""
    assert env.is_execution_only
    assert not env.discovery_required


@pytest.mark.parametrize("env", [env for env in Environment if env not in EXECUTION_ONLY])
def test_other_environments_are_not_execution_only(env):
    assert not env.is_execution_only


def test_profileprod_keeps_one_host():
    """One host runs one benchmark at a time; the queue scales out beyond it."""
    assert Environment.PROFILEPROD.is_prod
    assert Environment.PROFILEPROD.min_instances == 1


def test_prod_keeps_three_hosts():
    assert Environment.PROD.min_instances == 3


@pytest.mark.parametrize("env", [Environment.GPU, Environment.WINPROD, Environment.AARCH64PROD])
def test_other_prod_environments_keep_two_hosts(env):
    assert env.min_instances == 2


def test_profilestaging_can_scale_to_zero():
    assert Environment.PROFILESTAGING.min_instances == 0


@pytest.mark.parametrize("env", [Environment.PROFILEPROD, Environment.PROFILESTAGING])
def test_profile_environments_deploy_blue_green_from_their_own_branch(env):
    assert env.supports_blue_green
    assert env.version_key == f"version/{env.value}"


@pytest.mark.parametrize("env", [Environment.RUNNER, Environment.GPU_RUNNER, Environment.WINRUNNER])
def test_discovery_is_not_required_for_runners(env):
    assert not env.discovery_required
    assert env.is_runner


def test_winrunner_is_windows_so_it_looks_for_zip_builds():
    assert Environment.WINRUNNER.is_windows
    assert Environment.WINRUNNER.version_key == "version/winrunner"


def test_winrunner_does_not_keep_builds():
    assert not Environment.WINRUNNER.keep_builds


def test_prod_promotes_discovery_from_staging_then_beta():
    assert Environment.PROD.discovery_sources == [Environment.STAGING, Environment.BETA]


def test_winprod_promotes_discovery_from_winstaging():
    assert Environment.WINPROD.discovery_sources == [Environment.WINSTAGING]


@pytest.mark.parametrize("env", [Environment.STAGING, Environment.BETA, Environment.WINSTAGING, Environment.GPU])
def test_environments_discovery_runs_against_have_no_sources(env):
    assert env.discovery_sources == []
