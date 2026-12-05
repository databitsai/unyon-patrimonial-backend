"""Repositorio de casos sobre public.cases (Supabase)."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import Any, Optional

from supabase import Client

from app.core.entities.caso import Caso

CASE_COLUMNS_FULL = (
    "id, case_number, case_name, employee_number_ref, status, reviewer_user_id, "
    "case_type_id, priority_id, description, progress, created_by, linked_reports_count, "
    "created_at, updated_at, completed_at, archived_at"
)

CASE_COLUMNS_BASE = (
    "id, case_number, case_name, employee_number_ref, status, reviewer_user_id, "
    "created_at, updated_at, completed_at, archived_at"
)

# Campo del DTO de denuncia -> columna de public.cases.
DENUNCIA_COLUMNS = {
    "medio": "complaint_channel",
    "mensaje": "complaint_message",
    "empresa": "complaint_company",
    "otraEmpresa": "complaint_other_company",
    "ciudad": "complaint_city",
    "area": "complaint_area",
    "fechaHechos": "complaint_event_date",
}


def _es_investigador(row: dict[str, Any]) -> bool:
    """Rol Investigador (code 'investigador'). Revisor y Administrador no entran en la lista.

    'usuario' ya no existe y cuenta como Investigador. Compatibilidad con bases antiguas: un perfil con
    code 'revisor' cuyo nombre guardado diga "Investigador" todavía cuenta como Investigador.
    """
    code = str(row.get("role_code") or "").strip().lower()
    name = str(row.get("role_name") or "").strip().lower()
    if code in {"investigador", "usuario"}:
        return True
    if code == "revisor":
        return "investig" in name
    return not code and ("investig" in name or name == "usuario")


def _con_rol_de_catalogo(row: dict[str, Any], roles: dict[int, dict[str, Any]]) -> dict[str, Any]:
    merged = dict(row)
    role_id = row.get("role_id")
    if role_id is None:
        return merged
    try:
        role = roles.get(int(role_id))
    except (TypeError, ValueError):
        return merged
    if not role:
        return merged
    if not merged.get("role_code"):
        merged["role_code"] = role.get("code")
    if not merged.get("role_name"):
        merged["role_name"] = role.get("name")
    return merged


def _etiqueta_rol(row: dict[str, Any]) -> str:
    code = str(row.get("role_code") or "").strip().lower()
    name = str(row.get("role_name") or "").strip()
    if code in {"investigador", "usuario"} or "investig" in name.lower() or name.lower() == "usuario":
        return "Investigador"
    if code == "revisor" or name.lower() == "revisor":
        return "Revisor"
    if code == "admin" or "admin" in name.lower():
        return "Administrador"
    return name or code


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


def _row_to_entity(row: dict[str, Any]) -> Caso:
    return Caso(
        id=str(row["id"]),
        case_number=row.get("case_number") or "",
        case_name=row.get("case_name") or "",
        employee_number_ref=row.get("employee_number_ref"),
        status=row.get("status") or "ACTIVE",
        reviewer_user_id=str(row["reviewer_user_id"]) if row.get("reviewer_user_id") else None,
        case_type_id=row.get("case_type_id"),
        priority_id=row.get("priority_id"),
        description=row.get("description"),
        progress=int(row.get("progress") or 0),
        created_by=str(row["created_by"]) if row.get("created_by") else None,
        linked_reports_count=int(row.get("linked_reports_count") or 0),
        created_at=_parse_datetime(row.get("created_at")),
        updated_at=_parse_datetime(row.get("updated_at")),
        completed_at=_parse_datetime(row.get("completed_at")),
        archived_at=_parse_datetime(row.get("archived_at")),
    )


class SupabaseCasoRepository:
    def __init__(self, db: Client):
        self._db = db

    def _select_cases(
        self,
        *,
        case_id: str | None = None,
        q: str | None = None,
        investigador_id: str | None = None,
    ) -> list[dict[str, Any]]:
        def run(columns: str) -> list[dict[str, Any]]:
            query = self._db.table("cases").select(columns)
            if case_id:
                query = query.eq("id", case_id).limit(1)
            else:
                if investigador_id:
                    query = query.eq("reviewer_user_id", investigador_id)
                query = query.order("updated_at", desc=True)
            result = query.execute()
            rows: list[dict[str, Any]] = result.data or []
            if q and q.strip() and not case_id:
                term = q.strip().lower()
                rows = [
                    r
                    for r in rows
                    if term in (r.get("case_number") or "").lower()
                    or term in (r.get("case_name") or "").lower()
                    or term in (r.get("description") or "").lower()
                    or term in (r.get("employee_number_ref") or "").lower()
                ]
            return rows

        try:
            return run(CASE_COLUMNS_FULL)
        except Exception as exc:  # noqa: BLE001
            msg = str(exc).lower()
            if any(
                token in msg
                for token in (
                    "case_type_id",
                    "priority_id",
                    "description",
                    "progress",
                    "created_by",
                    "linked_reports_count",
                    "42703",
                )
            ):
                return run(CASE_COLUMNS_BASE)
            raise

    def list_all(self, q: str | None = None, investigador_id: str | None = None) -> list[Caso]:
        rows = self._select_cases(q=q, investigador_id=investigador_id)
        items = [_row_to_entity(r) for r in rows]
        self._hydrate(items)
        return items

    def get_by_id(self, caso_id: str) -> Optional[Caso]:
        rows = self._select_cases(case_id=caso_id)
        if not rows:
            return None
        item = _row_to_entity(rows[0])
        self._hydrate([item])
        return item

    def _hydrate(self, items: list[Caso]) -> None:
        if not items:
            return

        type_ids = {i.case_type_id for i in items if i.case_type_id}
        priority_ids = {i.priority_id for i in items if i.priority_id}
        profile_ids = {i.reviewer_user_id for i in items if i.reviewer_user_id} | {
            i.created_by for i in items if i.created_by
        }
        case_ids = [i.id for i in items]
        emp_refs = {i.employee_number_ref for i in items if i.employee_number_ref}
        db = self._db

        def fetch_types() -> dict[int, dict[str, Any]]:
            if not type_ids:
                return {}
            try:
                res = (
                    db.table("case_type")
                    .select("id, code, name")
                    .in_("id", list(type_ids))
                    .execute()
                )
                return {int(r["id"]): r for r in (res.data or [])}
            except Exception:  # noqa: BLE001
                return {}

        def fetch_priorities() -> dict[int, dict[str, Any]]:
            if not priority_ids:
                return {}
            try:
                res = (
                    db.table("case_priority")
                    .select("id, code, name")
                    .in_("id", list(priority_ids))
                    .execute()
                )
                return {int(r["id"]): r for r in (res.data or [])}
            except Exception:  # noqa: BLE001
                return {}

        def fetch_profiles() -> dict[str, str]:
            if not profile_ids:
                return {}
            try:
                res = (
                    db.table("profiles")
                    .select("id, full_name, email")
                    .in_("id", list(profile_ids))
                    .execute()
                )
                out: dict[str, str] = {}
                for r in res.data or []:
                    out[str(r["id"])] = (r.get("full_name") or r.get("email") or "").strip()
                return out
            except Exception:  # noqa: BLE001
                return {}

        def fetch_primary_parts() -> tuple[dict[str, str], set[str]]:
            primary_by_case: dict[str, str] = {}
            collab_ids: set[str] = set()
            try:
                parts = (
                    db.table("case_participants")
                    .select("case_id, collaborator_id, is_primary")
                    .in_("case_id", case_ids)
                    .execute()
                )
                for p in parts.data or []:
                    cid = str(p.get("case_id"))
                    collab_id = str(p.get("collaborator_id")) if p.get("collaborator_id") else ""
                    if not cid or not collab_id:
                        continue
                    if p.get("is_primary") or cid not in primary_by_case:
                        primary_by_case[cid] = collab_id
                        collab_ids.add(collab_id)
            except Exception:  # noqa: BLE001
                return {}, set()
            return primary_by_case, collab_ids

        # Catálogos + participantes en paralelo (antes se hacían 4 round-trips en serie).
        with ThreadPoolExecutor(max_workers=4) as pool:
            fut_types = pool.submit(fetch_types)
            fut_priorities = pool.submit(fetch_priorities)
            fut_profiles = pool.submit(fetch_profiles)
            fut_parts = pool.submit(fetch_primary_parts)
            types = fut_types.result()
            priorities = fut_priorities.result()
            profiles = fut_profiles.result()
            primary_by_case, collab_ids = fut_parts.result()

        collaborators: dict[str, str] = {}
        by_employee: dict[str, str] = {}
        try:
            ids = list(collab_ids)
            query = db.table("collaborators").select(
                "id, employee_number, first_name, paternal_last_name, maternal_last_name"
            )
            if ids:
                res = query.in_("id", ids).execute()
            elif emp_refs:
                res = query.in_("employee_number", list(emp_refs)).execute()
            else:
                res = None
            for r in (res.data if res else None) or []:
                name = " ".join(
                    p
                    for p in [
                        r.get("first_name") or "",
                        r.get("paternal_last_name") or "",
                        r.get("maternal_last_name") or "",
                    ]
                    if p
                ).strip()
                collaborators[str(r["id"])] = name
                if r.get("employee_number"):
                    by_employee[str(r["employee_number"])] = name
        except Exception:  # noqa: BLE001
            collaborators = {}
            by_employee = {}

        for item in items:
            if item.case_type_id and item.case_type_id in types:
                t = types[item.case_type_id]
                item.type_name = t.get("name")
                item.type_code = t.get("code")
            if item.priority_id and item.priority_id in priorities:
                p = priorities[item.priority_id]
                item.priority_name = p.get("name")
                item.priority_code = p.get("code")
            if item.reviewer_user_id:
                item.reviewer_name = profiles.get(item.reviewer_user_id) or ""
            if item.created_by:
                item.created_by_name = profiles.get(item.created_by) or ""

            collab_id = primary_by_case.get(item.id)
            if collab_id and collab_id in collaborators:
                item.collaborator_name = collaborators[collab_id]
            elif item.employee_number_ref and item.employee_number_ref in by_employee:
                item.collaborator_name = by_employee[item.employee_number_ref]

    def list_participantes(self, case_id: str) -> list[dict[str, Any]]:
        """Participantes del caso con nombre, rol y número de empleado."""
        try:
            parts = (
                self._db.table("case_participants")
                .select("id, case_id, collaborator_id, role_id, is_primary")
                .eq("case_id", case_id)
                .execute()
            )
        except Exception:  # noqa: BLE001
            return []

        rows = parts.data or []
        if not rows:
            return []

        collab_ids = [str(r["collaborator_id"]) for r in rows if r.get("collaborator_id")]
        role_ids = list({int(r["role_id"]) for r in rows if r.get("role_id") is not None})
        db = self._db

        def fetch_collaborators() -> dict[str, dict[str, Any]]:
            if not collab_ids:
                return {}
            try:
                cres = (
                    db.table("collaborators")
                    .select(
                        "id, employee_number, first_name, paternal_last_name, maternal_last_name"
                    )
                    .in_("id", collab_ids)
                    .execute()
                )
                return {str(c["id"]): c for c in (cres.data or [])}
            except Exception:  # noqa: BLE001
                return {}

        def fetch_roles() -> dict[int, str]:
            if not role_ids:
                return {}
            try:
                rres = (
                    db.table("participant_roles")
                    .select("id, name, code")
                    .in_("id", role_ids)
                    .execute()
                )
                return {
                    int(role["id"]): role.get("name") or role.get("code") or "Participante"
                    for role in rres.data or []
                }
            except Exception:  # noqa: BLE001
                return {}

        with ThreadPoolExecutor(max_workers=2) as pool:
            fut_collab = pool.submit(fetch_collaborators)
            fut_roles = pool.submit(fetch_roles)
            collaborators = fut_collab.result()
            roles = fut_roles.result()

        out: list[dict[str, Any]] = []
        for r in rows:
            cid = str(r.get("collaborator_id") or "")
            c = collaborators.get(cid) or {}
            nombre = " ".join(
                p
                for p in [
                    c.get("first_name") or "",
                    c.get("paternal_last_name") or "",
                    c.get("maternal_last_name") or "",
                ]
                if p
            ).strip() or "Sin nombre"
            role_id = r.get("role_id")
            rol = roles.get(int(role_id)) if role_id is not None else "Testigo"
            out.append(
                {
                    "id": str(r["id"]),
                    "collaborator_id": cid,
                    "nombre": nombre,
                    "rol": rol or "Testigo",
                    "is_primary": bool(r.get("is_primary")),
                    "numero_empleado": c.get("employee_number"),
                }
            )

        # Principal primero
        out.sort(key=lambda x: (not x["is_primary"], x["nombre"].lower()))
        return out

    def list_investigadores(self) -> list[dict[str, Any]]:
        """Perfiles con rol de investigador (revisor / investigador), activos e inactivos."""
        columns = "id, full_name, email, role_code, role_name, role_id, is_active, phone"
        try:
            res = self._db.table("profiles").select(columns).execute()
        except Exception:  # noqa: BLE001
            try:
                res = self._db.table("profiles").select(
                    "id, full_name, email, role_code, role_name, role_id, is_active"
                ).execute()
            except Exception:  # noqa: BLE001
                return []

        roles = self._roles_por_id()
        investigadores: list[dict[str, Any]] = []
        for raw in res.data or []:
            row = _con_rol_de_catalogo(raw, roles)
            if not _es_investigador(row):
                continue
            investigadores.append(
                {
                    "id": str(row["id"]),
                    "nombre": (row.get("full_name") or row.get("email") or "Sin nombre").strip(),
                    "email": row.get("email") or "",
                    "rol": _etiqueta_rol(row) or "Investigador",
                    "telefono": str(row.get("phone") or "").strip(),
                    "activo": row.get("is_active") is not False,
                }
            )
        investigadores.sort(key=lambda x: x["nombre"].lower())
        return investigadores

    def _roles_por_id(self) -> dict[int, dict[str, Any]]:
        try:
            res = self._db.table("roles").select("id, code, name").execute()
        except Exception:  # noqa: BLE001
            return {}
        out: dict[int, dict[str, Any]] = {}
        for row in res.data or []:
            try:
                out[int(row["id"])] = row
            except (TypeError, ValueError):
                continue
        return out

    def asignar_investigador(self, case_id: str, investigador_id: str | None) -> bool:
        """Asigna reviewer_user_id. Si RLS bloquea el UPDATE, lanza RuntimeError."""
        payload: dict[str, Any] = {"reviewer_user_id": investigador_id}
        try:
            res = (
                self._db.table("cases")
                .update(payload)
                .eq("id", case_id)
                .select("id, reviewer_user_id")
                .execute()
            )
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(f"No se pudo actualizar el caso: {exc}") from exc

        rows = res.data or []
        if not rows:
            # PostgREST con RLS suele devolver [] si no hay permiso UPDATE.
            raise RuntimeError(
                "No se pudo guardar la asignación (falta permiso UPDATE en cases o el caso no existe)."
            )

        updated = rows[0]
        current = updated.get("reviewer_user_id")
        current_s = str(current) if current else None
        if current_s != investigador_id:
            raise RuntimeError("La asignación no se persistió en reviewer_user_id.")
        return True

    def list_case_types(self) -> list[dict[str, Any]]:
        try:
            res = (
                self._db.table("case_type")
                .select("id, code, name, is_active")
                .order("id")
                .execute()
            )
        except Exception:  # noqa: BLE001
            return []
        out: list[dict[str, Any]] = []
        for row in res.data or []:
            if row.get("is_active") is False:
                continue
            out.append(
                {
                    "id": int(row["id"]),
                    "code": str(row.get("code") or ""),
                    "name": str(row.get("name") or ""),
                }
            )
        return out

    def list_case_subtypes(self) -> list[dict[str, Any]]:
        res = (
            self._db.table("case_subtype")
            .select("id, case_type_id, code, name, description, is_active")
            .order("case_type_id")
            .order("sort_order")
            .execute()
        )
        return [
            {
                "id": int(row["id"]),
                "caseTypeId": int(row["case_type_id"]),
                "code": str(row.get("code") or ""),
                "name": str(row.get("name") or ""),
                "description": row.get("description"),
            }
            for row in res.data or []
            if row.get("is_active") is not False
        ]

    def list_sites(self) -> list[dict[str, Any]]:
        res = (
            self._db.table("sites")
            .select("id, name, site_type, company, region, is_active")
            .order("name")
            .execute()
        )
        return [
            {
                "id": int(row["id"]),
                "nombre": str(row.get("name") or ""),
                "tipo": row.get("site_type"),
                "empresa": row.get("company"),
                "region": row.get("region"),
            }
            for row in res.data or []
            if row.get("is_active") is not False
        ]

    def next_case_number(self) -> str:
        year = datetime.utcnow().year
        prefix = f"EXP-{year}-"
        try:
            res = (
                self._db.table("cases")
                .select("case_number")
                .like("case_number", f"{prefix}%")
                .execute()
            )
        except Exception:  # noqa: BLE001
            res = None
        max_n = 0
        for row in (res.data if res else None) or []:
            num = str(row.get("case_number") or "")
            suffix = num.replace(prefix, "", 1)
            if suffix.isdigit():
                max_n = max(max_n, int(suffix))
        return f"{prefix}{max_n + 1:04d}"

    def create_case(self, payload: dict[str, Any]) -> Caso:
        data = dict(payload)
        if not data.get("case_number"):
            data["case_number"] = self.next_case_number()
        if not data.get("status"):
            data["status"] = "ACTIVE"
        if data.get("priority_id") is None:
            data["priority_id"] = 2
        if data.get("progress") is None:
            data["progress"] = 0

        res = (
            self._db.table("cases")
            .insert(data)
            .select(CASE_COLUMNS_FULL)
            .execute()
        )
        rows = res.data or []
        if not rows:
            # fallback sin columnas nuevas
            res = self._db.table("cases").insert(data).select(CASE_COLUMNS_BASE).execute()
            rows = res.data or []
        if not rows:
            raise RuntimeError("No se pudo crear el caso")
        item = _row_to_entity(rows[0])
        self._hydrate([item])
        return item

    def get_detalle_extra(self, case_id: str) -> dict[str, Any]:
        """Subtema, sitio y denuncia del caso; vacío si las columnas aún no existen."""
        columns = ", ".join(
            ["case_type_id", "case_subtype_id", "site_id", "created_at", *DENUNCIA_COLUMNS.values()]
        )
        try:
            res = self._db.table("cases").select(columns).eq("id", case_id).limit(1).execute()
        except Exception:  # noqa: BLE001
            return {}
        row = (res.data or [None])[0]
        if not row:
            return {}

        extra: dict[str, Any] = {
            "creadoEn": row.get("created_at"),
            "caseTypeId": row.get("case_type_id"),
            "caseSubtypeId": row.get("case_subtype_id"),
            "siteId": row.get("site_id"),
            "denuncia": {k: row.get(col) for k, col in DENUNCIA_COLUMNS.items()},
        }
        # Consulta aparte: si la migración 009 aún no corre, no se pierde el resto del detalle.
        try:
            anon = self._db.table("cases").select("complaint_anonymous").eq("id", case_id).limit(1).execute()
            extra["denuncia"]["anonima"] = bool(((anon.data or [{}])[0]).get("complaint_anonymous"))
        except Exception:  # noqa: BLE001
            extra["denuncia"]["anonima"] = False
        subtype_id = row.get("case_subtype_id")
        site_id = row.get("site_id")
        db = self._db

        def fetch_subtema() -> str | None:
            if subtype_id is None:
                return None
            sub = (
                db.table("case_subtype")
                .select("name")
                .eq("id", subtype_id)
                .limit(1)
                .execute()
            )
            return ((sub.data or [{}])[0]).get("name")

        def fetch_site() -> tuple[str | None, str | None]:
            if site_id is None:
                return None, None
            site = (
                db.table("sites")
                .select("name, region")
                .eq("id", site_id)
                .limit(1)
                .execute()
            )
            site_row = (site.data or [{}])[0]
            return site_row.get("name"), site_row.get("region")

        if subtype_id is not None or site_id is not None:
            with ThreadPoolExecutor(max_workers=2) as pool:
                fut_sub = pool.submit(fetch_subtema)
                fut_site = pool.submit(fetch_site)
                subtema = fut_sub.result()
                sitio, region = fut_site.result()
            if subtema is not None:
                extra["subtema"] = subtema
            if sitio is not None:
                extra["sitio"] = sitio
            if region is not None:
                extra["region"] = region
        return extra

    def update_case(self, case_id: str, payload: dict[str, Any]) -> None:
        if payload:
            self._db.table("cases").update(payload).eq("id", case_id).execute()

    def create_case_actions(self, case_id: str, actions: list[dict[str, Any]]) -> int:
        if not actions:
            return 0
        rows = []
        for action in actions:
            action_type = str(action.get("action_type") or "").strip() or "ACCION"
            status = str(action.get("status") or "PENDING").strip() or "PENDING"
            rows.append(
                {
                    "case_id": case_id,
                    "action_type": action_type[:120],
                    "status": status[:60],
                    "description": action.get("description"),
                }
            )
        try:
            self._db.table("case_actions").insert(rows).execute()
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(f"No se pudieron guardar los planes de acción: {exc}") from exc
        return len(rows)

    def find_collaborator_id_by_employee_number(self, employee_number: str) -> str | None:
        emp = (employee_number or "").strip()
        if not emp:
            return None
        try:
            res = (
                self._db.table("collaborators")
                .select("id")
                .eq("employee_number", emp)
                .limit(1)
                .execute()
            )
        except Exception:  # noqa: BLE001
            return None
        rows = res.data or []
        if not rows:
            return None
        return str(rows[0]["id"])
