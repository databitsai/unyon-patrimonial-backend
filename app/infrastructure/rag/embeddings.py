"""Embeddings con OpenAI (mismo enfoque que el proyecto Soporte: lotes + reintentos)."""

from __future__ import annotations

import time

from openai import OpenAI

from app.config.settings import settings

BATCH_SIZE = 64
MAX_RETRIES = 3

_client: OpenAI | None = None


def configurado() -> bool:
    return bool(settings.APP_OPENAI_API_KEY.strip())


def _get_client() -> OpenAI:
    global _client
    if _client is None:
        _client = OpenAI(api_key=settings.APP_OPENAI_API_KEY, timeout=60)
    return _client


def embed(textos: list[str]) -> list[list[float]]:
    vectores: list[list[float]] = []
    for inicio in range(0, len(textos), BATCH_SIZE):
        lote = textos[inicio : inicio + BATCH_SIZE]
        for intento in range(MAX_RETRIES):
            try:
                res = _get_client().embeddings.create(
                    model=settings.APP_EMBEDDING_MODEL,
                    input=lote,
                    dimensions=settings.APP_EMBEDDING_DIMENSIONS,
                )
                vectores.extend(item.embedding for item in res.data)
                break
            except Exception:  # noqa: BLE001
                if intento == MAX_RETRIES - 1:
                    raise
                time.sleep(2 * (intento + 1))
    return vectores
