"""Documentos de casos y de involucrados: el archivo vive en GCS; en BD solo metadatos y ruta."""

from __future__ import annotations

import logging
import mimetypes
import os
import re
import unicodedata
import uuid
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, UploadFile
from supabase import Client

from app.api.v1.endpoints.bitacora import DOCUMENTO_SUBIDO, registrar_actividad
from app.api.dependencies import get_current_user, get_db, get_token, get_writer_user
from app.application.ai.document_processor import (
    CODIGO_OTRO,
    metadata_inicial,
    procesar_documentos,
)
from app.application.mappers.ia_mapper import extraccion_dto
from app.application.mappers.involucrado_mapper import CODIGOS_CATALOGO, archivo_dto
from app.config.settings import settings
from app.infrastructure.repositories.supabase_caso_repository import SupabaseCasoRepository
from app.infrastructure.repositories.supabase_comentario_repository import (
    SupabaseComentarioRepository,
)
from app.infrastructure.repositories.supabase_document_repository import SupabaseDocumentRepository
from app.infrastructure.repositories.supabase_involucrado_repository import (
    SupabaseInvolucradoRepository,
)
from app.infrastructure.storage import gcs_client
from app.schemas.document import CaseDocumentDto, ComentarioDto, DocumentViewUrl
from app.schemas.involucrado import ArchivoDocumentoDto, ValidarDocumentoBody

router = APIRouter(tags=["documents"])
logger = logging.getLogger(__name__)

MAX_FILE_SIZE_BYTES = 10 * 1024 * 1024


def _uuid_or_404(value: str, detail: str) -> str:
    try:
        return str(uuid.UUID(value))
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=detail) from exc


def _safe_filename(name: str | None) -> str:
    base = os.path.basename((name or "").replace("\\", "/"))
    ascii_name = unicodedata.normalize("NFKD", base).encode("ascii", "ignore").decode()
    stem, ext = os.path.splitext(ascii_name)
    stem = re.sub(r"[^A-Za-z0-9._-]+", "_", stem).strip("._-")[:100] or "archivo"
    ext = re.sub(r"[^A-Za-z0-9]", "", ext)[:10].lower()
    return f"{stem}.{ext}" if ext else stem


def _read_upload(file: UploadFile) -> tuple[bytes, str, str]:
    data = file.file.read(MAX_FILE_SIZE_BYTES + 1)
    if not data:
        raise HTTPException(status_code=400, detail="El archivo está vacío")
    if len(data) > MAX_FILE_SIZE_BYTES:
        raise HTTPException(status_code=413, detail="El archivo excede el máximo de 10 MB")
    file_name = _safe_filename(file.filename)
    content_type = (
        file.content_type
        or mimetypes.guess_type(file_name)[0]
        or "application/octet-stream"
    )[:255]
    return data, file_name, content_type


def _upload_to_storage(bucket_path: str, data: bytes, content_type: str) -> None:
    try:
        gcs_client.upload_bytes(bucket_path, data, content_type)
    except Exception as exc:  # noqa: BLE001
        logger.exception("GCS upload failed for %s", bucket_path)
        raise HTTPException(
            status_code=502, detail="No se pudo subir el archivo al almacenamiento"
        ) from exc


def _rollback_storage(bucket_path: str) -> None:
    try:
        gcs_client.delete_object(bucket_path)
    except Exception:  # noqa: BLE001
        logger.exception("GCS rollback failed for %s", bucket_path)


def _metadata(base: dict[str, Any]) -> dict[str, Any]:
    extraction = metadata_inicial()
    return {**base, "extraction": extraction} if extraction else base


def _encolar_extraccion(
    background_tasks: BackgroundTasks, token: str, rows: list[dict[str, Any]]
) -> None:
    ids = [str(r["id"]) for r in rows if extraccion_dto(r.get("metadata")) is not None]
    if token and ids:
        background_tasks.add_task(procesar_documentos, token, ids)


def _to_dto(row: dict[str, Any]) -> CaseDocumentDto:
    meta = row.get("metadata") if isinstance(row.get("metadata"), dict) else {}
    name = row.get("document_name") or ""
    return CaseDocumentDto(
        id=str(row["id"]),
        case_id=str(row["case_id"]),
        file_name=name,
        original_file_name=meta.get("original_file_name") or name,
        bucket_path=row.get("storage_path") or "",
        content_type=row.get("mime_type") or "application/octet-stream",
        file_size=int(row.get("file_size_bytes") or 0),
        created_at=str(row["uploaded_at"]) if row.get("uploaded_at") else None,
        comment_id=row.get("comment_id"),
        extraccion=extraccion_dto(meta),
    )


