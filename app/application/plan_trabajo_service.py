"""Plan de trabajo y entrevistas del caso (pestaña Planeación). Solo BD, sin IA.

- case_work_plan: actividades manuales o aceptadas de una propuesta de la IA (origin='ia').
- case_interviews: una fila por involucrado del caso; se puede editar en cualquier estado.
"""

from __future__ import annotations

import logging
from datetime import date, datetime, time, timezone
from typing import Any

from supabase import Client

logger = logging.getLogger(__name__)

TABLA_PLAN = "case_work_plan"
TABLA_ENTREVISTAS = "case_interviews"
ESTATUS_ENTREVISTA = ("plan", "done", "omit")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def fecha_valida(valor: Any) -> str | None:
    """AAAA-MM-DD o None (descarta textos que no sean fecha)."""
    texto = str(valor or "").strip()[:10]
    if not texto:
        return None
    try:
        return date.fromisoformat(texto).isoformat()
    except ValueError:
        return None


def hora_valida(valor: Any) -> str | None:
    """HH:MM o None."""
    texto = str(valor or "").strip()[:5]
    if not texto:
        return None
    try:
        return time.fromisoformat(texto).strftime("%H:%M")
    except ValueError:
        return None


# ------------------------------------------------------------ plan de trabajo


def _actividad_dto(r: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(r["id"]),
        "actividad": r.get("activity") or "",
        "responsable": r.get("responsible") or "",
        "fecha": r.get("due_date"),
        "entregable": r.get("deliverable") or "",
        "avance": int(r.get("progress") or 0),
        "origen": r.get("origin") or "manual",
        "propuestaKey": r.get("proposal_key"),
        "creadoPor": r.get("created_by_name"),
        "actualizadoPor": r.get("updated_by_name"),
        "actualizadoEn": r.get("updated_at"),
    }


def listar_plan(db: Client, case_id: str) -> list[dict[str, Any]]:
    res = (
        db.table(TABLA_PLAN)
        .select("*")
        .eq("case_id", case_id)
        .order("sort_order")
        .order("created_at")
        .execute()
    )
    return [_actividad_dto(r) for r in res.data or []]


def crear_actividad(
    db: Client,
    case_id: str,
    datos: dict[str, Any],
    user: dict[str, Any],
    *,
    origen: str = "manual",
    propuesta_key: str | None = None,
) -> dict[str, Any]:
    actividad = str(datos.get("actividad") or "").strip()
    if not actividad:
        raise ValueError("La actividad no puede ir vacía")
    ultimo = (
        db.table(TABLA_PLAN).select("sort_order").eq("case_id", case_id).order("sort_order", desc=True).limit(1).execute()
    )
    orden = int((ultimo.data or [{"sort_order": 0}])[0].get("sort_order") or 0) + 1
    fila = {
        "case_id": case_id,
        "sort_order": orden,
        "activity": actividad[:500],
        "responsible": (str(datos.get("responsable") or "").strip() or None),
        "due_date": fecha_valida(datos.get("fecha")),
        "deliverable": (str(datos.get("entregable") or "").strip() or None),
        "progress": 0,
        "origin": origen,
        "proposal_key": propuesta_key,
        "created_by": user.get("id"),
        "created_by_name": user.get("full_name") or user.get("email"),
        "updated_by_name": user.get("full_name") or user.get("email"),
    }
    res = db.table(TABLA_PLAN).insert(fila).execute()
    if not res.data:
        raise RuntimeError("Sin permiso para agregar la actividad")
    return _actividad_dto(res.data[0])


def actualizar_actividad(
    db: Client, case_id: str, actividad_id: str, cambios: dict[str, Any], user: dict[str, Any]
) -> dict[str, Any]:
    fila: dict[str, Any] = {}
    if "actividad" in cambios:
        texto = str(cambios["actividad"] or "").strip()
        if not texto:
            raise ValueError("La actividad no puede ir vacía")
        fila["activity"] = texto[:500]
    if "responsable" in cambios:
        fila["responsible"] = str(cambios["responsable"] or "").strip() or None
    if "entregable" in cambios:
        fila["deliverable"] = str(cambios["entregable"] or "").strip() or None
    if "fecha" in cambios:
        fila["due_date"] = fecha_valida(cambios["fecha"])
    if "avance" in cambios:
        avance = int(cambios["avance"])
        if not 0 <= avance <= 100:
            raise ValueError("El avance va de 0 a 100")
        fila["progress"] = avance
    if not fila:
        raise ValueError("No hay cambios")
    fila["updated_at"] = _now()
    fila["updated_by_name"] = user.get("full_name") or user.get("email")
    res = db.table(TABLA_PLAN).update(fila).eq("id", actividad_id).eq("case_id", case_id).execute()
    if not res.data:
        raise LookupError("Actividad no encontrada")
    return _actividad_dto(res.data[0])


