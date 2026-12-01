from __future__ import annotations

import datetime
import json
import logging
import os
import sys
from pathlib import Path
from typing import Any, BinaryIO

import boto3
import click
from botocore.config import Config as BotoConfig

from lib.ce_utils import are_you_sure
from lib.cli import cli
from lib.quickbench_import import (
    DryRunWriter,
    Importer,
    LocalWriter,
    Progress,
    S3Writer,
    Writer,
    file_sha256,
    parse_s3_url,
    summarise,
)
from lib.quickbench_perf_fix import PerfFixer, PerfFixReport

DEFAULT_DEST = "s3://storage.godbolt.org/bench/qb/"
DEFAULT_PROGRESS_FILE = "quickbench-import-progress.jsonl"


@cli.group()
def quickbench():
    """Quick Bench migration commands."""


def _s3_client(concurrency: int) -> Any:
    # Not "standard" mode: its retry quota is shared across the client, so a burst of SlowDown on 64 threads empties
    # it and later errors aren't retried at all. That would abort the run, and a resume re-reads the whole dump.
    config = BotoConfig(max_pool_connections=concurrency, retries={"max_attempts": 10, "mode": "legacy"})
    return boto3.client("s3", config=config)


def _open_dump(dump: str, client: Any) -> tuple[BinaryIO, int]:
    if dump.startswith("s3://"):
        bucket, key = parse_s3_url(dump)
        response = client.get_object(Bucket=bucket, Key=key)
        return response["Body"], int(response["ContentLength"])
    return open(dump, "rb"), os.path.getsize(dump)


def _writer_for(dest: str, dry_run: bool, client: Any) -> Writer:
    if dry_run:
        return DryRunWriter()
    if dest.startswith("s3://"):
        bucket, prefix = parse_s3_url(dest)
        if prefix and not prefix.endswith("/"):
            prefix += "/"
        return S3Writer(client, bucket, prefix)
    return LocalWriter(Path(dest))


def _run_with_progress_bar(
    importer: Importer, source: BinaryIO, dump: str, expected_sha256: str | None, size: int
) -> dict[str, Any]:
    # Per-bucket log lines would break up the bar; they still show with --debug, and when stderr isn't a terminal.
    logger = logging.getLogger("lib.quickbench_import")
    if logger.getEffectiveLevel() > logging.DEBUG:
        logger.setLevel(logging.WARNING)
    with click.progressbar(length=size, label="Reading dump", file=sys.stderr, show_eta=True) as bar:
        return importer.run(source, os.path.basename(dump), expected_sha256, dump_bytes=size, on_read=bar.update)


