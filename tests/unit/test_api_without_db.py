"""Comportamento dell'API che non richiede il database: validazione ed errori RFC 7807.

get_conn è sostituita da un oggetto vuoto: se un endpoint provasse a usarlo,
il test fallirebbe con un AttributeError.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from app.core.db import get_conn
from app.main import create_app


def _fake_conn() -> Iterator[object]:
    yield object()


@pytest.fixture
def client() -> Iterator[TestClient]:
    app = create_app()
    app.dependency_overrides[get_conn] = _fake_conn
    with TestClient(app) as c:
        yield c


def test_health(client: TestClient) -> None:
    assert client.get("/health").json() == {"status": "ok"}


def test_invalid_isin_is_a_problem_document(client: TestClient) -> None:
    response = client.get("/api/v1/instruments/IT0005671274")  # cifra di controllo errata
    assert response.status_code == 422
    assert response.headers["content-type"] == "application/problem+json"
    body = response.json()
    assert body["type"] == "urn:norma:problem:invalid-isin"
    assert body["status"] == 422
    assert body["instance"] == "/api/v1/instruments/IT0005671274"
    assert "cifra di controllo" in body["detail"]


def test_invalid_date_is_a_problem_document(client: TestClient) -> None:
    response = client.get("/api/v1/tax-rules", params={"date": "2023-02-30"})
    assert response.status_code == 422
    assert response.headers["content-type"] == "application/problem+json"
    body = response.json()
    assert body["type"] == "urn:norma:problem:invalid-parameter"
    assert body["errors"][0]["field"] == "query.date"


def test_invalid_enum_is_a_problem_document(client: TestClient) -> None:
    response = client.get("/api/v1/tax-rules", params={"tax_type": "VAT"})
    assert response.status_code == 422
    assert response.json()["errors"][0]["field"] == "query.tax_type"


def test_unknown_route_is_a_problem_document(client: TestClient) -> None:
    response = client.get("/api/v1/nope")
    assert response.status_code == 404
    assert response.headers["content-type"] == "application/problem+json"
    assert response.json()["type"] == "about:blank"


def test_openapi_is_published(client: TestClient) -> None:
    spec = client.get("/openapi.json").json()
    assert spec["info"]["title"] == "Norma API"
    assert "/api/v1/instruments/{isin}" in spec["paths"]


@pytest.mark.parametrize("currency", ["EUR", "US", "U5D"])
def test_invalid_currency(client: TestClient, currency: str) -> None:
    response = client.get(f"/api/v1/fx/{currency}")
    assert response.status_code == 422
    assert response.json()["type"] == "urn:norma:problem:invalid-currency"


def test_fx_rate_in_the_future(client: TestClient) -> None:
    response = client.get("/api/v1/fx/USD", params={"date": "2999-01-01"})
    assert response.status_code == 422
    assert response.json()["type"] == "urn:norma:problem:date-in-future"


@pytest.mark.parametrize(
    ("params", "status", "problem"),
    [
        ({"value": "1000", "country": "CW", "year": 2025}, 422, "privileged-status-unknown"),
        ({"value": "1000", "country": "US", "year": 2025, "held_to": "2024-12-31"}, 422,
         "invalid-holding-period"),
        ({"value": "1000", "country": "US", "year": 2012}, 422, "invalid-parameter"),
        ({"value": "1000", "country": "US", "year": 2025, "share": "2"}, 422, "invalid-parameter"),
    ],
)  # fmt: skip
def test_ivafe_input_errors(
    client: TestClient, params: dict[str, object], status: int, problem: str
) -> None:
    response = client.get("/api/v1/ivafe", params=params)
    assert response.status_code == status
    assert response.json()["type"].endswith(problem)
