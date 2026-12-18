"""Sincronizza il dataset data/ nel database PostgreSQL.

data/ è la fonte di verità: dopo la sync il database contiene esattamente le
righe dei file, né più né meno, per le tabelle gestite qui. Le tabelle
alimentate da altre pipeline (osservazioni di indici) non vengono toccate.
Degli attributi fiscali degli strumenti (instrument_fiscal_attributes) la sync
gestisce le colonne dei fondi (data/fiscal/fund_attributes.csv). I cambi stanno
in data/fx/ (scritti da scripts/fetch_ecb_fx.py) e si sincronizzano come il resto,
in modalità bulk.

Garanzie:
* niente sync se la validazione fallisce;
* tutto in una sola transazione: o passa tutto, o non cambia nulla;
* idempotente: rilanciata sugli stessi file non modifica nulla
  (INSERT ... ON CONFLICT DO UPDATE solo se qualche valore è cambiato);
* i vincoli differiti (SCD2, periodi cedolari) vengono verificati prima del
  commit, con un errore esplicito.

Connessione: --dsn, oppure la variabile DATABASE_URL, oppure le variabili
standard di PostgreSQL (PGHOST, PGUSER, PGPASSWORD, PGDATABASE).

Uso:
    python scripts/sync_db.py [--dry-run] [--expect-no-changes]
"""

from __future__ import annotations

import argparse
import io
import os
import sys
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import psycopg
from psycopg import sql
from psycopg.rows import tuple_row

if __package__ in (None, ""):  # esecuzione diretta: python scripts/sync_db.py
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts.validate_data import Dataset, load_and_validate


# ---------------------------------------------------------------------------
# Conversioni: i file contengono stringhe, il DB riceve tipi Python espliciti
# (Decimal e mai float per i valori finanziari).
# ---------------------------------------------------------------------------
def _text(value: Any) -> Any:
    return value


def _date(value: Any) -> date | None:
    return None if value is None else date.fromisoformat(value)


def _decimal(value: Any) -> Decimal | None:
    return None if value is None else Decimal(value)


def _int(value: Any) -> int | None:
    return None if value is None else int(value)


def _bool(value: Any) -> bool | None:
    return None if value is None else value == "true"


@dataclass(frozen=True)
class Column:
    name: str
    convert: Callable[[Any], Any] = _text
    source: str | None = None  # campo nei file, se diverso dal nome colonna
    value_sql: str | None = None  # espressione SQL al posto del semplice parametro; {} = parametro


@dataclass(frozen=True)
class TableSync:
    table: str
    dataset: str
    key: tuple[str, ...]
    columns: tuple[Column, ...]
    # Tabelle grandi (serie storiche): COPY in una tabella temporanea e un solo upsert,
    # invece di una query per riga. Stesse garanzie, stessi conteggi.
    bulk: bool = False

    @property
    def non_key(self) -> tuple[Column, ...]:
        return tuple(c for c in self.columns if c.name not in self.key)

    def params(self, data: dict[str, Any]) -> dict[str, Any]:
        return {c.name: c.convert(data.get(c.source or c.name)) for c in self.columns}


