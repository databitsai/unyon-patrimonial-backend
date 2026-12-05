"""Document Processor: documento → texto → (campos en BD | chunks en Redis).

Corre en segundo plano (BackgroundTasks) con el JWT del usuario que subió el archivo.
El estado vive en documents.metadata.extraction.
"""

from __future__ import annotations

import logging
import posixpath
from datetime import datetime, timezone
from typing import Any

from supabase import Client

from app.application.ai.field_catalog import (
    PERFIL_CASO,
    PERFIL_INVOLUCRADO,
    PerfilEntidad,
    equivalentes,
    normalizar,
)
from app.application.ai import tablas_service
from app.application.ai.field_extractor import extraer_campos
from app.application.mappers.involucrado_mapper import CODIGOS_CATALOGO
from app.infrastructure.database.supabase_client import get_user_client
from app.infrastructure.extraction.text_extractor import extract_text
from app.infrastructure.llm import claude_client
from app.infrastructure.ocr import ocr_client
from app.infrastructure.rag import core_unyon, embeddings, ingestion
from app.infrastructure.rag.models import DocumentRef
from app.infrastructure.repositories.supabase_document_repository import SupabaseDocumentRepository
from app.infrastructure.storage import gcs_client

logger = logging.getLogger(__name__)

PROJECT = "patrimonial"
PENDING, PROCESSING, DONE, FAILED, UNSUPPORTED = "PENDING", "PROCESSING", "DONE", "FAILED", "UNSUPPORTED"
CODIGO_OTRO = "otro"
# Columnas que agrega la migración 006; si aún no corre, se omiten.
COLUMNAS_OPCIONALES = {"curp", "rfc"}
CONFIANZA_MINIMA = {"alta", "media"}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def habilitado() -> bool:
    return ocr_client.configurado()


def metadata_inicial() -> dict[str, Any] | None:
    return {"status": PENDING, "queued_at": _now()} if habilitado() else None


def procesar_documentos(token: str, document_ids: list[str]) -> None:
    for document_id in document_ids:
        procesar_documento(token, document_id)


def procesar_documento(token: str, document_id: str) -> None:
    db = get_user_client(token)
    repo = SupabaseDocumentRepository(db)
    try:
        row = repo.get_with_owner(document_id)
    except Exception:  # noqa: BLE001
        logger.exception("No se pudo cargar el documento %s para procesarlo", document_id)
        return
    if not row:
        logger.warning("Documento %s no encontrado para procesarlo", document_id)
        return

    try:
        repo.merge_extraction(
            document_id, {"status": PROCESSING, "started_at": _now(), "finished_at": None, "error": None}
        )
        resultado = _ejecutar(db, row)
    except Exception as exc:  # noqa: BLE001
        logger.exception("Procesamiento fallido del documento %s", document_id)
        resultado = {"status": FAILED, "error": str(exc)[:300]}
    try:
        repo.merge_extraction(document_id, {**resultado, "finished_at": _now()})
    except Exception:  # noqa: BLE001
        logger.exception("No se pudo guardar el resultado del documento %s", document_id)


def reclasificar_documentos(token: str, document_ids: list[str]) -> None:
    """Vuelve a extraer campos y diferencias con el texto YA guardado (`_ocr.txt`): no llama al OCR
    ni re-indexa. Sirve para aplicar mejoras del prompt de extracción a documentos ya procesados."""
    db = get_user_client(token)
    repo = SupabaseDocumentRepository(db)
    for document_id in document_ids:
        try:
            row = repo.get_with_owner(document_id)
            meta = (row or {}).get("metadata") if isinstance((row or {}).get("metadata"), dict) else {}
            ext = meta.get("extraction") if isinstance(meta.get("extraction"), dict) else {}
            if not row or ext.get("status") != DONE or not ext.get("text_path"):
                continue
            texto = gcs_client.download_bytes(ext["text_path"]).decode("utf-8", "ignore")
            if not texto.strip():
                continue
            perfil, entity_id, tipo_documento = _destino(row)
            filename = meta.get("original_file_name") or row.get("document_name") or "documento"
            if ext.get("tabla"):  # hoja de cálculo: resumen + primeras filas, como en el procesamiento
                lineas = [l for l in texto.splitlines() if l.startswith("[")][:40]
                texto = f"Resumen calculado:\n{ext['tabla']}\n\nPrimeras filas:\n" + "\n".join(lineas)
            resultado = _enriquecer(db, perfil, entity_id, texto, filename, tipo_documento)
            repo.merge_extraction(document_id, {**resultado, "reclassified_at": _now(), "apply_error": None})
        except Exception:  # noqa: BLE001
            logger.exception("No se pudo reclasificar el documento %s", document_id)


