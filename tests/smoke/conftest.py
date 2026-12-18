"""Fixture per gli smoke test contro l'API pubblica (attivi solo con NORMA_API_BASE_URL).

Fanno solo richieste GET in lettura: si possono lanciare contro Supabase in produzione.
"""

from __future__ import annotations

import os
from collections.abc import Iterator

import pytest

httpx = pytest.importorskip("httpx")

BASE_URL = os.environ.get("NORMA_API_BASE_URL", "").rstrip("/")
API_KEY = os.environ.get("NORMA_API_KEY", "")


@pytest.fixture(scope="session")
def api() -> Iterator[httpx.Client]:
    """Client verso https://<progetto>.supabase.co/rest/v1/rpc con la chiave pubblica."""
    if not BASE_URL or not API_KEY:
        pytest.skip("NORMA_API_BASE_URL o NORMA_API_KEY non impostate")
    with httpx.Client(
        base_url=f"{BASE_URL}/rest/v1/rpc", headers={"apikey": API_KEY}, timeout=30
    ) as client:
        yield client
