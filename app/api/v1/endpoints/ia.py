"""IA sobre Casos e Involucrados: procesamiento de documentos, índice RAG, AI Overview y chat."""

from __future__ import annotations

import hashlib
import logging
import uuid
from typing import Any, Literal

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from supabase import Client

from app.api.dependencies import get_current_user, get_db, get_token, get_writer_user, require_feature
from app.application import plan_trabajo_service
from app.application.ai import chat_service, overview_service, planeacion_service, sugerencias_service
from app.application.ai.context_builder import ContextoIA, construir
from app.application.ai.documentos_contexto import textos_completos
from app.application.ai.tablas_service import TablasEntidad
from app.application.ai.document_processor import PROJECT, habilitado, procesar_documentos, reclasificar_documentos
from app.infrastructure.llm import claude_client
from app.infrastructure.rag import core_unyon, redis_store
from app.infrastructure.repositories.supabase_caso_repository import SupabaseCasoRepository
from app.infrastructure.repositories.supabase_document_repository import SupabaseDocumentRepository
from app.schemas.ia import (
    ChatBody,
    ChatMensajeDto,
    DocumentoIndexadoDto,
    OverviewDto,
    OverviewRespuesta,
    ProcesarRespuesta,
)

router = APIRouter(prefix="/ia", tags=["ia"])
logger = logging.getLogger(__name__)

ENTIDADES = {"casos": "caso", "involucrados": "involucrado"}


def _uuid(value: str) -> str:
    try:
        return str(uuid.UUID(value))
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="No encontrado") from exc


def _entity_type(entidad: str) -> str:
    entity_type = ENTIDADES.get(entidad)
    if entity_type is None:
        raise HTTPException(status_code=404, detail="Entidad no soportada")
    return entity_type


def _contexto(db: Client, entidad: str, entity_id: str) -> ContextoIA:
    """Carga con el JWT del usuario: si RLS no le deja ver la entidad, es 404."""
    try:
        return construir(db, _entity_type(entidad), _uuid(entity_id))
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.exception("No se pudo armar el contexto de %s %s", entidad, entity_id)
        raise HTTPException(status_code=502, detail=f"No se pudo cargar la información: {exc}") from exc


def _requiere_claude() -> None:
    if not claude_client.configurado():
        raise HTTPException(
            status_code=503, detail="La IA no está configurada (falta APP_ANTHROPIC_API_KEY)"
        )


def _documentos(db: Client, entity_type: str, entity_id: str) -> list[dict[str, Any]]:
    repo = SupabaseDocumentRepository(db)
    if entity_type == "caso":
        return repo.list_by_case(entity_id)
    return repo.list_by_collaborator(entity_id)


# ------------------------------------------------------------ procesamiento


@router.post("/documentos/{document_id}/procesar", response_model=ProcesarRespuesta)
def reprocesar_documento(
    document_id: str,
    background_tasks: BackgroundTasks,
    _user: dict = Depends(get_writer_user),
    db: Client = Depends(get_db),
    token: str = Depends(get_token),
) -> ProcesarRespuesta:
    if not habilitado():
        raise HTTPException(status_code=503, detail="El OCR no está configurado (APP_OCR_URL)")
    document_id = _uuid(document_id)
    repo = SupabaseDocumentRepository(db)
    if not repo.get_with_owner(document_id):
        raise HTTPException(status_code=404, detail="Documento no encontrado")
    repo.merge_extraction(document_id, {"status": "PENDING", "error": None})
    background_tasks.add_task(procesar_documentos, token, [document_id])
    return ProcesarRespuesta(encolados=1)


@router.post("/{entidad}/{entity_id}/reclasificar", response_model=ProcesarRespuesta)
def reclasificar(
    entidad: str,
    entity_id: str,
    background_tasks: BackgroundTasks,
    _user: dict = Depends(get_writer_user),
    db: Client = Depends(get_db),
    token: str = Depends(get_token),
) -> ProcesarRespuesta:
    """Revisa de nuevo campos y diferencias de los documentos ya leídos, con el texto guardado.
    No usa el OCR (que es frágil): solo vuelve a llamar a Claude."""
    _requiere_claude()
    ctx = _contexto(db, entidad, entity_id)
    ids = []
    for row in _documentos(db, ctx.entity_type, ctx.entity_id):
        meta = row.get("metadata") if isinstance(row.get("metadata"), dict) else {}
        ext = meta.get("extraction") if isinstance(meta.get("extraction"), dict) else {}
        if ext.get("status") == "DONE" and ext.get("text_path"):
            ids.append(str(row["id"]))
    if ids:
        background_tasks.add_task(reclasificar_documentos, token, ids)
    return ProcesarRespuesta(encolados=len(ids))


