"""Documentos escritos a mano: transcripción para revisar antes de usarla en el caso.

Flujo:
1. Se sube la foto/PDF → se transcribe con el OCR de manuscritos → queda «por revisar».
   Se guarda aparte (GCS + Redis): NO es documento del caso, no lo ve la IA ni el OCR normal.
2. El investigador compara la imagen con la transcripción y corrige el texto interpretado.
3. «Agregar al expediente»: se crea el documento del caso con el texto aprobado como texto leído
   (`_ocr.txt`) y se indexa; desde ahí lo usan el resumen, el chat, el análisis y el cierre.
   «Descartar» lo deja fuera.
"""

from __future__ import annotations

import json
import logging
import mimetypes
import re
import uuid
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, BackgroundTasks, Depends, File, HTTPException, UploadFile
from pydantic import BaseModel
from supabase import Client

from app.config.settings import settings
from app.api.dependencies import get_current_user, get_db, get_writer_user
from app.application.ai.document_processor import PROJECT
from app.infrastructure.cache.redis_client import get_redis_binary_sync
from app.infrastructure.ocr import manuscrito_client
from app.infrastructure.rag import core_unyon, embeddings, ingestion
from app.infrastructure.rag.models import DocumentRef
from app.infrastructure.repositories.supabase_caso_repository import SupabaseCasoRepository
from app.infrastructure.repositories.supabase_document_repository import SupabaseDocumentRepository
from app.infrastructure.storage import gcs_client

router = APIRouter(prefix="/manuscritos", tags=["manuscritos"])
logger = logging.getLogger(__name__)

MAX_BYTES = 25 * 1024 * 1024  # límite del servicio de lectura a mano
TIPOS = ("image/", "application/pdf")


class AceptarBody(BaseModel):
    texto: str


def _clave(case_id: str) -> str:
    # Hash por caso (un campo por documento): la lectura en segundo plano no pisa otros cambios.
    return f"{settings.APP_SLUG}:manuscritos:v2:caso:{case_id}"


def _leer(case_id: str) -> dict[str, Any]:
    raw = get_redis_binary_sync().hgetall(_clave(case_id)) or {}
    return {(k.decode() if isinstance(k, bytes) else k): json.loads(v) for k, v in raw.items()}


def _guardar_item(case_id: str, item: dict[str, Any]) -> None:
    get_redis_binary_sync().hset(_clave(case_id), item["id"], json.dumps(item, ensure_ascii=False))


def _leer_en_fondo(case_id: str, mid: str) -> None:
    """Lee el documento con unyon-ocr-handwrite (puede tardar ~1 min en frío) y deja el resultado."""
    item = _leer(case_id).get(mid)
    if not item:
        return
    try:
        data = gcs_client.download_bytes(item["ruta"])
        resultado = manuscrito_client.transcribir(data, item["mime"], item["archivo"])
        item.update(
            {
                "estado": "por_revisar",
                "lineas": resultado["lineas"],
                "interpretado": resultado["interpretado"],
                "confianza": resultado["confianza"],
                "dudas": resultado.get("dudas") or [],
                "paginas": resultado.get("paginas"),
                "simulado": resultado.get("simulado", False),
                "motor": resultado.get("motor"),
                "error": None,
            }
        )
    except manuscrito_client.ManuscritoError as exc:
        item.update({"estado": "error", "error": str(exc)})
    except Exception:  # noqa: BLE001
        logger.exception("Falló la lectura del manuscrito %s", mid)
        item.update({"estado": "error", "error": "No se pudo leer el documento; intenta de nuevo."})
    item["leidoEn"] = datetime.now(timezone.utc).isoformat()
    _guardar_item(case_id, item)


def _caso(db: Client, case_id: str) -> str:
    try:
        case_id = str(uuid.UUID(case_id))
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="Caso no encontrado") from exc
    if SupabaseCasoRepository(db).get_by_id(case_id) is None:
        raise HTTPException(status_code=404, detail="Caso no encontrado")
    return case_id


