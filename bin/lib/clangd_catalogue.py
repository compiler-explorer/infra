"""Gives the clangd hosts the compilers and libraries of a release, in the format of the site's API.

The hosts have no internet access, so they read these lists from S3.
"""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any

from lib.amazon import get_current_key, s3_client
from lib.amazon_properties import get_properties_compilers_and_libraries
from lib.discovery import s3_key_for_discovery
from lib.env import Config, Environment
from lib.library_platform import LibraryPlatform

_LOGGER = logging.getLogger(__name__)

BUCKET = "compiler-explorer"
PREFIX = "public/clangd"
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


def read_library_version(library: dict[str, Any], version: str) -> dict[str, Any]:
    own = library.get("versionprops", {}).get(version, {})
    entry: dict[str, Any] = {
        "id": version,
        "path": [path for path in own.get("path", []) if path],
        "alias": [alias for alias in own.get("alias", []) if alias],
        "options": own.get("options", library.get("options", "")).split(),
        "packagedheaders": own.get("packagedheaders", library.get("packagedheaders", False)),
        "version": own.get("version"),
        "lookupname": own.get("lookupname", library.get("lookupname")),
        "lookupversion": own.get("lookupversion"),
        "sysroot": own.get("sysroot"),
    }
    return {name: value for name, value in entry.items() if value is not None}


def read_libraries(libraries: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "id": library_id,
            "versions": [
                read_library_version(library, version) for version in library.get("versions", "").split(":") if version
            ],
        }
        for library_id, library in sorted(libraries.items())
    ]


def fetch_catalogue(version: str) -> dict[str, list[dict[str, Any]]]:
    """Both lists for a release, by the object key the hosts ask for."""
    discovery_key = s3_key_for_discovery("prod", version)
    discovery = json.loads(s3_client.get_object(Bucket=BUCKET, Key=discovery_key)["Body"].read())
    [_, libraries] = get_properties_compilers_and_libraries(
        "c++", _LOGGER, LibraryPlatform.Linux, filter_binary_support=False, branch=version
    )
    lists = {
        get_object_key("compilers/c++"): read_compilers(discovery),
        get_object_key("libraries/c++"): read_libraries(libraries),
    }
    for key, entries in lists.items():
        if not entries:
            raise ValueError(f"nothing found for {key} in {version}")
    return lists


def encode_list(entries: list[dict[str, Any]]) -> bytes:
    return json.dumps(entries).encode("utf-8")


def save_catalogue(directory: Path, version: str | None = None) -> dict[Path, int]:
    """Write what publish_catalogue would upload to a directory. Returns the number of entries per file."""
    lists = fetch_catalogue(version or get_prod_version())
    directory.mkdir(parents=True, exist_ok=True)
    counts = {}
    for key, entries in lists.items():
        path = directory / f"{key.split('/')[-2]}.json"
        path.write_bytes(encode_list(entries))
        counts[path] = len(entries)
    return counts


def publish_catalogue(version: str | None = None, dry_run: bool = False) -> dict[str, int]:
    """Publish the lists of a release, or of what prod runs. Returns the number of entries per object key."""
    lists = fetch_catalogue(version or get_prod_version())
    if not dry_run:
        for key, entries in lists.items():
            s3_client.put_object(
                Bucket=BUCKET, Key=key, Body=encode_list(entries), ContentType="application/json", ACL="public-read"
            )
    return {key: len(entries) for key, entries in lists.items()}
