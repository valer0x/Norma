"""Fixture per i test contro un PostgreSQL reale (attivi solo con NORMA_TEST_DSN)."""

from __future__ import annotations

import os
from collections.abc import Iterator
from typing import Any

import pytest

psycopg = pytest.importorskip("psycopg")

DSN = os.environ.get("NORMA_TEST_DSN")


@pytest.fixture
def conn() -> Iterator[Any]:
    """Connessione in una transazione che viene sempre annullata: il DB resta com'era."""
    if not DSN:
        pytest.skip("NORMA_TEST_DSN non impostata")
    from psycopg.rows import dict_row

    connection = psycopg.connect(DSN, row_factory=dict_row)
    try:
        # Si parte da tabelle vuote; TRUNCATE è transazionale, il rollback finale lo annulla.
        connection.execute(
            "TRUNCATE sources, countries, reference_series, issuers, instruments, "
            "list_coverage, countries_whitelist, tax_rules, instrument_fiscal_attributes, "
            "dividend_withholding, coupon_schedules, fx_rates CASCADE"
        )
        yield connection
    finally:
        connection.rollback()
        connection.close()
