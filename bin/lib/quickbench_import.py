"""Import the Quick Bench dump into per-id objects (compiler-explorer#9728).

The dump is a tar of QB's `/data/<xx>/<sha1>.{cpp,opt,out,perf,func}` files, compressed as one xz block, so it can
only be read front to back. One streaming pass buffers a bucket directory at a time (the tar keeps each directory
together), turns every loadable id into a gzipped core JSON object and, when it has one, a gzipped perf annotation, and
writes them with bounded concurrency. A manifest of counts is written last. See docs/quickbench_import.md.
"""

from __future__ import annotations

import base64
import contextlib
import datetime
import gzip
import hashlib
import json
import logging
import os
import posixpath
import re
import tarfile
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import Any, BinaryIO, Protocol, cast

_LOGGER = logging.getLogger(__name__)

MANIFEST_NAME = "manifest.json"
MANIFEST_VERSION = 1
# data/00 to data/ff; only used for progress reporting.
EXPECTED_BUCKETS = 256

_BUCKET_DIR_RE = re.compile(r"^(?:\./)?data/[0-9a-f]{2}$")
_ID_FILE_RE = re.compile(r"^(?P<sha>[0-9a-f]{40})\.(?P<ext>[a-z]+)$")

# What QB read for an id. Only cpp, opt and out were required: its reload() failed without any of them.
_ID_EXTS = frozenset({"cpp", "opt", "out", "perf", "func"})
# Written by run-docker while a container ran, and not always cleaned up by kill-docker. Never read by QB.
_RUNNER_LEFTOVER_EXTS = frozenset({"cont", "cid", "lock"})
_REQUIRED_EXTS = ("out", "cpp", "opt")

# Quick Bench's three wrappers, as in its unwrapCode (and CE's lib/quick-bench/source.ts).
_PREFIX_V1 = "#include <benchmark/benchmark_api.h>\n"
_SUFFIX_V1 = "\n\nstatic void Noop(benchmark::State& state) {\n  while (state.KeepRunning());\n}\nBENCHMARK(Noop);\nBENCHMARK_MAIN()"
_PREFIX_V2 = "#include <benchmark/benchmark.h>\n"
_NOOP_V2 = "\n\nstatic void Noop(benchmark::State& state) {\n  for (auto _ : state) benchmark::DoNotOptimize(0);\n}\nBENCHMARK(Noop);"
_SUFFIX_V2 = _NOOP_V2 + "\nBENCHMARK_MAIN()"
_SUFFIX_V3 = _NOOP_V2 + "\nBENCHMARK_MAIN();"

# QB wrote a header line per benchmark function ("----------- BM_name") even when perf annotated nothing. CE's
# /api/qb/:id/perf reads the same lines as no annotation (isEmptyPerfAnnotation in lib/handlers/quick-bench.ts).
# Written to match that JavaScript exactly, since the two must agree: lines split on "\n" alone, JS's "." (anything but
# a line terminator) and JS's "\s".
_PERF_HEADER_RE = re.compile(r"-+( [^\n\r\u2028\u2029]*)?")
_PERF_BLANK_RE = re.compile(r"[\t\n\v\f\r \u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000\ufeff]*")

_TIME_UNIT_SECONDS = {"ns": 1e-9, "us": 1e-6, "ms": 1e-3, "s": 1.0}
# Upper bounds in seconds; CE's prod execution timeout is 20 s, QB's was 60 to 120 s.
_RUNTIME_BUCKETS = ((1, "<1s"), (5, "1-5s"), (10, "5-10s"), (20, "10-20s"), (60, "20-60s"), (120, "60-120s"))


class QuickBenchImportError(RuntimeError):
    pass


def quick_bench_id(sha1hex: str) -> str:
    """The 27-character link id QB handed out for a stored SHA-1: base64 with / as - and + as _, padding dropped."""
    encoded = base64.b64encode(bytes.fromhex(sha1hex)).decode("ascii")
    return encoded.rstrip("=").translate(str.maketrans("/+", "-_"))


def unwrap_code(code: str) -> str:
    """Strips QB's wrappers from a stored .cpp file, in the same order and with the same tests as QB's unwrapCode."""
    if code.startswith(_PREFIX_V1):
        code = code[len(_PREFIX_V1) :]
    if code.endswith(_SUFFIX_V1):
        code = code[: -len(_SUFFIX_V1)]
    if code.startswith(_PREFIX_V2):
        code = code[len(_PREFIX_V2) :]
    if code.endswith(_SUFFIX_V2):
        code = code[: -len(_SUFFIX_V2)]
    if code.endswith(_SUFFIX_V3):
        code = code[: -len(_SUFFIX_V3)]
    return code