def _case_or_404(db: Client, case_id: str) -> str:
    case_id = _uuid_or_404(case_id, "Caso no encontrado")
    try:
        caso = SupabaseCasoRepository(db).get_by_id(case_id)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=f"No se pudo cargar el caso: {exc}") from exc
    if caso is None:
        raise HTTPException(status_code=404, detail="Caso no encontrado")
    return case_id


def _guardar_en_caso(
    db: Client,
    case_id: str,
    upload: tuple[bytes, str, str, str],
    user_id: str,
    comment_id: str | None = None,
) -> dict[str, Any]:
    data, file_name, content_type, original_name = upload
    document_id = str(uuid.uuid4())
    bucket_path = f"cases/{case_id}/documents/{document_id}/{file_name}"
    _upload_to_storage(bucket_path, data, content_type)
    try:
        return SupabaseDocumentRepository(db).create_for_case(
            case_id,
            {
                "id": document_id,
                "document_name": file_name,
                "storage_path": bucket_path,
                "storage_bucket": gcs_client.bucket_name(),
                "mime_type": content_type,
                "file_size_bytes": len(data),
                "uploaded_by": user_id,
                "uploaded_at": datetime.now(timezone.utc).isoformat(),
                "metadata": _metadata({"original_file_name": original_name[:255]}),
            },
            comment_id,
        )
    except Exception as exc:  # noqa: BLE001
        logger.exception("Document insert failed for %s", bucket_path)
        _rollback_storage(bucket_path)
        raise HTTPException(
            status_code=502, detail=f"No se pudo registrar el documento: {exc}"
        ) from exc


def _leer(file: UploadFile) -> tuple[bytes, str, str, str]:
    data, file_name, content_type = _read_upload(file)
    return data, file_name, content_type, file.filename or file_name


@router.post("/cases/{case_id}/documents", response_model=CaseDocumentDto, status_code=201)
def upload_case_document(
    case_id: str,
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    user: dict = Depends(get_current_user),
    db: Client = Depends(get_db),
    token: str = Depends(get_token),
) -> CaseDocumentDto:
    case_id = _case_or_404(db, case_id)
    row = _guardar_en_caso(db, case_id, _leer(file), user["id"])
    _encolar_extraccion(background_tasks, token, [row])
    registrar_actividad(
        db, user, DOCUMENTO_SUBIDO,
        caso_id=case_id, objetivo_tipo="documento", objetivo_id=str(row.get("id") or ""),
        objetivo=row.get("document_name"),
        detalles={"origen": "evidencias"},
    )
    return _to_dto(row)


@router.get("/cases/{case_id}/documents", response_model=list[CaseDocumentDto])
def list_case_documents(
    case_id: str,
    _user: dict = Depends(get_current_user),
    db: Client = Depends(get_db),
) -> list[CaseDocumentDto]:
    case_id = _uuid_or_404(case_id, "Caso no encontrado")
    try:
        rows = SupabaseDocumentRepository(db).list_by_case(case_id)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(
            status_code=502, detail=f"No se pudieron cargar los documentos: {exc}"
        ) from exc
    return [_to_dto(r) for r in rows]


MAX_FILES_PER_COMMENT = 10


@router.get("/cases/{case_id}/comentarios", response_model=list[ComentarioDto])
def list_case_comments(
    case_id: str,
    _user: dict = Depends(get_current_user),
    db: Client = Depends(get_db),
) -> list[ComentarioDto]:
    case_id = _uuid_or_404(case_id, "Caso no encontrado")
    try:
        comentarios = SupabaseComentarioRepository(db).list_by_case(case_id)
        docs = SupabaseDocumentRepository(db).list_by_case(case_id) if comentarios else []
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(
            status_code=502, detail=f"No se pudieron cargar los comentarios: {exc}"
        ) from exc
    return [
        ComentarioDto(
            id=str(c["id"]),
            texto=c.get("body") or "",
            autor=c.get("created_by_name"),
            creadoEn=str(c["created_at"]) if c.get("created_at") else None,
            archivos=[_to_dto(d) for d in docs if d.get("comment_id") == str(c["id"])],
        )
        for c in comentarios
    ]


