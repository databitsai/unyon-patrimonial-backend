"""Progreso del caso para la franja "Siguiente paso" y el stepper.

Servicio NUEVO, solo lectura y sin IA: arma el estado a partir de BD (caso,
involucrados, documentos, cierre) y del lienzo cacheado si ya existe.
No hay módulo de entrevistas: las "declaraciones" se cuentan desde la línea
de tiempo del lienzo cuando está generado.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Literal

from supabase import Client

from app.application.ai import lienzo_service
from app.application.ai.context_builder import construir
from app.infrastructure.repositories.supabase_caso_repository import SupabaseCasoRepository
from app.infrastructure.repositories.supabase_cierre_repository import SupabaseCierreRepository

logger = logging.getLogger(__name__)

Stage = Literal["done", "cur", "pending"]
TipoPaso = Literal[
    "asignar",
    "involucrados",
    "analisis",
    "pendiente",
    "documentos",
    "cierre",
    "cerrado",
]


def _clean(value: Any) -> str:
    return " ".join(str(value or "").split())


def _dias_abiertos(created_at: Any) -> int | None:
    if not created_at:
        return None
    try:
        text = str(created_at).replace("Z", "+00:00")
        dt = datetime.fromisoformat(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return max(0, (datetime.now(timezone.utc) - dt).days)
    except ValueError:
        return None


def _etapa(stage: Stage, *, sub: str, pct: int | None = None, **extra: Any) -> dict[str, Any]:
    out: dict[str, Any] = {"stage": stage, "sub": sub, **extra}
    if pct is not None:
        out["pct"] = pct
    return out


def _paso(tipo: TipoPaso, titulo: str, detalle: str, pill: str | None = None) -> dict[str, Any]:
    return {"tipo": tipo, "titulo": titulo, "detalle": detalle, "pill": pill}


def armar(db: Client, case_id: str) -> dict[str, Any]:
    repo = SupabaseCasoRepository(db)
    caso = repo.get_by_id(case_id)
    if caso is None:
        raise LookupError("Caso no encontrado")

    extra = repo.get_detalle_extra(case_id)
    participantes = repo.list_participantes(case_id)
    n_inv = len(participantes)
    denuncia = extra.get("denuncia") or {}
    hay_brief = bool(_clean(caso.description) or _clean(denuncia.get("mensaje")))
    asignado = bool(caso.reviewer_user_id or caso.reviewer_name)

    try:
        ctx = construir(db, "caso", case_id)
        docs_total = ctx.documentos_total
        docs_idx = ctx.documentos_indexados
        docs_pend = ctx.documentos_pendientes
        lienzo = lienzo_service.obtener(ctx)
    except Exception:  # noqa: BLE001
        logger.exception("No se pudo armar el contexto de progreso del caso %s", case_id)
        docs_total = docs_idx = docs_pend = 0
        lienzo = None

    closure = {}
    try:
        closure = SupabaseCierreRepository(db).get_closure(case_id) or {}
    except Exception:  # noqa: BLE001
        logger.exception("No se pudo leer el cierre del caso %s", case_id)
    cerrado = bool(closure.get("closed_at"))
    hay_conclusion = bool(_clean(closure.get("conclusion")))

    con_decl = 0
    pendientes: list[dict[str, Any]] = []
    n_hipotesis = 0
    if isinstance(lienzo, dict):
        n_hipotesis = len(lienzo.get("hipotesis") or [])
        pendientes = [p for p in (lienzo.get("pendientesCierre") or []) if p.get("impacto") != "Listo"]
        ids = {
            str(e.get("personaId") or "")
            for e in (lienzo.get("lineaTiempo") or [])
            if e.get("tipo") == "decl" and e.get("personaId")
        }
        con_decl = len(ids)

    pct_docs = 0 if docs_total == 0 else round(100 * docs_idx / docs_total)
    pct_decl = 0 if n_inv == 0 else round(100 * con_decl / n_inv)
    alta = str(caso.created_at) if caso.created_at else None
    alta_corta = alta[:10] if alta else None

    asignacion = _etapa(
        "done" if asignado else "pending",
        sub=alta_corta or ("Asignado" if asignado else "Sin investigador"),
        fecha=alta,
    )
    brief = _etapa("done" if hay_brief else "pending", sub="Con denuncia" if hay_brief else "Sin síntesis")
    red = _etapa(
        "done" if n_inv > 0 else "pending",
        sub=f"{n_inv} involucrado{'s' if n_inv != 1 else ''}" if n_inv else "Sin involucrados",
        involucrados=n_inv,
    )
    if docs_total == 0:
        expedientes = _etapa("pending", sub="Sin documentos", indexados=0, total=0)
    elif docs_pend > 0:
        expedientes = _etapa(
            "cur",
            sub=f"{docs_idx} de {docs_total} indexados",
            pct=pct_docs,
            indexados=docs_idx,
            total=docs_total,
            pendientes=docs_pend,
        )
    else:
        expedientes = _etapa(
            "done",
            sub=f"{docs_idx} de {docs_total} indexados",
            pct=100,
            indexados=docs_idx,
            total=docs_total,
            pendientes=0,
        )

    if not lienzo or n_inv == 0:
        entrevistas = _etapa("pending", sub="Sin registro", conDeclaracion=con_decl, total=n_inv)
    elif con_decl >= n_inv:
        entrevistas = _etapa(
            "done",
            sub=f"{con_decl} de {n_inv} con declaración",
            pct=100,
            conDeclaracion=con_decl,
            total=n_inv,
        )
    elif con_decl > 0:
        entrevistas = _etapa(
            "cur",
            sub=f"{con_decl} de {n_inv} con declaración",
            pct=pct_decl,
            conDeclaracion=con_decl,
            total=n_inv,
        )
    else:
        entrevistas = _etapa(
            "pending",
            sub=f"0 de {n_inv} con declaración",
            pct=0,
            conDeclaracion=0,
            total=n_inv,
        )

    if cerrado:
        cierre = _etapa("done", sub="Cerrado", cerrado=True, hayConclusion=True)
    elif hay_conclusion:
        cierre = _etapa("cur", sub="Borrador", cerrado=False, hayConclusion=True)
    else:
        cierre = _etapa("pending", sub="Pendiente", cerrado=False, hayConclusion=False)

    if not asignado:
        siguiente = _paso("asignar", "Asignar investigador", "El caso no tiene investigador asignado.")
    elif n_inv == 0:
        siguiente = _paso(
            "involucrados",
            "Vincular involucrados",
            "La red de vínculo está vacía: no hay participantes ligados al caso.",
        )
    elif not lienzo:
        siguiente = _paso(
            "analisis",
            "Generar el análisis del expediente",
            (
                ("Hay 1 documento sin procesar" if docs_pend == 1 else f"Hay {docs_pend} documentos sin procesar")
                + "; el análisis usará lo que ya esté indexado."
                if docs_pend
                else "Aún no hay un lienzo generado para este caso."
            ),
            f"{docs_pend} doc. pendientes" if docs_pend else None,
        )
    elif pendientes:
        gap = pendientes[0]
        siguiente = _paso(
            "pendiente",
            _clean(gap.get("titulo")) or "Pendiente de la investigación",
            _clean(gap.get("nota")) or "Revisar el tablero de pendientes del análisis.",
            _clean(gap.get("impacto")) or None,
        )
    elif docs_pend > 0:
        siguiente = _paso(
            "documentos",
            "Procesar documentos pendientes",
            f"{docs_pend} de {docs_total} documentos del expediente aún no están indexados.",
            f"{docs_pend} pendientes",
        )
    elif not cerrado:
        siguiente = _paso(
            "cierre",
            "Cerrar el caso" if hay_conclusion else "Capturar la conclusión",
            (
                "Hay un borrador de conclusión; falta el cierre formal."
                if hay_conclusion
                else "El expediente ya tiene análisis; falta la conclusión de cierre."
            ),
        )
    else:
        siguiente = _paso("cerrado", "Caso cerrado", "No hay un siguiente paso operativo.")

    return {
        "siguientePaso": siguiente,
        "alta": alta,
        "diasAbiertos": _dias_abiertos(caso.created_at),
        "hipotesis": n_hipotesis,
        "etapas": {
            "asignacion": asignacion,
            "brief": brief,
            "redVinculo": red,
            "expedientes": expedientes,
            "entrevistas": entrevistas,
            "cierre": cierre,
        },
    }
