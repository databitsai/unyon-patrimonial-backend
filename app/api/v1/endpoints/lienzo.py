"""Lienzo de Análisis (pestaña Análisis): endpoints NUEVOS para el tablero de hipótesis,
la línea de tiempo por persona, la matriz de contradicciones, la solidez de los hechos,
los pendientes de cierre y el mapa de vínculos.

Reutiliza las dependencias de autenticación, el context_builder y el repositorio de casos
existentes; no modifica nada de la IA actual. Es solo lectura.
"""

from __future__ import annotations

import logging
import uuid

from fastapi import APIRouter, Depends, HTTPException
from supabase import Client

from app.api.dependencies import get_current_user, get_db, get_writer_user, require_feature
from app.application.ai import lienzo_service
from app.application.ai.context_builder import ContextoIA, construir
from app.application import progreso_service
from app.infrastructure.llm import claude_client
from app.infrastructure.repositories.supabase_caso_repository import SupabaseCasoRepository

router = APIRouter(prefix="/lienzo", tags=["lienzo"])
logger = logging.getLogger(__name__)


def _uuid(value: str) -> str:
    try:
        return str(uuid.UUID(value))
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="No encontrado") from exc


def _contexto(db: Client, case_id: str) -> ContextoIA:
    """Arma el contexto del caso con el JWT del usuario (si RLS no lo deja ver, es 404)."""
    try:
        return construir(db, "caso", _uuid(case_id))
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.exception("No se pudo armar el contexto del lienzo del caso %s", case_id)
        raise HTTPException(status_code=502, detail=f"No se pudo cargar la información: {exc}") from exc


def _requiere_claude() -> None:
    if not claude_client.configurado():
        raise HTTPException(
            status_code=503, detail="La IA no está configurada (falta APP_ANTHROPIC_API_KEY)"
        )


@router.get("/casos/{case_id}")
def obtener_lienzo(
    case_id: str,
    _user: dict = Depends(get_current_user),
    db: Client = Depends(get_db),
) -> dict:
    """Devuelve el lienzo cacheado (o null si aún no se ha generado)."""
    ctx = _contexto(db, case_id)
    lienzo = lienzo_service.obtener(ctx)
    return {
        "lienzo": lienzo,
        "desactualizado": lienzo_service.desactualizado(ctx, lienzo),
        "iaConfigurada": claude_client.configurado(),
        "documentosTotal": ctx.documentos_total,
        "documentosIndexados": ctx.documentos_indexados,
        "documentosPendientes": ctx.documentos_pendientes,
    }


@router.post("/casos/{case_id}")
def generar_lienzo(
    case_id: str,
    _user: dict = Depends(get_current_user),
    db: Client = Depends(get_db),
    _feature: None = Depends(require_feature("caso.analisis_riesgo")),
) -> dict:
    """Genera (y cachea) el lienzo con IA."""
    _requiere_claude()
    ctx = _contexto(db, case_id)
    participantes = SupabaseCasoRepository(db).list_participantes(_uuid(case_id))
    try:
        return {"lienzo": lienzo_service.generar(ctx, participantes), "iaConfigurada": True}
    except Exception as exc:  # noqa: BLE001
        logger.exception("No se pudo generar el lienzo del caso %s", case_id)
        raise HTTPException(status_code=502, detail="No se pudo generar el lienzo con IA") from exc


@router.delete("/casos/{case_id}/hipotesis/{hipotesis_id}")
def borrar_hipotesis(
    case_id: str,
    hipotesis_id: str,
    _user: dict = Depends(get_writer_user),
    db: Client = Depends(get_db),
) -> dict:
    ctx = _contexto(db, case_id)
    try:
        return {"lienzo": lienzo_service.borrar_hipotesis(ctx, hipotesis_id), "iaConfigurada": claude_client.configurado()}
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        logger.exception("No se pudo borrar la hipótesis %s del caso %s", hipotesis_id, case_id)
        raise HTTPException(status_code=502, detail="No se pudo eliminar la hipótesis") from exc


@router.get("/casos/{case_id}/progreso")
def obtener_progreso(
    case_id: str,
    _user: dict = Depends(get_current_user),
    db: Client = Depends(get_db),
) -> dict:
    """Siguiente paso + stepper (asignación, brief, red, expedientes, declaraciones, cierre)."""
    try:
        return progreso_service.armar(db, _uuid(case_id))
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.exception("No se pudo armar el progreso del caso %s", case_id)
        raise HTTPException(status_code=502, detail="No se pudo cargar el progreso del caso") from exc


@router.get("/casos/{case_id}/red-vinculo")
def obtener_red_vinculo(
    case_id: str,
    _user: dict = Depends(get_current_user),
    db: Client = Depends(get_db),
) -> dict:
    """Mapa de vínculos + antecedentes del caso (determinista, sin IA)."""
    case_id = _uuid(case_id)
    if SupabaseCasoRepository(db).get_by_id(case_id) is None:
        raise HTTPException(status_code=404, detail="Caso no encontrado")
    try:
        return lienzo_service.red_vinculo(db, case_id)
    except Exception as exc:  # noqa: BLE001
        logger.exception("No se pudo armar la red de vínculos del caso %s", case_id)
        raise HTTPException(status_code=502, detail="No se pudo armar la red de vínculos") from exc