@router.post("/cases/{case_id}/comentarios", response_model=ComentarioDto, status_code=201)
def create_case_comment(
    case_id: str,
    background_tasks: BackgroundTasks,
    texto: str = Form(...),
    files: list[UploadFile] = File(default=[]),
    user: dict = Depends(get_writer_user),
    db: Client = Depends(get_db),
    token: str = Depends(get_token),
) -> ComentarioDto:
    case_id = _case_or_404(db, case_id)
    texto = texto.strip()
    if not texto:
        raise HTTPException(status_code=400, detail="El comentario no puede estar vacío")
    if len(files) > MAX_FILES_PER_COMMENT:
        raise HTTPException(
            status_code=400, detail=f"Máximo {MAX_FILES_PER_COMMENT} archivos por comentario"
        )
    uploads = [_leer(f) for f in files]

    comentarios = SupabaseComentarioRepository(db)
    try:
        comentario = comentarios.create(
            case_id, texto, user["id"], user.get("full_name") or user.get("email") or ""
        )
    except Exception as exc:  # noqa: BLE001
        logger.exception("Comment insert failed for case %s", case_id)
        raise HTTPException(status_code=502, detail=f"No se pudo guardar el comentario: {exc}") from exc

    guardados: list[dict[str, Any]] = []
    try:
        for upload in uploads:
            guardados.append(_guardar_en_caso(db, case_id, upload, user["id"], str(comentario["id"])))
    except HTTPException:
        # Todo o nada: se revierten los archivos ya guardados y el comentario.
        repo = SupabaseDocumentRepository(db)
        for row in guardados:
            _rollback_storage(row.get("storage_path") or "")
            try:
                repo.delete_for_case(str(row["id"]))
            except Exception:  # noqa: BLE001
                logger.exception("Rollback failed for document %s", row.get("id"))
        try:
            comentarios.delete(str(comentario["id"]))
        except Exception:  # noqa: BLE001
            logger.exception("Rollback failed for comment %s", comentario.get("id"))
        raise

    _encolar_extraccion(background_tasks, token, guardados)
    for row in guardados:
        registrar_actividad(
            db, user, DOCUMENTO_SUBIDO,
            caso_id=case_id, objetivo_tipo="documento", objetivo_id=str(row.get("id") or ""),
            objetivo=row.get("document_name"),
            detalles={"origen": "actualizacion"},
        )
    return ComentarioDto(
        id=str(comentario["id"]),
        texto=comentario.get("body") or texto,
        autor=comentario.get("created_by_name"),
        creadoEn=str(comentario["created_at"]) if comentario.get("created_at") else None,
        archivos=[_to_dto(r) for r in guardados],
    )


def _resolve_document_type_id(db: Client, codigo: str, nombre: str) -> int | None:
    try:
        res = db.table("document_types").select("id, code, name").execute()
    except Exception:  # noqa: BLE001
        return None
    for tipo in res.data or []:
        if str(tipo.get("code") or "").strip().lower() == codigo or (
            str(tipo.get("name") or "").strip().lower() == nombre.strip().lower()
        ):
            return int(tipo["id"])
    return None


@router.post(
    "/involucrados/{collaborator_id}/documents",
    response_model=ArchivoDocumentoDto,
    status_code=201,
)
def upload_collaborator_document(
    collaborator_id: str,
    background_tasks: BackgroundTasks,
    codigo: str = Form(...),
    file: UploadFile = File(...),
    user: dict = Depends(get_writer_user),
    db: Client = Depends(get_db),
    token: str = Depends(get_token),
) -> ArchivoDocumentoDto:
    collaborator_id = _uuid_or_404(collaborator_id, "Involucrado no encontrado")
    codigo = codigo.strip().lower()
    nombre_tipo = "Otro documento" if codigo == CODIGO_OTRO else CODIGOS_CATALOGO.get(codigo)
    if nombre_tipo is None:
        raise HTTPException(status_code=400, detail="Tipo de documento no válido")

    try:
        involucrado = SupabaseInvolucradoRepository(db).get_by_id(collaborator_id)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(
            status_code=502, detail=f"No se pudo cargar el involucrado: {exc}"
        ) from exc
    if involucrado is None:
        raise HTTPException(status_code=404, detail="Involucrado no encontrado")

    data, file_name, content_type = _read_upload(file)
    document_id = str(uuid.uuid4())
    bucket_path = f"collaborators/{collaborator_id}/documents/{document_id}/{file_name}"
    _upload_to_storage(bucket_path, data, content_type)

    try:
        row = SupabaseDocumentRepository(db).create_for_collaborator(
            collaborator_id,
            {
                "id": document_id,
                "document_type_id": _resolve_document_type_id(db, codigo, nombre_tipo),
                "document_name": file_name,
                "storage_path": bucket_path,
                "storage_bucket": gcs_client.bucket_name(),
                "mime_type": content_type,
                "file_size_bytes": len(data),
                "uploaded_by": user["id"],
                "uploaded_at": datetime.now(timezone.utc).isoformat(),
                "metadata": _metadata(
                    {
                        "original_file_name": (file.filename or file_name)[:255],
                        "document_code": codigo,
                        "validation_status": "PROCESSING",
                    }
                ),
            },
        )
    except Exception as exc:  # noqa: BLE001
        logger.exception("Collaborator document insert failed for %s", bucket_path)
        _rollback_storage(bucket_path)
        raise HTTPException(
            status_code=502, detail=f"No se pudo registrar el documento: {exc}"
        ) from exc

    _encolar_extraccion(background_tasks, token, [row])
    return archivo_dto(row)


