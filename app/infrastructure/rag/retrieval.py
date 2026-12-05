"""Retrieval semántico filtrado por metadata (project + entidades)."""

from __future__ import annotations

from app.infrastructure.rag import embeddings, redis_store
from app.infrastructure.rag.models import EntityFilter, RetrievedChunk

MIN_SIMILARITY = 0.15


def retrieve(
    pregunta: str,
    project: str,
    filtros: list[EntityFilter],
    k: int = 6,
    min_similarity: float = MIN_SIMILARITY,
) -> list[RetrievedChunk]:
    if not pregunta.strip() or not embeddings.configurado():
        return []
    if not any(f.entity_ids for f in filtros):
        return []
    vector = embeddings.embed([pregunta])[0]
    return [c for c in redis_store.search(project, filtros, vector, k) if c.score >= min_similarity]


def format_context(chunks: list[RetrievedChunk], max_chars: int = 12000) -> str:
    partes: list[str] = []
    total = 0
    for c in chunks:
        parte = (
            f"[{c.filename}] ({c.entity_type} {c.entity_id}, fragmento {c.chunk_index + 1}, relevancia {c.score})\n"
            f"{c.content}"
        )
        if total + len(parte) > max_chars:
            break
        partes.append(parte)
        total += len(parte)
    return "\n\n---\n\n".join(partes)
