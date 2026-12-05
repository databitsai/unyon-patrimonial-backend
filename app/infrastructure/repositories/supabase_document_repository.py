"""Documentos sobre public.documents, ligados vía case_documents o collaborator_documents (Supabase)."""

from __future__ import annotations

from typing import Any, Optional

from supabase import Client

DOCUMENT_COLUMNS = (
    "id, document_name, storage_path, storage_bucket, mime_type, file_size_bytes, "
    "uploaded_by, uploaded_at, metadata"
)


class SupabaseDocumentRepository:
    def __init__(self, db: Client):
        self._db = db

    def create_for_case(
        self, case_id: str, document: dict[str, Any], comment_id: str | None = None
    ) -> dict[str, Any]:
        res = self._db.table("documents").insert(document).execute()
        row = (res.data or [document])[0]
        link = {"case_id": case_id, "document_id": document["id"]}
        if comment_id:
            link["comment_id"] = comment_id
        try:
            self._db.table("case_documents").insert(link).execute()
        except Exception:
            self._db.table("documents").delete().eq("id", document["id"]).execute()
            raise
        return {**row, "case_id": case_id, "comment_id": comment_id}

    def delete_for_case(self, document_id: str) -> None:
        self._db.table("case_documents").delete().eq("document_id", document_id).execute()
        self._db.table("documents").delete().eq("id", document_id).execute()

    def list_by_case(self, case_id: str) -> list[dict[str, Any]]:
        try:
            links = (
                self._db.table("case_documents")
                .select("document_id, comment_id")
                .eq("case_id", case_id)
                .execute()
            )
        except Exception:  # noqa: BLE001
            # comment_id aún no existe en BD
            links = (
                self._db.table("case_documents")
                .select("document_id")
                .eq("case_id", case_id)
                .execute()
            )
        comment_by_doc = {
            str(r["document_id"]): (str(r["comment_id"]) if r.get("comment_id") else None)
            for r in (links.data or [])
            if r.get("document_id")
        }
        ids = list(comment_by_doc)
        if not ids:
            return []
        res = (
            self._db.table("documents")
            .select(DOCUMENT_COLUMNS)
            .in_("id", ids)
            .order("uploaded_at", desc=True)
            .execute()
        )
        return [
            {**r, "case_id": case_id, "comment_id": comment_by_doc.get(str(r["id"]))}
            for r in (res.data or [])
        ]

    def create_for_collaborator(self, collaborator_id: str, document: dict[str, Any]) -> dict[str, Any]:
        res = self._db.table("documents").insert(document).execute()
        row = (res.data or [document])[0]
        try:
            self._db.table("collaborator_documents").insert(
                {"collaborator_id": collaborator_id, "document_id": document["id"]}
            ).execute()
        except Exception:
            self._db.table("documents").delete().eq("id", document["id"]).execute()
            raise
        return {**row, "collaborator_id": collaborator_id}

    def list_by_collaborator(self, collaborator_id: str) -> list[dict[str, Any]]:
        links = (
            self._db.table("collaborator_documents")
            .select("document_id")
            .eq("collaborator_id", collaborator_id)
            .execute()
        )
        ids = [str(r["document_id"]) for r in (links.data or []) if r.get("document_id")]
        if not ids:
            return []
        res = (
            self._db.table("documents")
            .select(DOCUMENT_COLUMNS)
            .in_("id", ids)
            .order("uploaded_at", desc=True)
            .execute()
        )
        return [{**r, "collaborator_id": collaborator_id} for r in (res.data or [])]

    def get_with_owner(self, document_id: str) -> Optional[dict[str, Any]]:
        """Documento solo si está ligado a un caso o a un colaborador (el cliente con JWT aplica RLS)."""
        owner: dict[str, str] = {}
        link = (
            self._db.table("case_documents")
            .select("case_id")
            .eq("document_id", document_id)
            .limit(1)
            .execute()
        )
        if link.data:
            owner["case_id"] = str(link.data[0]["case_id"])
        else:
            link = (
                self._db.table("collaborator_documents")
                .select("collaborator_id")
                .eq("document_id", document_id)
                .limit(1)
                .execute()
            )
            if not link.data:
                return None
            owner["collaborator_id"] = str(link.data[0]["collaborator_id"])

        res = (
            self._db.table("documents")
            .select(DOCUMENT_COLUMNS)
            .eq("id", document_id)
            .limit(1)
            .execute()
        )
        if not res.data:
            return None
        return {**res.data[0], **owner}

    def update_metadata(self, document_id: str, metadata: dict[str, Any]) -> None:
        self._db.table("documents").update({"metadata": metadata}).eq("id", document_id).execute()

    def merge_extraction(self, document_id: str, patch: dict[str, Any]) -> None:
        """Relee metadata justo antes de escribir para no pisar la validación manual."""
        res = self._db.table("documents").select("metadata").eq("id", document_id).limit(1).execute()
        current = ((res.data or [{}])[0] or {}).get("metadata")
        meta = dict(current) if isinstance(current, dict) else {}
        extraction = dict(meta.get("extraction") or {})
        extraction.update(patch)
        meta["extraction"] = extraction
        self.update_metadata(document_id, meta)
