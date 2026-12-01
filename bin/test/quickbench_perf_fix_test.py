from __future__ import annotations

import gzip
import io
import json

import pytest
from botocore.exceptions import ClientError
from lib.quickbench_perf_fix import MAX_HEADER_ONLY_BYTES, CoreRewriteError, PerfFixer, core_without_perf

PREFIX = "bench/qb/"
HEADER_ONLY = "a" * 40
ANNOTATED = "b" * 40
BIG = "c" * 40


def gz(data: bytes) -> bytes:
    return gzip.compress(data, mtime=0)


def core(has_perf: bool, code: str = "int main() {}") -> bytes:
    return gz(json.dumps({"id": "x", "code": code, "hasPerf": has_perf}, separators=(",", ":")).encode())


class FakeS3:
    """Just enough of an S3 client for PerfFixer, over an in-memory dict of key to bytes."""

    def __init__(self, objects: dict[str, bytes], sizes: dict[str, int] | None = None):
        self.objects = dict(objects)
        self.sizes = sizes or {}
        self.puts: list[dict] = []
        self.deletes: list[str] = []

    def get_paginator(self, name: str) -> FakeS3:
        assert name == "list_objects_v2"
        return self

    def paginate(self, Bucket: str, Prefix: str):
        keys = sorted(k for k in self.objects if k.startswith(Prefix))
        yield {"Contents": [{"Key": k, "Size": self.sizes.get(k, len(self.objects[k]))} for k in keys]}

    def get_object(self, Bucket: str, Key: str):
        if Key not in self.objects:
            raise ClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject")
        return {"Body": io.BytesIO(self.objects[Key])}

    def put_object(self, **kwargs):
        self.puts.append(kwargs)
        self.objects[kwargs["Key"]] = kwargs["Body"]

    def delete_object(self, Bucket: str, Key: str):
        self.deletes.append(Key)
        del self.objects[Key]


def fake_store() -> FakeS3:
    return FakeS3(
        {
            f"{PREFIX}{HEADER_ONLY}.json.gz": core(True),
            f"{PREFIX}{HEADER_ONLY}.perf.gz": gz(b"----------- BM_a\n----------- BM_b\n"),
            f"{PREFIX}{ANNOTATED}.json.gz": core(True),
            f"{PREFIX}{ANNOTATED}.perf.gz": gz(b"----------- BM_a\n  12.50 |  mov eax, 1\n"),
            f"{PREFIX}{BIG}.json.gz": core(True),
            f"{PREFIX}{BIG}.perf.gz": gz(b"-- not fetched"),
            f"{PREFIX}manifest.json": b"{}",
        },
        sizes={f"{PREFIX}{BIG}.perf.gz": MAX_HEADER_ONLY_BYTES + 1},
    )


def test_core_without_perf_changes_only_the_flag():
    code = 'printf("\\"hasPerf\\":true");'
    rewritten = core_without_perf(core(True, code))
    assert rewritten is not None
    parsed = json.loads(gzip.decompress(rewritten))
    assert parsed["hasPerf"] is False
    assert parsed["code"] == code


def test_core_without_perf_leaves_an_already_fixed_core():
    assert core_without_perf(core(False)) is None


def test_core_without_perf_refuses_a_core_with_no_flag():
    with pytest.raises(CoreRewriteError, match="expected one hasPerf key"):
        core_without_perf(gz(b'{"id":"x"}'))


def test_core_without_perf_leaves_a_nested_key_alone():
    assert core_without_perf(gz(b'{"options":{"hasPerf":true},"hasPerf":false}')) is None
    with pytest.raises(CoreRewriteError, match="2 true"):
        core_without_perf(gz(b'{"options":{"hasPerf":true},"hasPerf":true}'))


def test_dry_run_finds_header_only_perf_and_changes_nothing():
    s3 = fake_store()
    report = PerfFixer(s3, "bucket", PREFIX, apply=False, concurrency=2).run()
    assert report.listed == 3
    assert report.too_big == 1
    assert report.checked == 2
    assert report.header_only == [HEADER_ONLY]
    assert s3.puts == []
    assert s3.deletes == []


def test_apply_rewrites_the_core_then_deletes_the_perf():
    s3 = fake_store()
    report = PerfFixer(s3, "bucket", PREFIX, apply=True, concurrency=2).run()
    assert report.fixed == 1
    assert report.failed == []
    assert [p["Key"] for p in s3.puts] == [f"{PREFIX}{HEADER_ONLY}.json.gz"]
    assert s3.puts[0]["ContentType"] == "application/json"
    assert s3.puts[0]["ContentEncoding"] == "gzip"
    assert json.loads(gzip.decompress(s3.objects[f"{PREFIX}{HEADER_ONLY}.json.gz"]))["hasPerf"] is False
    assert s3.deletes == [f"{PREFIX}{HEADER_ONLY}.perf.gz"]
    assert f"{PREFIX}{ANNOTATED}.perf.gz" in s3.objects


def test_a_corrupt_object_is_reported_and_the_rest_still_run():
    s3 = fake_store()
    s3.objects[f"{PREFIX}{ANNOTATED}.perf.gz"] = b"not gzip"
    report = PerfFixer(s3, "bucket", PREFIX, apply=True, concurrency=2).run()
    assert report.failed == [ANNOTATED]
    assert report.fixed == 1


def test_apply_reports_an_id_whose_core_is_missing_and_keeps_its_perf():
    s3 = fake_store()
    del s3.objects[f"{PREFIX}{HEADER_ONLY}.json.gz"]
    report = PerfFixer(s3, "bucket", PREFIX, apply=True, concurrency=2).run()
    assert report.failed == [HEADER_ONLY]
    assert s3.deletes == []
