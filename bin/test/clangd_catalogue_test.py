"""Tests for publishing the compiler list to the clangd hosts."""

from __future__ import annotations

import json
import re
from pathlib import Path
from unittest.mock import patch
from urllib.parse import unquote_plus

import pytest
import requests
from lib.clangd_catalogue import BUCKET, PREFIX, RESOURCES, SITE_URL, get_object_key, publish_catalogue

REPO_ROOT = Path(__file__).resolve().parents[2]
COMPILERS = [{"id": "g151", "exe": "/opt/compiler-explorer/gcc-15.1.0/bin/g++"}]
LIBRARIES = [{"id": "fmt", "versions": []}]


@pytest.mark.parametrize("resource", RESOURCES)
def test_key_is_what_s3_makes_of_the_url(resource: str):
    assert get_object_key(resource) == unquote_plus(f"{PREFIX}/api/{resource}")


@patch("lib.clangd_catalogue.s3_client")
def test_publishes_both_lists(mock_s3, requests_mock):
    requests_mock.get(f"{SITE_URL}/api/compilers/c++", json=COMPILERS)
    requests_mock.get(f"{SITE_URL}/api/libraries/c++", json=LIBRARIES)
    publish_catalogue()
    uploads = {call.kwargs["Key"]: json.loads(call.kwargs["Body"]) for call in mock_s3.put_object.call_args_list}
    assert uploads == {
        "public/clangd/api/compilers/c  ": COMPILERS,
        "public/clangd/api/libraries/c  ": LIBRARIES,
    }


@patch("lib.clangd_catalogue.s3_client")
def test_dry_run_uploads_nothing(mock_s3, requests_mock):
    requests_mock.get(f"{SITE_URL}/api/compilers/c++", json=COMPILERS)
    requests_mock.get(f"{SITE_URL}/api/libraries/c++", json=LIBRARIES)
    publish_catalogue(dry_run=True)
    mock_s3.put_object.assert_not_called()


@pytest.mark.parametrize("bad", [[], {"error": "no"}])
@patch("lib.clangd_catalogue.s3_client")
def test_bad_list_publishes_nothing(mock_s3, requests_mock, bad):
    requests_mock.get(f"{SITE_URL}/api/compilers/c++", json=COMPILERS)
    requests_mock.get(f"{SITE_URL}/api/libraries/c++", json=bad)
    with pytest.raises(ValueError, match="libraries"):
        publish_catalogue()
    mock_s3.put_object.assert_not_called()


@patch("lib.clangd_catalogue.s3_client")
def test_failed_fetch_publishes_nothing(mock_s3, requests_mock):
    requests_mock.get(f"{SITE_URL}/api/compilers/c++", status_code=503)
    with pytest.raises(requests.HTTPError):
        publish_catalogue()
    mock_s3.put_object.assert_not_called()


def test_hosts_read_from_where_we_publish():
    unit = (REPO_ROOT / "init/clangd/ce-clangd-catalogue.service").read_text(encoding="utf-8")
    assert f"CATALOGUE_URL=https://{BUCKET}.s3.us-east-1.amazonaws.com/{PREFIX} " in unit
    network = (REPO_ROOT / "terraform/clangd-network.tf").read_text(encoding="utf-8")
    assert re.search(rf'clangd_catalogue_prefix\s+= "{PREFIX}"\n', network)


@pytest.mark.parametrize("name", ["clangd.tf", "clangd-route.tf", "clangd-network.tf"])
def test_hosts_have_no_way_to_the_internet(name: str):
    config = (REPO_ROOT / "terraform" / name).read_text(encoding="utf-8")
    assert "0.0.0.0/0" not in config
    assert not re.search(r"(associate_public_ip_address|map_public_ip_on_launch)\s*=\s*true", config)
