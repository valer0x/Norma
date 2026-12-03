"""Applicazione FastAPI. Avvio: uvicorn app.main:app"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api.v1 import router as v1_router
from app.core.db import close_pool
from app.core.errors import install_error_handlers

DESCRIPTION = """
Dati anagrafici e regole fiscali italiane sugli strumenti finanziari, **con storico**:
ogni endpoint accetta `?date=AAAA-MM-GG` e risponde con le regole in vigore a quella data.

Aliquote e importi sono stringhe decimali (`"0.125"` = 12,5%), mai numeri in virgola mobile.
Ogni regola riporta il riferimento normativo e la fonte.

**Avvertenza:** dati a scopo informativo, non costituiscono consulenza fiscale.
"""


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    yield
    close_pool()


def create_app() -> FastAPI:
    app = FastAPI(title="Norma API", version="0.1.0", description=DESCRIPTION, lifespan=lifespan)
    install_error_handlers(app)
    app.include_router(v1_router)

    @app.get("/health", tags=["system"])
    def health() -> dict[str, str]:
        return {"status": "ok"}

    return app


app = create_app()
