"""Contraste de información del caso.

GET    /analisis/casos/{id}/diferencias            documentos vs. datos registrados (pendientes y resueltas)
PUT    /analisis/casos/{id}/diferencias/{key}      {accion: aplicar | mantener}
DELETE /analisis/casos/{id}/diferencias/{key}      vuelve a dejarla pendiente
GET    /analisis/casos/{id}/similares              casos parecidos (personas, patrón, texto)
"""

from __future__ import annotations

import logging
import uuid
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from supabase import Client

from app.api.dependencies import get_current_user, get_db, get_writer_user
from app.application import diferencias_service
from app.application.ai import similares_service
from app.application.ai.context_builder import construir
from app.infrastructure.repositories.supabase_caso_repository import SupabaseCasoRepository

router = APIRouter(prefix="/analisis", tags=["analisis"])
logger = logging.getLogger(__name__)


class DecisionDiferenciaBody(BaseModel):
    accion: Literal["aplicar", "mantener"]


def _caso(db: Client, case_id: str) -> str:
    try:
        case_id = str(uuid.UUID(case_id))
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="Caso no encontrado") from exc
    if SupabaseCasoRepository(db).get_by_id(case_id) is None:
        raise HTTPException(status_code=404, detail="Caso no encontrado")
    return case_id


def _ejecutar(accion, mensaje: str):
    try:
        return accion()
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        logger.exception(mensaje)
        raise HTTPException(status_code=502, detail=mensaje) from exc


@router.get("/casos/{case_id}/diferencias")
def listar_diferencias(case_id: str, _user: dict = Depends(get_current_user), db: Client = Depends(get_db)) -> dict:
    case_id = _caso(db, case_id)
    return {"diferencias": _ejecutar(lambda: diferencias_service.listar(db, case_id, incluir_resueltas=True), "No se pudieron cargar las diferencias")}


@router.put("/casos/{case_id}/diferencias/{key}")
def decidir_diferencia(
    case_id: str, key: str, body: DecisionDiferenciaBody, user: dict = Depends(get_writer_user), db: Client = Depends(get_db)
) -> dict:
    case_id = _caso(db, case_id)
    return {"diferencias": _ejecutar(lambda: diferencias_service.decidir(db, case_id, key, body.accion, user), "No se pudo guardar la decisión")}


@router.delete("/casos/{case_id}/diferencias/{key}")
def deshacer_diferencia(case_id: str, key: str, _user: dict = Depends(get_writer_user), db: Client = Depends(get_db)) -> dict:
    case_id = _caso(db, case_id)
    return {"diferencias": _ejecutar(lambda: diferencias_service.deshacer(db, case_id, key), "No se pudo deshacer la decisión")}


@router.get("/casos/{case_id}/similares")
def casos_similares(case_id: str, _user: dict = Depends(get_current_user), db: Client = Depends(get_db)) -> dict:
    case_id = _caso(db, case_id)
    ctx = _ejecutar(lambda: construir(db, "caso", case_id), "No se pudo cargar el caso")
    return {"similares": _ejecutar(lambda: similares_service.buscar(db, ctx), "No se pudieron buscar casos similares")}