def _destino(row: dict[str, Any]) -> tuple[PerfilEntidad, str, str]:
    meta = row.get("metadata") if isinstance(row.get("metadata"), dict) else {}
    if row.get("collaborator_id"):
        codigo = str(meta.get("document_code") or "")
        tipo = CODIGOS_CATALOGO.get(codigo) or "Documento del colaborador"
        return PERFIL_INVOLUCRADO, str(row["collaborator_id"]), tipo
    return PERFIL_CASO, str(row["case_id"]), "Evidencia de la investigación"


def _ejecutar(db: Client, row: dict[str, Any]) -> dict[str, Any]:
    meta = row.get("metadata") if isinstance(row.get("metadata"), dict) else {}
    document_id = str(row["id"])
    filename = meta.get("original_file_name") or row.get("document_name") or "documento"
    perfil, entity_id, tipo_documento = _destino(row)
    storage_path = row.get("storage_path") or ""

    contenido = gcs_client.download_bytes(storage_path)
    extraido = extract_text(contenido, row.get("mime_type") or "", filename, tipo_documento)
    if extraido.supported and tablas_service.es_hoja(row):
        # Filas listas para la herramienta de cálculo del chat (todas, no solo las que van al texto).
        try:
            tablas_service.preparar(storage_path, contenido, filename, row.get("mime_type") or "")
        except Exception:  # noqa: BLE001
            logger.exception("No se pudieron preparar las filas de la hoja %s", document_id)
    if not extraido.supported:
        return {
            "status": UNSUPPORTED,
            "error": "Formato no soportado (PDF, imagen, texto u hoja de cálculo: xlsx, xls, ods, csv)",
        }
    if not extraido.text:
        return {"status": FAILED, "error": "No se encontró texto legible en el documento"}
    texto = extraido.text
    # Hojas de cálculo: a la extracción de campos va el resumen + primeras filas, no el inventario completo.
    texto_campos = extraido.texto_campos or texto

    resultado: dict[str, Any] = {
        "status": DONE,
        "engine": extraido.engine,
        "pages": extraido.pages,
        "characters": len(texto),
        "fields": {},
        "applied": [],
        "conflicts": [],
        "chunks": 0,
        "error": None,
        "apply_error": None,
        "index_error": None,
    }
    if extraido.resumen:
        # Resumen calculado de la tabla: el contexto de la IA lo incluye para preguntas de totales.
        resultado["tabla"] = extraido.resumen[:2500]
        resultado["rows"] = extraido.filas
        if extraido.avisos:
            resultado["warnings"] = list(extraido.avisos)

    text_path = f"{posixpath.dirname(storage_path)}/_ocr.txt"
    gcs_client.overwrite_bytes(text_path, texto.encode("utf-8"), "text/plain; charset=utf-8")
    resultado["text_path"] = text_path

    # Rama 1: extracción de campos → BD
    if claude_client.configurado():
        try:
            resultado.update(_enriquecer(db, perfil, entity_id, texto_campos, filename, tipo_documento))
        except Exception as exc:  # noqa: BLE001
            logger.exception("No se pudieron extraer/aplicar campos del documento %s", document_id)
            resultado["apply_error"] = str(exc)[:300]
    else:
        resultado["apply_error"] = "Claude no está configurado (APP_ANTHROPIC_API_KEY)"

    # Rama 2: ingesta RAG → CORE-UNYON (si está habilitado) o Redis propio
    if core_unyon.enabled():
        try:
            resultado["chunks"] = core_unyon.index_text(perfil.entity_type, entity_id, document_id, filename, texto)
            resultado["rag_backend"] = "core-unyon"
        except Exception as exc:  # noqa: BLE001
            logger.exception("No se pudo indexar en CORE-UNYON el documento %s", document_id)
            resultado["index_error"] = str(exc)[:300]
    elif embeddings.configurado():
        try:
            ref = DocumentRef(PROJECT, perfil.entity_type, entity_id, document_id, filename)
            resultado["chunks"] = ingestion.ingest_text(ref, texto, list(extraido.bloques) or None)
        except Exception as exc:  # noqa: BLE001
            logger.exception("No se pudo indexar en Redis el documento %s", document_id)
            resultado["index_error"] = str(exc)[:300]
    else:
        resultado["index_error"] = "Embeddings no configurados (APP_OPENAI_API_KEY)"
    return resultado


