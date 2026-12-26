from __future__ import annotations

from pathlib import Path

import click

from lib.clangd_catalogue import BUCKET, publish_catalogue, save_catalogue
from lib.cli import cli


@cli.group()
def clangd():
    """Commands for the clangd hosts."""


@clangd.command(name="publish-catalogue")
@click.option("--version", help="Release to publish the lists of, such as gh-12345 (default: what prod runs)")
@click.option("--dry-run", is_flag=True, help="Fetch and check the lists without uploading them")
@click.option(
    "--output",
    type=click.Path(file_okay=False, path_type=Path),
    help="Save the lists in this directory instead of uploading them",
)
def clangd_publish_catalogue(version: str | None, dry_run: bool, output: Path | None):
    """Put the compiler and library lists of a release where the clangd hosts can read them."""
    if output:
        for path, count in save_catalogue(output, version).items():
            print(f"Saved {count} entries to {path}")
        return
    action = "Would publish" if dry_run else "Published"
    for key, count in publish_catalogue(version, dry_run).items():
        print(f"{action} {count} entries to s3://{BUCKET}/{key!r}")