@router.get("/involucrados/{collaborator_id}/documents", response_model=list[ArchivoDocumentoDto])
def list_collaborator_documents(
    collaborator_id: str,
    _user: dict = Depends(get_current_user),
    db: Client = Depends(get_db),
) -> list[ArchivoDocumentoDto]:
    collaborator_id = _uuid_or_404(collaborator_id, "Involucrado no encontrado")
    try:
        rows = SupabaseDocumentRepository(db).list_by_collaborator(collaborator_id)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(
            status_code=502, detail=f"No se pudieron cargar los documentos: {exc}"
        ) from exc
    return [archivo_dto(r) for r in rows]


@router.patch("/documents/{document_id}/validation", response_model=ArchivoDocumentoDto)
def validate_collaborator_document(
    document_id: str,
    body: ValidarDocumentoBody,
    user: dict = Depends(get_writer_user),
    db: Client = Depends(get_db),
) -> ArchivoDocumentoDto:
    document_id = _uuid_or_404(document_id, "Documento no encontrado")
    repo = SupabaseDocumentRepository(db)
    try:
        row = repo.get_with_owner(document_id)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(
            status_code=502, detail=f"No se pudo cargar el documento: {exc}"
        ) from exc
    if not row or not row.get("collaborator_id"):
        raise HTTPException(status_code=404, detail="Documento no encontrado")

    meta = dict(row.get("metadata") or {}) if isinstance(row.get("metadata"), dict) else {}
    meta.update(
        {
            "validation_status": "APPROVED" if body.estado == "validado" else "REJECTED",
            "validated_by": user["id"],
            "validated_by_name": user.get("full_name") or user.get("email"),
            "validated_at": datetime.now(timezone.utc).isoformat(),
        }
    )
    try:
        repo.update_metadata(document_id, meta)
    except Exception as exc:  # noqa: BLE001
        logger.exception("Document validation update failed for %s", document_id)
        raise HTTPException(
            status_code=502, detail=f"No se pudo actualizar la validación: {exc}"
        ) from exc

    return archivo_dto({**row, "metadata": meta})


@router.get("/documents/{document_id}/view-url", response_model=DocumentViewUrl)
def get_document_view_url(
    document_id: str,
    _user: dict = Depends(get_current_user),
    db: Client = Depends(get_db),
) -> DocumentViewUrl:
    document_id = _uuid_or_404(document_id, "Documento no encontrado")
    try:
        row = SupabaseDocumentRepository(db).get_with_owner(document_id)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(
            status_code=502, detail=f"No se pudo cargar el documento: {exc}"
        ) from exc

    path = (row or {}).get("storage_path") or ""
    if row and row.get("case_id"):
        prefix = f"cases/{row['case_id']}/documents/"
    elif row and row.get("collaborator_id"):
        prefix = f"collaborators/{row['collaborator_id']}/documents/"
    else:
        prefix = None
    # Solo se firman rutas generadas por este backend para el dueño ligado.
    if not prefix or not path.startswith(prefix):
        raise HTTPException(status_code=404, detail="Documento no encontrado")

    try:
        url = gcs_client.generate_view_url(path, row.get("document_name") or "documento")
    except Exception as exc:  # noqa: BLE001
        logger.exception("Signed URL generation failed for %s", path)
        raise HTTPException(
            status_code=502, detail="No se pudo generar la URL del documento"
        ) from exc
    return DocumentViewUrl(url=url, expires_in=settings.APP_GCS_SIGNED_URL_TTL_SECONDS)
