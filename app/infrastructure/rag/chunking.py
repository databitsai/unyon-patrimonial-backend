"""Chunking por caracteres con solapamiento, cortando en punto o espacio."""

from __future__ import annotations

CHUNK_SIZE = 1000
CHUNK_OVERLAP = 200
MIN_CHUNK_CHARS = 20


def chunk_text(texto: str, size: int = CHUNK_SIZE, overlap: int = CHUNK_OVERLAP) -> list[str]:
    texto = texto.strip()
    chunks: list[str] = []
    inicio = 0
    while inicio < len(texto):
        fin = inicio + size
        chunk = texto[inicio:fin]
        if fin < len(texto):
            corte = max(chunk.rfind("."), chunk.rfind(" "))
            if corte > size // 2:
                chunk = chunk[: corte + 1]
                fin = inicio + corte + 1
        chunks.append(chunk.strip())
        if fin >= len(texto):
            break
        inicio = fin - overlap
    return [c for c in chunks if len(c) >= MIN_CHUNK_CHARS]
