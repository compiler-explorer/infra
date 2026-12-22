from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from botocore.exceptions import (
    NoCredentialsError,
    SSOTokenLoadError,
    TokenRetrievalError,
    UnauthorizedSSOTokenError,
)
from lib import ce, ce_install
from lib.aws_sign_in import sign_in_help
from lib.library_build_history import LibraryBuildHistory

BIN_DIR = Path(__file__).resolve().parents[1]

SSO_CONFIG = """
[sso-session test]
sso_start_url = https://example.awsapps.com/start
sso_region = us-east-1
sso_registration_scopes = sso:account:access

[default]
region = us-east-1
sso_session = test
sso_account_id = 123456789012
sso_role_name = Test
"""

SIGNED_OUT = [
    NoCredentialsError(),
    SSOTokenLoadError(error_msg="no token"),
    TokenRetrievalError(provider="sso", error_msg="expired"),
    UnauthorizedSSOTokenError(),
]


def test_help_gives_both_login_commands(monkeypatch):
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    lines = sign_in_help(NoCredentialsError()).splitlines()
    assert "    aws sso login" in lines
    assert "    aws sso login --use-device-code --no-browser" in lines


def test_help_names_the_profile_in_use(monkeypatch):
    monkeypatch.setenv("AWS_PROFILE", "my profile")
    lines = sign_in_help(NoCredentialsError()).splitlines()
    assert "    aws sso login --profile 'my profile'" in lines
    assert "    aws sso login --profile 'my profile' --use-device-code --no-browser" in lines


@pytest.mark.parametrize("error", SIGNED_OUT, ids=lambda e: type(e).__name__)
@pytest.mark.parametrize("module", [ce, ce_install], ids=["ce", "ce_install"])
def test_main_prints_help_when_signed_out(module, error):
    with patch.object(module, "cli", side_effect=error), pytest.raises(SystemExit) as exit_info:
        module.main()
    assert exit_info.value.code == sign_in_help(error)


@pytest.mark.parametrize("error", SIGNED_OUT, ids=lambda e: type(e).__name__)
def test_build_history_carries_on_when_signed_out(error):
    logger = MagicMock()
    with patch("lib.library_build_history.dynamodb_client") as client:
        client.put_item.side_effect = error
        LibraryBuildHistory(logger).insert("lib", "compiler", True)
    logger.error.assert_called_once()


@pytest.mark.parametrize(
    "module, args",
    [
        ("ce", ["--env", "staging", "instances", "status"]),
        ("ce_install", ["--enable", "non-free", "install", "orca-c 2.2.1"]),
    ],
)
def test_signed_out_command_prints_no_traceback(tmp_path, module, args):
    """Runs the real command, because botocore logs tracebacks of its own as well as raising."""
    config = tmp_path / "config"
    config.write_text(SSO_CONFIG)
    env = {k: v for k, v in os.environ.items() if not k.startswith("AWS_")}
    env |= {"HOME": str(tmp_path), "AWS_CONFIG_FILE": str(config), "PYTHONPATH": str(BIN_DIR)}
    if module == "ce_install":
        args = ["--dest", str(tmp_path), *args]
    result = subprocess.run(
        [sys.executable, "-c", f"from lib.{module} import main; main()", *args],
        cwd=BIN_DIR.parent,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1
    assert "aws sso login" in result.stderr
    assert "Traceback" not in result.stderr