def _lista(items: dict[str, Any]) -> list[dict[str, Any]]:
    return sorted(items.values(), key=lambda x: x.get("subidoEn") or "", reverse=True)


@router.get("/casos/{case_id}")
def listar(case_id: str, _user: dict = Depends(get_current_user), db: Client = Depends(get_db)) -> dict:
    case_id = _caso(db, case_id)
    return {"manuscritos": _lista(_leer(case_id)), "servicioReal": manuscrito_client.configurado()}


@router.post("/casos/{case_id}", status_code=201)
def subir(
    case_id: str,
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    user: dict = Depends(get_writer_user),
    db: Client = Depends(get_db),
) -> dict:
    case_id = _caso(db, case_id)
    data = file.file.read(MAX_BYTES + 1)
    if not data:
        raise HTTPException(status_code=400, detail="El archivo está vacío")
    if len(data) > MAX_BYTES:
        raise HTTPException(status_code=413, detail="El archivo excede el máximo de 25 MB")
    nombre = file.filename or "manuscrito"
    mime = (file.content_type or mimetypes.guess_type(nombre)[0] or "").lower()
    if not mime.startswith(TIPOS):
        raise HTTPException(status_code=415, detail="Sube una foto (JPG, PNG) o un PDF del documento escrito a mano")

    mid = str(uuid.uuid4())
    seguro = re.sub(r"[^A-Za-z0-9._-]+", "_", nombre)[:120] or "manuscrito"
    ruta = f"cases/{case_id}/manuscritos/{mid}/{seguro}"
    try:
        gcs_client.upload_bytes(ruta, data, mime)
    except Exception as exc:  # noqa: BLE001
        logger.exception("No se pudo subir el manuscrito %s", ruta)
        raise HTTPException(status_code=502, detail="No se pudo guardar el archivo") from exc

    item = {
        "id": mid,
        "archivo": nombre,
        "ruta": ruta,
        "mime": mime,
        "tamano": len(data),
        "estado": "leyendo",
        "lineas": [],
        "interpretado": "",
        "confianza": 0,
        "dudas": [],
        "simulado": not manuscrito_client.configurado(),
        "subidoEn": datetime.now(timezone.utc).isoformat(),
        "subidoPor": user.get("full_name") or user.get("email"),
    }
    _guardar_item(case_id, item)
    # La lectura puede tardar (arranque en frío del servicio): se hace en segundo plano.
    background_tasks.add_task(_leer_en_fondo, case_id, mid)
    return item


@router.post("/casos/{case_id}/{mid}/reintentar")
def reintentar(
    case_id: str,
    mid: str,
    background_tasks: BackgroundTasks,
    _user: dict = Depends(get_writer_user),
    db: Client = Depends(get_db),
) -> dict:
    case_id = _caso(db, case_id)
    item = _leer(case_id).get(mid)
    if not item:
        raise HTTPException(status_code=404, detail="Documento no encontrado")
    if item["estado"] not in ("error", "leyendo"):
        return item
    item.update({"estado": "leyendo", "error": None})
    _guardar_item(case_id, item)
    background_tasks.add_task(_leer_en_fondo, case_id, mid)
    return item


@router.get("/casos/{case_id}/{mid}/ver")
def ver(case_id: str, mid: str, _user: dict = Depends(get_current_user), db: Client = Depends(get_db)) -> dict:
    case_id = _caso(db, case_id)
    item = _leer(case_id).get(mid)
    if not item:
        raise HTTPException(status_code=404, detail="Documento no encontrado")
    try:
        return {"url": gcs_client.generate_view_url(item["ruta"], item["archivo"]), "mime": item["mime"]}
    except Exception as exc:  # noqa: BLE001
        logger.exception("No se pudo firmar la URL del manuscrito %s", mid)
        raise HTTPException(status_code=502, detail="No se pudo abrir el archivo") from exc