def estimated_runtime_seconds(result: dict[str, Any]) -> float:
    """Sum of iterations x real_time over a Google Benchmark result: the measured time only, so a lower bound."""
    total = 0.0
    benchmarks = result.get("benchmarks")
    if not isinstance(benchmarks, list):
        return total
    for bench in benchmarks:
        if not isinstance(bench, dict):
            continue
        iterations = bench.get("iterations")
        real_time = bench.get("real_time")
        unit = _TIME_UNIT_SECONDS.get(bench.get("time_unit", "ns"))
        if isinstance(iterations, int | float) and isinstance(real_time, int | float) and unit is not None:
            total += iterations * real_time * unit
    return total


def perf_has_annotation(data: bytes) -> bool:
    """Whether a .perf file holds an annotation, rather than nothing or only QB's per-function header lines."""
    text = data.decode("utf-8", errors="replace")
    return not all(_PERF_BLANK_RE.fullmatch(line) or _PERF_HEADER_RE.fullmatch(line) for line in text.split("\n"))


def runtime_bucket(seconds: float) -> str:
    for bound, label in _RUNTIME_BUCKETS:
        if seconds < bound:
            return label
    return ">=120s"


def benchmark_count_bucket(count: int) -> str:
    if count <= 10:
        return str(count)
    if count <= 20:
        return "11-20"
    if count <= 50:
        return "21-50"
    return ">50"


class Stats:
    """Named counters that merge and round-trip through JSON, so a resumed run can add up earlier buckets."""

    def __init__(self, counters: dict[str, dict[str, int]] | None = None):
        self.counters: dict[str, Counter[str]] = {name: Counter(values) for name, values in (counters or {}).items()}

    def add(self, category: str, key: str, amount: int = 1) -> None:
        self.counters.setdefault(category, Counter())[key] += amount

    def merge(self, other: Stats) -> None:
        for name, values in other.counters.items():
            self.counters.setdefault(name, Counter()).update(values)

    def get(self, category: str, key: str) -> int:
        return self.counters.get(category, Counter())[key]

    def to_json(self) -> dict[str, dict[str, int]]:
        return {name: dict(sorted(values.items())) for name, values in sorted(self.counters.items())}


@dataclass(frozen=True)
class IdFile:
    data: bytes
    mtime: int


@dataclass(frozen=True)
class StoredObject:
    name: str
    body: bytes
    content_type: str
    content_encoding: str | None


def _reject_constant(name: str) -> Any:
    # NaN and Infinity aren't JSON, and a browser's JSON.parse would choke on them.
    raise ValueError(f"non-standard JSON constant {name}")


def _parse_json_object(data: bytes, stats: Stats, what: str) -> dict[str, Any] | None:
    # Decoded leniently first, as QB's fs.readFile(..., 'utf8') did: a stray byte in a benchmark label didn't stop
    # the link loading there.
    text = _text(data, stats, what)
    try:
        parsed = json.loads(text, parse_constant=_reject_constant)
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _text(data: bytes, stats: Stats, what: str) -> str:
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        stats.add("invalidUtf8", what)
        return data.decode("utf-8", errors="replace")


def _gzip(data: bytes) -> bytes:
    # mtime=0 keeps the bytes identical across runs.
    # -6 rather than -9: about 5x faster for objects about 5% bigger, and CPU is the limit on the admin node.
    return gzip.compress(data, compresslevel=6, mtime=0)


