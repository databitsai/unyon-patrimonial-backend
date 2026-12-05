"""Cierre de caso: conclusiones, plan de acción y cierre formal."""

from __future__ import annotations

import logging
import uuid
from datetime import date
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from supabase import Client

from app.api.v1.endpoints.bitacora import CASO_CERRADO, etiqueta_caso, registrar_actividad
from app.api.dependencies import get_current_user, get_db, get_writer_user
from app.infrastructure.repositories.supabase_caso_repository import SupabaseCasoRepository
from app.infrastructure.repositories.supabase_cierre_repository import SupabaseCierreRepository
from app.schemas.cierre import (
    CierreDto,
    ConclusionBody,
    ConclusionDto,
    PlanAccionBody,
    PlanAccionDto,
    PlanAccionPatch,
)

router = APIRouter(prefix="/cases", tags=["cierre"])
logger = logging.getLogger(__name__)

ESTATUS_DB = {
    "Pendiente": "PENDING",
    "En proceso": "IN_PROGRESS",
    "Completado": "COMPLETED",
    "Cancelado": "CANCELLED",
}
ESTATUS_UI = {v: k for k, v in ESTATUS_DB.items()}


def _clean(value: str | None) -> str | None:
    text = (value or "").strip()
    return text or None


def _case_or_404(db: Client, case_id: str) -> None:
    try:
        uuid.UUID(case_id)
        caso = SupabaseCasoRepository(db).get_by_id(case_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="Caso no encontrado") from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=f"No se pudo cargar el caso: {exc}") from exc
    if caso is None:
        raise HTTPException(status_code=404, detail="Caso no encontrado")


def _closure_dto(row: dict[str, Any] | None) -> ConclusionDto | None:
    if not row:
        return None
    return ConclusionDto(
        temaInvestigado=row.get("investigated_topic"),
        madurez=row.get("maturity"),
        temaIdentificado=row.get("identified_topic"),
        conclusion=row.get("conclusion"),
        consecuencia=row.get("consequence"),
        actualizadoEn=row.get("updated_at"),
        cerradoEn=row.get("closed_at"),
        cerradoPor=row.get("closed_by_name"),
    )


def _plan_dto(row: dict[str, Any]) -> PlanAccionDto:
    return PlanAccionDto(
        id=str(row["id"]),
        causaRaiz=row.get("root_cause"),
        actividad=row.get("activity") or row.get("action_type") or "",
        responsable=row.get("responsible"),
        areaResponsable=row.get("responsible_area"),
        fechaCompromiso=str(row["due_date"]) if row.get("due_date") else None,
        estatus=ESTATUS_UI.get(str(row.get("status") or "").upper(), "Pendiente"),
        # Planes capturados antes del cierre guardaban todo en description.
        descripcion=None if row.get("activity") else row.get("description"),
    )


def _cierre(repo: SupabaseCierreRepository, case_id: str) -> CierreDto:
    closure = repo.get_closure(case_id)
    return CierreDto(
        conclusion=_closure_dto(closure),
        planes=[_plan_dto(r) for r in repo.list_actions(case_id)],
        cerrado=bool(closure and closure.get("closed_at")),
    )


def _abierto_o_409(repo: SupabaseCierreRepository, case_id: str) -> None:
    closure = repo.get_closure(case_id)
    if closure and closure.get("closed_at"):
        raise HTTPException(status_code=409, detail="El caso ya está cerrado")


def _fecha(value: str | None) -> str | None:
    # Fechas que no son AAAA-MM-DD (p. ej. "inmediato" de la IA) se guardan sin fecha en vez de rechazar el plan.
    text = _clean(value)
    if not text:
        return None
    try:
        return date.fromisoformat(text[:10]).isoformat()
    except ValueError:
        return None


@router.get("/{case_id}/cierre", response_model=CierreDto)
def get_cierre(
    case_id: str,
    _user: dict = Depends(get_current_user),
    db: Client = Depends(get_db),
) -> CierreDto:
    _case_or_404(db, case_id)
    try:
        return _cierre(SupabaseCierreRepository(db), case_id)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=f"No se pudo cargar el cierre: {exc}") from exc


@router.put("/{case_id}/cierre/conclusion", response_model=CierreDto)
def guardar_conclusion(
    case_id: str,
    body: ConclusionBody,
    user: dict = Depends(get_writer_user),
    db: Client = Depends(get_db),
) -> CierreDto:
    _case_or_404(db, case_id)
    repo = SupabaseCierreRepository(db)
    _abierto_o_409(repo, case_id)
    try:
        repo.upsert_closure(
            case_id,
            {
                "investigated_topic": _clean(body.temaInvestigado),
                "maturity": _clean(body.madurez),
                "identified_topic": _clean(body.temaIdentificado),
                "conclusion": _clean(body.conclusion),
                "consequence": _clean(body.consecuencia),
            },
            user["id"],
        )
        return _cierre(repo, case_id)
    except Exception as exc:  # noqa: BLE001
        logger.exception("Conclusion upsert failed for case %s", case_id)
        raise HTTPException(status_code=502, detail=f"No se pudo guardar la conclusión: {exc}") from exc


