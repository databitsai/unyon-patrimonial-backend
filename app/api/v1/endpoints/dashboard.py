"""Dashboard general: indicadores con datos reales y resumen ejecutivo con IA.

GET  /dashboard                 indicadores (Mi día, operación, patrones, alertas)
GET  /dashboard/resumen         resumen IA en caché (o null)
POST /dashboard/resumen         genera el resumen IA con los mismos filtros
Filtros (query): desde, hasta (AAAA-MM-DD), region, sitio, tema, investigador.
"""

from __future__ import annotations

import logging
from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Query
from supabase import Client

from app.api.dependencies import get_current_user, get_db
from app.application import dashboard_service
from app.application.ai import dashboard_ia
from app.infrastructure.llm import claude_client

router = APIRouter(prefix="/dashboard", tags=["dashboard"])
logger = logging.getLogger(__name__)


def _fecha(valor: str | None) -> date | None:
    if not valor:
        return None
    try:
        return date.fromisoformat(valor[:10])
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=f"Fecha no válida: {valor}") from exc


def _filtros(
    desde: str | None = Query(None),
    hasta: str | None = Query(None),
    region: str | None = Query(None),
    sitio: int | None = Query(None),
    tema: int | None = Query(None),
    investigador: str | None = Query(None),
) -> dashboard_service.Filtros:
    return dashboard_service.Filtros(
        desde=_fecha(desde),
        hasta=_fecha(hasta),
        region=region or None,
        sitio_id=sitio,
        tema_id=tema,
        investigador_id=investigador or None,
    )


def _datos(db: Client, filtros: dashboard_service.Filtros) -> dict:
    try:
        return dashboard_service.armar(db, filtros)
    except Exception as exc:  # noqa: BLE001
        logger.exception("No se pudo armar el dashboard")
        raise HTTPException(status_code=502, detail="No se pudo cargar el dashboard") from exc


@router.get("")
def obtener_dashboard(
    filtros: dashboard_service.Filtros = Depends(_filtros),
    _user: dict = Depends(get_current_user),
    db: Client = Depends(get_db),
) -> dict:
    return _datos(db, filtros)


@router.get("/resumen")
def obtener_resumen(
    filtros: dashboard_service.Filtros = Depends(_filtros),
    user: dict = Depends(get_current_user),
    db: Client = Depends(get_db),
) -> dict:
    resumen = dashboard_ia.obtener(str(user["id"]), vars(filtros))
    desactualizado = None
    if resumen:
        try:
            # El resumen se regenera solo cuando cambian las cifras del dashboard.
            desactualizado = resumen.get("firma") != dashboard_ia.firma(_datos(db, filtros))
        except Exception:  # noqa: BLE001
            logger.exception("No se pudo comparar el resumen del dashboard")
    return {"resumen": resumen, "iaConfigurada": claude_client.configurado(), "desactualizado": desactualizado}


@router.post("/resumen")
def generar_resumen(
    filtros: dashboard_service.Filtros = Depends(_filtros),
    user: dict = Depends(get_current_user),
    db: Client = Depends(get_db),
) -> dict:
    if not claude_client.configurado():
        raise HTTPException(status_code=503, detail="La IA no está configurada (falta APP_ANTHROPIC_API_KEY)")
    datos = _datos(db, filtros)
    try:
        return {"resumen": dashboard_ia.generar(str(user["id"]), vars(filtros), datos), "iaConfigurada": True}
    except Exception as exc:  # noqa: BLE001
        logger.exception("No se pudo generar el resumen del dashboard")
        raise HTTPException(status_code=502, detail="No se pudo generar el resumen con IA") from exc
