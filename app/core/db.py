"""Connessioni al database: un pool creato al primo utilizzo.

Lazy di proposito: l'app parte (e risponde agli errori di validazione) anche
senza database raggiungibile, e i test possono sostituire get_conn.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from typing import Any

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

Connection = psycopg.Connection[dict[str, Any]]

_pool: ConnectionPool[Connection] | None = None


def get_pool() -> ConnectionPool[Connection]:
    global _pool
    if _pool is None:
        _pool = ConnectionPool(
            os.environ.get("DATABASE_URL", ""),
            connection_class=Connection,
            # prepare_threshold=None: niente prepared statement lato server, che il
            # pooler di Supabase in modalità transaction (porta 6543) non supporta.
            kwargs={"row_factory": dict_row, "prepare_threshold": None},
            min_size=1,
            max_size=int(os.environ.get("NORMA_DB_POOL_MAX", "10")),
            open=False,
        )
        _pool.open()
    return _pool


def close_pool() -> None:
    global _pool
    if _pool is not None:
        _pool.close()
        _pool = None


def get_conn() -> Iterator[Connection]:
    """Dipendenza FastAPI: una connessione dal pool per la durata della richiesta."""
    with get_pool().connection() as conn:
        yield conn
