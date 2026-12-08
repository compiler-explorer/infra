from __future__ import annotations

import gzip
import hashlib
import io
import json
import lzma
import re
import tarfile
import threading
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from lib.quickbench_import import (
    DryRunWriter,
    IdFile,
    Importer,
    LocalWriter,
    Progress,
    QuickBenchImportError,
    S3Writer,
    Stats,
    StoredObject,
    build_objects,
    estimated_runtime_seconds,
    parse_s3_url,
    perf_has_annotation,
    quick_bench_id,
    runtime_bucket,
    unwrap_code,
)

MIGRATED_AT = "2026-12-01T00:00:00Z"
MTIME = 1_600_000_000  # 2020-09-13T12:26:40Z
SHA_A = "97" + "a" * 38
SHA_B = "97" + "b" * 38
SHA_C = "98" + "c" * 38
SHA_D = "98" + "d" * 38

V2_WRAPPED = (
    "#include <benchmark/benchmark.h>\nstatic void F(benchmark::State& s) { for (auto _ : s) {} }\nBENCHMARK(F);"
    "\n\nstatic void Noop(benchmark::State& state) {\n  for (auto _ : state) benchmark::DoNotOptimize(0);\n}\n"
    "BENCHMARK(Noop);\nBENCHMARK_MAIN();"
)
OPT = json.dumps({"protocolVersion": 5, "compiler": "clang-17.0", "optim": "3", "cppVersion": "c++20"})
OUT = json.dumps({
    "context": {},
    "benchmarks": [
        {"name": "F", "iterations": 1000, "real_time": 2.0, "time_unit": "ms"},
        {"name": "Noop", "iterations": 10, "real_time": 1.0, "time_unit": "ns"},
    ],
})


def add_file(tar: tarfile.TarFile, name: str, data: bytes, mtime: int = MTIME) -> None:
    info = tarfile.TarInfo(name)
    info.size = len(data)
    info.mtime = mtime
    tar.addfile(info, io.BytesIO(data))


def add_dir(tar: tarfile.TarFile, name: str) -> None:
    info = tarfile.TarInfo(name)
    info.type = tarfile.DIRTYPE
    tar.addfile(info)


