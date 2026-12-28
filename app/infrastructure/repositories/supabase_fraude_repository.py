"""Expedientes de Predicciones de fraude (fraud_analyses) y sus documentos (fraud_documents).

docs/sql/004_predicciones_fraude.sql
"""

from __future__ import annotations

from typing import Any

from supabase import Client

COLUMNAS_ANALISIS = (
    "id, name, context, case_id, status, score, level, error, prompt_version, model, predicted_at, "
    "created_by, created_by_name, created_at, updated_at"
)
COLUMNAS_DOCUMENTO = (
    "id, analysis_id, file_name, storage_path, mime_type, file_size_bytes, declared_type, detected_type, status, "
    "text_chars, text_truncated, ocr_engine, analysis, error, prompt_version, uploaded_by_name, created_at, updated_at"
)


class SupabaseFraudeRepository:
    def __init__(self, db: Client) -> None:
        self.db = db

    # ---------------------------------------------------------------- expedientes
    def listar(self, limite: int = 200) -> list[dict[str, Any]]:
        res = (
            self.db.table("fraud_analyses")
            .select(COLUMNAS_ANALISIS + ", fraud_documents(count)")
            .order("created_at", desc=True)
            .limit(limite)
            .execute()
        )
        return res.data or []

    def obtener(self, analysis_id: str, con_resultado: bool = True) -> dict[str, Any] | None:
        columnas = COLUMNAS_ANALISIS + (", result" if con_resultado else "")
        res = self.db.table("fraud_analyses").select(columnas).eq("id", analysis_id).limit(1).execute()
        return (res.data or [None])[0]

    def crear(self, fila: dict[str, Any]) -> dict[str, Any]:
        res = self.db.table("fraud_analyses").insert(fila).execute()
        return res.data[0]

    def actualizar(self, analysis_id: str, cambios: dict[str, Any]) -> None:
        self.db.table("fraud_analyses").update(cambios).eq("id", analysis_id).execute()

    def borrar(self, analysis_id: str) -> None:
        self.db.table("fraud_analyses").delete().eq("id", analysis_id).execute()

    # ---------------------------------------------------------------- documentos
    def documentos(self, analysis_id: str) -> list[dict[str, Any]]:
        res = (
            self.db.table("fraud_documents")
            .select(COLUMNAS_DOCUMENTO)
            .eq("analysis_id", analysis_id)
            .order("created_at")
            .execute()
        )
        return res.data or []

    def documento(self, document_id: str) -> dict[str, Any] | None:
        res = self.db.table("fraud_documents").select(COLUMNAS_DOCUMENTO).eq("id", document_id).limit(1).execute()
        return (res.data or [None])[0]

    def crear_documento(self, fila: dict[str, Any]) -> dict[str, Any]:
        res = self.db.table("fraud_documents").insert(fila).execute()
        return res.data[0]

    def actualizar_documento(self, document_id: str, cambios: dict[str, Any]) -> None:
        self.db.table("fraud_documents").update(cambios).eq("id", document_id).execute()

    def borrar_documento(self, document_id: str) -> None:
        self.db.table("fraud_documents").delete().eq("id", document_id).execute()