def borrar_actividad(db: Client, case_id: str, actividad_id: str) -> dict[str, Any]:
    """Borra la actividad y regresa la fila borrada (para registrar en la bitácora qué se quitó)."""
    res = db.table(TABLA_PLAN).delete().eq("id", actividad_id).eq("case_id", case_id).execute()
    if not res.data:
        raise LookupError("Actividad no encontrada")
    return res.data[0]


def borrar_por_propuesta(db: Client, case_id: str, propuesta_key: str) -> None:
    db.table(TABLA_PLAN).delete().eq("case_id", case_id).eq("proposal_key", propuesta_key).execute()


def existe_propuesta_en_plan(db: Client, case_id: str, propuesta_key: str) -> bool:
    res = (
        db.table(TABLA_PLAN).select("id").eq("case_id", case_id).eq("proposal_key", propuesta_key).limit(1).execute()
    )
    return bool(res.data)


# ------------------------------------------------------------ entrevistas


def _entrevista_dto(r: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(r["id"]),
        "collaboratorId": str(r["collaborator_id"]) if r.get("collaborator_id") else None,
        "manual": not r.get("collaborator_id"),
        "nombre": r.get("person_name") or "",
        "rol": r.get("person_role") or "",
        "estatus": r.get("status"),
        "fecha": r.get("interview_date"),
        "hora": hora_valida(r.get("interview_time")),
        "modalidad": r.get("modality") or "",
        "aspectos": r.get("aspects") or "",
        "motivo": r.get("omit_reason") or "",
        "actualizadoPor": r.get("updated_by_name"),
        "actualizadoEn": r.get("updated_at"),
    }


def listar_entrevistas(db: Client, case_id: str) -> list[dict[str, Any]]:
    res = db.table(TABLA_ENTREVISTAS).select("*").eq("case_id", case_id).execute()
    return [_entrevista_dto(r) for r in res.data or []]


def _fila_entrevista(datos: dict[str, Any], user: dict[str, Any]) -> dict[str, Any]:
    estatus = str(datos.get("estatus") or "").strip()
    if estatus not in ESTATUS_ENTREVISTA:
        raise ValueError("Estatus de entrevista no válido")
    fecha = fecha_valida(datos.get("fecha"))
    aspectos = str(datos.get("aspectos") or "").strip()
    motivo = str(datos.get("motivo") or "").strip()
    if estatus in ("plan", "done") and not fecha:
        raise ValueError("La fecha es obligatoria")
    if estatus == "done" and not aspectos:
        raise ValueError("Registra los aspectos relevantes de la entrevista")
    if estatus == "omit" and not motivo:
        raise ValueError("Indica el motivo para omitir la entrevista")
    return {
        "status": estatus,
        "interview_date": fecha if estatus != "omit" else None,
        "interview_time": hora_valida(datos.get("hora")) if estatus != "omit" else None,
        "modality": (str(datos.get("modalidad") or "").strip() or None) if estatus != "omit" else None,
        "aspects": aspectos or None,
        "omit_reason": motivo if estatus == "omit" else None,
        "updated_by": user.get("id"),
        "updated_by_name": user.get("full_name") or user.get("email"),
        "updated_at": _now(),
    }


def _sin_columna_hora(exc: Exception) -> bool:
    # Si la base no tiene docs/sql/001_esquema_inicial.sql completo, la columna interview_time no existe.
    return "interview_time" in str(exc)


def guardar_entrevista(
    db: Client, case_id: str, collaborator_id: str, datos: dict[str, Any], user: dict[str, Any]
) -> dict[str, Any]:
    """Programar, registrar, omitir o corregir: se puede editar en cualquier estado."""
    fila = {"case_id": case_id, "collaborator_id": collaborator_id, **_fila_entrevista(datos, user)}
    try:
        res = db.table(TABLA_ENTREVISTAS).upsert(fila, on_conflict="case_id,collaborator_id").execute()
    except Exception as exc:  # noqa: BLE001
        if not _sin_columna_hora(exc):
            raise
        logger.warning("case_interviews.interview_time no existe: aplica docs/sql/001_esquema_inicial.sql")
        fila.pop("interview_time")
        res = db.table(TABLA_ENTREVISTAS).upsert(fila, on_conflict="case_id,collaborator_id").execute()
    if not res.data:
        raise RuntimeError("Sin permiso para guardar la entrevista")
    return _entrevista_dto(res.data[0])