def make_dump(entries: list[tuple[str, bytes | None]]) -> bytes:
    """A .tar.xz with the given members in order; None data makes a directory."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:xz") as tar:
        for name, data in entries:
            if data is None:
                add_dir(tar, name)
            else:
                add_file(tar, name, data)
    return buffer.getvalue()


def id_files(
    sha: str, *, perf: bytes | None = b"perf text", out: bytes | None = None
) -> list[tuple[str, bytes | None]]:
    prefix = f"data/{sha[:2]}/{sha}"
    entries: list[tuple[str, bytes | None]] = [
        (f"{prefix}.cpp", V2_WRAPPED.encode()),
        (f"{prefix}.func", b"F\nNoop\n"),
        (f"{prefix}.opt", OPT.encode()),
    ]
    if out is not None:
        entries.append((f"{prefix}.out", out))
    if perf is not None:
        entries.append((f"{prefix}.perf", perf))
    return entries


def standard_dump() -> bytes:
    return make_dump([
        ("data", None),
        ("data/97", None),
        *id_files(SHA_A, out=OUT.encode()),
        *id_files(SHA_B, out=None),
        (f"data/97/{SHA_B}.cont", b"f" * 64),
        ("data/97/.nfs000000001", b""),
        ("data/98", None),
        *id_files(SHA_C, out=OUT.encode(), perf=b""),
        (f"data/98/{SHA_D}.out", None),
        *id_files(SHA_D, out=None),
    ])


def read_gz_json(path: Path) -> dict:
    return json.loads(gzip.decompress(path.read_bytes()))


class RecordingWriter:
    def __init__(self, fail_on: str | None = None):
        self.objects: dict[str, StoredObject] = {}
        self._fail_on = fail_on
        self._lock = threading.Lock()

    def put(self, obj: StoredObject) -> None:
        if self._fail_on and obj.name.startswith(self._fail_on):
            raise OSError("boom")
        with self._lock:
            self.objects[obj.name] = obj

    def describe(self) -> str:
        return "recording"


def test_quick_bench_id_matches_the_documented_example():
    # The example link from the adoption doc, decoded the way CE's decodeQuickBenchId does.
    sha = "630d398cbd8e8c9d76bd3fb17ede3b77abe4302e"
    assert quick_bench_id(sha) == "Yw05jL2OjJ12vT_xft47d6vkMC4"


def test_unwrap_code_strips_each_wrapper():
    body = "static void F(benchmark::State& s) {}\nBENCHMARK(F);"
    v1 = (
        "#include <benchmark/benchmark_api.h>\n"
        + body
        + "\n\nstatic void Noop(benchmark::State& state) {\n  while (state.KeepRunning());\n}\nBENCHMARK(Noop);"
        + "\nBENCHMARK_MAIN()"
    )
    noop = "\n\nstatic void Noop(benchmark::State& state) {\n  for (auto _ : state) benchmark::DoNotOptimize(0);\n}"
    v2 = "#include <benchmark/benchmark.h>\n" + body + noop + "\nBENCHMARK(Noop);\nBENCHMARK_MAIN()"
    v3 = "#include <benchmark/benchmark.h>\n" + body + noop + "\nBENCHMARK(Noop);\nBENCHMARK_MAIN();"
    assert unwrap_code(v1) == body
    assert unwrap_code(v2) == body
    assert unwrap_code(v3) == body
    assert unwrap_code(body) == body


def test_estimated_runtime_sums_iterations_times_real_time():
    assert estimated_runtime_seconds(json.loads(OUT)) == pytest.approx(2.0 + 1e-8)
    assert estimated_runtime_seconds({"benchmarks": [{"iterations": "x", "real_time": 1}]}) == 0
    assert estimated_runtime_seconds({}) == 0


@pytest.mark.parametrize(("seconds", "bucket"), [(0.5, "<1s"), (19.9, "10-20s"), (20, "20-60s"), (500, ">=120s")])
def test_runtime_bucket(seconds, bucket):
    assert runtime_bucket(seconds) == bucket


def test_build_objects_writes_core_and_perf():
    stats = Stats()
    files = {
        "cpp": IdFile(V2_WRAPPED.encode(), MTIME),
        "opt": IdFile(OPT.encode(), MTIME),
        "out": IdFile(OUT.encode(), MTIME),
        "func": IdFile(b"F\nNoop\n", MTIME),
        "perf": IdFile(b"perf text", MTIME),
    }
    objects = build_objects(SHA_A, files, MIGRATED_AT, stats)

    assert [o.name for o in objects] == [f"{SHA_A}.json.gz", f"{SHA_A}.perf.gz"]
    assert all(o.content_encoding == "gzip" for o in objects)
    core = json.loads(gzip.decompress(objects[0].body))
    assert core["id"] == quick_bench_id(SHA_A)
    assert core["protocolVersion"] == 5
    assert core["options"] == json.loads(OPT)
    assert core["code"] == "static void F(benchmark::State& s) { for (auto _ : s) {} }\nBENCHMARK(F);"
    assert core["result"] == json.loads(OUT)
    assert core["func"] == ["F", "Noop"]
    assert core["ranAt"] == "2020-09-13T12:26:40Z"
    assert core["migratedAt"] == MIGRATED_AT
    assert gzip.decompress(objects[1].body) == b"perf text"
    assert stats.get("written", "ids") == 1
    assert stats.get("written", "perf") == 1
    assert stats.get("compiler", "clang-17.0") == 1
    assert stats.get("perfByYear", "2020") == 1
    assert stats.get("estimatedRuntime", "1-5s") == 1


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        (b"", False),
        (b"-----------\n-----------\n", False),
        (b"----------- BM_Variant\n----------- BM_Primitive\n", False),
        (b"\r\n \t\n", False),
        # CE's JavaScript doesn't strip "\r", so to CE (and here) that's an annotation.
        (b"----------- BM_x\r\n", True),
        (b"\x1f\n", True),
        (b"----------- BM_x\n  12.50 \xe2\x94\x82  mov eax, 1\n", True),
        (b"perf text", True),
    ],
)
def test_perf_has_annotation(data, expected):
    assert perf_has_annotation(data) is expected


def test_build_objects_treats_header_only_perf_as_none():
    stats = Stats()
    files = {
        "cpp": IdFile(b"x", MTIME),
        "opt": IdFile(OPT.encode(), MTIME),
        "out": IdFile(OUT.encode(), MTIME),
        "perf": IdFile(b"----------- F\n----------- Noop\n", MTIME),
    }
    objects = build_objects(SHA_A, files, MIGRATED_AT, stats)

    assert [o.name for o in objects] == [f"{SHA_A}.json.gz"]
    assert json.loads(gzip.decompress(objects[0].body))["hasPerf"] is False
    assert stats.get("ignored", "header-only-perf") == 1
    assert stats.get("written", "perf") == 0


def test_build_objects_is_deterministic():
    files = {"cpp": IdFile(b"x", MTIME), "opt": IdFile(OPT.encode(), MTIME), "out": IdFile(OUT.encode(), MTIME)}
    assert build_objects(SHA_A, files, MIGRATED_AT, Stats()) == build_objects(SHA_A, files, MIGRATED_AT, Stats())


@pytest.mark.parametrize(
    ("files", "reason"),
    [
        ({"cpp": b"x", "opt": OPT.encode()}, "no-out"),
        ({"cpp": b"x", "opt": OPT.encode(), "out": b""}, "empty-out"),
        ({"opt": OPT.encode(), "out": OUT.encode()}, "no-cpp"),
        ({"cpp": b"x", "opt": b"not json", "out": OUT.encode()}, "bad-opt"),
        ({"cpp": b"x", "opt": b"[1]", "out": OUT.encode()}, "bad-opt"),
        ({"cpp": b"x", "opt": OPT.encode(), "out": b'{"benchmarks": [NaN]}'}, "bad-out"),
        ({"cpp": b"x", "opt": OPT.encode(), "out": b'{"benchmarks": [{"real_time": 1e400}]}'}, "non-finite-number"),
    ],
)
def test_build_objects_skips_what_quick_bench_could_not_load(files, reason):
    stats = Stats()
    objects = build_objects(SHA_A, {k: IdFile(v, MTIME) for k, v in files.items()}, MIGRATED_AT, stats)
    assert objects == []
    assert stats.get("skippedIds", reason) == 1
    assert stats.get("written", "ids") == 0


def test_build_objects_replaces_invalid_utf8_and_counts_it():
    stats = Stats()
    files = {"cpp": IdFile(b"caf\xe9", MTIME), "opt": IdFile(OPT.encode(), MTIME), "out": IdFile(OUT.encode(), MTIME)}
    core = json.loads(gzip.decompress(build_objects(SHA_A, files, MIGRATED_AT, stats)[0].body))
    assert core["code"] == "caf�"
    assert stats.get("invalidUtf8", "cpp") == 1


def test_import_to_local_directory(tmp_path):
    dest = tmp_path / "out"
    manifest = Importer(LocalWriter(dest), MIGRATED_AT, concurrency=4).run(io.BytesIO(standard_dump()), "dump.tar.xz")

    assert sorted(p.name for p in dest.iterdir()) == sorted([
        f"{SHA_A}.json.gz",
        f"{SHA_A}.perf.gz",
        f"{SHA_C}.json.gz",
        "manifest.json",
    ])
    assert read_gz_json(dest / f"{SHA_A}.json.gz")["func"] == ["F", "Noop"]
    assert json.loads((dest / "manifest.json").read_text()) == manifest
    assert manifest["written"]["ids"] == 2
    assert manifest["written"]["perf"] == 1
    assert manifest["skippedIds"] == {"no-out": 2}
    assert manifest["ignored"] == {
        "directory": 3,
        "empty-perf": 1,
        "junk-name": 1,
        "not-a-file": 1,
        "runner-leftover": 1,
    }
    assert manifest["buckets"] == {"imported": 2, "resumed": 0}
    assert manifest["migratedAt"] == MIGRATED_AT


def test_manifest_records_the_dump_sha256():
    dump = standard_dump()
    manifest = Importer(DryRunWriter(), MIGRATED_AT).run(io.BytesIO(dump), "dump.tar.xz")

    assert manifest["dump"] == {"name": "dump.tar.xz", "sha256": hashlib.sha256(dump).hexdigest(), "bytes": len(dump)}


def test_dry_run_writes_nothing(tmp_path):
    manifest = Importer(DryRunWriter(), MIGRATED_AT).run(io.BytesIO(standard_dump()), "dump.tar.xz")
    assert manifest["written"]["ids"] == 2
    assert list(tmp_path.iterdir()) == []


def test_import_rejects_a_tar_that_revisits_a_directory():
    dump = make_dump([*id_files(SHA_A, out=OUT.encode()), *id_files(SHA_C, out=OUT.encode()), *id_files(SHA_B)])
    with pytest.raises(QuickBenchImportError, match="appears twice"):
        Importer(DryRunWriter(), MIGRATED_AT).run(io.BytesIO(dump), "dump.tar.xz")


def test_import_rejects_a_corrupt_dump():
    dump = standard_dump()
    corrupt = dump[:100] + bytes(b ^ 0xFF for b in dump[100:200]) + dump[200:]
    with pytest.raises((lzma.LZMAError, tarfile.TarError, EOFError)):
        Importer(DryRunWriter(), MIGRATED_AT).run(io.BytesIO(corrupt), "dump.tar.xz")


def test_failed_write_aborts_without_recording_the_bucket(tmp_path):
    progress = Progress(tmp_path / "progress.jsonl", {"dump": "d"}, MIGRATED_AT)
    writer = RecordingWriter(fail_on=SHA_C)
    with pytest.raises(QuickBenchImportError, match="a write failed"):
        Importer(writer, MIGRATED_AT, progress=progress, concurrency=2).run(io.BytesIO(standard_dump()), "d")
    assert set(progress.done) == {"data/97"}
    assert "manifest.json" not in writer.objects


class HeldWriter(RecordingWriter):
    """Holds SHA_A's writes until the importer has seen SHA_C's write fail."""

    def __init__(self) -> None:
        super().__init__(fail_on=SHA_C)
        self.failure_seen = threading.Event()

    def put(self, obj: StoredObject) -> None:
        if obj.name.startswith(SHA_A):
            assert self.failure_seen.wait(timeout=30)
        super().put(obj)


class FailureSignallingImporter(Importer):
    def __init__(self, writer: HeldWriter, *args, **kwargs) -> None:
        super().__init__(writer, *args, **kwargs)
        self._held_writer = writer

    def _on_imported(self, job, future) -> None:
        super()._on_imported(job, future)
        if not future.cancelled() and future.exception() is not None:
            self._held_writer.failure_seen.set()


def test_bucket_finishing_after_another_bucket_fails_is_still_recorded(tmp_path):
    # data/97's last write lands only after data/98's write has failed. All of data/97 was written, so it must be
    # recorded, or a resume rewrites it.
    progress = Progress(tmp_path / "progress.jsonl", {"dump": "d"}, MIGRATED_AT)
    writer = HeldWriter()
    with pytest.raises(QuickBenchImportError, match="a write failed"):
        FailureSignallingImporter(writer, MIGRATED_AT, progress=progress, concurrency=4).run(
            io.BytesIO(standard_dump()), "d"
        )
    assert f"{SHA_A}.json.gz" in writer.objects
    assert set(progress.done) == {"data/97"}
    assert set(Progress(tmp_path / "progress.jsonl", {"dump": "d"}, MIGRATED_AT).done) == {"data/97"}


def test_resume_skips_finished_buckets_and_totals_match(tmp_path):
    dump = standard_dump()
    full = Importer(RecordingWriter(), MIGRATED_AT).run(io.BytesIO(dump), "d")

    path = tmp_path / "progress.jsonl"
    with pytest.raises(QuickBenchImportError):
        Importer(RecordingWriter(fail_on=SHA_C), MIGRATED_AT, progress=Progress(path, {"dump": "d"}, MIGRATED_AT)).run(
            io.BytesIO(dump), "d"
        )

    resumed_progress = Progress(path, {"dump": "d"}, "2027-01-01T00:00:00Z")
    assert resumed_progress.migrated_at == MIGRATED_AT
    writer = RecordingWriter()
    resumed = Importer(writer, "2027-01-01T00:00:00Z", progress=resumed_progress).run(io.BytesIO(dump), "d")

    assert sorted(writer.objects) == [f"{SHA_C}.json.gz", "manifest.json"]
    assert resumed["buckets"] == {"imported": 1, "resumed": 1}
    for key in ("written", "skippedIds", "ignored", "compiler", "protocolVersion", "migratedAt", "dump"):
        assert resumed[key] == full[key]


def test_progress_refuses_a_different_import(tmp_path):
    path = tmp_path / "progress.jsonl"
    Progress(path, {"dump": "a", "dest": "x"}, MIGRATED_AT)
    with pytest.raises(QuickBenchImportError, match="dump differ"):
        Progress(path, {"dump": "b", "dest": "x"}, MIGRATED_AT)


def test_progress_ignores_a_truncated_last_line(tmp_path):
    path = tmp_path / "progress.jsonl"
    progress = Progress(path, {"dump": "a"}, MIGRATED_AT)
    progress.record("data/97", Stats({"written": {"ids": 3}}))
    with path.open("a") as f:
        f.write('{"dir": "data/98", "sta')

    reloaded = Progress(path, {"dump": "a"}, MIGRATED_AT)
    assert set(reloaded.done) == {"data/97"}
    reloaded.record("data/99", Stats())
    assert set(Progress(path, {"dump": "a"}, MIGRATED_AT).done) == {"data/97", "data/99"}


def test_s3_writer_sets_content_encoding_only_when_compressed():
    client = MagicMock()
    writer = S3Writer(client, "storage.godbolt.org", "bench/qb/")
    writer.put(StoredObject("x.json.gz", b"body", "application/json", "gzip"))
    writer.put(StoredObject("manifest.json", b"{}", "application/json", None))

    first, second = client.put_object.call_args_list
    assert first.kwargs == {
        "Bucket": "storage.godbolt.org",
        "Key": "bench/qb/x.json.gz",
        "Body": b"body",
        "ContentType": "application/json",
        "ContentEncoding": "gzip",
    }
    assert "ContentEncoding" not in second.kwargs
    assert writer.describe() == "s3://storage.godbolt.org/bench/qb/"


def test_parse_s3_url():
    assert parse_s3_url("s3://bucket/some/prefix/") == ("bucket", "some/prefix/")
    assert parse_s3_url("s3://bucket") == ("bucket", "")
    with pytest.raises(ValueError):
        parse_s3_url("/local/path")


def test_build_objects_replaces_lone_surrogates_in_json():
    stats = Stats()
    opt = b'{"protocolVersion": 5, "compiler": "clang-17.0\\ud800"}'
    files = {"cpp": IdFile(b"x", MTIME), "opt": IdFile(opt, MTIME), "out": IdFile(OUT.encode(), MTIME)}
    core = json.loads(gzip.decompress(build_objects(SHA_A, files, MIGRATED_AT, stats)[0].body))
    assert core["options"]["compiler"] == "clang-17.0?"
    assert stats.get("invalidUtf8", "json") == 1


def test_import_ignores_bucket_directories_outside_data_and_links():
    dump = io.BytesIO()
    with tarfile.open(fileobj=dump, mode="w:xz") as tar:
        for name, data in id_files(SHA_A, out=OUT.encode()):
            assert data is not None
            add_file(tar, name, data)
        for name, data in id_files(SHA_B, out=OUT.encode()):
            assert data is not None
            add_file(tar, name.replace("data/", "old/"), data)
        link = tarfile.TarInfo(f"data/98/{SHA_C}.out")
        link.type = tarfile.LNKTYPE
        link.linkname = f"data/97/{SHA_A}.out"
        tar.addfile(link)
    manifest = Importer(DryRunWriter(), MIGRATED_AT).run(io.BytesIO(dump.getvalue()), "d")
    assert manifest["written"]["ids"] == 1
    assert manifest["ignored"]["outside-bucket"] == 5
    assert manifest["ignored"]["link"] == 1


def test_import_checks_the_expected_sha256():
    dump = standard_dump()
    writer = RecordingWriter()
    with pytest.raises(QuickBenchImportError, match="expected"):
        Importer(writer, MIGRATED_AT).run(io.BytesIO(dump), "d", expected_sha256="0" * 64)
    assert "manifest.json" not in writer.objects
    good = hashlib.sha256(dump).hexdigest().upper()
    assert Importer(DryRunWriter(), MIGRATED_AT).run(io.BytesIO(dump), "d", expected_sha256=good)["written"]["ids"] == 2


def test_failure_recording_a_bucket_fails_the_run(tmp_path):
    progress = Progress(tmp_path / "progress.jsonl", {"dump": "d"}, MIGRATED_AT)
    with patch.object(progress, "record", side_effect=OSError("disk full")):
        with pytest.raises(OSError, match="disk full"):
            Importer(RecordingWriter(), MIGRATED_AT, progress=progress).run(io.BytesIO(standard_dump()), "d")


def test_progress_with_a_broken_header_says_so(tmp_path):
    path = tmp_path / "progress.jsonl"
    path.write_text('{"dump": "a", "dumpB')
    with pytest.raises(QuickBenchImportError, match="no readable header"):
        Progress(path, {"dump": "a"}, MIGRATED_AT)


def test_progress_log_reports_share_of_dump_read(caplog):
    dump = standard_dump()
    with caplog.at_level("INFO", logger="lib.quickbench_import"):
        Importer(DryRunWriter(), MIGRATED_AT).run(io.BytesIO(dump), "d", dump_bytes=len(dump))
    # Buckets finish on worker threads, so either may be counted first.
    assert re.search(r"\[[12]/256\] data/97: would write 1 ids, skipped 1 unloadable", caplog.text)
    assert "% of dump read" in caplog.text


def test_core_records_has_perf_and_last_requested_at():
    files = {
        "cpp": IdFile(b"x", MTIME + 60),
        "opt": IdFile(OPT.encode(), MTIME),
        "out": IdFile(OUT.encode(), MTIME),
        "perf": IdFile(b"", MTIME),
    }
    core = json.loads(gzip.decompress(build_objects(SHA_A, files, MIGRATED_AT, Stats())[0].body))
    assert core["hasPerf"] is False
    assert core["lastRequestedAt"] == "2020-09-13T12:27:40Z"


def test_out_with_invalid_utf8_is_kept_as_qb_did():
    stats = Stats()
    out = b'{"benchmarks": [{"name": "F", "label": "\xff"}]}'
    files = {"cpp": IdFile(b"x", MTIME), "opt": IdFile(OPT.encode(), MTIME), "out": IdFile(out, MTIME)}
    core = json.loads(gzip.decompress(build_objects(SHA_A, files, MIGRATED_AT, stats)[0].body))
    assert core["result"]["benchmarks"][0]["label"] == "\ufffd"
    assert stats.get("invalidUtf8", "out") == 1


def test_skipped_ids_with_a_result_are_named():
    stats = Stats()
    files = {"cpp": IdFile(b"x", MTIME), "opt": IdFile(b"nope", MTIME), "out": IdFile(OUT.encode(), MTIME)}
    build_objects(SHA_A, files, MIGRATED_AT, stats)
    build_objects(SHA_B, {"cpp": IdFile(b"x", MTIME), "opt": IdFile(OPT.encode(), MTIME)}, MIGRATED_AT, stats)
    assert stats.to_json()["skippedWithResult"] == {f"{SHA_A}:bad-opt": 1}


def test_an_id_that_breaks_conversion_is_skipped_not_fatal():
    bad_out = json.dumps({"benchmarks": [{"iterations": 1, "real_time": 1, "time_unit": []}]}).encode()
    dump = make_dump([*id_files(SHA_A, out=bad_out), *id_files(SHA_B, out=OUT.encode())])
    manifest = Importer(DryRunWriter(), MIGRATED_AT).run(io.BytesIO(dump), "d")
    assert manifest["written"]["ids"] == 1
    assert manifest["skippedIds"] == {"error": 1}
    assert manifest["skippedWithResult"] == {f"{SHA_A}:error": 1}


def test_a_dump_with_no_bucket_directories_fails():
    dump = make_dump([("other/file.txt", b"hello")])
    writer = RecordingWriter()
    with pytest.raises(QuickBenchImportError, match="no data/<xx>/ directories"):
        Importer(writer, MIGRATED_AT).run(io.BytesIO(dump), "d")
    assert writer.objects == {}
