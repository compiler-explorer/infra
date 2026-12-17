from __future__ import annotations

import requests

CE_USER_AGENT_URL = "https://github.com/compiler-explorer/infra"


def ce_user_agent(product: str = "") -> str:
    """Build a CE User-Agent as `product (+url)`, so every request carries a contact URL."""
    product = product.strip() or f"python-requests/{requests.__version__}"
    return f"{product} (+{CE_USER_AGENT_URL})"
