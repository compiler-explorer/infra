from __future__ import annotations

import requests
from lib.user_agent import ce_user_agent


def test_ce_user_agent_appends_contact_url():
    assert ce_user_agent("curl/8.0.1") == "curl/8.0.1 (+https://github.com/compiler-explorer/infra)"


def test_ce_user_agent_strips_product():
    assert ce_user_agent("  CE Bot  ") == "CE Bot (+https://github.com/compiler-explorer/infra)"


def test_ce_user_agent_defaults_to_requests_product():
    expected = f"python-requests/{requests.__version__} (+https://github.com/compiler-explorer/infra)"
    assert ce_user_agent() == expected
    assert ce_user_agent("   ") == expected
