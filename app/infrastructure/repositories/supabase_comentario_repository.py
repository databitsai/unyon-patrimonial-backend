"""Historial de comentarios del caso sobre public.case_comments (Supabase)."""

from __future__ import annotations

from typing import Any

from supabase import Client

COMMENT_COLUMNS = "id, case_id, body, created_by, created_by_name, created_at"


class SupabaseComentarioRepository:
    def __init__(self, db: Client):
        self._db = db

    def list_by_case(self, case_id: str) -> list[dict[str, Any]]:
        res = (
            self._db.table("case_comments")
            .select(COMMENT_COLUMNS)
            .eq("case_id", case_id)
            .order("created_at", desc=True)
            .execute()
        )
        return res.data or []

    def create(self, case_id: str, body: str, user_id: str, user_name: str) -> dict[str, Any]:
        row = {"case_id": case_id, "body": body, "created_by": user_id, "created_by_name": user_name}
        res = self._db.table("case_comments").insert(row).execute()
        if not res.data:
            raise RuntimeError("No se pudo guardar el comentario")
        return res.data[0]

    def delete(self, comment_id: str) -> None:
        self._db.table("case_comments").delete().eq("id", comment_id).execute()
