"""Planning and applying Terraform changes without a maintainer's own machine."""

from __future__ import annotations

import sys

import click

from lib.cli import cli
from lib.terraform_build import build_output, start_build, wait_for_build


@cli.group()
def terraform():
    """Plan and apply the main Terraform root in CodeBuild. See terraform/README.md."""


def _run(plan_id: str | None) -> None:
    build_id = start_build(plan_id)
    click.echo(f"Started {build_id}, logged to /ce/terraform")
    build = wait_for_build(build_id)
    click.echo(build_output(build))
    status = build["buildStatus"]
    click.echo(f"{build_id}: {status}")
    sys.exit(0 if status == "SUCCEEDED" else 1)


@terraform.command(name="plan")
def terraform_plan():
    """Plan what is on main, and save the plan for an hour."""
    _run(None)


@terraform.command(name="apply")
@click.argument("plan_id")
def terraform_apply(plan_id: str):
    """Apply exactly the plan that `ce terraform plan` saved as PLAN_ID."""
    _run(plan_id)
