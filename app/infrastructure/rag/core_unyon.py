"""RAG vía CORE-UNYON (app_key=APP_CORE_UNYON_APP_KEY, purpose=documentos)."""

from __future__ import annotations

import logging
import time
from typing import Any

import httpx

from app.config.settings import settings
from app.infrastructure.rag.models import EntityFilter, RetrievedChunk
from app.infrastructure.rag.retrieval import retrieve as retrieve_local

logger = logging.getLogger(__name__)

PROJECT = "patrimonial"
FINALES = {"INDEXED", "FAILED", "UNSUPPORTED"}


def enabled() -> bool:
    return bool(
        settings.APP_CORE_UNYON_RAG_ENABLED and settings.APP_CORE_UNYON_API_URL and settings.APP_CORE_UNYON_API_KEY
    )


def _client(timeout: float = 30) -> httpx.Client:
    return httpx.Client(
        base_url=f"{settings.APP_CORE_UNYON_API_URL.rstrip('/')}/api/v1/rag",
        headers={"X-API-Key": settings.APP_CORE_UNYON_API_KEY},
        timeout=timeout,
    )


def _ref() -> dict[str, str]:
    return {"app_key": settings.APP_CORE_UNYON_APP_KEY, "purpose": settings.APP_CORE_UNYON_RAG_PURPOSE}


def _ids(filtros: list[EntityFilter]) -> list[str]:
    return [i for f in filtros for i in f.entity_ids]


def index_text(
    entity_type: str, entity_id: str, document_id: str, filename: str, texto: str, wait_seconds: int = 120
) -> int:
    """Indexa y espera el resultado (corre dentro del procesamiento en segundo plano). Regresa chunks."""
    with _client() as c:
        c.post(
            "/documents/text",
            json={
                **_ref(), "entity_type": entity_type, "entity_id": entity_id,
                "external_id": document_id, "filename": filename, "text": texto,
            },
        ).raise_for_status()
        limite = time.monotonic() + wait_seconds
        while time.monotonic() < limite:
            time.sleep(2)
            doc = c.get(f"/documents/external/{document_id}", params=_ref()).json()
            if doc.get("status") in FINALES:
                if doc["status"] != "INDEXED":
                    raise RuntimeError(doc.get("error") or doc["status"])
                return int(doc.get("chunks") or 0)
    raise TimeoutError("CORE-UNYON no terminó de indexar a tiempo (el documento sigue en cola)")


def retrieve(pregunta: str, filtros: list[EntityFilter], k: int = 6, min_similarity: float = 0.15) -> list[RetrievedChunk]:
    ids = _ids(filtros)
    if not pregunta.strip() or not ids:
        return []
    with _client(timeout=20) as c:
        res = c.post("/search", json={**_ref(), "query": pregunta, "entity_ids": ids, "k": k, "min_score": min_similarity})
        res.raise_for_status()
    return [
        RetrievedChunk(
            project=PROJECT,
            entity_type=h["entity_type"],
            entity_id=h["entity_id"],
            # El ID del documento en la plataforma es external_id; document_id es interno de CORE-UNYON.
            document_id=h.get("external_id") or h["document_id"],
            filename=h["filename"],
            chunk_index=h["chunk_index"],
            content=h["content"],
            score=h["score"],
        )
        for h in res.json()
    ]


def buscar(pregunta: str, filtros: list[EntityFilter], k: int) -> list[RetrievedChunk]:
    """Búsqueda para chat y overview: CORE-UNYON si está habilitado, si no el índice propio."""
    if enabled():
        return retrieve(pregunta, filtros, k=k)
    return retrieve_local(pregunta, PROJECT, filtros, k=k)


def stats(filtros: list[EntityFilter]) -> list[dict[str, Any]]:
    """Equivalente a redis_store.stats: documentos indexados y sus chunks."""
    ids = _ids(filtros)
    if not ids:
        return []
    with _client(timeout=20) as c:
        res = c.get("/documents", params={**_ref(), "entity_ids": ",".join(ids), "status": "INDEXED", "limit": 1000})
        res.raise_for_status()
    return [
        {
            "document_id": d.get("external_id") or d["id"],
            "filename": d["filename"],
            "entity_type": d["entity_type"],
            "entity_id": d["entity_id"],
            "chunks": d["chunks"],
        }
        for d in res.json()
    ]


def delete_document(document_id: str) -> None:
    with _client() as c:
        res = c.delete(f"/documents/external/{document_id}", params=_ref())
        if res.status_code != 404:
            res.raise_for_status()


def delete_entity(entity_type: str, entity_id: str) -> None:
    with _client() as c:
        c.delete("/entities", params={**_ref(), "entity_type": entity_type, "entity_id": entity_id}).raise_for_status()
