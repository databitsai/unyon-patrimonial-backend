"""Cierre de caso sobre public.case_closures + public.case_actions (Supabase)."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Optional

from supabase import Client

CLOSURE_COLUMNS = (
    "case_id, investigated_topic, maturity, identified_topic, conclusion, consequence, "
    "updated_at, closed_at, closed_by_name"
)
ACTION_COLUMNS = (
    "id, case_id, action_type, status, description, root_cause, activity, responsible, "
    "responsible_area, due_date, created_at"
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class SupabaseCierreRepository:
    def __init__(self, db: Client):
        self._db = db

    def get_closure(self, case_id: str) -> Optional[dict[str, Any]]:
        res = (
            self._db.table("case_closures")
            .select(CLOSURE_COLUMNS)
            .eq("case_id", case_id)
            .limit(1)
            .execute()
        )
        return (res.data or [None])[0]

    def upsert_closure(self, case_id: str, data: dict[str, Any], user_id: str) -> dict[str, Any]:
        row = {**data, "case_id": case_id, "updated_by": user_id, "updated_at": _now()}
        self._db.table("case_closures").upsert(row, on_conflict="case_id").execute()
        return self.get_closure(case_id) or row

    def mark_closed(self, case_id: str, user_id: str, user_name: str) -> None:
        now = _now()
        self._db.table("case_closures").update(
            {"closed_by": user_id, "closed_by_name": user_name, "closed_at": now}
        ).eq("case_id", case_id).execute()
        self._db.table("cases").update({"status": "COMPLETE", "completed_at": now}).eq(
            "id", case_id
        ).execute()

    def list_actions(self, case_id: str) -> list[dict[str, Any]]:
        res = (
            self._db.table("case_actions")
            .select(ACTION_COLUMNS)
            .eq("case_id", case_id)
            .order("created_at")
            .execute()
        )
        return res.data or []

    def get_action(self, case_id: str, action_id: str) -> Optional[dict[str, Any]]:
        res = (
            self._db.table("case_actions")
            .select(ACTION_COLUMNS)
            .eq("case_id", case_id)
            .eq("id", action_id)
            .limit(1)
            .execute()
        )
        return (res.data or [None])[0]

    def create_action(self, case_id: str, data: dict[str, Any], user_id: str) -> dict[str, Any]:
        row = {**data, "case_id": case_id, "created_by": user_id}
        res = self._db.table("case_actions").insert(row).execute()
        return (res.data or [row])[0]

    def update_action(self, case_id: str, action_id: str, data: dict[str, Any]) -> None:
        self._db.table("case_actions").update({**data, "updated_at": _now()}).eq("case_id", case_id).eq(
            "id", action_id
        ).execute()

    def delete_action(self, case_id: str, action_id: str) -> None:
        self._db.table("case_actions").delete().eq("case_id", case_id).eq("id", action_id).execute()
