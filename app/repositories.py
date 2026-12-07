"""Query SQL. Tutte le query storiche usano validity @> data (indici GiST)."""

from __future__ import annotations

from datetime import date
from typing import Any

from psycopg import Connection

Row = dict[str, Any]
Conn = Connection[Row]


def get_instrument(conn: Conn, isin: str) -> Row | None:
    return conn.execute(
        """
        SELECT i.*, s.issuer_code, s.name AS issuer_name, s.issuer_type,
               s.is_intl_org_ratified_it,
               s.country_code AS issuer_country, src.url AS source_url
        FROM instruments i
        JOIN issuers s USING (issuer_id)
        LEFT JOIN sources src ON src.source_id = i.source_id
        WHERE i.isin = %s
        """,
        (isin,),
    ).fetchone()


def list_status(conn: Conn, country: str | None, list_code: str, on: date) -> bool | None:
    """Lo Stato è nella lista alla data? None = non lo sappiamo (lista non ricostruita).

    L'assenza di una riga in countries_whitelist vale "fuori lista" solo se la lista
    è coperta da list_coverage a quella data.
    """
    row = conn.execute(
        """
        SELECT
            EXISTS (SELECT 1 FROM list_coverage
                    WHERE list_code = %(list)s AND known_from <= %(on)s::date) AS covered,
            EXISTS (SELECT 1 FROM countries_whitelist
                    WHERE country_code = %(country)s AND list_code = %(list)s
                      AND validity @> %(on)s::date) AS listed
        """,
        {"country": country, "list": list_code, "on": on},
    ).fetchone()
    assert row is not None
    if row["listed"]:
        return True
    return False if row["covered"] else None


def get_regime_rates(conn: Conn, regime: str, on: date) -> list[Row]:
    return conn.execute(
        """
        SELECT r.tax_type, r.rate, r.legal_ref, r.valid_from, r.valid_to, src.url AS source_url
        FROM tax_rules r
        LEFT JOIN sources src USING (source_id)
        WHERE r.regime_code = %s AND r.taxpayer_type = 'ANY'
          AND r.tax_type IN ('CAPITAL_INCOME', 'CAPITAL_GAIN')
          AND r.validity @> %s::date
        ORDER BY r.tax_type
        """,
        (regime, on),
    ).fetchall()


def get_current_coupon(conn: Conn, isin: str, on: date) -> Row | None:
    """Cedola in maturazione alla data (base per il calcolo del rateo)."""
    return conn.execute(
        """
        SELECT accrual_start, accrual_end, payment_date, annual_rate,
               gross_amount_per_100, status
        FROM coupon_schedules
        WHERE isin = %s AND flow_type = 'COUPON' AND status <> 'CANCELLED'
          AND daterange(accrual_start, accrual_end, '[)') @> %s::date
        """,
        (isin, on),
    ).fetchone()


def get_cash_flows(conn: Conn, isin: str) -> list[Row]:
    return conn.execute(
        """
        SELECT flow_type, accrual_start, accrual_end, payment_date, annual_rate,
               gross_amount_per_100, index_ratio, status
        FROM coupon_schedules
        WHERE isin = %s
        ORDER BY payment_date, flow_type
        """,
        (isin,),
    ).fetchall()


def get_tax_rules(conn: Conn, on: date, tax_type: str | None) -> list[Row]:
    return conn.execute(
        """
        SELECT r.tax_type, r.regime_code, r.taxpayer_type, r.rate, r.min_amount, r.max_amount,
               r.valid_from, r.valid_to, r.description, r.legal_ref, src.url AS source_url
        FROM tax_rules r
        LEFT JOIN sources src USING (source_id)
        WHERE r.validity @> %(on)s::date
          AND (%(tax_type)s::text IS NULL OR r.tax_type = %(tax_type)s::text)
        ORDER BY r.tax_type, r.regime_code, r.taxpayer_type
        """,
        {"on": on, "tax_type": tax_type},
    ).fetchall()


def get_fx_rate(conn: Conn, currency: str, rate_type: str, on: date) -> Row | None:
    """Ultimo cambio pubblicato alla data (lookup as-of, coperto dalla chiave primaria)."""
    return conn.execute(
        """
        SELECT f.rate_date, f.units_per_eur, src.url AS source_url
        FROM fx_rates f
        LEFT JOIN sources src USING (source_id)
        WHERE f.currency = %s AND f.rate_type = %s AND f.rate_date <= %s::date
        ORDER BY f.rate_date DESC
        LIMIT 1
        """,
        (currency, rate_type, on),
    ).fetchone()


def get_ivafe_rule(conn: Conn, regime: str, on: date) -> Row | None:
    """Aliquota IVAFE per le persone fisiche alla data (la riga specifica prevale su ANY)."""
    return conn.execute(
        """
        SELECT r.regime_code, r.rate, r.legal_ref, r.valid_from, r.valid_to,
               src.url AS source_url
        FROM tax_rules r
        LEFT JOIN sources src USING (source_id)
        WHERE r.tax_type = 'IVAFE' AND r.regime_code = %s
          AND r.taxpayer_type IN ('NATURAL_PERSON', 'ANY')
          AND r.validity @> %s::date
        ORDER BY (r.taxpayer_type = 'ANY')
        LIMIT 1
        """,
        (regime, on),
    ).fetchone()
