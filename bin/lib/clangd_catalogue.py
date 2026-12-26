"""Gives the clangd hosts the compilers and libraries of a release, in the format of the site's API.

The hosts have no internet access, so they read these lists from S3.
"""

from __future__ import annotations

import json
import re
from typing import Any

import requests

from lib.amazon import get_current_key, s3_client
from lib.discovery import s3_key_for_discovery
from lib.env import Config, Environment

BUCKET = "compiler-explorer"
PREFIX = "public/clangd"
PROPERTIES_URL = (
    "https://raw.githubusercontent.com/compiler-explorer/compiler-explorer/{version}/etc/config/c++.amazon.properties"
)
COMPILER_FIELDS = ("id", "lang", "exe", "options", "compilerType", "instructionSet", "semver", "includeFlag")


def get_object_key(resource: str) -> str:
    """The key S3 looks up for a resource: it reads an unescaped + in a URL path as a space."""
    return f"{PREFIX}/api/{resource}".replace("+", " ")


def get_prod_version() -> str:
    key = get_current_key(Config(env=Environment.PROD)) or ""
    match = re.fullmatch(r"dist/gh/.+/(\d+)\.tar\.xz", key)
    if not match:
        raise ValueError(f"prod runs {key!r}, which is not a release")
    return f"gh-{match.group(1)}"


def read_compilers(discovery: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {field: compiler[field] for field in COMPILER_FIELDS if field in compiler}
        for compiler in discovery.get("compilers", [])
        if compiler.get("lang") == "c++"
    ]


def read_library_version(properties: dict[str, str], library: str, version: str) -> dict[str, Any]:
    own = f"libs.{library}.versions.{version}."
    shared = f"libs.{library}."
    entry: dict[str, Any] = {
        "id": version,
        "path": [path for path in properties.get(f"{own}path", "").split(":") if path],
        "alias": [alias for alias in properties.get(f"{own}alias", "").split(":") if alias],
        "options": properties.get(f"{own}options", properties.get(f"{shared}options", "")).split(),
        "packagedheaders": properties.get(f"{own}packagedheaders", properties.get(f"{shared}packagedheaders"))
        == "true",
        "version": properties.get(f"{own}version"),
        "lookupname": properties.get(f"{own}lookupname", properties.get(f"{shared}lookupname")),
        "lookupversion": properties.get(f"{own}lookupversion"),
        "sysroot": properties.get(f"{own}sysroot"),
    }
    return {name: value for name, value in entry.items() if value is not None}


def read_libraries(text: str) -> list[dict[str, Any]]:
    settings = (line.strip().split("=", 1) for line in text.splitlines() if line.startswith("libs.") and "=" in line)
    properties = {key.strip(): value.strip() for key, value in settings}
    libraries = []
    for library in sorted({key.split(".")[1] for key in properties}):
        versions = [version for version in properties.get(f"libs.{library}.versions", "").split(":") if version]
        libraries.append({
            "id": library,
            "versions": [read_library_version(properties, library, version) for version in versions],
        })
    return libraries


def fetch_catalogue(version: str) -> dict[str, list[dict[str, Any]]]:
    """Both lists for a release, by the object key the hosts ask for."""
    discovery_key = s3_key_for_discovery("prod", version)
    discovery = json.loads(s3_client.get_object(Bucket=BUCKET, Key=discovery_key)["Body"].read())
    response = requests.get(PROPERTIES_URL.format(version=version), timeout=60)
    response.raise_for_status()
    lists = {
        get_object_key("compilers/c++"): read_compilers(discovery),
        get_object_key("libraries/c++"): read_libraries(response.text),
    }
    for key, entries in lists.items():
        if not entries:
            raise ValueError(f"nothing found for {key} in {version}")
    return lists


def publish_catalogue(version: str | None = None, dry_run: bool = False) -> dict[str, int]:
    """Publish the lists of a release, or of what prod runs. Returns the number of entries per object key."""
    lists = fetch_catalogue(version or get_prod_version())
    if not dry_run:
        for key, entries in lists.items():
            body = json.dumps(entries).encode("utf-8")
            s3_client.put_object(Bucket=BUCKET, Key=key, Body=body, ContentType="application/json", ACL="public-read")
    return {key: len(entries) for key, entries in lists.items()}
