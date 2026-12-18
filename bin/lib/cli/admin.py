from __future__ import annotations

import datetime
import sys
from collections.abc import Callable

import click
from botocore.exceptions import ClientError

from lib import ami_cleanup
from lib.amazon import ec2_client
from lib.cli import cli
from lib.instance import AdminInstance
from lib.ssh import exec_remote_to_stdout, find_aws_cli, run_remote_shell


@cli.group()
def admin():
    """
    Administrative instance commands
    """


_SSM_HELP = "Connect over AWS Session Manager (by instance id) instead of ssh to the public IP"


@admin.command(name="login")
@click.option("--mosh/--ssh", help="Use mosh to connect (direct path only; not with --ssm)")
@click.option("--ssm", is_flag=True, help=_SSM_HELP)
@click.option(
    "-i",
    "--identity-file",
    envvar="CE_ADMIN_SSH_KEY",
    show_envvar=True,
    type=click.Path(exists=True, dir_okay=False),
    help="Private key to log in with",
)
def admin_login(mosh: bool, ssm: bool, identity_file: str | None):
    """Log in to the administrative instance."""
    if ssm and mosh:
        raise click.UsageError("--mosh cannot run over Session Manager; drop --ssm to use mosh")
    try:
        if ssm:
            # Fail on a missing aws CLI before looking anything up.
            find_aws_cli()
        run_remote_shell(AdminInstance.instance(), use_mosh=mosh, identity_file=identity_file, use_ssm=ssm)
    except RuntimeError as e:
        raise click.ClickException(str(e)) from e


@admin.command(name="exec")
@click.argument("command", nargs=-1)
def admin_exec(command: list[str]):
    """Execute a command on the admin instance."""
    exec_remote_to_stdout(AdminInstance.instance(), command)


@admin.command(name="info")
def admin_info():
    """Shows address of the admin instance."""
    click.echo(f"Admin instance is at: {AdminInstance.instance().address}")


_GONE_ERROR_CODES = {"InvalidAMIID.Unavailable", "InvalidAMIID.NotFound", "InvalidSnapshot.NotFound"}


def delete_ignoring_failures(what: str, delete: Callable[..., object], in_use_ok: bool = False, **kwargs: str) -> int:
    """Runs a deletion, tolerating already-gone errors; returns the number of failures (0 or 1).

    A persistent per-item failure must not abort the whole run (the cron would then wedge
    at the same point every day), so failures are reported to stderr and counted instead.
    in_use_ok treats InvalidSnapshot.InUse as benign: right after a deregister_image the
    snapshot delete can transiently see the AMI as still registered; the next run's orphan
    sweep mops it up, so it shouldn't fail the run (and mail) in the meantime."""
    try:
        delete(**kwargs)
    except ClientError as e:
        code = e.response["Error"]["Code"]
        if code in _GONE_ERROR_CODES:
            return 0
        if in_use_ok and code == "InvalidSnapshot.InUse":
            click.echo(f"Skipping {what}: still in use; a later orphan sweep will retry")
            return 0
        click.echo(f"Failed to remove {what}: {e}", err=True)
        return 1
    return 0


@admin.command(name="cleanup")
@click.option(
    "--dry-run/--no-dry-run",
    default=True,
    show_default=True,
    help="print what would be deleted without deleting anything",
)
@click.option(
    "--min-age-days",
    default=ami_cleanup.DEFAULT_MINIMUM_AGE_DAYS,
    show_default=True,
    help="never delete AMIs younger than this",
)
def admin_cleanup(dry_run: bool, min_age_days: int):
    """Runs a bunch of cleanup tasks: old opted-in AMIs, then orphaned snapshots.

    Only AMIs tagged AmiCleanup=auto are considered for deregistration; see
    https://github.com/compiler-explorer/infra/issues/2220 for the policy.
    """
    would = "Would remove" if dry_run else "Removing"
    failures = 0

    click.echo("Finding image ids referenced by launch templates and instances...")
    referenced = ami_cleanup.find_referenced_image_ids(ec2_client)
    click.echo(f"Found {len(referenced)} referenced image ids")
    tf_mentioned = ami_cleanup.find_terraform_mentioned_image_ids()
    click.echo(f"Found {len(tf_mentioned)} image ids mentioned in terraform source")
    images = [ami_cleanup.ami_info_from_image(image) for image in ami_cleanup.describe_own_images(ec2_client)]
    plan = ami_cleanup.plan_ami_cleanup(
        images,
        referenced,
        now=datetime.datetime.now(datetime.UTC),
        minimum_age_days=min_age_days,
        terraform_mentioned_image_ids=tf_mentioned,
    )
    for image_id, reason in sorted(plan.kept.items()):
        click.echo(f"Keeping {image_id}: {reason}")
    total_gb = 0
    for image in plan.to_delete:
        click.echo(
            f"{would} {image.image_id} ({image.name}, {image.creation_date:%Y-%m-%d}, {image.size_gb} GB, "
            f"snapshots: {', '.join(image.snapshot_ids) or 'none'})"
        )
        total_gb += image.size_gb
        if not dry_run:
            if delete_ignoring_failures(image.image_id, ec2_client.deregister_image, ImageId=image.image_id):
                failures += 1
                continue  # a registered AMI's snapshots can't be deleted; don't compound the failure
            for snapshot_id in image.snapshot_ids:
                failures += delete_ignoring_failures(
                    snapshot_id, ec2_client.delete_snapshot, in_use_ok=True, SnapshotId=snapshot_id
                )
    not_opted_in = len(images) - len(plan.to_delete) - len(plan.kept)
    click.echo(
        f"AMI summary: {len(plan.to_delete)} removed ({total_gb} GB of snapshots), "
        f"{len(plan.kept)} kept, {not_opted_in} not opted in (no {ami_cleanup.CLEANUP_TAG_KEY} tag)"
        f"{' [dry run: nothing deleted]' if dry_run else ''}"
    )

    snapshots_in_use = set()
    click.echo("Listing AMIs to find in-use snapshots")
    for raw_image in ami_cleanup.describe_own_images(ec2_client):
        for mapping in raw_image["BlockDeviceMappings"]:
            if "Ebs" in mapping and "SnapshotId" in mapping["Ebs"]:
                snapshots_in_use.add(mapping["Ebs"]["SnapshotId"])
    click.echo(f"Found {len(snapshots_in_use)} snapshots in use")
    click.echo("Listing snapshots...")
    paginator = ec2_client.get_paginator("describe_snapshots")
    for page in paginator.paginate(OwnerIds=["self"]):
        for snapshot in page["Snapshots"]:
            snapshot_id = snapshot["SnapshotId"]
            if ami_cleanup.is_backup_snapshot(snapshot) or snapshot_id in snapshots_in_use:
                continue
            if ami_cleanup.is_recent_snapshot(
                snapshot, datetime.datetime.now(datetime.UTC), minimum_age=datetime.timedelta(days=1)
            ):
                continue  # may belong to an in-flight CreateImage (packer can run at any time)
            if not ami_cleanup.is_ami_debris_snapshot(snapshot):
                click.echo(f"Keeping unreferenced snapshot {snapshot_id}: not AMI debris, assumed deliberate")
                continue
            click.echo(f"{would} orphaned snapshot {snapshot_id}")
            if not dry_run:
                failures += delete_ignoring_failures(snapshot_id, ec2_client.delete_snapshot, SnapshotId=snapshot_id)
    if failures:
        click.echo(f"{failures} deletions failed", err=True)
        sys.exit(1)
    click.echo("done")
