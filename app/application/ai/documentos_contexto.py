"""Texto COMPLETO de los documentos de un caso o colaborador para el chat.

La búsqueda por similitud (RAG) solo trae unos fragmentos; para preguntarle cualquier cosa a
cualquier documento subido, el chat recibe el texto íntegro de cada documento ya leído (el que
quedó guardado en GCS como `_ocr.txt` al procesarlo: no se vuelve a usar el OCR). El modelo tiene
ventana de 1M de tokens; si un expediente rebasa el presupuesto, entran los documentos que caben
y del resto el chat sigue recibiendo fragmentos del RAG.

El bloque armado se guarda en Redis por una firma de los documentos (id + fecha de lectura), así
que solo se reconstruye cuando se sube, borra o vuelve a leer un documento.
"""

from __future__ import annotations

import hashlib
import json
import logging
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any

from supabase import Client

from app.config.settings import settings
from app.application.ai.tablas_service import es_hoja
from app.infrastructure.cache.redis_client import get_redis_binary_sync
from app.infrastructure.repositories.supabase_document_repository import SupabaseDocumentRepository
from app.infrastructure.storage import gcs_client

logger = logging.getLogger(__name__)

PRESUPUESTO_CARACTERES = 800_000  # ≈ 200K tokens: deja holgura en la ventana de 1M
CACHE_TTL_SECONDS = 6 * 60 * 60


@dataclass
class DocumentosCompletos:
    texto: str = ""
    incluidos: list[dict[str, str]] = field(default_factory=list)
    omitidos: list[str] = field(default_factory=list)


def _documentos(db: Client, entity_type: str, entity_id: str) -> list[dict[str, Any]]:
    repo = SupabaseDocumentRepository(db)
    return repo.list_by_case(entity_id) if entity_type == "caso" else repo.list_by_collaborator(entity_id)


def _leidos(rows: list[dict[str, Any]]) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    salida = []
    for r in rows:
        meta = r.get("metadata") if isinstance(r.get("metadata"), dict) else {}
        ext = meta.get("extraction") if isinstance(meta.get("extraction"), dict) else {}
        # Las hojas de cálculo no van como texto: el chat las consulta con la herramienta de cálculo.
        if ext.get("status") == "DONE" and ext.get("text_path") and not es_hoja(r):
            salida.append((r, ext))
    # Orden estable (por fecha de subida) para que el bloque no cambie y la caché de Claude sirva.
    return sorted(salida, key=lambda x: (str(x[0].get("uploaded_at") or ""), str(x[0]["id"])))


def _nombre(row: dict[str, Any]) -> str:
    meta = row.get("metadata") if isinstance(row.get("metadata"), dict) else {}
    return str(meta.get("original_file_name") or row.get("document_name") or "documento")


def _descargar(path: str) -> str:
    try:
        return gcs_client.download_bytes(path).decode("utf-8", "ignore").strip()
    except Exception:  # noqa: BLE001
        logger.exception("No se pudo leer el texto guardado %s", path)
        return ""


def textos_completos(db: Client, entity_type: str, entity_id: str) -> DocumentosCompletos:
    try:
        leidos = _leidos(_documentos(db, entity_type, entity_id))
    except Exception:  # noqa: BLE001
        logger.exception("No se pudieron listar los documentos de %s %s", entity_type, entity_id)
        return DocumentosCompletos()
    if not leidos:
        return DocumentosCompletos()

    firma = hashlib.sha256(
        "|".join(f"{r['id']}:{e.get('finished_at') or ''}:{e.get('text_path')}" for r, e in leidos).encode()
    ).hexdigest()[:24]
    clave = f"{settings.APP_SLUG}:docs_completos:{entity_type}:{entity_id}:{firma}"
    try:
        raw = get_redis_binary_sync().get(clave)
        if raw:
            return DocumentosCompletos(**json.loads(raw))
    except Exception:  # noqa: BLE001
        logger.exception("No se pudo leer la caché de documentos completos")

    with ThreadPoolExecutor(max_workers=8) as pool:
        textos = list(pool.map(lambda x: _descargar(x[1]["text_path"]), leidos))

    resultado = DocumentosCompletos()
    partes: list[str] = []
    total = 0
    for (row, _ext), texto in zip(leidos, textos):
        nombre = _nombre(row)
        if not texto:
            continue
        bloque = f'<documento nombre="{nombre}" subido="{str(row.get("uploaded_at") or "")[:10]}">\n{texto}\n</documento>'
        if total + len(bloque) > PRESUPUESTO_CARACTERES:
            resultado.omitidos.append(nombre)
            continue
        partes.append(bloque)
        total += len(bloque)
        resultado.incluidos.append({"documentId": str(row["id"]), "filename": nombre})
    resultado.texto = "\n\n".join(partes)
    try:
        get_redis_binary_sync().set(
            clave,
            json.dumps(
                {"texto": resultado.texto, "incluidos": resultado.incluidos, "omitidos": resultado.omitidos},
                ensure_ascii=False,
            ),
            ex=CACHE_TTL_SECONDS,
        )
    except Exception:  # noqa: BLE001
        logger.exception("No se pudo guardar la caché de documentos completos")
    return resultado
