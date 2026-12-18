"""LEI (ISO 17442): 18 alfanumerici + 2 check digit, ISO 7064 MOD 97-10.

Stessa logica della funzione SQL ``lei_is_valid`` in supabase/migrations.
"""

from __future__ import annotations

import re

_LEI_RE = re.compile(r"[A-Z0-9]{18}[0-9]{2}")


def is_valid_lei(value: str) -> bool:
    if not _LEI_RE.fullmatch(value):
        return False
    remainder = 0
    for ch in value:
        if ch.isdigit():
            remainder = (remainder * 10 + int(ch)) % 97
        else:
            remainder = (remainder * 100 + ord(ch) - 55) % 97
    return remainder == 1
