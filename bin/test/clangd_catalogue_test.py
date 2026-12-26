"""Tests for publishing the compiler and library lists to the clangd hosts."""

from __future__ import annotations

import io
import json
import re
from pathlib import Path
from unittest.mock import patch
from urllib.parse import unquote_plus

import pytest
from click.testing import CliRunner
from lib.clangd_catalogue import (
    BUCKET,
    PREFIX,
    get_object_key,
    get_prod_version,
    publish_catalogue,
)
from lib.cli.clangd import clangd_publish_catalogue
from lib.installation_context import FetchFailure

REPO_ROOT = Path(__file__).resolve().parents[2]
GCC = {"id": "g151", "lang": "c++", "exe": "/opt/compiler-explorer/gcc-15.1.0/bin/g++", "semver": "15.1"}
DISCOVERY = {"compilers": [{**GCC, "objdumper": "/usr/bin/objdump"}, {"id": "cg151", "lang": "c", "exe": "gcc"}]}
PROPERTIES_URL = (
    "https://raw.githubusercontent.com/compiler-explorer/compiler-explorer/gh-1/etc/config/c%2B%2B.amazon.properties"
)
PROPERTIES = """
compilers=&gcc86
libs.fmt.name={fmt}
libs.fmt.versions=1000:trunk
libs.fmt.options=-DSHARED
libs.fmt.lookupname=fmtlib
libs.fmt.versions.1000.version=10.0.0
libs.fmt.versions.1000.path=/opt/libs/fmt/10.0.0/include:/opt/libs/fmt/extra
libs.fmt.versions.1000.options=-DA=1 -DB
libs.fmt.versions.trunk.version=trunk
libs.fmt.versions.trunk.alias=main:latest
libs.fmt.versions.trunk.packagedheaders=true
"""


LIBRARIES = [
    {
        "id": "fmt",
        "versions": [
            {
                "id": "1000",
                "path": ["/opt/libs/fmt/10.0.0/include", "/opt/libs/fmt/extra"],
                "alias": [],
                "options": ["-DA=1", "-DB"],
                "packagedheaders": False,
                "version": "10.0.0",
                "lookupname": "fmtlib",
            },
            {
                "id": "trunk",
                "path": [],
                "alias": ["main", "latest"],
                "options": ["-DSHARED"],
                "packagedheaders": True,
                "version": "trunk",
                "lookupname": "fmtlib",
            },
        ],
    }
]


@pytest.fixture(name="s3")
def fixture_s3():
    with patch("lib.clangd_catalogue.s3_client") as s3:
        s3.get_object.side_effect = lambda **_: {"Body": io.BytesIO(json.dumps(DISCOVERY).encode())}
        yield s3


@pytest.mark.parametrize("resource", ["compilers/c++", "libraries/c++"])
def test_key_is_what_s3_makes_of_the_url(resource: str):
    assert get_object_key(resource) == unquote_plus(f"{PREFIX}/api/{resource}")


def test_publishes_both_lists_of_a_release(s3, requests_mock):
    requests_mock.get(PROPERTIES_URL, text=PROPERTIES)
    publish_catalogue("gh-1")
    s3.get_object.assert_called_once_with(Bucket=BUCKET, Key="dist/discovery/release/gh-1.json")
    uploads = {call.kwargs["Key"]: json.loads(call.kwargs["Body"]) for call in s3.put_object.call_args_list}
    assert uploads == {
        "public/clangd/api/compilers/c  ": [GCC],
        "public/clangd/api/libraries/c  ": LIBRARIES,
    }


def test_dry_run_uploads_nothing(s3, requests_mock):
    requests_mock.get(PROPERTIES_URL, text=PROPERTIES)
    publish_catalogue("gh-1", dry_run=True)
    s3.put_object.assert_not_called()


def test_output_saves_what_would_be_uploaded(s3, requests_mock, tmp_path: Path):
    requests_mock.get(PROPERTIES_URL, text=PROPERTIES)
    output = tmp_path / "new" / "lists"
    result = CliRunner().invoke(clangd_publish_catalogue, ["--version", "gh-1", "--output", str(output)])
    assert result.exit_code == 0, result.output
    s3.put_object.assert_not_called()
    saved = {path.name: path.read_bytes() for path in output.iterdir()}
    assert {name: json.loads(body) for name, body in saved.items()} == {
        "compilers.json": [GCC],
        "libraries.json": LIBRARIES,
    }
    publish_catalogue("gh-1")
    assert [call.kwargs["Body"] for call in s3.put_object.call_args_list] == [
        saved["compilers.json"],
        saved["libraries.json"],
    ]


def test_empty_list_publishes_nothing(s3, requests_mock):
    requests_mock.get(PROPERTIES_URL, text="compilers=&gcc86\n")
    with pytest.raises(ValueError, match="libraries"):
        publish_catalogue("gh-1")
    s3.put_object.assert_not_called()


def test_failed_fetch_publishes_nothing(s3, requests_mock):
    requests_mock.get(PROPERTIES_URL, status_code=404)
    with pytest.raises(FetchFailure):
        publish_catalogue("gh-1")
    s3.put_object.assert_not_called()


@patch("lib.clangd_catalogue.get_current_key", return_value="dist/gh/main/22942.tar.xz")
def test_prod_version(_mock_key):
    assert get_prod_version() == "gh-22942"


@pytest.mark.parametrize("key", [None, "dist/something-else.tar.xz"])
def test_unknown_prod_version_is_an_error(key: str | None):
    with patch("lib.clangd_catalogue.get_current_key", return_value=key), pytest.raises(ValueError, match="release"):
        get_prod_version()


def test_hosts_read_from_where_we_publish():
    unit = (REPO_ROOT / "init/clangd/ce-clangd-catalogue.service").read_text(encoding="utf-8")
    assert f"CATALOGUE_URL=https://{BUCKET}.s3.us-east-1.amazonaws.com/{PREFIX} " in unit
    network = (REPO_ROOT / "terraform/clangd-network.tf").read_text(encoding="utf-8")
    assert re.search(rf'clangd_catalogue_prefix\s+= "{PREFIX}"\n', network)


@pytest.mark.parametrize("path", sorted((REPO_ROOT / "terraform").glob("clangd*.tf")), ids=lambda path: path.name)
def test_hosts_have_no_way_to_the_internet(path: Path):
    config = path.read_text(encoding="utf-8")
    assert "0.0.0.0/0" not in config
    assert not re.search(r"(associate_public_ip_address|map_public_ip_on_launch)\s*=\s*true", config)
