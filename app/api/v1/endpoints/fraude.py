"""Predicciones de fraude: expedientes con documentos que la IA analiza para predecir el riesgo de fraude
por faltantes. Prompts en CORE-UNYON (app `predicciones_fraude`); archivos en GCS bajo fraude/<analisis>/."""

from __future__ import annotations

import logging
import uuid
from typing import Any

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, UploadFile
from supabase import Client

from app.api.dependencies import get_current_user, get_db, get_token, get_writer_user, require_feature
from app.api.v1.endpoints.bitacora import registrar_actividad
from app.api.v1.endpoints.documents import _read_upload
from app.application.ai import fraude_service
from app.config.settings import settings
from app.infrastructure.llm import claude_client, fraude_prompts
from app.infrastructure.repositories.supabase_fraude_repository import SupabaseFraudeRepository
from app.infrastructure.storage import gcs_client
from app.schemas.fraude import (
    AnalisisDetalleDto,
    AnalisisResumenDto,
    CrearAnalisisBody,
    DocumentoFraudeDto,
    EditarAnalisisBody,
    TipoDocumentoDto,
    VerDocumentoDto,
)

FEATURE = "app.predicciones_fraude"
router = APIRouter(prefix="/fraude", tags=["fraude"], dependencies=[Depends(require_feature(FEATURE))])
logger = logging.getLogger(__name__)

ANALISIS_CREADO = "fraude_analisis_creado"
PREDICCION_SOLICITADA = "fraude_prediccion_solicitada"
EN_CURSO = {"pendiente", "procesando"}


def _uuid_o_404(valor: str, detalle: str) -> str:
    try:
        return str(uuid.UUID(valor))
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=detalle) from exc


def _analisis_o_404(repo: SupabaseFraudeRepository, analysis_id: str, con_resultado: bool = False) -> dict[str, Any]:
    analysis_id = _uuid_o_404(analysis_id, "Expediente no encontrado")
    try:
        fila = repo.obtener(analysis_id, con_resultado=con_resultado)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(
            status_code=502, detail="No se pudo leer el expediente. ¿Corriste docs/sql/004_predicciones_fraude.sql?"
        ) from exc
    if not fila:
        raise HTTPException(status_code=404, detail="Expediente no encontrado")
    return fila


def _documento_dto(row: dict[str, Any]) -> DocumentoFraudeDto:
    return DocumentoFraudeDto(
        id=str(row["id"]),
        nombre=row.get("file_name") or "",
        tamano=int(row.get("file_size_bytes") or 0),
        tipo_declarado=row.get("declared_type") or "auto",
        tipo_detectado=row.get("detected_type"),
        estado=row.get("status") or "pendiente",
        error=row.get("error"),
        caracteres=row.get("text_chars"),
        truncado=bool(row.get("text_truncated")),
        motor=row.get("ocr_engine"),
        analisis=row.get("analysis"),
        prompt_version=row.get("prompt_version"),
        subido_por=row.get("uploaded_by_name"),
        subido_en=str(row["created_at"]) if row.get("created_at") else None,
    )


def _resumen(row: dict[str, Any], documentos: int | None = None) -> dict[str, Any]:
    if documentos is None:
        conteo = row.get("fraud_documents") or [{}]
        documentos = int((conteo[0] or {}).get("count") or 0) if isinstance(conteo, list) else 0
    return {
        "id": str(row["id"]),
        "nombre": row.get("name") or "",
        "contexto": row.get("context") or "",
        "caso_id": str(row["case_id"]) if row.get("case_id") else None,
        "estado": row.get("status") or "borrador",
        "score": row.get("score"),
        "nivel": row.get("level"),
        "error": row.get("error"),
        "documentos": documentos,
        "creado_por": row.get("created_by_name"),
        "creado_en": str(row["created_at"]) if row.get("created_at") else None,
        "predicho_en": str(row["predicted_at"]) if row.get("predicted_at") else None,
    }


def _detalle(repo: SupabaseFraudeRepository, analysis_id: str) -> AnalisisDetalleDto:
    fila = _analisis_o_404(repo, analysis_id, con_resultado=True)
    docs = repo.documentos(fila["id"])
    return AnalisisDetalleDto(
        **_resumen(fila, len(docs)),
        resultado=fila.get("result"),
        prompt_version=fila.get("prompt_version"),
        modelo=fila.get("model"),
        lista_documentos=[_documento_dto(d) for d in docs],
    )


@router.get("/tipos-documento", response_model=list[TipoDocumentoDto])
def tipos_documento(_user: dict = Depends(get_current_user)) -> list[TipoDocumentoDto]:
    return [TipoDocumentoDto(clave=k, nombre=v) for k, v in fraude_prompts.TIPOS_DOCUMENTO.items()]


