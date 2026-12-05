"""Mapeo entidad Caso → DTOs de API (camelCase / UI)."""

from __future__ import annotations

from datetime import datetime, timezone

from app.core.entities.caso import Caso
from app.schemas.caso import (
    CasoDetalle,
    CasoListItem,
    CasoParticipanteDto,
    EstadoCasoUi,
    PrioridadCasoUi,
)

STATUS_UI: dict[str, EstadoCasoUi] = {
    "ACTIVE": "activo",
    "PENDING": "pendiente",
    "COMPLETE": "completo",
    "ARCHIVED": "archivado",
}

PRIORITY_UI: dict[str, PrioridadCasoUi] = {
    "HIGH": "alta",
    "MEDIUM": "media",
    "LOW": "baja",
}


def _relativo(value: datetime | None) -> str:
    if not value:
        return ""
    now = datetime.now(timezone.utc)
    dt = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    seconds = max(0, int((now - dt.astimezone(timezone.utc)).total_seconds()))
    if seconds < 60:
        return "Hace unos segundos"
    minutes = seconds // 60
    if minutes < 60:
        return f"Hace {minutes} min"
    hours = minutes // 60
    if hours < 24:
        return f"Hace {hours} hora" if hours == 1 else f"Hace {hours} horas"
    days = hours // 24
    if days == 1:
        return "Ayer"
    if days < 7:
        return f"Hace {days} días"
    return dt.strftime("%d/%m/%Y")


def to_list_item(caso: Caso) -> CasoListItem:
    estado = STATUS_UI.get((caso.status or "").upper(), "activo")
    prioridad: PrioridadCasoUi = "media"
    if caso.priority_code:
        prioridad = PRIORITY_UI.get(caso.priority_code.upper(), "media")
    elif caso.priority_name:
        name = caso.priority_name.lower()
        if "alta" in name or "high" in name:
            prioridad = "alta"
        elif "baja" in name or "low" in name:
            prioridad = "baja"

    return CasoListItem(
        id=caso.id,
        numeroExpediente=caso.case_number,
        nombre=caso.case_name or "",
        titulo=caso.type_name or caso.case_name or "Sin tipo",
        descripcion=caso.description or "",
        colaborador=caso.collaborator_name or "",
        revisor=caso.reviewer_name or "",
        creadoPor=caso.created_by_name or "",
        estado=estado,
        prioridad=prioridad,
        progreso=max(0, min(100, int(caso.progress or 0))),
        actualizado=_relativo(caso.updated_at),
        denunciasVinculadas=int(caso.linked_reports_count or 0),
        employeeNumberRef=caso.employee_number_ref,
        investigadorId=caso.reviewer_user_id,
    )


def to_detalle(
    caso: Caso,
    participantes: list[CasoParticipanteDto] | None = None,
) -> CasoDetalle:
    base = to_list_item(caso)
    return CasoDetalle(
        **base.model_dump(),
        investigador=caso.reviewer_name or "",
        involucrados=participantes or [],
    )
