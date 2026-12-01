"""Drop the header-only perf annotations the first Quick Bench import stored (compiler-explorer#9733).

That import counted any non-empty `.perf` file as an annotation, but QB wrote a `----------- BM_name` line per
benchmark function even when perf caught nothing. About a tenth of the stored `<sha1>.perf.gz` objects hold nothing
else, and their core objects say `hasPerf: true`. This finds them, sets `hasPerf` to false in the core object and
deletes the perf object, which is what the fixed importer would have written. See docs/quickbench_import.md.
"""

from __future__ import annotations

import gzip
import json
import logging
import threading
from collections.abc import Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from functools import partial
from typing import Any

from lib.quickbench_import import perf_has_annotation

_LOGGER = logging.getLogger(__name__)

# Header-only objects are a few hundred bytes gzipped; anything this big holds a real annotation, so isn't fetched.
MAX_HEADER_ONLY_BYTES = 16 * 1024

_PERF_SUFFIX = ".perf.gz"
_HAS_PERF_TRUE = b'"hasPerf":true'
_HAS_PERF_FALSE = b'"hasPerf":false'


class CoreRewriteError(RuntimeError):
    pass


def core_without_perf(core_gz: bytes) -> bytes | None:
    """The core object with `hasPerf` set to false, or None if it already is.

    Only those bytes change, rather than the JSON being written again. Inside a JSON string every quote is escaped, so
    `"hasPerf":true` can only be a key, but `options` or `result` could hold one of their own: hence the check that
    there's exactly one, and the top-level value read from the parsed JSON.
    """
    core = gzip.decompress(core_gz)
    has_perf = json.loads(core).get("hasPerf")
    if has_perf is False:
        return None
    count = core.count(_HAS_PERF_TRUE)
    if has_perf is not True or count != 1:
        raise CoreRewriteError(f"expected one hasPerf key set true, found hasPerf {has_perf} and {count} true")
    # mtime=0 and level 6, as the importer wrote them.
    return gzip.compress(core.replace(_HAS_PERF_TRUE, _HAS_PERF_FALSE), compresslevel=6, mtime=0)


@dataclass
class PerfFixReport:
    listed: int = 0
    too_big: int = 0
    checked: int = 0
    header_only: list[str] = field(default_factory=list)
    fixed: int = 0
    already_fixed: int = 0
    failed: list[str] = field(default_factory=list)


class PerfFixer:
    def __init__(self, client: Any, bucket: str, prefix: str, *, apply: bool, concurrency: int = 32):
        self._client = client
        self._bucket = bucket
        self._prefix = prefix
        self._apply = apply
        self._concurrency = concurrency
        self._lock = threading.Lock()

    def perf_objects(self) -> Iterator[tuple[str, int]]:
        """Every stored perf object, as (sha1, gzipped size)."""
        paginator = self._client.get_paginator("list_objects_v2")
        for page in paginator.paginate(Bucket=self._bucket, Prefix=self._prefix):
            for obj in page.get("Contents", []):
                name = obj["Key"][len(self._prefix) :]
                if name.endswith(_PERF_SUFFIX) and "/" not in name:
                    yield name[: -len(_PERF_SUFFIX)], int(obj["Size"])

    def run(self, on_progress: Callable[[PerfFixReport], None] | None = None) -> PerfFixReport:
        report = PerfFixReport()
        # A few checks queued per thread, no more: listing is far faster than checking, and queueing all ~700k would
        # take over a gigabyte and leave nothing for Ctrl-C to cancel.
        slots = threading.BoundedSemaphore(self._concurrency * 4)
        pool = ThreadPoolExecutor(self._concurrency)
        try:
            for sha1, size in self.perf_objects():
                report.listed += 1
                if on_progress and report.listed % 10000 == 0:
                    on_progress(report)
                if size > MAX_HEADER_ONLY_BYTES:
                    report.too_big += 1
                    continue
                slots.acquire()
                future = pool.submit(self._check, sha1, report)
                future.add_done_callback(partial(self._finished, slots, sha1, report))
        except BaseException:
            pool.shutdown(wait=True, cancel_futures=True)
            raise
        pool.shutdown(wait=True)
        report.header_only.sort()
        report.failed.sort()
        return report

    def _finished(self, slots: threading.BoundedSemaphore, sha1: str, report: PerfFixReport, future: Future) -> None:
        slots.release()
        if future.cancelled():
            return
        # Any failure, so one bad object or dropped stream can't stop the rest; each is reported by name.
        error = future.exception()
        if error is not None:
            _LOGGER.error("Failed on %s: %r", sha1, error)
            with self._lock:
                report.failed.append(sha1)

    def _get(self, name: str) -> bytes:
        return self._client.get_object(Bucket=self._bucket, Key=self._prefix + name)["Body"].read()

    def _check(self, sha1: str, report: PerfFixReport) -> None:
        perf = gzip.decompress(self._get(f"{sha1}{_PERF_SUFFIX}"))
        header_only = not perf_has_annotation(perf)
        with self._lock:
            report.checked += 1
            if header_only:
                report.header_only.append(sha1)
        if header_only and self._apply:
            self._fix(sha1, report)

    def _fix(self, sha1: str, report: PerfFixReport) -> None:
        # The core object first: if the delete then fails, CE still serves the header-only perf as a 404.
        rewritten = core_without_perf(self._get(f"{sha1}.json.gz"))
        if rewritten is not None:
            self._client.put_object(
                Bucket=self._bucket,
                Key=f"{self._prefix}{sha1}.json.gz",
                Body=rewritten,
                ContentType="application/json",
                ContentEncoding="gzip",
            )
        self._client.delete_object(Bucket=self._bucket, Key=f"{self._prefix}{sha1}{_PERF_SUFFIX}")
        with self._lock:
            if rewritten is None:
                report.already_fixed += 1
            else:
                report.fixed += 1
