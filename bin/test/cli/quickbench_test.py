import gzip
import io
import json
import tarfile
from unittest.mock import MagicMock, patch

from click.testing import CliRunner
from lib.cli.quickbench import quickbench_import

SHA = "97" + "a" * 38
OPT = {"protocolVersion": 4, "compiler": "gcc-13.2", "optim": "3", "cppVersion": "c++20"}
OUT = {"benchmarks": [{"name": "F", "iterations": 1, "real_time": 1.0, "time_unit": "ns"}]}


def write_dump(path):
    with tarfile.open(path, mode="w:xz") as tar:
        for ext, data in (("cpp", b"code"), ("opt", json.dumps(OPT).encode()), ("out", json.dumps(OUT).encode())):
            info = tarfile.TarInfo(f"data/97/{SHA}.{ext}")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))


@patch("lib.cli.quickbench._s3_client", return_value=MagicMock())
def test_import_to_a_local_directory(_client, tmp_path):
    dump = tmp_path / "dump.tar.xz"
    write_dump(dump)
    dest = tmp_path / "dest"
    progress = tmp_path / "progress.jsonl"

    result = CliRunner().invoke(quickbench_import, [str(dump), "--dest", str(dest), "--progress-file", str(progress)])

    assert result.exit_code == 0, result.output
    assert json.loads(gzip.decompress((dest / f"{SHA}.json.gz").read_bytes()))["code"] == "code"
    assert json.loads((dest / "manifest.json").read_text())["compiler"] == {"gcc-13.2": 1}
    assert progress.exists()

    rerun = CliRunner().invoke(quickbench_import, [str(dump), "--dest", str(dest), "--progress-file", str(progress)])
    assert rerun.exit_code == 0, rerun.output
    assert "Resuming: 1 bucket directories already done" in rerun.output


@patch("lib.cli.quickbench._s3_client", return_value=MagicMock())
def test_dry_run_writes_nothing_and_prints_the_manifest(_client, tmp_path):
    dump = tmp_path / "dump.tar.xz"
    write_dump(dump)
    progress = tmp_path / "progress.jsonl"

    result = CliRunner().invoke(
        quickbench_import, [str(dump), "--dest", str(tmp_path / "dest"), "--dry-run", "--progress-file", str(progress)]
    )

    assert result.exit_code == 0, result.output
    assert '"ids": 1' in result.output
    assert not (tmp_path / "dest").exists()
    assert not progress.exists()


@patch("lib.cli.quickbench.are_you_sure", return_value=True)
@patch("lib.cli.quickbench._s3_client")
def test_import_to_s3_asks_first_and_writes_gzipped_objects(client_factory, are_you_sure, tmp_path):
    client = MagicMock()
    client_factory.return_value = client
    dump = tmp_path / "dump.tar.xz"
    write_dump(dump)

    result = CliRunner().invoke(quickbench_import, [str(dump), "--progress-file", str(tmp_path / "p.jsonl")])

    assert result.exit_code == 0, result.output
    are_you_sure.assert_called_once()
    keys = {call.kwargs["Key"]: call.kwargs for call in client.put_object.call_args_list}
    assert keys[f"bench/qb/{SHA}.json.gz"]["ContentEncoding"] == "gzip"
    assert keys[f"bench/qb/{SHA}.json.gz"]["Bucket"] == "storage.godbolt.org"
    assert "bench/qb/manifest.json" in keys


@patch("lib.cli.quickbench._s3_client", return_value=MagicMock())
def test_wrong_expected_sha256_stops_before_reading(_client, tmp_path):
    dump = tmp_path / "dump.tar.xz"
    write_dump(dump)
    dest = tmp_path / "dest"

    result = CliRunner().invoke(
        quickbench_import,
        [str(dump), "--dest", str(dest), "--expected-sha256", "0" * 64, "--progress-file", str(tmp_path / "p")],
    )

    assert result.exit_code != 0
    assert "expected" in result.output
    assert not dest.exists()
