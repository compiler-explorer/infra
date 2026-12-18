"""Fetches AWS's session-manager-plugin into the repo for `ce ... --ssm`.

`make ce` runs this as `python -m lib.ssm_plugin`, so bin/ce's `make -q ce` check covers it.
"""

from __future__ import annotations

import hashlib
import io
import os
import platform
import sys
import tarfile
import tempfile
import time
import urllib.request
import zipfile
from pathlib import Path

VERSION = "1.2.936.0"
PLUGIN_NAME = "session-manager-plugin"
BUNDLED_DIR = Path(__file__).resolve().parents[2] / ".session-manager-plugin"
_VERSION_FILE = ".version"
_URL_BASE = "https://s3.amazonaws.com/session-manager-downloads/plugin"

# (system, machine) -> (package path under the version, sha256)
PACKAGES: dict[tuple[str, str], tuple[str, str]] = {
    ("Linux", "x86_64"): (
        "ubuntu_64bit/session-manager-plugin.deb",
        "f042771a760edf8397c05bcd163179b60016ef2c374cab8df3d9da91e5da6200",
    ),
    ("Linux", "aarch64"): (
        "ubuntu_arm64/session-manager-plugin.deb",
        "487b4480f4f15855f2fe92c83688e727adabd8eba13b89b7e919318cb3c6ca35",
    ),
    ("Darwin", "x86_64"): (
        "mac/sessionmanager-bundle.zip",
        "ab5d396fd7c4f8328745b1d61e94314406f14458d6465080ef5f7d92e3e74410",
    ),
    ("Darwin", "arm64"): (
        "mac_arm64/sessionmanager-bundle.zip",
        "cac947db1a29bff24a1f8a6c9e7de2b107b56c603499f7f0b33ef6d6fcd9a1e0",
    ),
}
_MACHINE_ALIASES = {"amd64": "x86_64", "arm64": "arm64", "aarch64": "aarch64"}


def package_for(system: str, machine: str) -> tuple[str, str] | None:
    """The (url, sha256) of the plugin package for a host, or None if AWS ships none we handle."""
    machine = _MACHINE_ALIASES.get(machine.lower(), machine)
    if system == "Linux" and machine == "arm64":
        machine = "aarch64"
    if system == "Darwin" and machine == "aarch64":
        machine = "arm64"
    package = PACKAGES.get((system, machine))
    if package is None:
        return None
    path, sha256 = package
    return f"{_URL_BASE}/{VERSION}/{path}", sha256


def binary_from_deb(data: bytes) -> bytes:
    """Pull the plugin binary out of a .deb (an ar archive holding data.tar.*), without dpkg."""
    if not data.startswith(b"!<arch>\n"):
        raise ValueError("not a .deb (ar) archive")
    offset = 8
    while offset + 60 <= len(data):
        header = data[offset : offset + 60]
        name = header[:16].decode().strip().rstrip("/")
        size = int(header[48:58].decode().strip())
        body = data[offset + 60 : offset + 60 + size]
        if name.startswith("data.tar"):
            with tarfile.open(fileobj=io.BytesIO(body)) as tar:
                return _single_binary(tar.getnames(), lambda member: tar.extractfile(member))
        offset += 60 + size + (size % 2)
    raise ValueError("no data.tar in .deb")


def binary_from_zip(data: bytes) -> bytes:
    """Pull the plugin binary out of AWS's macOS bundle zip."""
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        return _single_binary(archive.namelist(), archive.open)


def _single_binary(names: list[str], open_member) -> bytes:
    matches = [name for name in names if name.endswith(f"/bin/{PLUGIN_NAME}")]
    if len(matches) != 1:
        raise ValueError(f"expected one bin/{PLUGIN_NAME} in the package, found {matches}")
    member = open_member(matches[0])
    if member is None:
        raise ValueError(f"{matches[0]} is not a regular file")
    with member:
        return member.read()


def installed_version(dest: Path) -> str | None:
    version_file = dest / _VERSION_FILE
    if not (dest / PLUGIN_NAME).is_file() or not version_file.is_file():
        return None
    return version_file.read_text().strip()


def _download(url: str, attempts: int = 3) -> bytes:
    for attempt in range(1, attempts + 1):
        try:
            with urllib.request.urlopen(url, timeout=60) as response:
                return response.read()
        except OSError as e:
            if attempt == attempts:
                raise RuntimeError(f"Failed to download {url}: {e}") from e
            time.sleep(2 * attempt)
    raise AssertionError("unreachable")


def install(dest: Path, system: str, machine: str, download=_download) -> bool:
    """Install the pinned plugin into dest; returns False if it was already there."""
    package = package_for(system, machine)
    if package is None:
        raise RuntimeError(f"No {PLUGIN_NAME} package known for {system} {machine}; add one to {__name__}.PACKAGES")
    if installed_version(dest) == VERSION:
        return False
    url, expected_sha256 = package
    data = download(url)
    actual_sha256 = hashlib.sha256(data).hexdigest()
    if actual_sha256 != expected_sha256:
        raise RuntimeError(f"Checksum mismatch for {url}: expected {expected_sha256}, got {actual_sha256}")
    binary = binary_from_zip(data) if url.endswith(".zip") else binary_from_deb(data)

    dest.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=dest, delete=False) as tmp:
        tmp.write(binary)
    os.chmod(tmp.name, 0o755)
    os.replace(tmp.name, dest / PLUGIN_NAME)
    (dest / _VERSION_FILE).write_text(f"{VERSION}\n")
    return True


def main() -> int:
    dest = Path(sys.argv[1]) if len(sys.argv) > 1 else BUNDLED_DIR
    if install(dest, platform.system(), platform.machine()):
        print(f"Installed {PLUGIN_NAME} {VERSION} to {dest}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
