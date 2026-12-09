"""Pestaña Planeación: propuestas del agente (síntesis objetiva y acciones inmediatas).

GET    /planeacion/casos/{id}/propuestas/{seccion}                 estado (decisión en BD o borrador en Redis)
POST   /planeacion/casos/{id}/propuestas/{seccion}/generar         genera borradores con IA
PUT    /planeacion/casos/{id}/propuestas/{seccion}/{item}          aceptar / editar / descartar
DELETE /planeacion/casos/{id}/propuestas/{seccion}/{item}          deshacer la decisión
seccion = sintesis | acciones_inmediatas
"""

from __future__ import annotations

import logging
import uuid
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from supabase import Client

from app.api.dependencies import get_current_user, get_db, get_writer_user, require_feature
from app.api.v1.endpoints.bitacora import ACTIVIDAD_QUITADA, registrar_actividad
from app.application import plan_trabajo_service as plan
from app.application.ai import actividades_service, planeacion_service
from app.application.ai.context_builder import ContextoIA, construir
from app.infrastructure.llm import claude_client
from app.infrastructure.repositories.supabase_caso_repository import SupabaseCasoRepository

router = APIRouter(prefix="/planeacion", tags=["planeacion"])
logger = logging.getLogger(__name__)

Seccion = Literal["sintesis", "acciones_inmediatas", "causa_raiz"]


class DecisionBody(BaseModel):
    estado: Literal["accepted", "edited", "discarded"]
    contenido: dict[str, Any] | None = None


class ActividadBody(BaseModel):
    actividad: str
    responsable: str | None = None
    fecha: str | None = None
    entregable: str | None = None


class QuitarActividadBody(BaseModel):
    motivo: str


class ActividadCambiosBody(BaseModel):
    actividad: str | None = None
    responsable: str | None = None
    fecha: str | None = None
    entregable: str | None = None
    avance: int | None = None


class EntrevistaBody(BaseModel):
    estatus: Literal["plan", "done", "omit"]
    fecha: str | None = None
    hora: str | None = None
    modalidad: str | None = None
    aspectos: str | None = None
    motivo: str | None = None


class EntrevistaManualBody(EntrevistaBody):
    nombre: str
    rol: str | None = None


def _uuid(value: str) -> str:
    try:
        return str(uuid.UUID(value))
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="No encontrado") from exc


def _existe(db: Client, case_id: str) -> str:
    case_id = _uuid(case_id)
    if SupabaseCasoRepository(db).get_by_id(case_id) is None:
        raise HTTPException(status_code=404, detail="Caso no encontrado")
    return case_id


