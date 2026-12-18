"""Tests for fetching session-manager-plugin; no network."""

import hashlib
import io
import tarfile
import zipfile
from pathlib import Path

import pytest
from lib import ssm_plugin
from lib.ssm_plugin import (
    PLUGIN_NAME,
    VERSION,
    binary_from_deb,
    binary_from_zip,
    install,
    installed_version,
    package_for,
)

BINARY = b"\x7fELF fake plugin"


def _tar_gz(members: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def _ar_member(name: str, data: bytes) -> bytes:
    header = f"{name + '/':<16}{0:<12}{0:<6}{0:<6}{100644:<8}{len(data):<10}`\n".encode()
    padding = b"\n" if len(data) % 2 else b""
    return header + data + padding


def _deb(binary: bytes = BINARY) -> bytes:
    data_tar = _tar_gz({
        "./usr/local/sessionmanagerplugin/bin/session-manager-plugin": binary,
        "./usr/local/sessionmanagerplugin/VERSION": b"1.2.3\n",
    })
    return (
        b"!<arch>\n"
        + _ar_member("debian-binary", b"2.0\n")
        + _ar_member("control.tar.gz", _tar_gz({"./control": b"Package: x\n"}))
        + _ar_member("data.tar.gz", data_tar)
    )


def _zip(binary: bytes = BINARY) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("sessionmanager-bundle/bin/session-manager-plugin", binary)
        archive.writestr("sessionmanager-bundle/install", b"#!/bin/sh\n")
    return buffer.getvalue()


@pytest.mark.parametrize(
    ("system", "machine", "suffix"),
    [
        ("Linux", "x86_64", "/ubuntu_64bit/session-manager-plugin.deb"),
        ("Linux", "aarch64", "/ubuntu_arm64/session-manager-plugin.deb"),
        ("Linux", "arm64", "/ubuntu_arm64/session-manager-plugin.deb"),
        ("Darwin", "x86_64", "/mac/sessionmanager-bundle.zip"),
        ("Darwin", "arm64", "/mac_arm64/sessionmanager-bundle.zip"),
    ],
)
def test_package_for_supported_hosts(system, machine, suffix):
    package = package_for(system, machine)
    assert package is not None
    url, sha256 = package
    assert url.endswith(f"/{VERSION}{suffix}")
    assert len(sha256) == 64


def test_package_for_unsupported_host():
    assert package_for("Linux", "riscv64") is None


def test_binary_from_deb():
    assert binary_from_deb(_deb()) == BINARY


def test_binary_from_deb_rejects_non_deb():
    with pytest.raises(ValueError, match="not a .deb"):
        binary_from_deb(b"PK\x03\x04")


def test_binary_from_zip():
    assert binary_from_zip(_zip()) == BINARY


def _fake_packages(monkeypatch, data: bytes, path: str = "ubuntu_64bit/session-manager-plugin.deb"):
    sha256 = hashlib.sha256(data).hexdigest()
    monkeypatch.setattr(ssm_plugin, "PACKAGES", {("Linux", "x86_64"): (path, sha256)})


def test_install_writes_executable_and_version(tmp_path: Path, monkeypatch):
    deb = _deb()
    _fake_packages(monkeypatch, deb)
    downloads = []

    def download(url):
        downloads.append(url)
        return deb

    assert install(tmp_path, "Linux", "x86_64", download=download)
    plugin = tmp_path / PLUGIN_NAME
    assert plugin.read_bytes() == BINARY
    assert plugin.stat().st_mode & 0o111
    assert installed_version(tmp_path) == VERSION
    assert len(downloads) == 1


def test_install_skips_when_version_present(tmp_path: Path, monkeypatch):
    deb = _deb()
    _fake_packages(monkeypatch, deb)
    install(tmp_path, "Linux", "x86_64", download=lambda _url: deb)

    def fail(_url):
        raise AssertionError("should not download")

    assert not install(tmp_path, "Linux", "x86_64", download=fail)


def test_install_replaces_other_version(tmp_path: Path, monkeypatch):
    deb = _deb()
    _fake_packages(monkeypatch, deb)
    (tmp_path / PLUGIN_NAME).write_bytes(b"old")
    (tmp_path / ".version").write_text("0.0.1\n")
    assert install(tmp_path, "Linux", "x86_64", download=lambda _url: deb)
    assert (tmp_path / PLUGIN_NAME).read_bytes() == BINARY


def test_install_from_zip(tmp_path: Path, monkeypatch):
    bundle = _zip()
    _fake_packages(monkeypatch, bundle, path="mac/sessionmanager-bundle.zip")
    assert install(tmp_path, "Linux", "x86_64", download=lambda _url: bundle)
    assert (tmp_path / PLUGIN_NAME).read_bytes() == BINARY


def test_install_rejects_checksum_mismatch(tmp_path: Path, monkeypatch):
    _fake_packages(monkeypatch, _deb())
    with pytest.raises(RuntimeError, match="Checksum mismatch"):
        install(tmp_path, "Linux", "x86_64", download=lambda _url: _deb(b"tampered"))
    assert not (tmp_path / PLUGIN_NAME).exists()


def test_install_rejects_unsupported_host(tmp_path: Path):
    with pytest.raises(RuntimeError, match="No session-manager-plugin package"):
        install(tmp_path, "Linux", "riscv64")