C = Column
# Ordine = ordine delle dipendenze (prima i "genitori"). Le cancellazioni avvengono al contrario.
TABLES: tuple[TableSync, ...] = (
    TableSync(
        "sources", "sources", ("source_id",),
        (C("source_id"), C("publisher"), C("title"), C("legal_ref"), C("url"),
         C("published_on", _date), C("notes")),
    ),
    TableSync(
        "countries", "countries", ("country_code",),
        (C("country_code"), C("name_it"), C("name_en")),
    ),
    TableSync(
        "reference_series", "reference_series", ("series_code",),
        (C("series_code"), C("name"), C("publisher"), C("frequency"), C("unit"),
         C("base_period"), C("source_id")),
    ),
    TableSync(
        "issuers", "issuers", ("issuer_code",),
        (C("issuer_code"), C("lei"), C("name"), C("issuer_type"), C("country_code"),
         C("is_intl_org_ratified_it", _bool), C("source_id")),
    ),
    TableSync(
        "instruments", "instruments", ("isin",),
        (C("isin"), C("name"), C("instrument_class"), C("product_line"),
         C("issuer_id", source="issuer_code",
           value_sql="(SELECT issuer_id FROM issuers WHERE issuer_code = {})"),
         C("currency"), C("status"), C("issue_date", _date), C("maturity_date", _date),
         C("is_perpetual", _bool), C("coupon_type"), C("coupon_frequency", _int),
         C("day_count"), C("min_denomination", _decimal), C("floating_series"),
         C("floating_spread", _decimal), C("inflation_series"), C("fund_domicile"),
         C("source_id")),
    ),
    TableSync(
        "list_coverage", "list_coverage", ("list_code",),
        (C("list_code"), C("known_from", _date), C("source_id"), C("notes")),
    ),
    TableSync(
        "countries_whitelist", "countries_whitelist",
        ("country_code", "list_code", "valid_from"),
        (C("country_code"), C("list_code"), C("valid_from", _date), C("valid_to", _date),
         C("source_id"), C("notes")),
    ),
    TableSync(
        "tax_rules", "tax_rules",
        ("tax_type", "regime_code", "taxpayer_type", "valid_from"),
        (C("tax_type"), C("regime_code"), C("taxpayer_type"), C("valid_from", _date),
         C("rate", _decimal), C("min_amount", _decimal), C("max_amount", _decimal),
         C("valid_to", _date), C("description"), C("legal_ref"), C("source_id")),
    ),
    TableSync(
        "instrument_fiscal_attributes", "fund_attributes", ("isin", "valid_from"),
        (C("isin"), C("valid_from", _date), C("fund_regime"),
         C("govt_bond_share", _decimal), C("valid_to", _date), C("source_id")),
    ),
    TableSync(
        "dividend_withholding", "dividend_withholding", ("country_code", "valid_from"),
        (C("country_code"), C("valid_from", _date), C("valid_to", _date),
         C("statutory_rate", _decimal), C("treaty_rate", _decimal),
         C("statutory_source_id"), C("treaty_source_id"), C("notes")),
    ),
    TableSync(
        "coupon_schedules", "coupons", ("isin", "flow_type", "payment_date"),
        (C("isin"), C("flow_type"), C("payment_date", _date), C("accrual_start", _date),
         C("accrual_end", _date), C("record_date", _date), C("annual_rate", _decimal),
         C("gross_amount_per_100", _decimal), C("index_ratio", _decimal), C("status"),
         C("fixed_on", _date), C("source_id")),
    ),
    TableSync(
        "fx_rates", "fx_rates", ("currency", "rate_type", "rate_date"),
        (C("currency"), C("rate_type"), C("rate_date", _date), C("units_per_eur", _decimal),
         C("source_id")),
        bulk=True,
    ),
)  # fmt: skip


# ---------------------------------------------------------------------------
# SQL
# ---------------------------------------------------------------------------
def _cols(spec: TableSync) -> sql.Composed:
    return sql.SQL(", ").join(sql.Identifier(c.name) for c in spec.columns)