def _iso(timestamp: int) -> str:
    return datetime.datetime.fromtimestamp(timestamp, tz=datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def skip_id(sha1hex: str, files: dict[str, IdFile], reason: str, stats: Stats) -> None:
    """Counts a skipped id, and names it when it had a result: those are the ones someone might have linked to."""
    stats.add("skippedIds", reason)
    out = files.get("out")
    if out and out.data:
        stats.add("skippedWithResult", f"{sha1hex}:{reason}")


def build_objects(sha1hex: str, files: dict[str, IdFile], migrated_at: str, stats: Stats) -> list[StoredObject]:
    """The objects to write for one id, or none if QB could never have loaded it. Counts what it decides in stats."""
    for ext in _REQUIRED_EXTS:
        if ext not in files:
            skip_id(sha1hex, files, f"no-{ext}", stats)
            return []
        if not files[ext].data:
            skip_id(sha1hex, files, f"empty-{ext}", stats)
            return []
    options = _parse_json_object(files["opt"].data, stats, "opt")
    if options is None:
        skip_id(sha1hex, files, "bad-opt", stats)
        return []
    result = _parse_json_object(files["out"].data, stats, "out")
    if result is None:
        skip_id(sha1hex, files, "bad-out", stats)
        return []
    perf = files.get("perf")
    has_perf = bool(perf and perf_has_annotation(perf.data))

    ran_at = _iso(files["out"].mtime)
    core: dict[str, Any] = {
        "id": quick_bench_id(sha1hex),
        "protocolVersion": options.get("protocolVersion"),
        "options": options,
        "code": unwrap_code(_text(files["cpp"].data, stats, "cpp")),
        "result": result,
    }
    func = files.get("func")
    if func and func.data:
        core["func"] = _text(func.data, stats, "func").splitlines()
    core["hasPerf"] = has_perf
    core["ranAt"] = ran_at
    # QB rewrote .cpp/.opt/.func on every Run, cached or not, so this is when someone last pressed Run.
    core["lastRequestedAt"] = _iso(files["cpp"].mtime)
    core["migratedAt"] = migrated_at

    try:
        # allow_nan=False also catches overflows like 1e400, which parse to inf without passing parse_constant.
        core_json = json.dumps(core, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    except ValueError:
        skip_id(sha1hex, files, "non-finite-number", stats)
        return []
    try:
        core_bytes = core_json.encode("utf-8")
    except UnicodeEncodeError:
        # A lone surrogate escape (\ud800) in the JSON, which Node's JSON.stringify writes for broken strings.
        stats.add("invalidUtf8", "json")
        core_bytes = core_json.encode("utf-8", errors="replace")
    core_body = _gzip(core_bytes)
    objects = [StoredObject(f"{sha1hex}.json.gz", core_body, "application/json", "gzip")]
    perf_body = _gzip(perf.data) if perf and has_perf else None
    if perf_body:
        objects.append(StoredObject(f"{sha1hex}.perf.gz", perf_body, "text/plain; charset=utf-8", "gzip"))
    elif perf:
        stats.add("ignored", "empty-perf" if not perf.data else "header-only-perf")

    protocol = str(options.get("protocolVersion", "none"))
    compiler = options.get("compiler")
    year = ran_at[:4]
    stats.add("written", "ids")
    stats.add("written", "coreBytes", len(core_body))
    if perf_body:
        stats.add("written", "perf")
        stats.add("written", "perfBytes", len(perf_body))
        stats.add("perfByProtocolVersion", protocol)
        stats.add("perfByYear", year)
    stats.add("protocolVersion", protocol)
    stats.add("compiler", compiler if isinstance(compiler, str) else "none")
    stats.add("optim", str(options.get("optim", "none")))
    stats.add("year", year)
    benchmarks = result.get("benchmarks")
    stats.add("benchmarksPerResult", benchmark_count_bucket(len(benchmarks) if isinstance(benchmarks, list) else 0))
    stats.add("estimatedRuntime", runtime_bucket(estimated_runtime_seconds(result)))
    return objects


class Writer(Protocol):
    def put(self, obj: StoredObject) -> None: ...

    def describe(self) -> str: ...


class S3Writer:
    def __init__(self, client: Any, bucket: str, prefix: str):
        self._client = client
        self._bucket = bucket
        self._prefix = prefix

    def put(self, obj: StoredObject) -> None:
        extra = {"ContentEncoding": obj.content_encoding} if obj.content_encoding else {}
        self._client.put_object(
            Bucket=self._bucket,
            Key=self._prefix + obj.name,
            Body=obj.body,
            ContentType=obj.content_type,
            **extra,
        )

    def describe(self) -> str:
        return f"s3://{self._bucket}/{self._prefix}"


class LocalWriter:
    def __init__(self, root: Path):
        self._root = root
        root.mkdir(parents=True, exist_ok=True)

    def put(self, obj: StoredObject) -> None:
        path = self._root / obj.name
        temp = path.with_name(path.name + ".tmp")
        temp.write_bytes(obj.body)
        os.replace(temp, path)

    def describe(self) -> str:
        return str(self._root.resolve())


class DryRunWriter:
    def put(self, obj: StoredObject) -> None:
        pass

    def describe(self) -> str:
        return "dry run"


class Progress:
    """Records each finished bucket directory and its stats as a JSON line, so an interrupted import can resume."""

    def __init__(self, path: Path, header: dict[str, Any], migrated_at: str):
        self._path = path
        self._lock = threading.Lock()
        self.done: dict[str, Stats] = {}
        if path.exists():
            lines = path.read_text(encoding="utf-8").splitlines()
            try:
                saved = json.loads(lines[0])
            except (IndexError, ValueError) as error:
                raise QuickBenchImportError(f"{path} has no readable header; use --restart to discard it") from error
            mismatched = ", ".join(key for key, value in header.items() if saved.get(key) != value)
            if mismatched:
                raise QuickBenchImportError(
                    f"{path} is from a different import ({mismatched} differ); use --restart to discard it"
                )
            self.migrated_at: str = saved["migratedAt"]
            for line in lines[1:]:
                # A line cut short by a crash is a bucket that wasn't recorded, so it is redone.
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue
                self.done[entry["dir"]] = Stats(entry["stats"])
        else:
            self.migrated_at = migrated_at
            self._append({**header, "migratedAt": migrated_at})

    def record(self, directory: str, stats: Stats) -> None:
        with self._lock:
            self._append({"dir": directory, "stats": stats.to_json()})
            self.done[directory] = stats

    def _append(self, entry: dict[str, Any]) -> None:
        with self._path.open("a", encoding="utf-8") as f:
            # A crash can leave a line without its newline; start afresh so the next entry isn't glued onto it.
            if f.tell() and not self._ends_with_newline():
                f.write("\n")
            f.write(json.dumps(entry, separators=(",", ":")) + "\n")
            f.flush()
            os.fsync(f.fileno())

    def _ends_with_newline(self) -> bool:
        with self._path.open("rb") as f:
            f.seek(-1, os.SEEK_END)
            return f.read(1) == b"\n"


class HashingReader:
    """Passes reads through, hashing and counting the bytes, so the dump's SHA-256 comes from the same pass."""

    def __init__(self, raw: BinaryIO, on_read: Callable[[int], None] | None = None):
        self._raw = raw
        self._on_read = on_read
        self.sha256 = hashlib.sha256()
        self.bytes_read = 0

    def read(self, size: int = -1) -> bytes:
        data = self._raw.read(size)
        self.sha256.update(data)
        self.bytes_read += len(data)
        if self._on_read:
            self._on_read(len(data))
        return data

    def drain(self) -> None:
        while self.read(1 << 20):
            pass


@dataclass
class _BucketJob:
    directory: str
    stats: Stats
    remaining: int


@dataclass
class _Pending:
    finished: list[_BucketJob] = field(default_factory=list)
    error: BaseException | None = None


class Importer:
    def __init__(self, writer: Writer, migrated_at: str, progress: Progress | None = None, concurrency: int = 64):
        self._writer = writer
        self._migrated_at = progress.migrated_at if progress else migrated_at
        self._progress = progress
        self._concurrency = concurrency
        self._lock = threading.Lock()
        self._slots = threading.BoundedSemaphore(concurrency * 4)
        self._pending = _Pending()
        self._finished = Stats()
        self._finished_buckets = 0
        self._resumed_buckets = 0
        self._started = time.monotonic()
        self._reader: HashingReader | None = None
        self._dump_bytes: int | None = None
        self._verb = "would write" if isinstance(writer, DryRunWriter) else "wrote"

    @property
    def migrated_at(self) -> str:
        return self._migrated_at

    def run(
        self,
        source: BinaryIO,
        dump_name: str,
        expected_sha256: str | None = None,
        dump_bytes: int | None = None,
        on_read: Callable[[int], None] | None = None,
    ) -> dict[str, Any]:
        """Imports the whole dump, writes the manifest last, and returns it.

        tarfile stops at the end-of-archive marker, so the xz footer is never checked; expected_sha256 is the check
        that the whole file is the one intended. A mismatch fails the run before the manifest is written.
        """
        started_at = _iso(int(datetime.datetime.now(tz=datetime.UTC).timestamp()))
        reader = HashingReader(source, on_read)
        self._reader = reader
        self._dump_bytes = dump_bytes
        global_stats = Stats()
        done = dict(self._progress.done) if self._progress else {}
        self._resumed_buckets = len(done)
        self._started = time.monotonic()
        with ThreadPoolExecutor(max_workers=self._concurrency) as executor:
            try:
                with tarfile.open(fileobj=cast(BinaryIO, reader), mode="r|xz") as tar:
                    self._stream(tar, executor, global_stats, done)
            except BaseException:
                with self._lock:
                    self._pending.error = self._pending.error or QuickBenchImportError("import aborted")
                executor.shutdown(wait=True, cancel_futures=True)
                # Buckets that were wholly written before the failure needn't be redone. If recording fails as
                # well, they are redone on resume; the original error is the one to report.
                with contextlib.suppress(OSError):
                    self._record_finished()
                raise
        self._record_finished()
        self._raise_if_failed()
        reader.drain()
        sha256 = reader.sha256.hexdigest()
        if not done and not self._finished_buckets:
            raise QuickBenchImportError("found no data/<xx>/ directories in the dump; is it the right file?")
        if expected_sha256 and sha256 != expected_sha256.strip().lower():
            raise QuickBenchImportError(f"dump sha256 is {sha256}, expected {expected_sha256}")

        total = Stats()
        total.merge(global_stats)
        for stats in done.values():
            total.merge(stats)
        total.merge(self._finished)
        manifest = {
            "manifestVersion": MANIFEST_VERSION,
            "dump": {"name": dump_name, "sha256": sha256, "bytes": reader.bytes_read},
            "startedAt": started_at,
            "finishedAt": _iso(int(datetime.datetime.now(tz=datetime.UTC).timestamp())),
            "migratedAt": self._migrated_at,
            "buckets": {"imported": self._finished_buckets, "resumed": len(done)},
            **total.to_json(),
        }
        self._writer.put(
            StoredObject(MANIFEST_NAME, (json.dumps(manifest, indent=2) + "\n").encode(), "application/json", None)
        )
        return manifest

    def _stream(
        self, tar: tarfile.TarFile, executor: ThreadPoolExecutor, global_stats: Stats, done: dict[str, Stats]
    ) -> None:
        seen: set[str] = set()
        current: str | None = None
        bucket_stats = Stats()
        files: dict[str, dict[str, IdFile]] = {}
        for member in tar:
            self._record_finished()
            self._raise_if_failed()
            name = member.name.rstrip("/")
            directory, base = posixpath.split(name)
            # Only data/<xx>/: a stray <xx> directory elsewhere would write over the same flat keys.
            if not _BUCKET_DIR_RE.match(directory):
                global_stats.add("ignored", "directory" if member.isdir() else "outside-bucket")
                continue
            if directory != current:
                if directory in seen:
                    raise QuickBenchImportError(f"{directory} appears twice in the tar; the importer needs it grouped")
                if current is not None and current not in done:
                    self._flush(executor, current, files, bucket_stats)
                seen.add(directory)
                current = directory
                bucket_stats = Stats()
                files = {}
            if directory in done:
                continue
            self._add_member(tar, member, directory, base, files, bucket_stats)
        if current is not None and current not in done:
            self._flush(executor, current, files, bucket_stats)

    @staticmethod
    def _add_member(
        tar: tarfile.TarFile,
        member: tarfile.TarInfo,
        directory: str,
        base: str,
        files: dict[str, dict[str, IdFile]],
        stats: Stats,
    ) -> None:
        match = _ID_FILE_RE.match(base)
        if not match:
            stats.add("ignored", "junk-name")
            return
        sha, ext = match["sha"], match["ext"]
        if ext in _RUNNER_LEFTOVER_EXTS:
            stats.add("ignored", "runner-leftover")
            return
        if ext not in _ID_EXTS:
            stats.add("ignored", "unknown-extension")
            return
        if member.islnk() or member.issym():
            # Not expected in the dump; counted apart so the manifest would show it rather than more no-out skips.
            stats.add("ignored", "link")
            return
        if not member.isfile():
            stats.add("ignored", "not-a-file")
            return
        if sha[:2] != posixpath.basename(directory):
            stats.add("ignored", "wrong-bucket")
            return
        extracted = tar.extractfile(member)
        assert extracted is not None
        id_files = files.setdefault(sha, {})
        if ext in id_files:
            stats.add("ignored", "duplicate-member")
        id_files[ext] = IdFile(extracted.read(), int(member.mtime))

    def _flush(
        self, executor: ThreadPoolExecutor, directory: str, files: dict[str, dict[str, IdFile]], stats: Stats
    ) -> None:
        job = _BucketJob(directory, stats, len(files))
        if not files:
            self._complete(job)
            return
        for sha in sorted(files):
            self._raise_if_failed()
            self._submit(executor, job, sha, files[sha])

    def _submit(self, executor: ThreadPoolExecutor, job: _BucketJob, sha: str, id_files: dict[str, IdFile]) -> None:
        self._slots.acquire()
        try:
            future = executor.submit(self._import_id, sha, id_files)
        except BaseException:
            self._slots.release()
            raise
        future.add_done_callback(partial(self._on_imported, job))

    def _import_id(self, sha: str, id_files: dict[str, IdFile]) -> Stats:
        # Runs on a worker thread, so parsing and gzip overlap with the PUTs.
        stats = Stats()
        try:
            objects = build_objects(sha, id_files, self._migrated_at, stats)
        except (TypeError, ValueError, KeyError, AttributeError, RecursionError, OverflowError) as error:
            # Odd data in one id shouldn't stop the import, nor every resume after it, at the same place.
            _LOGGER.warning("%s: skipped after %s: %s", sha, type(error).__name__, error)
            stats = Stats()
            skip_id(sha, id_files, "error", stats)
            return stats
        for obj in objects:
            self._writer.put(obj)
        return stats

    def _on_imported(self, job: _BucketJob, future: Future[Stats]) -> None:
        self._slots.release()
        if future.cancelled():
            return
        error = future.exception()
        with self._lock:
            if error is not None:
                self._pending.error = self._pending.error or error
                return
            job.stats.merge(future.result())
            job.remaining -= 1
            # Every id in the bucket was written, so it is finished even if another bucket has already failed; it
            # is recorded on the abort path, and isn't redone on resume.
            if job.remaining == 0:
                # Recorded on the main thread: concurrent.futures only logs a done-callback's exceptions.
                self._pending.finished.append(job)

    def _complete(self, job: _BucketJob) -> None:
        if self._progress:
            self._progress.record(job.directory, job.stats)
        with self._lock:
            self._finished.merge(job.stats)
            self._finished_buckets += 1
            buckets_done = self._finished_buckets + self._resumed_buckets
        elapsed = time.monotonic() - self._started
        _LOGGER.info(
            "[%d/%d] %s: %s %d ids, skipped %d unloadable, %s",
            buckets_done,
            EXPECTED_BUCKETS,
            job.directory,
            self._verb,
            job.stats.get("written", "ids"),
            sum(job.stats.counters.get("skippedIds", Counter()).values()),
            self._timing(elapsed),
        )

    def _timing(self, elapsed: float) -> str:
        """Elapsed time, plus the share of the compressed dump read and an ETA when its size is known."""
        minutes = elapsed / 60
        read = self._reader.bytes_read if self._reader else 0
        if not self._dump_bytes or not read:
            return f"{minutes:.1f} min elapsed"
        fraction = min(read / self._dump_bytes, 1.0)
        remaining = (elapsed / fraction - elapsed) / 60
        percent = fraction * 100
        return f"{percent:.1f}% of dump read, {minutes:.1f} min elapsed, about {remaining:.0f} min to go"

    def _record_finished(self) -> None:
        while True:
            # One at a time, so a failed record leaves the rest queued for the next call.
            with self._lock:
                if not self._pending.finished:
                    return
                job = self._pending.finished.pop(0)
            self._complete(job)

    def _raise_if_failed(self) -> None:
        with self._lock:
            error = self._pending.error
        if error is not None:
            raise QuickBenchImportError(f"a write failed: {error}") from error


def file_sha256(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(1 << 20):
            digest.update(chunk)
    return digest.hexdigest()


def parse_s3_url(url: str) -> tuple[str, str]:
    """Splits s3://bucket/prefix into its bucket and key; the key keeps any trailing slash."""
    if not url.startswith("s3://"):
        raise ValueError(f"not an s3:// URL: {url}")
    bucket, _, key = url[len("s3://") :].partition("/")
    if not bucket:
        raise ValueError(f"no bucket in {url}")
    return bucket, key


def summarise(manifest: dict[str, Any], categories: Iterable[str] = ("written", "skippedIds", "ignored")) -> str:
    lines = [f"dump sha256 {manifest['dump']['sha256']} ({manifest['dump']['bytes']} bytes)"]
    for category in categories:
        values = manifest.get(category, {})
        lines.append(f"{category}: " + (", ".join(f"{k}={v}" for k, v in values.items()) or "none"))
    return "\n".join(lines)