def _vacio(valor: Any) -> bool:
    return valor is None or (isinstance(valor, str) and not valor.strip())


def _leer_actual(db: Client, tabla: str, entity_id: str, columnas: list[str]) -> dict[str, Any]:
    def run(cols: list[str]) -> dict[str, Any]:
        res = db.table(tabla).select(", ".join(cols)).eq("id", entity_id).limit(1).execute()
        if not res.data:
            raise LookupError(f"No se encontró el registro en {tabla}")
        return res.data[0]

    try:
        return run(columnas)
    except LookupError:
        raise
    except Exception:  # noqa: BLE001
        restantes = [c for c in columnas if c not in COLUMNAS_OPCIONALES]
        if len(restantes) == len(columnas):
            raise
        return run(restantes)


def _nombre_entidad(perfil: PerfilEntidad, actual: dict[str, Any]) -> str:
    if perfil is PERFIL_INVOLUCRADO:
        partes = [actual.get("first_name"), actual.get("paternal_last_name"), actual.get("maternal_last_name")]
        return " ".join(str(p) for p in partes if p) or "Sin nombre"
    return str(actual.get("case_name") or "Caso")


def _enriquecer(
    db: Client,
    perfil: PerfilEntidad,
    entity_id: str,
    texto: str,
    filename: str,
    tipo_documento: str,
) -> dict[str, Any]:
    """Solo llena columnas vacías; si ya hay un valor distinto, se registra como conflicto."""
    columnas = [c.columna for c in perfil.campos]
    extra = ["case_name"] if perfil is PERFIL_CASO else []
    actual = _leer_actual(db, perfil.tabla, entity_id, columnas + extra)
    valores_actuales = {c: actual.get(c) for c in columnas if c in actual}

    extraccion = extraer_campos(
        perfil=perfil,
        nombre_entidad=_nombre_entidad(perfil, actual),
        valores_actuales=valores_actuales,
        texto=texto,
        filename=filename,
        tipo_documento=tipo_documento,
    )
    naturaleza = extraccion["naturaleza"]
    propuestas = extraccion["campos"]
    # Datos del caso (fecha de los hechos, ciudad, área…) solo desde documentos que narran los hechos:
    # un reporte periódico trae la fecha y la sucursal del reporte, no de la denuncia.
    if perfil is PERFIL_CASO and naturaleza != "narra_hechos":
        propuestas = []

    por_columna = {c.columna: c for c in perfil.campos}
    datos: dict[str, str] = {}
    cambios: dict[str, str] = {}
    conflictos: list[dict[str, str]] = []
    for p in propuestas:
        campo = por_columna[p["campo"]]
        valor = normalizar(campo, p.get("valor"))
        if not valor or p.get("confianza") not in CONFIANZA_MINIMA or campo.etiqueta in datos:
            continue
        datos[campo.etiqueta] = valor
        existente = valores_actuales.get(campo.columna)
        if _vacio(existente):
            cambios[campo.columna] = valor
        elif not equivalentes(existente, valor, campo.tipo):
            conflictos.append(
                {
                    "campo": campo.etiqueta,
                    "columna": campo.columna,
                    "actual": str(existente),
                    "propuesto": valor,
                    "evidencia": (p.get("evidencia") or "")[:200],
                }
            )

    if cambios:
        res = db.table(perfil.tabla).update(cambios).eq("id", entity_id).execute()
        if not res.data:
            raise RuntimeError(f"Sin permiso para actualizar {perfil.tabla}")
    aplicados = [
        {"campo": por_columna[col].etiqueta, "columna": col, "valor": valor} for col, valor in cambios.items()
    ]
    return {
        "fields": datos,
        "applied": aplicados,
        "conflicts": conflictos,
        "document_kind": naturaleza,
        "period": extraccion["periodo"],
    }