def _upsert_sql(spec: TableSync, rows: sql.Composable | None = None) -> sql.Composed:
    """INSERT ... ON CONFLICT DO UPDATE, solo se qualche valore è cambiato.

    rows: da dove arrivano le righe; di default VALUES con un parametro per colonna.
    RETURNING (xmax = 0) distingue le righe inserite da quelle aggiornate.
    """
    table = sql.Identifier(spec.table)
    if rows is None:
        values = [
            sql.SQL(c.value_sql).format(sql.Placeholder(c.name)) if c.value_sql
            else sql.Placeholder(c.name)
            for c in spec.columns
        ]  # fmt: skip
        rows = sql.SQL("VALUES ({})").format(sql.SQL(", ").join(values))
    non_key = [sql.Identifier(c.name) for c in spec.non_key]
    return sql.SQL(
        "INSERT INTO {table} ({cols}) {rows} "
        "ON CONFLICT ({key}) DO UPDATE SET {assign} "
        "WHERE ROW({current}) IS DISTINCT FROM ROW({incoming}) "
        "RETURNING (xmax = 0) AS inserted"
    ).format(
        table=table,
        cols=_cols(spec),
        rows=rows,
        key=sql.SQL(", ").join(sql.Identifier(k) for k in spec.key),
        assign=sql.SQL(", ").join(sql.SQL("{c} = EXCLUDED.{c}").format(c=c) for c in non_key),
        current=sql.SQL(", ").join(sql.SQL("{t}.{c}").format(t=table, c=c) for c in non_key),
        incoming=sql.SQL(", ").join(sql.SQL("EXCLUDED.{c}").format(c=c) for c in non_key),
    )


def _staging(spec: TableSync) -> sql.Identifier:
    return sql.Identifier(f"_incoming_{spec.table}")


def _bulk_load(cur: psycopg.Cursor[Any], spec: TableSync, rows: list[dict[str, Any]]) -> None:
    """Copia le righe desiderate in una tabella temporanea (COPY: una sola andata e ritorno)."""
    assert not any(c.value_sql for c in spec.columns), "value_sql non supportato in modalità bulk"
    staging = _staging(spec)
    cur.execute(sql.SQL("DROP TABLE IF EXISTS {}").format(staging))
    cur.execute(
        sql.SQL("CREATE TEMP TABLE {s} AS SELECT {cols} FROM {t} WITH NO DATA").format(
            s=staging, cols=_cols(spec), t=sql.Identifier(spec.table)
        )
    )
    copy_sql = sql.SQL("COPY {s} ({cols}) FROM STDIN").format(s=staging, cols=_cols(spec))
    with cur.copy(copy_sql) as copy:
        for row in rows:
            copy.write_row([row[c.name] for c in spec.columns])


def _bulk_upsert_sql(spec: TableSync) -> sql.Composed:
    rows = sql.SQL("SELECT {cols} FROM {s}").format(cols=_cols(spec), s=_staging(spec))
    return _upsert_sql(spec, rows)


def _bulk_delete_sql(spec: TableSync) -> sql.Composed:
    """Elimina le righe che non sono più nella tabella temporanea."""
    table, staging = sql.Identifier(spec.table), _staging(spec)
    return sql.SQL(
        "DELETE FROM {t} WHERE NOT EXISTS (SELECT 1 FROM {s} WHERE {cond}) RETURNING 1"
    ).format(
        t=table,
        s=staging,
        cond=sql.SQL(" AND ").join(
            sql.SQL("{s}.{k} = {t}.{k}").format(s=staging, t=table, k=sql.Identifier(k))
            for k in spec.key
        ),
    )


def _select_keys_sql(spec: TableSync) -> sql.Composed:
    return sql.SQL("SELECT {key} FROM {table}").format(
        key=sql.SQL(", ").join(sql.Identifier(k) for k in spec.key),
        table=sql.Identifier(spec.table),
    )


def _delete_sql(spec: TableSync) -> sql.Composed:
    return sql.SQL("DELETE FROM {table} WHERE {cond}").format(
        table=sql.Identifier(spec.table),
        cond=sql.SQL(" AND ").join(
            sql.SQL("{k} = {p}").format(k=sql.Identifier(k), p=sql.Placeholder(k)) for k in spec.key
        ),
    )


# ---------------------------------------------------------------------------
# Sync
# ---------------------------------------------------------------------------
@dataclass
class TableResult:
    table: str
    inserted: int = 0
    updated: int = 0
    deleted: int = 0
    unchanged: int = 0

    @property
    def changes(self) -> int:
        return self.inserted + self.updated + self.deleted


