"""Responsabilidad 2 de Claude: AI Overview (BD + RAG), cacheado en Redis."""

from __future__ import annotations

import hashlib
import json
import logging
from datetime import datetime, timezone
from typing import Any

from app.config.settings import settings
from app.application.ai.context_builder import ContextoIA
from app.infrastructure.cache.redis_client import get_redis_binary_sync
from app.infrastructure.llm import claude_client
from app.infrastructure.llm.prompts import get_prompt
from app.infrastructure.rag import core_unyon
from app.infrastructure.rag.retrieval import format_context

logger = logging.getLogger(__name__)

CACHE_TTL_SECONDS = 60 * 60 * 24 * 30
CONSULTA_RAG = {
    "involucrado": "quién es la persona, puesto, área, antigüedad, datos personales y su participación en los hechos",
    "caso": "hechos denunciados, evidencia principal, personas involucradas, fechas y montos relevantes",
}


def _key(ctx: ContextoIA) -> str:
    return f"{settings.APP_SLUG}:overview:{ctx.entity_type}:{ctx.entity_id}"


def _firma(ctx: ContextoIA) -> str:
    prompt = get_prompt(f"patrimonial.overview.{ctx.entity_type}")
    # La fecha del día no cuenta como información nueva.
    datos = "\n".join(l for l in ctx.texto.splitlines() if not l.startswith("Fecha de hoy:"))
    base = f"{prompt.version}|{claude_client.modelo()}|{datos}"
    return hashlib.sha256(base.encode("utf-8")).hexdigest()


def obtener(ctx: ContextoIA) -> tuple[dict[str, Any] | None, bool]:
    """Overview en caché y si quedó desactualizado frente a los datos actuales."""
    try:
        raw = get_redis_binary_sync().get(_key(ctx))
    except Exception:  # noqa: BLE001
        logger.exception("No se pudo leer el overview en caché")
        return None, False
    if not raw:
        return None, False
    data = json.loads(raw)
    return data["overview"], data.get("firma") != _firma(ctx)


def generar(ctx: ContextoIA) -> dict[str, Any]:
    prompt = get_prompt(f"patrimonial.overview.{ctx.entity_type}")
    try:
        fragmentos = core_unyon.buscar(f"{ctx.nombre}: {CONSULTA_RAG[ctx.entity_type]}", ctx.filtros, 8)
    except Exception:  # noqa: BLE001
        logger.exception("Retrieval fallido para el overview de %s %s", ctx.entity_type, ctx.entity_id)
        fragmentos = []
    contenido = (
        f"<datos_estructurados>\n{ctx.texto}\n</datos_estructurados>\n\n"
        f"<fragmentos_documentos>\n{format_context(fragmentos) or '(sin documentos indexados)'}\n</fragmentos_documentos>"
    )
    texto = claude_client.generar_texto(
        system=prompt.system, contenido=contenido, max_tokens=prompt.max_tokens, effort=prompt.effort
    )
    if not texto:
        raise RuntimeError("Claude no devolvió texto para el overview")

    fuentes: dict[str, dict[str, str]] = {}
    for f in fragmentos:
        fuentes.setdefault(f.document_id, {"documentId": f.document_id, "filename": f.filename})
    overview = {
        "texto": texto,
        "fuentes": list(fuentes.values()),
        "generadoEn": datetime.now(timezone.utc).isoformat(),
        "modelo": claude_client.modelo(),
        "promptVersion": prompt.version,
        "documentosTotal": ctx.documentos_total,
        "documentosIndexados": ctx.documentos_indexados,
        "documentosPendientes": ctx.documentos_pendientes,
    }
    try:
        get_redis_binary_sync().set(
            _key(ctx),
            json.dumps({"firma": _firma(ctx), "overview": overview}, ensure_ascii=False),
            ex=CACHE_TTL_SECONDS,
        )
    except Exception:  # noqa: BLE001
        logger.exception("No se pudo guardar el overview en caché")
    return overview