@router.get("/analisis", response_model=list[AnalisisResumenDto])
def listar(_user: dict = Depends(get_current_user), db: Client = Depends(get_db)) -> list[AnalisisResumenDto]:
    try:
        filas = SupabaseFraudeRepository(db).listar()
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(
            status_code=502, detail="No se pudieron leer los expedientes. ¿Corriste docs/sql/004_predicciones_fraude.sql?"
        ) from exc
    return [AnalisisResumenDto(**_resumen(f)) for f in filas]


@router.post("/analisis", response_model=AnalisisDetalleDto, status_code=201)
def crear(
    body: CrearAnalisisBody, user: dict = Depends(get_writer_user), db: Client = Depends(get_db)
) -> AnalisisDetalleDto:
    caso_id = _uuid_o_404(body.caso_id, "Caso no encontrado") if body.caso_id else None
    repo = SupabaseFraudeRepository(db)
    fila = repo.crear({
        "name": body.nombre.strip(),
        "context": body.contexto.strip(),
        "case_id": caso_id,
        "created_by": user["id"],
        "created_by_name": user.get("full_name") or user.get("email"),
    })
    registrar_actividad(
        db, user, ANALISIS_CREADO, caso_id=caso_id, objetivo_tipo="fraude_analisis",
        objetivo_id=str(fila["id"]), objetivo=fila["name"],
    )
    return _detalle(repo, str(fila["id"]))


@router.get("/analisis/{analysis_id}", response_model=AnalisisDetalleDto)
def detalle(analysis_id: str, _user: dict = Depends(get_current_user), db: Client = Depends(get_db)) -> AnalisisDetalleDto:
    return _detalle(SupabaseFraudeRepository(db), analysis_id)


@router.patch("/analisis/{analysis_id}", response_model=AnalisisDetalleDto)
def editar(
    analysis_id: str, body: EditarAnalisisBody, _user: dict = Depends(get_writer_user), db: Client = Depends(get_db)
) -> AnalisisDetalleDto:
    repo = SupabaseFraudeRepository(db)
    fila = _analisis_o_404(repo, analysis_id)
    cambios = {k: v.strip() for k, v in (("name", body.nombre), ("context", body.contexto)) if v is not None}
    if cambios:
        repo.actualizar(fila["id"], cambios)
    return _detalle(repo, fila["id"])


@router.delete("/analisis/{analysis_id}")
def borrar(analysis_id: str, _user: dict = Depends(get_writer_user), db: Client = Depends(get_db)) -> dict:
    repo = SupabaseFraudeRepository(db)
    fila = _analisis_o_404(repo, analysis_id)
    for doc in repo.documentos(fila["id"]):
        _borrar_archivo(doc["storage_path"])
    repo.borrar(fila["id"])
    return {"ok": True}


def _borrar_archivo(path: str) -> None:
    try:
        gcs_client.delete_object(path)
    except Exception:  # noqa: BLE001
        logger.exception("No se pudo borrar %s de GCS", path)


@router.post("/analisis/{analysis_id}/documentos", response_model=list[DocumentoFraudeDto], status_code=202)
def subir_documentos(
    analysis_id: str,
    background_tasks: BackgroundTasks,
    files: list[UploadFile] = File(...),
    tipo: str = Form("auto"),
    user: dict = Depends(get_writer_user),
    db: Client = Depends(get_db),
    token: str = Depends(get_token),
) -> list[DocumentoFraudeDto]:
    if tipo not in fraude_prompts.TIPOS_DOCUMENTO:
        raise HTTPException(status_code=400, detail=f"Tipo de documento desconocido: {tipo}")
    repo = SupabaseFraudeRepository(db)
    fila = _analisis_o_404(repo, analysis_id)
    existentes = len(repo.documentos(fila["id"]))
    if existentes + len(files) > settings.APP_FRAUDE_MAX_DOCUMENTOS:
        raise HTTPException(
            status_code=413, detail=f"Un expediente admite hasta {settings.APP_FRAUDE_MAX_DOCUMENTOS} documentos"
        )
    creados = []
    for file in files:
        data, file_name, content_type = _read_upload(file)
        document_id = str(uuid.uuid4())
        path = f"fraude/{fila['id']}/{document_id}/{file_name}"
        try:
            gcs_client.upload_bytes(path, data, content_type)
        except Exception as exc:  # noqa: BLE001
            logger.exception("GCS upload failed for %s", path)
            raise HTTPException(status_code=502, detail="No se pudo subir el archivo al almacenamiento") from exc
        try:
            creados.append(repo.crear_documento({
                "id": document_id,
                "analysis_id": fila["id"],
                "file_name": file_name,
                "storage_path": path,
                "mime_type": content_type,
                "file_size_bytes": len(data),
                "declared_type": tipo,
                "uploaded_by": user["id"],
                "uploaded_by_name": user.get("full_name") or user.get("email"),
            }))
        except Exception as exc:  # noqa: BLE001
            _borrar_archivo(path)
            raise HTTPException(status_code=502, detail="No se pudo registrar el documento") from exc
    if token and creados:
        background_tasks.add_task(fraude_service.procesar_documentos, token, fila["id"], [str(d["id"]) for d in creados])
    return [_documento_dto(d) for d in creados]


