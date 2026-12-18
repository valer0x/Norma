"""Smoke test dell'API pubblica su Supabase: un controllo per endpoint con valori noti da data/,
più i codici d'errore. Solo GET: non modificano nulla.

Lancio: NORMA_API_BASE_URL=https://<progetto>.supabase.co NORMA_API_KEY=<chiave pubblica>
        pytest tests/smoke
"""

from __future__ import annotations

from typing import Any

import pytest

BTP = "IT0005671273"  # BTP 2.85% 01/02/2031 (data/instruments/govt_it/btp.csv)


def _ok(api: Any, path: str, **params: Any) -> Any:
    r = api.get(path, params=params)
    assert r.status_code == 200, f"{path} {params}: {r.status_code} {r.text}"
    return r.json()


def test_instrument(api: Any) -> None:
    body = _ok(api, "instrument", isin=BTP, as_of="2026-12-01")
    assert body["name"] == "BTP 2.85% 01/02/2031"
    assert body["tax"]["regime"] == "REDUCED_GOVT"
    assert body["tax"]["capital_income"]["rate"] == 0.125
    assert body["current_coupon"]["payment_date"] == "2027-02-01"


def test_cash_flows_json_and_csv(api: Any) -> None:
    rows = _ok(api, "cash_flows", isin=BTP, limit=2)
    assert [r["payment_date"] for r in rows] == ["2026-02-01", "2026-08-01"]
    assert rows[0]["gross_amount_per_100"] == 0.952582

    r = api.get("cash_flows", params={"isin": BTP, "limit": 1}, headers={"Accept": "text/csv"})
    assert r.status_code == 200
    assert r.text.splitlines()[0].startswith("flow_type,accrual_start")


def test_tax_rules_at(api: Any) -> None:
    rows = _ok(api, "tax_rules_at", as_of="2026-01-01", tax_type="eq.IVAFE")
    rates = {r["regime_code"]: r["rate"] for r in rows}
    assert rates == {"DEFAULT": 0.002, "PRIVILEGED_TAX_STATE": 0.004}


def test_fx_rate_ecb(api: Any) -> None:
    body = _ok(api, "fx_rate", currency="USD", as_of="2025-12-31")
    assert body["units_per_eur"] == 1.175
    assert body["rate_type"] == "ECB_REFERENCE"


def test_fx_rate_bdi_monthly_average(api: Any) -> None:
    body = _ok(api, "fx_rate", currency="USD", as_of="2025-12-01", rate_type="BDI_MONTHLY_AVG")
    assert body["units_per_eur"] == 1.1709


@pytest.mark.parametrize(("country", "tax"), [("US", 20.0), ("PA", 40.0)])
def test_ivafe_two_and_four_per_mille(api: Any, country: str, tax: float) -> None:
    body = _ok(api, "ivafe", value=10000, country=country, year=2025)
    assert body["tax"] == tax
    assert body["privileged_tax_state"] is (country == "PA")


def test_ivafe_converts_with_monthly_average(api: Any) -> None:
    body = _ok(api, "ivafe", value=1000, country="US", year=2025, currency="USD")
    assert body["fx"]["units_per_eur"] == 1.1709
    assert body["tax"] == 1.71


@pytest.mark.parametrize(
    ("path", "params", "status", "code"),
    [
        ("instrument", {"isin": "IT0000000000"}, 422, "invalid-isin"),
        ("instrument", {"isin": "US0378331005"}, 404, "instrument-not-found"),
        ("fx_rate", {"currency": "USD", "rate_type": "FOO"}, 422, "invalid-parameter"),
        ("fx_rate", {"currency": "XYZ"}, 404, "fx-rate-not-found"),
        ("ivafe", {"value": 100, "country": "U1", "year": 2025}, 422, "invalid-country"),
        (
            "ivafe",
            {"value": 100, "country": "US", "year": 2025, "share": 2},
            422,
            "invalid-parameter",
        ),
        (
            "ivafe",
            {
                "value": 100,
                "country": "US",
                "year": 2025,
                "held_from": "2025-06-01",
                "held_to": "2025-03-01",
            },
            422,
            "invalid-holding-period",
        ),
    ],
)
def test_errors(api: Any, path: str, params: dict[str, Any], status: int, code: str) -> None:
    r = api.get(path, params=params)
    assert r.status_code == status, r.text
    body = r.json()
    assert body["code"] == code
    assert body["message"]