def sync(conn: psycopg.Connection[Any], dataset: Dataset) -> list[TableResult]:
    """Allinea il DB al dataset nella transazione corrente. Il commit spetta al chiamante."""
    results = {spec.table: TableResult(spec.table) for spec in TABLES}
    desired: dict[str, set[tuple[Any, ...]]] = {}

    # Righe come tuple, qualunque sia il row_factory della connessione ricevuta.
    with conn.cursor(row_factory=tuple_row) as cur:
        for spec in TABLES:
            result = results[spec.table]
            rows = [spec.params(record.data) for record in dataset.get(spec.dataset)]
            desired[spec.table] = {tuple(params[k] for k in spec.key) for params in rows}
            if spec.bulk:
                _bulk_load(cur, spec, rows)
                cur.execute(_bulk_upsert_sql(spec))
                flags = [row[0] for row in cur.fetchall()]
                result.inserted += sum(flags)
                result.updated += len(flags) - sum(flags)
                result.unchanged += len(rows) - len(flags)
                continue
            query = _upsert_sql(spec)
            for params in rows:
                cur.execute(query, params)
                row = cur.fetchone()
                if row is None:
                    result.unchanged += 1
                elif row[0]:
                    result.inserted += 1
                else:
                    result.updated += 1

        for spec in reversed(TABLES):  # prima i "figli", poi i "genitori"
            if spec.bulk:
                cur.execute(_bulk_delete_sql(spec))
                results[spec.table].deleted += len(cur.fetchall())
                cur.execute(sql.SQL("DROP TABLE {}").format(_staging(spec)))
                continue
            cur.execute(_select_keys_sql(spec))
            existing = {tuple(row) for row in cur.fetchall()}
            delete = _delete_sql(spec)
            for stale in sorted(existing - desired[spec.table], key=repr):
                cur.execute(delete, dict(zip(spec.key, stale, strict=True)))
                results[spec.table].deleted += 1

        # I vincoli differiti scatterebbero al COMMIT: verifichiamoli adesso.
        cur.execute("SET CONSTRAINTS ALL IMMEDIATE")

    return [results[spec.table] for spec in TABLES]


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def _print_report(results: list[TableResult]) -> None:
    print(f"{'tabella':<22}{'nuove':>8}{'modificate':>12}{'eliminate':>11}{'invariate':>11}")
    for r in results:
        print(f"{r.table:<22}{r.inserted:>8}{r.updated:>12}{r.deleted:>11}{r.unchanged:>11}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Sincronizza data/ nel database PostgreSQL.")
    parser.add_argument(
        "--data-dir", type=Path, default=Path(__file__).resolve().parent.parent / "data"
    )
    parser.add_argument("--dsn", default=os.environ.get("DATABASE_URL", ""))
    parser.add_argument(
        "--dry-run", action="store_true", help="mostra cosa cambierebbe, poi annulla tutto"
    )
    parser.add_argument(
        "--expect-no-changes",
        action="store_true",
        help="fallisce se il DB non è già allineato (verifica di idempotenza in CI)",
    )
    args = parser.parse_args(argv)
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(encoding="utf-8")

    dataset, issues = load_and_validate(args.data_dir)
    errors = [i for i in issues if i.level == "error"]
    for issue in issues:
        print(issue.as_text())
    if errors:
        print(f"\nSync annullata: {len(errors)} errori di validazione.")
        return 1
    if not any(dataset.tables.values()):
        print("Sync annullata: il dataset è vuoto (cartella sbagliata?).")
        return 1

    try:
        with psycopg.connect(args.dsn) as conn:
            results = sync(conn, dataset)
            _print_report(results)
            changes = sum(r.changes for r in results)
            if args.expect_no_changes and changes:
                conn.rollback()
                print(
                    f"\nERRORE: attese 0 modifiche, trovate {changes}: la sync non è idempotente."
                )
                return 1
            if args.dry_run:
                conn.rollback()
                print(f"\nDry run: {changes} modifiche NON applicate.")
            else:
                conn.commit()
                print(f"\nSync completata: {changes} modifiche applicate.")
    except psycopg.Error as exc:
        print(f"\nSync annullata, nessuna modifica applicata. Errore del database:\n{exc}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
