"""Copies the public compiler and library lists to S3 for the clangd hosts, which have no internet access."""

from __future__ import annotations

import json

import requests

from lib.amazon import s3_client

SITE_URL = "https://godbolt.org"
BUCKET = "compiler-explorer"
PREFIX = "public/clangd"
COMPILER_FIELDS = "id,lang,exe,options,compilerType,instructionSet,semver,includeFlag"
RESOURCES = {"compilers/c++": {"fields": COMPILER_FIELDS}, "libraries/c++": {}}


def get_object_key(resource: str) -> str:
    """The key S3 looks up for a resource: it reads an unescaped + in a URL path as a space."""
    return f"{PREFIX}/api/{resource}".replace("+", " ")


def fetch_list(base_url: str, resource: str, params: dict[str, str]) -> list[dict]:
    response = requests.get(
        f"{base_url}/api/{resource}", params=params, headers={"Accept": "application/json"}, timeout=60
    )
    response.raise_for_status()
    entries = response.json()
    if not isinstance(entries, list) or not entries:
        raise ValueError(f"{resource} is not a list with entries in it")
    return entries


def publish_catalogue(base_url: str = SITE_URL, dry_run: bool = False) -> dict[str, int]:
    """Publishes nothing unless every list could be fetched. Returns the number of entries per object key."""
    lists = {get_object_key(resource): fetch_list(base_url, resource, params) for resource, params in RESOURCES.items()}
    if not dry_run:
        for key, entries in lists.items():
            body = json.dumps(entries).encode("utf-8")
            s3_client.put_object(Bucket=BUCKET, Key=key, Body=body, ContentType="application/json", ACL="public-read")
    return {key: len(entries) for key, entries in lists.items()}
