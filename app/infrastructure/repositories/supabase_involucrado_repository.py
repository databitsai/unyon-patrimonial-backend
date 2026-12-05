"""Repositorio de involucrados sobre public.collaborators (Supabase)."""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime
from time import monotonic
from typing import Any, List, Optional

from supabase import Client

# Catálogo casi estático: evita un round-trip a Supabase por cada detalle.
_VALIDATION_TYPES_CACHE: list[dict[str, Any]] | None = None
_VALIDATION_TYPES_CACHE_AT = 0.0
_VALIDATION_TYPES_TTL_S = 300.0

from app.core.entities.involucrado import Involucrado
from app.core.interfaces.repositories.involucrado_repository import AbstractInvolucradoRepository

COLLABORATOR_COLUMNS = (
    "id, employee_number, first_name, paternal_last_name, maternal_last_name, "
    "gender, birth_date, place_of_origin, education_level, hire_date, "
    "previous_position, previous_company, address, employee_type, position_name, "
    "supervisor_name, people_in_charge, active, area, site_name, marital_status, "
    "children_summary, previous_period, previous_exit_reason, conflict_of_interest, "
    "social_networks, evaluations, created_at, updated_at"
)

# Migración 006 (datos de identificación llenados por la extracción con IA).
COLLABORATOR_COLUMNS_ID = COLLABORATOR_COLUMNS + ", curp, rfc"

# Fallback si aún no corrieron el ALTER de evaluations / social_networks.
COLLABORATOR_COLUMNS_BASE = (
    "id, employee_number, first_name, paternal_last_name, maternal_last_name, "
    "gender, birth_date, place_of_origin, education_level, hire_date, "
    "previous_position, previous_company, address, employee_type, position_name, "
    "supervisor_name, people_in_charge, active, area, site_name, marital_status, "
    "children_summary, previous_period, previous_exit_reason, conflict_of_interest, "
    "created_at, updated_at"
)

STATUS_UI = {
    "APPROVED": "validado",
    "PENDING": "pendiente",
    "IN_REVIEW": "pendiente",
    "REJECTED": "rechazado",
    "NOT_APPLICABLE": "no_aplica",
}


def _parse_date(value: Any) -> Optional[date]:
    if value is None:
        return None
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    text = str(value)[:10]
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def _parse_datetime(value: Any) -> Optional[datetime]:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value
    text = str(value).replace("Z", "+00:00")
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def _parse_evaluations(value: Any) -> list[dict[str, Any]]:
    if value is None:
        return []
    if isinstance(value, list):
        return [item for item in value if isinstance(item, dict)]
    if isinstance(value, dict):
        return [value]
    return []


def _row_to_entity(row: dict[str, Any]) -> Involucrado:
    return Involucrado(
        id=str(row["id"]),
        employee_number=row.get("employee_number"),
        first_name=row.get("first_name") or "",
        paternal_last_name=row.get("paternal_last_name"),
        maternal_last_name=row.get("maternal_last_name"),
        gender=row.get("gender"),
        birth_date=_parse_date(row.get("birth_date")),
        place_of_origin=row.get("place_of_origin"),
        education_level=row.get("education_level"),
        hire_date=_parse_date(row.get("hire_date")),
        previous_position=row.get("previous_position"),
        previous_company=row.get("previous_company"),
        address=row.get("address"),
        employee_type=row.get("employee_type"),
        position_name=row.get("position_name"),
        supervisor_name=row.get("supervisor_name"),
        people_in_charge=int(row.get("people_in_charge") or 0),
        active=bool(row.get("active", True)),
        area=row.get("area"),
        site_name=row.get("site_name"),
        marital_status=row.get("marital_status"),
        children_summary=row.get("children_summary"),
        previous_period=row.get("previous_period"),
        previous_exit_reason=row.get("previous_exit_reason"),
        conflict_of_interest=row.get("conflict_of_interest"),
        social_networks=row.get("social_networks"),
        evaluations=_parse_evaluations(row.get("evaluations")),
        curp=row.get("curp"),
        rfc=row.get("rfc"),
        created_at=_parse_datetime(row.get("created_at")),
        updated_at=_parse_datetime(row.get("updated_at")),
    )