@router.post("/analisis/{analysis_id}/documentos/{document_id}/reprocesar", response_model=DocumentoFraudeDto)
def reprocesar_documento(
    analysis_id: str,
    document_id: str,
    background_tasks: BackgroundTasks,
    _user: dict = Depends(get_writer_user),
    db: Client = Depends(get_db),
    token: str = Depends(get_token),
) -> DocumentoFraudeDto:
    repo = SupabaseFraudeRepository(db)
    fila = _analisis_o_404(repo, analysis_id)
    doc = repo.documento(_uuid_o_404(document_id, "Documento no encontrado"))
    if not doc or str(doc["analysis_id"]) != fila["id"]:
        raise HTTPException(status_code=404, detail="Documento no encontrado")
    repo.actualizar_documento(doc["id"], {"status": "pendiente", "error": None})
    background_tasks.add_task(fraude_service.procesar_documentos, token, fila["id"], [str(doc["id"])])
    return _documento_dto({**doc, "status": "pendiente", "error": None})


@router.delete("/analisis/{analysis_id}/documentos/{document_id}")
def borrar_documento(
    analysis_id: str, document_id: str, _user: dict = Depends(get_writer_user), db: Client = Depends(get_db)
) -> dict:
    repo = SupabaseFraudeRepository(db)
    fila = _analisis_o_404(repo, analysis_id)
    doc = repo.documento(_uuid_o_404(document_id, "Documento no encontrado"))
    if not doc or str(doc["analysis_id"]) != fila["id"]:
        raise HTTPException(status_code=404, detail="Documento no encontrado")
    repo.borrar_documento(doc["id"])
    _borrar_archivo(doc["storage_path"])
    return {"ok": True}


@router.get("/documentos/{document_id}/ver", response_model=VerDocumentoDto)
def ver_documento(document_id: str, _user: dict = Depends(get_current_user), db: Client = Depends(get_db)) -> VerDocumentoDto:
    doc = SupabaseFraudeRepository(db).documento(_uuid_o_404(document_id, "Documento no encontrado"))
    if not doc:
        raise HTTPException(status_code=404, detail="Documento no encontrado")
    try:
        return VerDocumentoDto(url=gcs_client.generate_view_url(doc["storage_path"], doc["file_name"]))
    except Exception as exc:  # noqa: BLE001
        logger.exception("No se pudo firmar la URL de %s", doc["storage_path"])
        raise HTTPException(status_code=502, detail="No se pudo generar el enlace del documento") from exc


@router.post("/analisis/{analysis_id}/predecir", response_model=AnalisisDetalleDto, status_code=202)
def solicitar_prediccion(
    analysis_id: str,
    background_tasks: BackgroundTasks,
    user: dict = Depends(get_writer_user),
    db: Client = Depends(get_db),
    token: str = Depends(get_token),
) -> AnalisisDetalleDto:
    if not claude_client.configurado():
        raise HTTPException(status_code=503, detail="La IA no está configurada (APP_ANTHROPIC_API_KEY)")
    if not fraude_prompts.configurado():
        raise HTTPException(status_code=503, detail="CORE-UNYON no está configurado para la app de fraude")
    repo = SupabaseFraudeRepository(db)
    fila = _analisis_o_404(repo, analysis_id)
    if fila.get("status") == "prediciendo":
        raise HTTPException(status_code=409, detail="La predicción ya está en curso")
    docs = repo.documentos(fila["id"])
    if any(d.get("status") in EN_CURSO for d in docs):
        raise HTTPException(status_code=409, detail="Espera a que la IA termine de leer todos los documentos")
    if not any(d.get("status") == "listo" for d in docs):
        raise HTTPException(status_code=409, detail="Carga al menos un documento y espera a que la IA lo lea")
    repo.actualizar(fila["id"], {"status": "prediciendo", "error": None})
    registrar_actividad(
        db, user, PREDICCION_SOLICITADA, caso_id=fila.get("case_id"), objetivo_tipo="fraude_analisis",
        objetivo_id=fila["id"], objetivo=fila.get("name"), detalles={"documentos": len(docs)},
    )
    background_tasks.add_task(fraude_service.predecir, token, fila["id"])
    return _detalle(repo, fila["id"])
