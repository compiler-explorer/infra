"""Tests that the clangd image keeps the protections its hosts rely on."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest
from lib.cefs.autofs import make_first_level_map

REPO_ROOT = Path(__file__).resolve().parents[2]
CONF = REPO_ROOT / "init" / "clangd"
SETUP = (REPO_ROOT / "setup-clangd.sh").read_text(encoding="utf-8")
SERVICE = (CONF / "ce-clangd.service").read_text(encoding="utf-8")
CATALOGUE_SERVICE = (CONF / "ce-clangd-catalogue.service").read_text(encoding="utf-8")
ENV = dict(
    line.split("=", 1) for line in (CONF / "ce-clangd.env").read_text(encoding="utf-8").splitlines() if "=" in line
)


def test_first_level_map_matches_ce_install_map():
    match = re.search(r"^\s*(printf .*) > /etc/auto\.cefs$", SETUP, re.MULTILINE)
    assert match
    output = subprocess.run(["bash", "-c", match.group(1)], capture_output=True, check=True, text=True).stdout
    assert output == make_first_level_map(Path("/etc/auto.cefs.sub"))


def test_image_never_includes_compiler_explorer():
    for forbidden in ("setup-node.sh", "setup-common.sh", "init/compiler-explorer.service", "update_code"):
        assert forbidden not in SETUP
    assert "Conflicts=compiler-explorer.service" in SERVICE
    assert "/infra/.deploy" in (CONF / "check-host.sh").read_text(encoding="utf-8")


@pytest.mark.parametrize("name", ["NSJAIL_COMMIT=[0-9a-f]{40}", "NODE_SHA256=[0-9a-f]{64}"])
def test_downloads_are_pinned(name: str):
    assert re.search(f"^{name}$", SETUP, re.MULTILINE)


def test_release_is_pinned():
    pin = (REPO_ROOT / "clangd-release.sha256").read_text(encoding="utf-8")
    assert re.fullmatch(r"[0-9a-f]{64}\n", pin)


def test_node_version_matches_the_rest_of_the_site():
    version = (REPO_ROOT / "node-version").read_text(encoding="utf-8").strip()
    assert f"NODE_VERSION={version}\n" in SETUP


@pytest.mark.parametrize("unit", [SERVICE, CATALOGUE_SERVICE])
@pytest.mark.parametrize(
    "setting", ["NoNewPrivileges=yes", "CapabilityBoundingSet=", "ProtectSystem=strict", "ProtectKernelTunables=yes"]
)
def test_units_are_locked_down(unit: str, setting: str):
    assert setting in unit.splitlines()


def test_service_does_not_fetch_anything_itself():
    assert ENV["CATALOGUE_URL"] == "none"


def test_firewall_opens_only_the_service_port():
    rules = (CONF / "nftables.conf").read_text(encoding="utf-8")
    chain = rules.split("chain input {")[1].split("}\n\n")[0]
    assert "policy drop" in chain
    assert re.findall(r"tcp dport (\S+)", chain) == [ENV["PORT"]]


def test_service_user_cannot_open_connections():
    rules = (CONF / "nftables.conf").read_text(encoding="utf-8")
    chain = rules.split("chain service {")[1].split("}")[0].split("\n")
    assert [line.strip() for line in chain if line.strip()] == [
        "ct direction reply ct state established,related accept",
        "counter reject with icmpx admin-prohibited",
    ]


def test_nsjail_may_only_run_clangd():
    profile = (CONF / "nsjail.apparmor").read_text(encoding="utf-8")
    transitions = [line.strip() for line in profile.splitlines() if "->" in line]
    assert transitions == ["allow pix /opt/compiler-explorer/clang-*/bin/clangd* -> &ce-clangd-jailed,"]
