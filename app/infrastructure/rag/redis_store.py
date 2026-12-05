"""Índice vectorial en Redis Search: un HASH por chunk con metadata de origen."""

from __future__ import annotations

import logging
import re
from typing import Any

import numpy as np
from redis.commands.search.aggregation import AggregateRequest
from redis.commands.search import reducers
from redis.commands.search.field import NumericField, TagField, TextField, VectorField
from redis.commands.search.indexDefinition import IndexDefinition, IndexType
from redis.commands.search.query import Query
from redis.exceptions import ResponseError

from app.config.settings import settings
from app.infrastructure.cache.redis_client import get_redis_binary_sync
from app.infrastructure.rag.models import DocumentRef, EntityFilter, RetrievedChunk

logger = logging.getLogger(__name__)

PREFIX = "rag:"
_TAGS = ("project", "entity_type", "entity_id", "document_id", "filename")
_index_listo = False


def _key(project: str, document_id: str, index: int) -> str:
    return f"{PREFIX}{project}:{document_id}:{index}"


def _esc(valor: str) -> str:
    return re.sub(r"([^A-Za-z0-9_])", r"\\\1", valor)


def _s(valor: Any) -> str:
    return valor.decode("utf-8", "ignore") if isinstance(valor, bytes) else str(valor or "")


def ensure_index() -> None:
    global _index_listo
    if _index_listo:
        return
    r = get_redis_binary_sync()
    try:
        r.ft(settings.APP_RAG_INDEX).info()
    except ResponseError:
        schema = (
            *(TagField(t) for t in _TAGS),
            TextField("content"),
            NumericField("chunk_index"),
            VectorField(
                "embedding",
                "HNSW",
                {
                    "TYPE": "FLOAT32",
                    "DIM": settings.APP_EMBEDDING_DIMENSIONS,
                    "DISTANCE_METRIC": "COSINE",
                },
            ),
        )
        r.ft(settings.APP_RAG_INDEX).create_index(
            schema, definition=IndexDefinition(prefix=[PREFIX], index_type=IndexType.HASH)
        )
        logger.info("Índice RAG %s creado", settings.APP_RAG_INDEX)
    _index_listo = True


def delete_document(project: str, document_id: str) -> int:
    r = get_redis_binary_sync()
    keys = list(r.scan_iter(match=f"{PREFIX}{project}:{document_id}:*", count=500))
    if keys:
        r.delete(*keys)
    return len(keys)


def upsert_document(ref: DocumentRef, chunks: list[str], vectores: list[list[float]]) -> None:
    pipe = get_redis_binary_sync().pipeline(transaction=False)
    for i, (chunk, vector) in enumerate(zip(chunks, vectores)):
        pipe.hset(
            _key(ref.project, ref.document_id, i),
            mapping={
                "project": ref.project,
                "entity_type": ref.entity_type,
                "entity_id": ref.entity_id,
                "document_id": ref.document_id,
                "filename": ref.filename,
                "content": chunk,
                "chunk_index": i,
                "embedding": np.array(vector, dtype=np.float32).tobytes(),
            },
        )
    pipe.execute()


def filter_expression(project: str, filtros: list[EntityFilter]) -> str | None:
    partes = [
        f"(@entity_type:{{{_esc(f.entity_type)}}} @entity_id:{{{' | '.join(_esc(i) for i in f.entity_ids)}}})"
        for f in filtros
        if f.entity_ids
    ]
    if not partes:
        return None
    return f"@project:{{{_esc(project)}}} ({' | '.join(partes)})"


def search(project: str, filtros: list[EntityFilter], vector: list[float], k: int) -> list[RetrievedChunk]:
    expr = filter_expression(project, filtros)
    if expr is None:
        return []
    ensure_index()
    query = (
        Query(f"({expr})=>[KNN {k} @embedding $vec AS score]")
        .sort_by("score")
        .return_fields(*_TAGS, "content", "chunk_index", "score")
        .paging(0, k)
        .dialect(2)
    )
    res = get_redis_binary_sync().ft(settings.APP_RAG_INDEX).search(
        query, query_params={"vec": np.array(vector, dtype=np.float32).tobytes()}
    )
    return [
        RetrievedChunk(
            project=_s(getattr(d, "project", "")),
            entity_type=_s(getattr(d, "entity_type", "")),
            entity_id=_s(getattr(d, "entity_id", "")),
            document_id=_s(getattr(d, "document_id", "")),
            filename=_s(getattr(d, "filename", "")),
            chunk_index=int(_s(getattr(d, "chunk_index", "0")) or 0),
            content=_s(getattr(d, "content", "")),
            score=round(1 - float(_s(getattr(d, "score", "1")) or 1), 3),
        )
        for d in res.docs
    ]


def stats(project: str, filtros: list[EntityFilter]) -> list[dict[str, Any]]:
    """Documentos indexados y número de chunks por documento."""
    expr = filter_expression(project, filtros)
    if expr is None:
        return []
    ensure_index()
    campos = [f"@{t}" for t in _TAGS[1:]]
    req = (
        AggregateRequest(expr)
        .load(*campos)
        .group_by(campos, reducers.count().alias("chunks"))
        .dialect(2)
    )
    res = get_redis_binary_sync().ft(settings.APP_RAG_INDEX).aggregate(req)
    out: list[dict[str, Any]] = []
    for fila in res.rows:
        valores = [_s(v) for v in fila]
        item = dict(zip(valores[::2], valores[1::2]))
        item["chunks"] = int(item.get("chunks") or 0)
        out.append(item)
    return sorted(out, key=lambda x: x.get("filename", ""))