@quickbench.command(name="import")
@click.argument("dump")
@click.option(
    "--dest",
    default=DEFAULT_DEST,
    show_default=True,
    help="Where to write: an s3://bucket/prefix/ URL or a local directory.",
)
@click.option("--dry-run", is_flag=True, help="Read and convert everything, write nothing, print the manifest.")
@click.option("--concurrency", default=64, show_default=True, type=click.IntRange(1, 512), help="Parallel writes.")
@click.option(
    "--progress-file",
    default=DEFAULT_PROGRESS_FILE,
    show_default=True,
    type=click.Path(dir_okay=False, path_type=Path),
    help="Records finished bucket directories; a re-run with the same file skips them.",
)
@click.option("--restart", is_flag=True, help="Discard an existing progress file and import everything again.")
@click.option("--expected-sha256", help="Fail before writing the manifest unless the dump has this SHA-256.")
@click.option("--yes", is_flag=True, help="Don't ask before writing to S3.")
def quickbench_import(
    dump: str,
    dest: str,
    dry_run: bool,
    concurrency: int,
    progress_file: Path,
    restart: bool,
    expected_sha256: str | None,
    yes: bool,
):
    """Import the Quick Bench dump DUMP (a .tar.xz path or s3:// URL) as per-id objects under --dest.

    Writes <sha1>.json.gz and <sha1>.perf.gz for every id Quick Bench could load, then manifest.json.
    See docs/quickbench_import.md.
    """
    client = _s3_client(concurrency)
    if expected_sha256 and not dump.startswith("s3://"):
        # Hashing the compressed file locally takes seconds; finding out after 1.76M PUTs takes rather longer.
        actual = file_sha256(dump)
        if actual != expected_sha256.strip().lower():
            raise click.ClickException(f"{dump} has sha256 {actual}, expected {expected_sha256}")
    writer = _writer_for(dest, dry_run, client)
    destination = writer.describe()
    if isinstance(writer, S3Writer) and not yes and not are_you_sure(f"import {dump} to {destination}"):
        return
    source, size = _open_dump(dump, client)
    migrated_at = datetime.datetime.now(tz=datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    progress = None
    if not dry_run:
        if restart:
            progress_file.unlink(missing_ok=True)
        header = {"dump": os.path.basename(dump), "dumpBytes": size, "dest": destination}
        progress = Progress(progress_file, header, migrated_at)
        if progress.done:
            done_count = len(progress.done)
            click.echo(f"Resuming: {done_count} bucket directories already done, per {progress_file}")
    importer = Importer(writer, migrated_at, progress=progress, concurrency=concurrency)
    try:
        if sys.stderr.isatty():
            manifest = _run_with_progress_bar(importer, source, dump, expected_sha256, size)
        else:
            manifest = importer.run(source, os.path.basename(dump), expected_sha256, dump_bytes=size)
    finally:
        source.close()
    if dry_run:
        click.echo(json.dumps(manifest, indent=2))
    click.echo(summarise(manifest))


def _perf_fix_progress(report: PerfFixReport) -> None:
    click.echo(f"Listed {report.listed} perf objects, checked {report.checked}...", err=True)


@quickbench.command(name="fix-perf")
@click.option(
    "--dest",
    default=DEFAULT_DEST,
    show_default=True,
    help="The s3://bucket/prefix/ the import wrote to.",
)
@click.option("--apply", is_flag=True, help="Rewrite and delete. Without it, only count what would change.")
@click.option("--concurrency", default=32, show_default=True, type=click.IntRange(1, 256), help="Parallel requests.")
@click.option(
    "--report",
    default="quickbench-header-only-perf.txt",
    show_default=True,
    type=click.Path(dir_okay=False, path_type=Path),
    help="Where to list the sha1 of every header-only perf object found.",
)
@click.option("--yes", is_flag=True, help="Don't ask before writing to S3.")
def quickbench_fix_perf(dest: str, apply: bool, concurrency: int, report: Path, yes: bool):
    """Drop stored perf objects that hold only Quick Bench's per-function header lines.

    For each, sets hasPerf to false in <sha1>.json.gz and deletes <sha1>.perf.gz, matching what the importer now
    writes. A dry run unless --apply is given. See docs/quickbench_import.md.
    """
    bucket, prefix = parse_s3_url(dest)
    if prefix and not prefix.endswith("/"):
        prefix += "/"
    if apply and not yes and not are_you_sure(f"rewrite header-only perf objects under s3://{bucket}/{prefix}"):
        return
    fixer = PerfFixer(_s3_client(concurrency), bucket, prefix, apply=apply, concurrency=concurrency)
    result = fixer.run(on_progress=_perf_fix_progress)
    report.write_text("".join(f"{sha1}\n" for sha1 in result.header_only))
    header_only = len(result.header_only)
    click.echo(
        f"{result.listed} perf objects: {result.too_big} too big to be header-only, {result.checked} checked, "
        f"{header_only} header-only (listed in {report})."
    )
    if apply:
        click.echo(f"Rewrote {result.fixed} core objects ({result.already_fixed} already said hasPerf false).")
    if result.failed:
        failed = ", ".join(result.failed[:20])
        raise click.ClickException(f"{len(result.failed)} failed: {failed}")
