"""Tipos del motor RAG. Genéricos: no conocen la plataforma ni sus entidades."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class DocumentRef:
    """Origen de cada chunk; project separa la información entre proyectos."""

    project: str
    entity_type: str
    entity_id: str
    document_id: str
    filename: str


@dataclass(frozen=True)
class EntityFilter:
    entity_type: str
    entity_ids: tuple[str, ...]


@dataclass(frozen=True)
class RetrievedChunk:
    project: str
    entity_type: str
    entity_id: str
    document_id: str
    filename: str
    chunk_index: int
    content: str
    score: float