@router.post("/{case_id}/cierre/planes", response_model=CierreDto, status_code=201)
def agregar_plan(
    case_id: str,
    body: PlanAccionBody,
    user: dict = Depends(get_writer_user),
    db: Client = Depends(get_db),
) -> CierreDto:
    _case_or_404(db, case_id)
    repo = SupabaseCierreRepository(db)
    _abierto_o_409(repo, case_id)
    actividad = body.actividad.strip()[:2000]
    if not actividad:
        raise HTTPException(status_code=400, detail="La actividad es obligatoria")
    try:
        repo.create_action(
            case_id,
            {
                "action_type": actividad[:120],
                "activity": actividad,
                "root_cause": _clean(body.causaRaiz),
                "responsible": _clean(body.responsable),
                "responsible_area": _clean(body.areaResponsable),
                "due_date": _fecha(body.fechaCompromiso),
                "status": ESTATUS_DB.get(body.estatus, "PENDING"),
            },
            user["id"],
        )
        return _cierre(repo, case_id)
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.exception("Action insert failed for case %s", case_id)
        raise HTTPException(status_code=502, detail=f"No se pudo guardar el plan: {exc}") from exc


@router.patch("/{case_id}/cierre/planes/{plan_id}", response_model=CierreDto)
def actualizar_plan(
    case_id: str,
    plan_id: str,
    body: PlanAccionPatch,
    _user: dict = Depends(get_writer_user),
    db: Client = Depends(get_db),
) -> CierreDto:
    _case_or_404(db, case_id)
    repo = SupabaseCierreRepository(db)
    if body.estatus not in ESTATUS_DB:
        raise HTTPException(status_code=400, detail="Estatus no válido")
    try:
        if repo.get_action(case_id, plan_id) is None:
            raise HTTPException(status_code=404, detail="Plan no encontrado")
        repo.update_action(case_id, plan_id, {"status": ESTATUS_DB[body.estatus]})
        return _cierre(repo, case_id)
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=f"No se pudo actualizar el plan: {exc}") from exc


@router.delete("/{case_id}/cierre/planes/{plan_id}", response_model=CierreDto)
def borrar_plan(
    case_id: str,
    plan_id: str,
    _user: dict = Depends(get_writer_user),
    db: Client = Depends(get_db),
) -> CierreDto:
    _case_or_404(db, case_id)
    repo = SupabaseCierreRepository(db)
    _abierto_o_409(repo, case_id)
    try:
        if repo.get_action(case_id, plan_id) is None:
            raise HTTPException(status_code=404, detail="Plan no encontrado")
        repo.delete_action(case_id, plan_id)
        return _cierre(repo, case_id)
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=f"No se pudo borrar el plan: {exc}") from exc


@router.post("/{case_id}/cerrar", response_model=CierreDto)
def cerrar_caso(
    case_id: str,
    user: dict = Depends(get_writer_user),
    db: Client = Depends(get_db),
) -> CierreDto:
    _case_or_404(db, case_id)
    repo = SupabaseCierreRepository(db)
    try:
        closure = repo.get_closure(case_id)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=f"No se pudo cargar el cierre: {exc}") from exc
    if closure and closure.get("closed_at"):
        raise HTTPException(status_code=409, detail="El caso ya está cerrado")
    if not closure or not _clean(closure.get("conclusion")):
        raise HTTPException(status_code=400, detail="Captura y guarda la conclusión antes de cerrar el caso")
    try:
        repo.mark_closed(case_id, user["id"], user.get("full_name") or user.get("email") or "")
        cierre = _cierre(repo, case_id)
    except Exception as exc:  # noqa: BLE001
        logger.exception("Case close failed for %s", case_id)
        raise HTTPException(status_code=502, detail=f"No se pudo cerrar el caso: {exc}") from exc
    registrar_actividad(
        db, user, CASO_CERRADO,
        caso_id=case_id, objetivo_tipo="caso", objetivo_id=case_id,
        objetivo=_etiqueta_del_caso(db, case_id),
    )
    return cierre


def _etiqueta_del_caso(db: Client, case_id: str) -> str:
    try:
        res = db.table("cases").select("case_number, case_name").eq("id", case_id).limit(1).execute()
        fila = (res.data or [{}])[0]
    except Exception:  # noqa: BLE001
        fila = {}
    return etiqueta_caso(fila.get("case_number"), fila.get("case_name"))