class SupabaseInvolucradoRepository(AbstractInvolucradoRepository):
    def __init__(self, db: Client):
        self._db = db

    def _select_collaborators(self, *, eq_filters: dict[str, Any] | None = None, limit: int | None = None):
        def run(columns: str):
            query = self._db.table("collaborators").select(columns)
            if eq_filters:
                for key, value in eq_filters.items():
                    query = query.eq(key, value)
            if limit is not None:
                query = query.limit(limit)
            else:
                query = query.eq("active", True).order("first_name")
            return query.execute()

        try:
            return run(COLLABORATOR_COLUMNS_ID)
        except Exception as exc:
            msg = str(exc).lower()
            if not ("curp" in msg or "rfc" in msg or "42703" in msg):
                raise
        try:
            return run(COLLABORATOR_COLUMNS)
        except Exception as exc:
            msg = str(exc).lower()
            if "social_networks" in msg or "evaluations" in msg or "42703" in msg:
                return run(COLLABORATOR_COLUMNS_BASE)
            raise

    def list_all(self, q: Optional[str] = None) -> List[Involucrado]:
        result = self._select_collaborators()
        rows: list[dict[str, Any]] = result.data or []
        items = [_row_to_entity(r) for r in rows]

        if q and q.strip():
            term = q.strip().lower()
            items = [
                i
                for i in items
                if term in _full_name(i).lower()
                or term in (i.employee_number or "").lower()
            ]
        return items

    def get_by_id(self, involucrado_id: str) -> Optional[Involucrado]:
        result = self._select_collaborators(eq_filters={"id": involucrado_id}, limit=1)
        rows = result.data or []
        if not rows:
            return None
        return _row_to_entity(rows[0])

    def find_by_employee_number(self, employee_number: str) -> Optional[Involucrado]:
        result = self._select_collaborators(
            eq_filters={"employee_number": employee_number}, limit=1
        )
        rows = result.data or []
        if not rows:
            return None
        return _row_to_entity(rows[0])

    def create(self, payload: dict[str, Any]) -> Involucrado:
        res = (
            self._db.table("collaborators")
            .insert(payload)
            .select(COLLABORATOR_COLUMNS_BASE)
            .execute()
        )
        rows = res.data or []
        if not rows:
            emp = payload.get("employee_number")
            if emp:
                found = self.find_by_employee_number(str(emp))
                if found:
                    return found
            raise RuntimeError("No se pudo crear el involucrado")
        return _row_to_entity(rows[0])

    def list_participant_roles(self) -> list[dict[str, Any]]:
        res = (
            self._db.table("participant_roles")
            .select("id, code, name, description, involvement")
            .order("sort_order")
            .order("id")
            .execute()
        )
        return res.data or []

    def find_role_id(self, role_code: str) -> Optional[int]:
        role_res = (
            self._db.table("participant_roles")
            .select("id, code, name")
            .eq("code", role_code)
            .limit(1)
            .execute()
        )
        role_rows = role_res.data or []
        if not role_rows:
            # fallback por nombre UI
            role_res = (
                self._db.table("participant_roles")
                .select("id, code, name")
                .ilike("name", role_code)
                .limit(1)
                .execute()
            )
            role_rows = role_res.data or []
        return int(role_rows[0]["id"]) if role_rows else None

    def link_to_case(
        self,
        case_id: str,
        collaborator_id: str,
        role_code: str,
        *,
        is_primary: bool = False,
    ) -> dict[str, Any]:
        role_id = self.find_role_id(role_code)
        if role_id is None:
            raise RuntimeError(f"Rol de participante no encontrado: {role_code}")

        existing = (
            self._db.table("case_participants")
            .select("id, case_id, collaborator_id, role_id, is_primary")
            .eq("case_id", case_id)
            .eq("collaborator_id", collaborator_id)
            .limit(1)
            .execute()
        )
        if existing.data:
            row = existing.data[0]
            self._db.table("case_participants").update(
                {"role_id": role_id, "is_primary": is_primary}
            ).eq("id", row["id"]).execute()
            return {
                "id": str(row["id"]),
                "collaborator_id": collaborator_id,
                "role_id": role_id,
                "is_primary": is_primary,
            }

        inserted = (
            self._db.table("case_participants")
            .insert(
                {
                    "case_id": case_id,
                    "collaborator_id": collaborator_id,
                    "role_id": role_id,
                    "is_primary": is_primary,
                }
            )
            .select("id, case_id, collaborator_id, role_id, is_primary")
            .execute()
        )
        rows = inserted.data or []
        if not rows:
            raise RuntimeError("No se pudo vincular el involucrado al caso")
        row = rows[0]
        return {
            "id": str(row["id"]),
            "collaborator_id": collaborator_id,
            "role_id": role_id,
            "is_primary": bool(row.get("is_primary")),
        }

    def unlink_from_case(self, case_id: str, collaborator_id: str) -> bool:
        """Quita al colaborador del caso (y sus validaciones de ESE caso). El colaborador y sus
        documentos se conservan. False si no estaba vinculado."""
        existing = (
            self._db.table("case_participants")
            .select("id")
            .eq("case_id", case_id)
            .eq("collaborator_id", collaborator_id)
            .execute()
        )
        ids = [str(r["id"]) for r in existing.data or []]
        if not ids:
            return False
        self._db.table("participant_validations").delete().in_("case_participant_id", ids).execute()
        deleted = self._db.table("case_participants").delete().in_("id", ids).execute()
        if not deleted.data:
            raise RuntimeError("Sin permiso para quitar al colaborador del caso")
        return True

    def validation_summary_by_collaborator_ids(
        self, collaborator_ids: List[str]
    ) -> dict[str, dict[str, int]]:
        empty = {cid: {"total": 0, "validados": 0, "pendientes": 0, "rechazados": 0} for cid in collaborator_ids}
        if not collaborator_ids:
            return empty

        try:
            parts = (
                self._db.table("case_participants")
                .select("id, collaborator_id")
                .in_("collaborator_id", collaborator_ids)
                .execute()
            )
        except Exception:
            return empty

        part_rows = parts.data or []
        if not part_rows:
            return empty

        part_to_collab = {str(p["id"]): str(p["collaborator_id"]) for p in part_rows}
        part_ids = list(part_to_collab.keys())

        try:
            vals = (
                self._db.table("participant_validations")
                .select("case_participant_id, status")
                .in_("case_participant_id", part_ids)
                .execute()
            )
        except Exception:
            return empty

        summary: dict[str, dict[str, int]] = defaultdict(
            lambda: {"total": 0, "validados": 0, "pendientes": 0, "rechazados": 0}
        )
        for cid in collaborator_ids:
            summary[cid]  # ensure key

        for v in vals.data or []:
            collab_id = part_to_collab.get(str(v.get("case_participant_id")))
            if not collab_id:
                continue
            ui = STATUS_UI.get(str(v.get("status") or "").upper(), "pendiente")
            if ui == "no_aplica":
                continue
            summary[collab_id]["total"] += 1
            if ui == "validado":
                summary[collab_id]["validados"] += 1
            elif ui == "rechazado":
                summary[collab_id]["rechazados"] += 1
            else:
                summary[collab_id]["pendientes"] += 1

        return dict(summary)

    def list_validaciones_for_collaborator(self, collaborator_id: str) -> list[dict[str, Any]]:
        """Agrupa validaciones del colaborador (todas sus participaciones) para el detalle."""
        try:
            parts = (
                self._db.table("case_participants")
                .select("id")
                .eq("collaborator_id", collaborator_id)
                .execute()
            )
        except Exception:
            return []

        part_ids = [str(p["id"]) for p in (parts.data or [])]
        if not part_ids:
            return []

        try:
            vals = (
                self._db.table("participant_validations")
                .select("status, required, review_notes, validation_type_id, document_id")
                .in_("case_participant_id", part_ids)
                .execute()
            )
        except Exception:
            return []

        return vals.data or []

    def list_validation_types(self) -> list[dict[str, Any]]:
        """Catálogo real de documentos/validaciones. No incluye category: esa columna no existe."""
        global _VALIDATION_TYPES_CACHE, _VALIDATION_TYPES_CACHE_AT
        now = monotonic()
        if (
            _VALIDATION_TYPES_CACHE is not None
            and now - _VALIDATION_TYPES_CACHE_AT < _VALIDATION_TYPES_TTL_S
        ):
            return _VALIDATION_TYPES_CACHE
        try:
            res = (
                self._db.table("validation_types")
                .select("id, name, code, description")
                .order("id")
                .execute()
            )
        except Exception:
            return _VALIDATION_TYPES_CACHE or []
        rows = res.data or []
        _VALIDATION_TYPES_CACHE = rows
        _VALIDATION_TYPES_CACHE_AT = now
        return rows


def _full_name(inv: Involucrado) -> str:
    parts = [inv.first_name, inv.paternal_last_name or "", inv.maternal_last_name or ""]
    return " ".join(p for p in parts if p).strip() or "Sin nombre"