def borrar_entrevista(db: Client, case_id: str, collaborator_id: str) -> None:
    db.table(TABLA_ENTREVISTAS).delete().eq("case_id", case_id).eq("collaborator_id", collaborator_id).execute()


def _persona_manual(datos: dict[str, Any]) -> dict[str, Any]:
    nombre = str(datos.get("nombre") or "").strip()
    if not nombre:
        raise ValueError("Indica el nombre de la persona a entrevistar")
    return {"person_name": nombre[:200], "person_role": (str(datos.get("rol") or "").strip()[:120] or None)}


def crear_entrevista_manual(db: Client, case_id: str, datos: dict[str, Any], user: dict[str, Any]) -> dict[str, Any]:
    """Entrevista de alguien que no está vinculado al caso como involucrado."""
    fila = {"case_id": case_id, "collaborator_id": None, **_persona_manual(datos), **_fila_entrevista(datos, user)}
    res = db.table(TABLA_ENTREVISTAS).insert(fila).execute()
    if not res.data:
        raise RuntimeError("Sin permiso para guardar la entrevista")
    return _entrevista_dto(res.data[0])


def actualizar_entrevista_manual(
    db: Client, case_id: str, entrevista_id: str, datos: dict[str, Any], user: dict[str, Any]
) -> dict[str, Any]:
    fila = {**_persona_manual(datos), **_fila_entrevista(datos, user)}
    res = (
        db.table(TABLA_ENTREVISTAS)
        .update(fila)
        .eq("id", entrevista_id)
        .eq("case_id", case_id)
        .is_("collaborator_id", "null")
        .execute()
    )
    if not res.data:
        raise LookupError("Entrevista no encontrada")
    return _entrevista_dto(res.data[0])


def borrar_entrevista_manual(db: Client, case_id: str, entrevista_id: str) -> None:
    res = (
        db.table(TABLA_ENTREVISTAS)
        .delete()
        .eq("id", entrevista_id)
        .eq("case_id", case_id)
        .is_("collaborator_id", "null")
        .execute()
    )
    if not res.data:
        raise LookupError("Entrevista no encontrada")


def _nombre_entrevistado(e: dict[str, Any], nombres: dict[str, str]) -> str:
    if e["manual"]:
        return f"{e['nombre']} ({e['rol'] or 'sin rol'}; no es involucrado del caso)"
    return nombres.get(e["collaboratorId"] or "", "Involucrado")


def resumen_para_ia(db: Client, case_id: str, participantes: list[dict[str, Any]]) -> str:
    """Plan actual y entrevistas registradas, para que la IA no proponga lo que ya existe."""
    plan = listar_plan(db, case_id)
    nombres = {str(p.get("collaborator_id")): f"{p.get('nombre')} ({p.get('rol')})" for p in participantes}
    entrevistas = listar_entrevistas(db, case_id)
    etiqueta = {"plan": "programada", "done": "realizada", "omit": "omitida"}
    lineas_plan = [
        f"- {a['actividad']} · {a['responsable'] or 'sin responsable'} · {a['fecha'] or 'sin fecha'} · {a['avance']}%"
        for a in plan
    ]
    lineas_ent = [
        f"- {_nombre_entrevistado(e, nombres)} · {etiqueta.get(e['estatus'], e['estatus'])}"
        + (f" {e['fecha']}" if e["fecha"] else "")
        + (f" {e['hora']} h" if e["hora"] else "")
        + (f" · {e['modalidad']}" if e["modalidad"] else "")
        + (f" · {e['aspectos'][:300]}" if e["aspectos"] else "")
        + (f" · motivo: {e['motivo']}" if e["motivo"] else "")
        for e in entrevistas
    ]
    return (
        "<plan_de_trabajo_actual>\n" + ("\n".join(lineas_plan) or "(sin actividades)") + "\n</plan_de_trabajo_actual>\n\n"
        "<entrevistas_registradas>\n" + ("\n".join(lineas_ent) or "(sin entrevistas)") + "\n</entrevistas_registradas>"
    )