@router.post("/{entidad}/{entity_id}/procesar", response_model=ProcesarRespuesta)
def procesar_pendientes(
    entidad: str,
    entity_id: str,
    background_tasks: BackgroundTasks,
    todos: bool = Query(default=False, description="Reprocesar también los ya completados"),
    _user: dict = Depends(get_writer_user),
    db: Client = Depends(get_db),
    token: str = Depends(get_token),
) -> ProcesarRespuesta:
    """Procesa documentos sin extracción o con error (p. ej. subidos antes de habilitar la IA)."""
    if not habilitado():
        raise HTTPException(status_code=503, detail="El OCR no está configurado (APP_OCR_URL)")
    ctx = _contexto(db, entidad, entity_id)
    repo = SupabaseDocumentRepository(db)
    ids: list[str] = []
    for row in _documentos(db, ctx.entity_type, ctx.entity_id):
        meta = row.get("metadata") if isinstance(row.get("metadata"), dict) else {}
        estado = (meta.get("extraction") or {}).get("status") if isinstance(meta.get("extraction"), dict) else None
        # UNSUPPORTED también: formatos que antes no se leían (hojas de cálculo) se vuelven a intentar.
        if todos or estado in (None, "FAILED", "UNSUPPORTED"):
            repo.merge_extraction(str(row["id"]), {"status": "PENDING", "error": None})
            ids.append(str(row["id"]))
    if ids:
        background_tasks.add_task(procesar_documentos, token, ids)
    return ProcesarRespuesta(encolados=len(ids))


@router.get("/{entidad}/{entity_id}/indice", response_model=list[DocumentoIndexadoDto])
def documentos_indexados(
    entidad: str,
    entity_id: str,
    _user: dict = Depends(get_current_user),
    db: Client = Depends(get_db),
) -> list[DocumentoIndexadoDto]:
    ctx = _contexto(db, entidad, entity_id)
    try:
        filas = (
            core_unyon.stats(ctx.filtros) if core_unyon.enabled() else redis_store.stats(PROJECT, ctx.filtros)
        )
    except Exception as exc:  # noqa: BLE001
        logger.exception("No se pudo consultar el índice RAG")
        raise HTTPException(status_code=502, detail="No se pudo consultar Redis") from exc
    return [
        DocumentoIndexadoDto(
            documentId=f.get("document_id", ""),
            filename=f.get("filename", ""),
            entityType=f.get("entity_type", ""),
            entityId=f.get("entity_id", ""),
            chunks=f["chunks"],
        )
        for f in filas
    ]


# ------------------------------------------------------------ AI Overview


@router.get("/{entidad}/{entity_id}/overview", response_model=OverviewRespuesta)
def obtener_overview(
    entidad: str,
    entity_id: str,
    _user: dict = Depends(get_current_user),
    db: Client = Depends(get_db),
) -> OverviewRespuesta:
    ctx = _contexto(db, entidad, entity_id)
    overview, desactualizado = overview_service.obtener(ctx)
    return OverviewRespuesta(
        overview=OverviewDto(**overview) if overview else None,
        desactualizado=desactualizado,
        documentosTotal=ctx.documentos_total,
        documentosIndexados=ctx.documentos_indexados,
        documentosPendientes=ctx.documentos_pendientes,
        iaConfigurada=claude_client.configurado(),
    )


@router.post("/{entidad}/{entity_id}/overview", response_model=OverviewDto)
def generar_overview(
    entidad: str,
    entity_id: str,
    _user: dict = Depends(get_current_user),
    db: Client = Depends(get_db),
    _feature: None = Depends(require_feature("caso.ai_overview")),
) -> OverviewDto:
    _requiere_claude()
    ctx = _contexto(db, entidad, entity_id)
    try:
        return OverviewDto(**overview_service.generar(ctx))
    except Exception as exc:  # noqa: BLE001
        logger.exception("No se pudo generar el overview de %s %s", entidad, entity_id)
        raise HTTPException(status_code=502, detail="No se pudo generar el AI Overview") from exc


# ------------------------------------------------------------ Chat


@router.get("/{entidad}/{entity_id}/chat", response_model=list[ChatMensajeDto])
def historial_chat(
    entidad: str,
    entity_id: str,
    user: dict = Depends(get_current_user),
    db: Client = Depends(get_db),
) -> list[ChatMensajeDto]:
    ctx = _contexto(db, entidad, entity_id)
    try:
        mensajes = chat_service.historial(ctx.entity_type, ctx.entity_id, user["id"])
    except Exception as exc:  # noqa: BLE001
        logger.exception("No se pudo leer el historial del chat")
        raise HTTPException(status_code=502, detail="No se pudo leer el historial") from exc
    return [ChatMensajeDto(**m) for m in mensajes]


@router.delete("/{entidad}/{entity_id}/chat")
def limpiar_chat(
    entidad: str,
    entity_id: str,
    user: dict = Depends(get_current_user),
    db: Client = Depends(get_db),
) -> dict:
    ctx = _contexto(db, entidad, entity_id)
    chat_service.limpiar(ctx.entity_type, ctx.entity_id, user["id"])
    return {"ok": True}


