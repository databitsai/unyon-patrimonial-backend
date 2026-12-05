"""Bitácora de actividad (tabla activity_log, docs/sql/001_esquema_inicial.sql).

Registra la consulta de datos personales de un colaborador desde el brief del caso y, con
`registrar_actividad`, las acciones sobre casos: crear, modificar, cerrar, agregar/quitar
colaborador y subir documentos al caso.
Se escribe con el JWT del usuario (RLS: solo filas a su nombre) y solo Administrador y
Responsable/Coordinador pueden leerla.
"""

from __future__ import annotations

import logging
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query
from postgrest import ReturnMethod
from pydantic import BaseModel
from supabase import Client

from app.api.dependencies import _perfil, get_current_user, get_db

router = APIRouter(prefix="/bitacora", tags=["bitacora"])
logger = logging.getLogger(__name__)

ACCION_DATOS = "consulta_datos_personales"
ACCION_HIJOS = "consulta_datos_hijos"


class ConsultaDatosBody(BaseModel):
    colaboradorId: str
    colaboradorNombre: str | None = None
    casoId: str | None = None
    # Los datos de los hijos solo se muestran si son relevantes para el caso: exige motivo.
    incluyeHijos: bool = False
    motivo: str | None = None


def _rol_legible(code: str, name: str) -> str:
    if code == "admin" or "admin" in name:
        return "admin"
    if code in ("responsable", "coordinador") or "responsable" in name or "coordinador" in name:
        return "responsable"
    return "investigador"


def _uuid_o_none(valor: str | None) -> str | None:
    try:
        return str(uuid.UUID(str(valor))) if valor else None
    except ValueError:
        return None


# Acciones sobre casos (las etiquetas legibles viven en el frontend, Logs.tsx).
CASO_CREADO = "caso_creado"
CASO_MODIFICADO = "caso_modificado"
CASO_CERRADO = "caso_cerrado"
COLABORADOR_AGREGADO = "colaborador_agregado"
COLABORADOR_QUITADO = "colaborador_quitado"
DOCUMENTO_SUBIDO = "documento_subido"
INVESTIGADOR_ASIGNADO = "investigador_asignado"
ACTIVIDAD_QUITADA = "actividad_quitada"


def registrar_actividad(
    db: Client,
    user: dict,
    accion: str,
    *,
    caso_id: str | None,
    objetivo_tipo: str,
    objetivo_id: str | None,
    objetivo: str | None,
    detalles: dict | None = None,
) -> None:
    """Agrega un evento a la bitácora a nombre del usuario.

    No interrumpe la acción si la bitácora falla (p. ej. sin la tabla): solo se registra en el log.
    Distinto de «Mostrar datos», donde los datos no se muestran si no queda registro.
    """
    try:
        code, name, full_name = _perfil(user, db)
        fila = {
            "user_id": user["id"],
            "user_name": full_name,
            "user_role": _rol_legible(code, name),
            "action": accion,
            "target_type": objetivo_tipo,
            "target_id": objetivo_id,
            "target_label": (objetivo or "").strip() or None,
            "case_id": _uuid_o_none(caso_id),
            "details": detalles or {},
        }
        db.table("activity_log").insert(fila, returning=ReturnMethod.minimal).execute()
    except Exception:  # noqa: BLE001
        logger.exception("No se pudo registrar %s en la bitácora (caso %s)", accion, caso_id)


def etiqueta_caso(case_number: str | None, case_name: str | None) -> str:
    return " · ".join(x for x in ((case_number or "").strip(), (case_name or "").strip()) if x)


@router.post("/datos-personales", status_code=201)
def registrar_consulta_datos(
    body: ConsultaDatosBody,
    user: dict = Depends(get_current_user),
    db: Client = Depends(get_db),
) -> dict:
    motivo = (body.motivo or "").strip()
    if body.incluyeHijos and len(motivo) < 10:
        raise HTTPException(status_code=400, detail="Escribe por qué los datos de los hijos son relevantes para el caso.")
    code, name, full_name = _perfil(user, db)
    fila = {
        "user_id": user["id"],
        "user_name": full_name,
        "user_role": _rol_legible(code, name),
        "action": ACCION_HIJOS if body.incluyeHijos else ACCION_DATOS,
        "target_type": "colaborador",
        "target_id": body.colaboradorId,
        "target_label": (body.colaboradorNombre or "").strip() or None,
        "case_id": _uuid_o_none(body.casoId),
        "details": {"motivo": motivo} if motivo else {},
    }
    try:
        # Sin RETURNING: la política de lectura solo deja ver la bitácora a Admin/Responsable,
        # y con RETURNING Postgres rechazaría el insert de los demás roles.
        db.table("activity_log").insert(fila, returning=ReturnMethod.minimal).execute()
    except Exception as exc:  # noqa: BLE001
        logger.exception("No se pudo registrar la consulta de datos personales en la bitácora")
        raise HTTPException(
            status_code=502,
            detail="No se pudo registrar la consulta en la bitácora; los datos siguen ocultos.",
        ) from exc
    return {"ok": True}


@router.get("")
def listar_bitacora(
    limite: int = Query(200, ge=1, le=500),
    user: dict = Depends(get_current_user),
    db: Client = Depends(get_db),
) -> list[dict]:
    code, name, _ = _perfil(user, db)
    if _rol_legible(code, name) == "investigador":
        raise HTTPException(status_code=403, detail="Solo Administrador o Responsable pueden ver la bitácora")
    try:
        res = (
            db.table("activity_log")
            .select("id, created_at, user_name, user_role, action, target_type, target_id, target_label, case_id, details")
            .order("created_at", desc=True)
            .limit(limite)
            .execute()
        )
    except Exception as exc:  # noqa: BLE001
        logger.exception("No se pudo leer la bitácora")
        raise HTTPException(status_code=502, detail="No se pudo leer la bitácora") from exc
    return [
        {
            "id": f["id"],
            "fecha": f["created_at"],
            "usuario": f.get("user_name") or "—",
            "rol": f.get("user_role") or "investigador",
            "accion": f["action"],
            "objetivoTipo": f.get("target_type"),
            "objetivoId": f.get("target_id"),
            "objetivo": f.get("target_label") or "",
            "casoId": f.get("case_id"),
            "detalles": f.get("details") or {},
        }
        for f in (res.data or [])
    ]
