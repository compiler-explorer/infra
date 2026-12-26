from __future__ import annotations

import click

from lib.clangd_catalogue import BUCKET, publish_catalogue
from lib.cli import cli


@cli.group()
def clangd():
    """Commands for the clangd hosts."""


@clangd.command(name="publish-catalogue")
@click.option("--dry-run", is_flag=True, help="Fetch and check the lists without uploading them")
def clangd_publish_catalogue(dry_run: bool):
    """Copy the public compiler and library lists to where the clangd hosts can read them."""
    action = "Would publish" if dry_run else "Published"
    for key, count in publish_catalogue(dry_run=dry_run).items():
        print(f"{action} {count} entries to s3://{BUCKET}/{key!r}")