@router.put("/casos/{case_id}/{mid}/aceptar")
def aceptar(
    case_id: str,
    mid: str,
    body: AceptarBody,
    user: dict = Depends(get_writer_user),
    db: Client = Depends(get_db),
) -> dict:
    case_id = _caso(db, case_id)
    items = _leer(case_id)
    item = items.get(mid)
    if not item:
        raise HTTPException(status_code=404, detail="Documento no encontrado")
    if item["estado"] == "agregado":
        return item
    if item["estado"] != "por_revisar":
        raise HTTPException(status_code=409, detail="El documento todavía no tiene una lectura para revisar")
    texto = body.texto.strip()
    if not texto:
        raise HTTPException(status_code=422, detail="El texto está vacío")

    ruta_texto = f"cases/{case_id}/manuscritos/{mid}/_ocr.txt"
    gcs_client.overwrite_bytes(ruta_texto, texto.encode("utf-8"), "text/plain; charset=utf-8")
    ahora = datetime.now(timezone.utc).isoformat()
    # El texto aprobado entra al RAG igual que un documento procesado.
    chunks, index_error = 0, None
    try:
        if core_unyon.enabled():
            chunks = core_unyon.index_text("caso", case_id, mid, item["archivo"], texto)
        elif embeddings.configurado():
            chunks = ingestion.ingest_text(DocumentRef(PROJECT, "caso", case_id, mid, item["archivo"]), texto)
    except Exception as exc:  # noqa: BLE001
        logger.exception("No se pudo indexar el manuscrito %s", mid)
        index_error = str(exc)[:300]

    metadata = {
        "original_file_name": item["archivo"][:255],
        "kind": "manuscrito",
        "extraction": {
            "status": "DONE",
            "engine": "manuscrito revisado por el investigador",
            "text_path": ruta_texto,
            "characters": len(texto),
            "chunks": chunks,
            "fields": {},
            "applied": [],
            "conflicts": [],
            "error": None,
            "index_error": index_error,
            "finished_at": ahora,
            "reviewed_by": user.get("full_name") or user.get("email"),
            "simulated_ocr": item.get("simulado", False),
        },
    }
    try:
        SupabaseDocumentRepository(db).create_for_case(
            case_id,
            {
                "id": mid,
                "document_name": item["archivo"][:255],
                "storage_path": item["ruta"],
                "storage_bucket": gcs_client.bucket_name(),
                "mime_type": item["mime"],
                "file_size_bytes": item.get("tamano") or 0,
                "uploaded_by": user.get("id"),
                "uploaded_at": ahora,
                "metadata": metadata,
            },
        )
    except Exception as exc:  # noqa: BLE001
        logger.exception("No se pudo registrar el manuscrito %s como documento", mid)
        raise HTTPException(status_code=502, detail="No se pudo agregar al expediente") from exc

    item.update({"estado": "agregado", "textoFinal": texto, "decididoEn": ahora, "decididoPor": metadata["extraction"]["reviewed_by"]})
    _guardar_item(case_id, item)
    return item


@router.put("/casos/{case_id}/{mid}/descartar")
def descartar(case_id: str, mid: str, user: dict = Depends(get_writer_user), db: Client = Depends(get_db)) -> dict:
    case_id = _caso(db, case_id)
    items = _leer(case_id)
    item = items.get(mid)
    if not item:
        raise HTTPException(status_code=404, detail="Documento no encontrado")
    if item["estado"] == "agregado":
        raise HTTPException(status_code=409, detail="Ya está en el expediente; quítalo desde Evidencias")
    item.update(
        {"estado": "descartado", "decididoEn": datetime.now(timezone.utc).isoformat(), "decididoPor": user.get("full_name") or user.get("email")}
    )
    _guardar_item(case_id, item)
    return item
