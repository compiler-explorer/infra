from __future__ import annotations

import datetime
import os
import sys
from collections.abc import Callable

import click
from botocore.exceptions import BotoCoreError, ClientError

from lib import ami_cleanup
from lib.admin_run import (
    LOG_GROUP,
    AdminRequest,
    announce,
    ask_for_approval,
    caller_name,
    is_agent,
    start_command,
    wait_for_approval,
    wait_for_command,
)
from lib.amazon import ec2_client
from lib.cli import cli
from lib.instance import AdminInstance
from lib.ssh import (
    exec_ssm_to_stdout,
    find_aws_cli,
    public_key_for,
    push_public_key,
    run_ssm_shell,
    run_ssm_tmux,
    ssm_proxy_args,
    ssm_region_for,
)


@cli.group()
def admin():
    """
    Administrative instance commands
    """


def identity_file_option(*flags: str) -> Callable[[Callable], Callable]:
    """The option for choosing the private key used to reach the admin node, under the given flag names."""
    return click.option(
        *flags,
        "identity_file",
        envvar="CE_ADMIN_SSH_KEY",
        show_envvar=True,
        type=click.Path(exists=True, dir_okay=False),
        help="Private key to log in with (default: the first key in your ssh agent)",
    )


@admin.command(name="login")
@identity_file_option("-i", "--identity-file")
@click.option(
    "--tmux/--no-tmux",
    default=False,
    envvar="CE_ADMIN_TMUX",
    show_envvar=True,
    show_default=True,
    help="Attach to the node's tmux session, and reconnect to it whenever the connection drops",
)
def admin_login(identity_file: str | None, tmux: bool):
    """Log in to the administrative instance."""
    try:
        # Fail on a missing aws CLI before looking anything up.
        find_aws_cli()
        if tmux:
            sys.exit(run_ssm_tmux(AdminInstance.instance(), identity_file=identity_file))
        run_ssm_shell(AdminInstance.instance(), identity_file=identity_file)
    except RuntimeError as e:
        raise click.ClickException(str(e)) from e


# No -i here: click would take it from an unseparated remote command, so `exec grep -i FILE` would lose its
# arguments instead of being rejected.
@admin.command(name="exec")
@identity_file_option("--identity-file")
@click.argument("command", nargs=-1)
def admin_exec(identity_file: str | None, command: list[str]):
    """Execute a command on the admin instance."""
    try:
        find_aws_cli()
        exec_ssm_to_stdout(AdminInstance.instance(), command, identity_file=identity_file)
    except RuntimeError as e:
        raise click.ClickException(str(e)) from e


@admin.command(name="run")
@click.option("--reason", help="Why it is needed, shown on Discord. An AI agent has to give one")
@click.argument("command")
def admin_run(reason: str | None, command: str):
    """Run COMMAND on the admin node without ssh, log it, announce it on Discord, and wait for the result.

    COMMAND is a single quoted argument, run by bash as ubuntu in ~/infra. An AI agent's command only runs once
    someone has pressed Approve on Discord. See docs/admin_run.md.
    """
    try:
        request = AdminRequest(command, caller_name(), reason)
        if is_agent(request.who):
            if not reason:
                raise ValueError(f"{request.who} has to give a --reason")
            request_id = ask_for_approval(request)
            click.echo("Asked on Discord. It runs once someone presses Approve there, within the next hour")
            click.echo(f"If this is interrupted, carry on with: ce admin run-result --request {request_id}")
            command_id = wait_for_approval(request_id)
            click.echo("Approved")
        else:
            command_id = start_command(AdminInstance.instance().instance.instance_id, request)
        click.echo(f"Started {command_id}, logged to {LOG_GROUP}")
        click.echo(f"If this is interrupted, carry on with: ce admin run-result {command_id}")
        sys.exit(wait_for_command(command_id))
    except (BotoCoreError, ClientError, RuntimeError, ValueError) as e:
        raise click.ClickException(str(e)) from e


@admin.command(name="run-result")
@click.option("--request", is_flag=True, help="ID is a request for approval, not a command")
@click.argument("id_", metavar="ID")
def admin_run_result(request: bool, id_: str):
    """Wait for an earlier `ce admin run` and show its result."""
    try:
        sys.exit(wait_for_command(wait_for_approval(id_) if request else id_))
    except (BotoCoreError, ClientError, RuntimeError, ValueError) as e:
        raise click.ClickException(str(e)) from e


@admin.command(name="log")
@click.option("--since", default="10m", show_default=True, help="How far back to start, such as 30m, 2h or 1d")
@click.option("--follow/--no-follow", default=True, show_default=True, help="Keep showing new output until Ctrl-C")
def admin_log(since: str, follow: bool):
    """Show the output of `ce admin run` commands, live, and of failed cron jobs.

    This only reads the log. Needs version 2 of the AWS CLI.
    """
    try:
        aws = find_aws_cli()
    except RuntimeError as e:
        raise click.ClickException(str(e)) from e
    args = [aws, "logs", "tail", LOG_GROUP, "--region=us-east-1", "--format=short", f"--since={since}"]
    if follow:
        args.append("--follow")
    os.execvp(aws, args)


@admin.command(name="announce-run", hidden=True)
@click.option("--who", required=True)
@click.option("--reason")
@click.option("--exit-code", type=int)
@click.option("--post", help="The id of the post to edit")
@click.argument("command")
def admin_announce_run(
    who: str,
    reason: str | None,
    exit_code: int | None,
    post: str | None,
    command: str,
):
    """Tell Discord about a command, and print the id of the post.

    `ce admin run` calls this on the admin node, before and after the command.
    """
    try:
        click.echo(announce(AdminRequest(command, who, reason), exit_code, post))
    except RuntimeError as e:
        raise click.ClickException(str(e)) from e


@admin.command(name="ssh-proxy")
@identity_file_option("-i", "--identity-file")
@click.argument("port", default="22")
def admin_ssh_proxy(identity_file: str | None, port: str):
    """ssh ProxyCommand to the admin node over Session Manager, for plain ssh and scp.

    Pushes your key with EC2 Instance Connect, then becomes the Session Manager tunnel. In ~/.ssh/config:

    \b
        Host ce-admin
            User ubuntu
            ProxyCommand /path/to/infra/bin/ce admin ssh-proxy %p
    """
    try:
        aws = find_aws_cli()
        instance = AdminInstance.instance()
        push_public_key(instance, public_key_for(identity_file))
    except RuntimeError as e:
        raise click.ClickException(str(e)) from e
    proxy = ssm_proxy_args(aws, instance.instance.instance_id, ssm_region_for(instance), os.environ["PATH"], port)
    # Nothing may go to stdout before this: it is ssh's connection.
    os.execvp(proxy[0], proxy)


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