def _contexto(db: Client, case_id: str) -> ContextoIA:
    try:
        return construir(db, "caso", case_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        logger.exception("No se pudo armar el contexto de planeación del caso %s", case_id)
        raise HTTPException(status_code=502, detail="No se pudo cargar la información del caso") from exc


@router.get("/casos/{case_id}/propuestas/{seccion}")
def obtener_propuestas(
    case_id: str,
    seccion: Seccion,
    _user: dict = Depends(get_current_user),
    db: Client = Depends(get_db),
) -> dict:
    case_id = _existe(db, case_id)
    try:
        actual = planeacion_service.firma(construir(db, "caso", case_id))
    except Exception:  # noqa: BLE001
        # Sin firma solo se pierde el aviso de "información nueva"; las propuestas se muestran igual.
        logger.exception("No se pudo calcular la firma de planeación del caso %s", case_id)
        actual = None
    try:
        return planeacion_service.estado(db, case_id, seccion, actual)
    except Exception as exc:  # noqa: BLE001
        logger.exception("No se pudieron leer las propuestas %s del caso %s", seccion, case_id)
        raise HTTPException(status_code=502, detail="No se pudieron cargar las propuestas") from exc


@router.post("/casos/{case_id}/propuestas/{seccion}/generar")
def generar_propuestas(
    case_id: str,
    seccion: Seccion,
    _user: dict = Depends(get_writer_user),
    db: Client = Depends(get_db),
    _feature: None = Depends(require_feature("caso.planeacion_ia")),
) -> dict:
    if not claude_client.configurado():
        raise HTTPException(status_code=503, detail="La IA no está configurada (falta APP_ANTHROPIC_API_KEY)")
    case_id = _existe(db, case_id)
    ctx = _contexto(db, case_id)
    participantes = SupabaseCasoRepository(db).list_participantes(case_id)
    try:
        return planeacion_service.generar(db, ctx, participantes, seccion)
    except Exception as exc:  # noqa: BLE001
        logger.exception("No se pudieron generar las propuestas %s del caso %s", seccion, case_id)
        raise HTTPException(status_code=502, detail="No se pudieron generar las propuestas con IA") from exc


@router.put("/casos/{case_id}/propuestas/{seccion}/{item_key}")
def decidir_propuesta(
    case_id: str,
    seccion: Seccion,
    item_key: str,
    body: DecisionBody,
    user: dict = Depends(get_writer_user),
    db: Client = Depends(get_db),
) -> dict:
    case_id = _existe(db, case_id)
    try:
        return planeacion_service.decidir(db, case_id, seccion, item_key, body.estado, body.contenido, user)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        logger.exception("No se pudo guardar la decisión %s/%s del caso %s", seccion, item_key, case_id)
        raise HTTPException(status_code=502, detail="No se pudo guardar la decisión") from exc


@router.delete("/casos/{case_id}/propuestas/{seccion}/{item_key}")
def deshacer_propuesta(
    case_id: str,
    seccion: Seccion,
    item_key: str,
    _user: dict = Depends(get_writer_user),
    db: Client = Depends(get_db),
) -> dict:
    case_id = _existe(db, case_id)
    try:
        return planeacion_service.deshacer(db, case_id, seccion, item_key)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        logger.exception("No se pudo deshacer la decisión %s/%s del caso %s", seccion, item_key, case_id)
        raise HTTPException(status_code=502, detail="No se pudo deshacer la decisión") from exc


# ------------------------------------------------------------ errores comunes


def _ejecutar(accion, mensaje: str, *ids: str):
    try:
        return accion()
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.exception("%s (%s)", mensaje, ", ".join(ids))
        raise HTTPException(status_code=502, detail=mensaje) from exc


def _requiere_ia() -> None:
    if not claude_client.configurado():
        raise HTTPException(status_code=503, detail="La IA no está configurada (falta APP_ANTHROPIC_API_KEY)")


def _participante(db: Client, case_id: str, collaborator_id: str) -> list[dict]:
    participantes = SupabaseCasoRepository(db).list_participantes(case_id)
    if not any(str(p.get("collaborator_id")) == collaborator_id for p in participantes):
        raise HTTPException(status_code=404, detail="La persona no está vinculada a este caso")
    return participantes


# ------------------------------------------------------------ plan de trabajo


@router.get("/casos/{case_id}/plan")
def listar_plan(case_id: str, _user: dict = Depends(get_current_user), db: Client = Depends(get_db)) -> dict:
    case_id = _existe(db, case_id)
    return {"actividades": _ejecutar(lambda: plan.listar_plan(db, case_id), "No se pudo cargar el plan de trabajo", case_id)}


@router.post("/casos/{case_id}/plan")
def crear_actividad(
    case_id: str, body: ActividadBody, user: dict = Depends(get_writer_user), db: Client = Depends(get_db)
) -> dict:
    case_id = _existe(db, case_id)
    return _ejecutar(
        lambda: plan.crear_actividad(db, case_id, body.model_dump(), user), "No se pudo agregar la actividad", case_id
    )


@router.patch("/casos/{case_id}/plan/{actividad_id}")
def actualizar_actividad(
    case_id: str,
    actividad_id: str,
    body: ActividadCambiosBody,
    user: dict = Depends(get_writer_user),
    db: Client = Depends(get_db),
) -> dict:
    case_id, actividad_id = _existe(db, case_id), _uuid(actividad_id)
    cambios = body.model_dump(exclude_unset=True)
    return _ejecutar(
        lambda: plan.actualizar_actividad(db, case_id, actividad_id, cambios, user),
        "No se pudo actualizar la actividad",
        case_id,
        actividad_id,
    )


MIN_MOTIVO = 10


@router.delete("/casos/{case_id}/plan/{actividad_id}")
def borrar_actividad(
    case_id: str,
    actividad_id: str,
    body: QuitarActividadBody | None = None,
    user: dict = Depends(get_writer_user),
    db: Client = Depends(get_db),
) -> dict:
    """Quita una actividad del plan. El motivo es obligatorio y queda en la bitácora."""
    motivo = ((body.motivo if body else "") or "").strip()
    if len(motivo) < MIN_MOTIVO:
        raise HTTPException(status_code=400, detail="Escribe el motivo para quitar la actividad (mínimo 10 caracteres).")
    case_id, actividad_id = _existe(db, case_id), _uuid(actividad_id)
    quitada = _ejecutar(lambda: plan.borrar_actividad(db, case_id, actividad_id), "No se pudo quitar la actividad", case_id)
    registrar_actividad(
        db, user, ACTIVIDAD_QUITADA,
        caso_id=case_id, objetivo_tipo="actividad", objetivo_id=actividad_id,
        objetivo=(quitada or {}).get("activity"),
        detalles={"motivo": motivo},
    )
    return {"ok": True}


# ------------------------------------------------------------ actividades sugeridas por la IA


@router.get("/casos/{case_id}/sugerencias-actividades")
def obtener_sugerencias(case_id: str, _user: dict = Depends(get_current_user), db: Client = Depends(get_db)) -> dict:
    case_id = _existe(db, case_id)
    huella = planeacion_service.firma(_contexto(db, case_id))
    return _ejecutar(
        lambda: actividades_service.estado(db, case_id, huella), "No se pudieron cargar las sugerencias", case_id
    )


@router.post("/casos/{case_id}/sugerencias-actividades/generar")
def generar_sugerencias(
    case_id: str,
    _user: dict = Depends(get_writer_user),
    db: Client = Depends(get_db),
    _feature: None = Depends(require_feature("caso.planeacion_ia")),
) -> dict:
    _requiere_ia()
    case_id = _existe(db, case_id)
    ctx = _contexto(db, case_id)
    participantes = SupabaseCasoRepository(db).list_participantes(case_id)
    return _ejecutar(
        lambda: actividades_service.generar(db, ctx, participantes), "No se pudieron generar las sugerencias", case_id
    )


@router.put("/casos/{case_id}/sugerencias-actividades/{item_key}")
def decidir_sugerencia(
    case_id: str,
    item_key: str,
    body: DecisionBody,
    user: dict = Depends(get_writer_user),
    db: Client = Depends(get_db),
) -> dict:
    case_id = _existe(db, case_id)
    return _ejecutar(
        lambda: actividades_service.decidir(db, case_id, item_key, body.estado, body.contenido, user),
        "No se pudo guardar la decisión",
        case_id,
        item_key,
    )


# ------------------------------------------------------------ entrevistas


@router.get("/casos/{case_id}/entrevistas")
def listar_entrevistas(case_id: str, _user: dict = Depends(get_current_user), db: Client = Depends(get_db)) -> dict:
    case_id = _existe(db, case_id)
    return {
        "entrevistas": _ejecutar(lambda: plan.listar_entrevistas(db, case_id), "No se pudieron cargar las entrevistas", case_id)
    }


@router.put("/casos/{case_id}/entrevistas/{collaborator_id}")
def guardar_entrevista(
    case_id: str,
    collaborator_id: str,
    body: EntrevistaBody,
    user: dict = Depends(get_writer_user),
    db: Client = Depends(get_db),
) -> dict:
    case_id, collaborator_id = _existe(db, case_id), _uuid(collaborator_id)
    _participante(db, case_id, collaborator_id)
    return _ejecutar(
        lambda: plan.guardar_entrevista(db, case_id, collaborator_id, body.model_dump(), user),
        "No se pudo guardar la entrevista",
        case_id,
        collaborator_id,
    )


@router.delete("/casos/{case_id}/entrevistas/{collaborator_id}")
def borrar_entrevista(
    case_id: str, collaborator_id: str, _user: dict = Depends(get_writer_user), db: Client = Depends(get_db)
) -> dict:
    case_id, collaborator_id = _existe(db, case_id), _uuid(collaborator_id)
    _ejecutar(lambda: plan.borrar_entrevista(db, case_id, collaborator_id), "No se pudo cancelar la entrevista", case_id)
    return {"ok": True}


@router.post("/casos/{case_id}/entrevistas-manuales")
def crear_entrevista_manual(
    case_id: str, body: EntrevistaManualBody, user: dict = Depends(get_writer_user), db: Client = Depends(get_db)
) -> dict:
    case_id = _existe(db, case_id)
    return _ejecutar(
        lambda: plan.crear_entrevista_manual(db, case_id, body.model_dump(), user), "No se pudo agregar la entrevista", case_id
    )


@router.put("/casos/{case_id}/entrevistas-manuales/{entrevista_id}")
def actualizar_entrevista_manual(
    case_id: str,
    entrevista_id: str,
    body: EntrevistaManualBody,
    user: dict = Depends(get_writer_user),
    db: Client = Depends(get_db),
) -> dict:
    case_id, entrevista_id = _existe(db, case_id), _uuid(entrevista_id)
    return _ejecutar(
        lambda: plan.actualizar_entrevista_manual(db, case_id, entrevista_id, body.model_dump(), user),
        "No se pudo guardar la entrevista",
        case_id,
        entrevista_id,
    )


@router.delete("/casos/{case_id}/entrevistas-manuales/{entrevista_id}")
def borrar_entrevista_manual(
    case_id: str, entrevista_id: str, _user: dict = Depends(get_writer_user), db: Client = Depends(get_db)
) -> dict:
    case_id, entrevista_id = _existe(db, case_id), _uuid(entrevista_id)
    _ejecutar(
        lambda: plan.borrar_entrevista_manual(db, case_id, entrevista_id), "No se pudo quitar la entrevista", case_id
    )
    return {"ok": True}


# ------------------------------------------------------------ guía de entrevista


@router.get("/casos/{case_id}/guia/{collaborator_id}")
def obtener_guia(
    case_id: str, collaborator_id: str, _user: dict = Depends(get_current_user), db: Client = Depends(get_db)
) -> dict:
    case_id, collaborator_id = _existe(db, case_id), _uuid(collaborator_id)
    guia = actividades_service.obtener_guia(case_id, collaborator_id)
    # Desactualizada si el caso cambió desde que se generó (las guías sin firma también).
    desactualizada = bool(guia) and guia.get("firma") != planeacion_service.firma(_contexto(db, case_id))
    return {"guia": guia, "iaConfigurada": claude_client.configurado(), "desactualizada": desactualizada}


@router.post("/casos/{case_id}/guia/{collaborator_id}/generar")
def generar_guia(
    case_id: str,
    collaborator_id: str,
    _user: dict = Depends(get_writer_user),
    db: Client = Depends(get_db),
    _feature: None = Depends(require_feature("caso.planeacion_ia")),
) -> dict:
    _requiere_ia()
    case_id, collaborator_id = _existe(db, case_id), _uuid(collaborator_id)
    participantes = _participante(db, case_id, collaborator_id)
    ctx = _contexto(db, case_id)
    return {
        "guia": _ejecutar(
            lambda: actividades_service.generar_guia(db, ctx, participantes, collaborator_id),
            "No se pudo generar la guía de entrevista",
            case_id,
            collaborator_id,
        ),
        "iaConfigurada": True,
    }