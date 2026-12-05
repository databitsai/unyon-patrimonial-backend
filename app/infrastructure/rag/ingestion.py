"""Ingesta RAG: texto → chunks → embeddings → Redis."""

from __future__ import annotations

from app.infrastructure.rag import embeddings, redis_store
from app.infrastructure.rag.chunking import chunk_text
from app.infrastructure.rag.models import DocumentRef


def ingest_text(ref: DocumentRef, texto: str, bloques: list[str] | None = None) -> int:
    """Reemplaza los chunks previos del documento; regresa cuántos quedaron indexados.
    `bloques`: fragmentos ya armados (p. ej. filas de una hoja de cálculo); si vienen, no se re-cortan."""
    redis_store.ensure_index()
    redis_store.delete_document(ref.project, ref.document_id)
    chunks = [b for b in (bloques or []) if b.strip()] or chunk_text(texto)
    if not chunks:
        return 0
    vectores = embeddings.embed([f"[{ref.filename}]\n{c}" for c in chunks])
    redis_store.upsert_document(ref, chunks, vectores)
    return len(chunks)


def remove_document(project: str, document_id: str) -> int:
    return redis_store.delete_document(project, document_id)
