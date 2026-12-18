"""Riferimenti normativi citati nei testi di Norma, secondo la data.

Dal 1-1-2027 si applicano il nuovo TUIR (D.Lgs. 117/2026, art. 377) e il testo unico
versamenti e riscossione (D.Lgs. 33/2025, art. 243): le regole non cambiano, cambia dove
sono scritte (abrogazioni: D.Lgs. 117/2026, art. 376; D.Lgs. 33/2025, art. 241).
Corrispondenze verificate su Normattiva il 18-12-2026. Replica SQL:
norma_private.law_ref (supabase/migrations/20261218060000_legal_refs_2027.sql).
"""

from __future__ import annotations

from datetime import date

NEW_CODES_FROM = date(2027, 1, 1)

# chiave -> (fino al 31/12/2026, dal 1/1/2027)
LAW_REFS: dict[str, tuple[str, str]] = {
    "OICR_INCOME": ("TUIR art. 44, c. 1, lett. g", "D.Lgs. 117/2026, art. 46, c. 1, lett. h"),
    "OICR_LOSS": ("TUIR art. 67, c. 1, lett. c-ter", "D.Lgs. 117/2026, art. 76, c. 1, lett. f"),
    "LOSS_CARRY_FORWARD": ("TUIR art. 68, c. 5", "D.Lgs. 117/2026, art. 77, c. 6"),
    "OICR_NOT_SUPERVISED": ("L. 77/1983, art. 10-ter, c. 6", "D.Lgs. 33/2025, art. 59, c. 9 e 10"),
    "INTL_ORG_EQUIVALENT": (
        "D.Lgs. 461/1997, art. 12, c. 13-bis",
        "D.Lgs. 117/2026, art. 46, c. 4",
    ),
    "FOREIGN_TAX_CREDIT": ("TUIR art. 165", "D.Lgs. 117/2026, art. 185"),
    "PRIVILEGED_TAX_STATES": ("TUIR art. 47-bis", "D.Lgs. 117/2026, art. 162"),
    "FOREIGN_DIVIDEND_WITHHOLDING": (
        "D.P.R. 600/1973, art. 27, c. 4",
        "D.Lgs. 33/2025, art. 55, c. 6 e 7",
    ),
}


def law_ref(key: str, on: date) -> str:
    """Riferimento in vigore alla data; KeyError se la chiave non esiste."""
    old, new = LAW_REFS[key]
    return new if on >= NEW_CODES_FROM else old
