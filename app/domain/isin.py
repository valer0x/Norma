"""ISIN (ISO 6166): 2 lettere paese + 9 alfanumerici + check digit Luhn.

Stessa logica della funzione SQL ``isin_is_valid`` in supabase/migrations:
le lettere diventano numeri (A=10 ... Z=35), poi Luhn sulla stringa di cifre
raddoppiando a partire dalla cifra più a destra del payload.
"""

from __future__ import annotations

import re

_ISIN_RE = re.compile(r"[A-Z]{2}[A-Z0-9]{9}[0-9]")
_PAYLOAD_RE = re.compile(r"[A-Z]{2}[A-Z0-9]{9}")


def isin_check_digit(payload: str) -> int:
    """Check digit per i primi 11 caratteri di un ISIN."""
    if not _PAYLOAD_RE.fullmatch(payload):
        raise ValueError(f"payload ISIN non valido: {payload!r}")
    digits = "".join(ch if ch.isdigit() else str(ord(ch) - 55) for ch in payload)
    total = 0
    double = True
    for ch in reversed(digits):
        d = int(ch)
        if double:
            d *= 2
            if d > 9:
                d -= 9
        total += d
        double = not double
    return (10 - total % 10) % 10


def is_valid_isin(value: str) -> bool:
    if not _ISIN_RE.fullmatch(value):
        return False
    return isin_check_digit(value[:11]) == int(value[11])