@router.post("/{entidad}/{entity_id}/chat")
def enviar_chat(
    entidad: str,
    entity_id: str,
    body: ChatBody,
    user: dict = Depends(get_current_user),
    db: Client = Depends(get_db),
    _feature: None = Depends(require_feature("caso.chat_ia")),
) -> StreamingResponse:
    _requiere_claude()
    ctx = _contexto(db, entidad, entity_id)
    extra = chat_service.contexto_caso(db, ctx) if ctx.entity_type == "caso" else ""
    # Texto completo de los documentos ya leídos (de GCS, sin OCR; en caché por firma).
    documentos = textos_completos(db, ctx.entity_type, ctx.entity_id)
    # Hojas de cálculo: no van como texto; el chat calcula sobre ellas con la herramienta consultar_tablas.
    tablas = TablasEntidad(db, ctx.entity_type, ctx.entity_id)
    return StreamingResponse(
        chat_service.responder(ctx, user["id"], body.mensaje.strip(), extra, documentos, tablas),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# ------------------------------------------------------------ Prueba: análisis y cierre con IA


@router.get("/casos/{case_id}/analisis")
def obtener_analisis(
    case_id: str,
    _user: dict = Depends(get_current_user),
    db: Client = Depends(get_db),
) -> dict:
    ctx = _contexto(db, "casos", case_id)
    return {"analisis": sugerencias_service.obtener_analisis(ctx), "iaConfigurada": claude_client.configurado()}


@router.post("/casos/{case_id}/analisis")
def generar_analisis(
    case_id: str,
    _user: dict = Depends(get_current_user),
    db: Client = Depends(get_db),
    _feature: None = Depends(require_feature("caso.analisis_riesgo")),
) -> dict:
    _requiere_claude()
    ctx = _contexto(db, "casos", case_id)
    try:
        return {"analisis": sugerencias_service.generar_analisis(ctx), "iaConfigurada": True}
    except Exception as exc:  # noqa: BLE001
        logger.exception("No se pudo generar el análisis del caso %s", case_id)
        raise HTTPException(status_code=502, detail="No se pudo generar el análisis con IA") from exc


@router.post("/casos/{case_id}/cierre/sugerencia")
def sugerir_cierre(
    case_id: str,
    _user: dict = Depends(get_writer_user),
    db: Client = Depends(get_db),
    _feature: None = Depends(require_feature("caso.cierre_ia")),
) -> dict:
    """Nueva versión de propuestas de conclusiones y planes; no toca el cierre guardado."""
    _requiere_claude()
    ctx = _contexto(db, "casos", case_id)
    try:
        return sugerencias_service.sugerir_cierre(ctx, _firma_cierre(db, ctx), chat_service.contexto_caso(db, ctx))
    except Exception as exc:  # noqa: BLE001
        logger.exception("No se pudo sugerir el cierre del caso %s", case_id)
        raise HTTPException(status_code=502, detail="No se pudo generar la sugerencia con IA") from exc


def _firma_cierre(db: Client, ctx: ContextoIA) -> str:
    """Cambia cuando se guarda información relevante: datos, documentos, plan o entrevistas."""
    participantes = SupabaseCasoRepository(db).list_participantes(ctx.entity_id)
    base = planeacion_service.firma(ctx) + plan_trabajo_service.resumen_para_ia(db, ctx.entity_id, participantes)
    return hashlib.sha256(base.encode("utf-8")).hexdigest()


@router.get("/casos/{case_id}/cierre/sugerencias")
def propuestas_cierre(
    case_id: str,
    _user: dict = Depends(get_current_user),
    db: Client = Depends(get_db),
) -> dict:
    ctx = _contexto(db, "casos", case_id)
    versiones = sugerencias_service.versiones_cierre(ctx)
    try:
        desactualizado = bool(versiones) and versiones[0].get("firma") != _firma_cierre(db, ctx)
    except Exception:  # noqa: BLE001
        logger.exception("No se pudo calcular la firma de cierre del caso %s", case_id)
        desactualizado = False
    return {"versiones": versiones, "desactualizado": desactualizado, "iaConfigurada": claude_client.configurado()}


class DecisionCierreBody(BaseModel):
    elemento: str
    estado: Literal["agregada", "descartada"]


@router.put("/casos/{case_id}/cierre/sugerencias/{version_id}")
def decidir_propuesta_cierre(
    case_id: str,
    version_id: str,
    body: DecisionCierreBody,
    _user: dict = Depends(get_writer_user),
    db: Client = Depends(get_db),
) -> dict:
    ctx = _contexto(db, "casos", case_id)
    try:
        return {"versiones": sugerencias_service.decidir_cierre(ctx, version_id, body.elemento, body.estado)}
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
