"""Tests for uploading the discovery json from a runner."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from lib.discovery import upload_discovery


def _fake_get_remote_file(_instance, _remote_path: str, local_path: str) -> None:
    Path(local_path).write_text('{"compilers": []}', encoding="utf-8")


@patch("lib.discovery.boto3")
@patch("lib.discovery.get_remote_file", side_effect=_fake_get_remote_file)
def test_upload_discovery_uploads_the_checked_contents(_mock_get, mock_boto3):
    check = MagicMock()

    upload_discovery(MagicMock(), "/remote.json", "staging", "gh-1", check)

    check.assert_called_once_with('{"compilers": []}')
    mock_boto3.client.return_value.put_object.assert_called_once_with(
        Bucket="compiler-explorer",
        Key="dist/discovery/staging/gh-1.json",
        Body=b'{"compilers": []}',
        ACL="public-read",
    )


@patch("lib.discovery.boto3")
@patch("lib.discovery.get_remote_file", side_effect=_fake_get_remote_file)
def test_upload_discovery_does_not_upload_when_the_check_raises(_mock_get, mock_boto3):
    check = MagicMock(side_effect=RuntimeError("too few compilers"))

    with pytest.raises(RuntimeError, match="too few compilers"):
        upload_discovery(MagicMock(), "/remote.json", "staging", "gh-1", check)

    mock_boto3.client.return_value.put_object.assert_not_called()
