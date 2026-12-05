"""Prueba: análisis de riesgo y borrador de cierre del caso generados con Claude (BD + RAG)."""

from __future__ import annotations

import json
import logging
import uuid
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
VERSIONES_CIERRE = 5
ETAPAS = [
    "Documentación inicial",
    "Identificación de involucrados",
    "Análisis preliminar",
    "Entrevistas",
    "Validaciones pendientes",
    "Conclusión",
]
# Mismos catálogos que el frontend (src/data/catalogosCaso.ts).
MADUREZ = ["Sustentado", "Parcialmente sustentado", "No sustentado"]
CONSECUENCIAS = ["No aplica", "Acta administrativa", "Carta compromiso", "Feedback positivo", "Despido", "Renuncia", "Capacitación", "Otro"]
AREAS = [
    "Capital Humano", "Operaciones", "Comercial", "Logística", "Administración", "Producción",
    "Seguridad Patrimonial", "Compras", "Finanzas", "Legal", "Tecnología", "Corporativo", "Otro",
]
ESTATUS = ["Pendiente", "En proceso", "Completado", "Cancelado"]


def _obj(props: dict[str, Any]) -> dict[str, Any]:
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


def _arr(items: dict[str, Any]) -> dict[str, Any]:
    return {"type": "array", "items": items}


_S = {"type": "string"}
_B = {"type": "boolean"}
_I = {"type": "integer"}

SCHEMA_ANALISIS = _obj({
    "resumen": _arr(_S),
    "atencion": _arr(_obj({"prioridad": {"type": "string", "enum": ["alta", "media"]}, "titulo": _S, "detalle": _S})),
    "progreso": _I,
    "etapasCompletadas": _arr({"type": "string", "enum": ETAPAS}),
    "cronologia": _arr(_obj({
        "fecha": _S, "titulo": _S, "detalle": _S,
        "tipo": {"type": "string", "enum": ["normal", "relevante", "anomalia"]},
    })),
    "hallazgos": _arr(_obj({
        "titulo": _S, "contradiccion": _B,
        "comparacion": _arr(_obj({"etiqueta": _S, "valor": _S})),
        "fuentes": _arr(_S),
    })),
    "involucrados": _arr(_obj({"nombre": _S, "rol": _S, "datos": _arr(_S)})),
    "causas": _arr(_obj({"titulo": _S, "detalle": _S})),
    "normativa": _obj({"internas": _arr(_S), "legislacion": _arr(_S)}),
    "apoyoInstitucional": _obj({
        "impactoJuridico": _S,
        "impactoPsicologico": _S,
        "acompanamientoJuridico": {"type": "string", "enum": ["Sí", "No", "Sin dato"]},
        "apoyoPsicologico": {"type": "string", "enum": ["Sí", "No", "Sin dato"]},
        "seguridadPsicologica": _S,
    }),
    "categoriasDocumentos": _arr(_obj({"nombre": _S, "total": _I})),
    "prioridad": {"type": "string", "enum": ["alta", "media"]},
    "prioridadMotivos": _arr(_S),
})

SCHEMA_CIERRE = _obj({
    "temaInvestigado": _S,
    "madurez": {"type": "string", "enum": [*MADUREZ, ""]},
    "temaIdentificado": _S,
    "conclusion": _S,
    "consecuencia": {"type": "string", "enum": [*CONSECUENCIAS, ""]},
    "planes": _arr(_obj({
        "causaRaiz": _S,
        "actividad": _S,
        "responsable": _S,
        "areaResponsable": {"type": "string", "enum": [*AREAS, ""]},
        "fechaCompromiso": _S,
        "estatus": {"type": "string", "enum": ESTATUS},
    })),
    "advertencias": _arr(_S),
})


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _contenido(ctx: ContextoIA, consulta: str, catalogos: str = "") -> tuple[str, list[dict[str, str]]]:
    try:
        fragmentos = core_unyon.buscar(f"{ctx.nombre}: {consulta}", ctx.filtros, 12)
    except Exception:  # noqa: BLE001
        logger.exception("Retrieval fallido para sugerencias del caso %s", ctx.entity_id)
        fragmentos = []
    fuentes: dict[str, dict[str, str]] = {}
    for f in fragmentos:
        fuentes.setdefault(f.document_id, {"documentId": f.document_id, "filename": f.filename})
    contenido = (
        f"<datos_estructurados>\n{ctx.texto}\n</datos_estructurados>\n\n"
        f"<fragmentos_documentos>\n{format_context(fragmentos, max_chars=20000) or '(sin documentos indexados)'}\n"
        f"</fragmentos_documentos>{catalogos}"
    )
    return contenido, list(fuentes.values())


def _key(ctx: ContextoIA) -> str:
    return f"{settings.APP_SLUG}:analisis:{ctx.entity_type}:{ctx.entity_id}"


def obtener_analisis(ctx: ContextoIA) -> dict[str, Any] | None:
    try:
        raw = get_redis_binary_sync().get(_key(ctx))
    except Exception:  # noqa: BLE001
        logger.exception("No se pudo leer el análisis en caché")
        return None
    return json.loads(raw) if raw else None


def generar_analisis(ctx: ContextoIA) -> dict[str, Any]:
    prompt = get_prompt("patrimonial.analisis.caso")
    contenido, fuentes = _contenido(
        ctx,
        "situación denunciada, declaraciones de las partes, evidencias, perfil de los involucrados, fechas, "
        "normativa aplicable, apoyo a la víctima, causas y pendientes de la investigación",
    )
    out = claude_client.generar_json(
        system=prompt.system, contenido=contenido, schema=SCHEMA_ANALISIS,
        max_tokens=prompt.max_tokens, effort=prompt.effort,
    )
    hallazgos = out.get("hallazgos") or []
    atencion = out.get("atencion") or []
    completadas = set(out.get("etapasCompletadas") or [])
    analisis = {
        "aiSummary": {
            "texto": out.get("resumen") or [],
            "findings": len(hallazgos),
            "contradictions": sum(1 for h in hallazgos if h.get("contradiccion")),
            "pending": len(atencion),
            "documents": ctx.documentos_total,
        },
        "atencion": atencion,
        "investigationProgress": max(0, min(100, int(out.get("progreso") or 0))),
        "etapas": [{"nombre": e, "completada": e in completadas} for e in ETAPAS],
        "metricas": [
            {"valor": ctx.documentos_total, "etiqueta": "documentos"},
            {"valor": ctx.involucrados_total, "etiqueta": "involucrados"},
            {"valor": len(hallazgos), "etiqueta": "hallazgos"},
            {"valor": len(atencion), "etiqueta": "pendientes"},
        ],
        "cronologia": out.get("cronologia") or [],
        "hallazgos": hallazgos,
        "involucrados": out.get("involucrados") or [],
        "causas": out.get("causas") or [],
        "normativa": out.get("normativa") or {"internas": [], "legislacion": []},
        "apoyoInstitucional": out.get("apoyoInstitucional"),
        "documentos": {
            "total": ctx.documentos_total,
            "analizados": ctx.documentos_indexados,
            "pendientes": max(ctx.documentos_total - ctx.documentos_indexados, 0),
            "categorias": out.get("categoriasDocumentos") or [],
        },
        "priority": out.get("prioridad") or "media",
        "prioridadMotivos": out.get("prioridadMotivos") or [],
        "fuentes": fuentes,
        "generadoEn": _now(),
        "modelo": claude_client.modelo(),
        "promptVersion": prompt.version,
    }
    try:
        get_redis_binary_sync().set(_key(ctx), json.dumps(analisis, ensure_ascii=False), ex=CACHE_TTL_SECONDS)
    except Exception:  # noqa: BLE001
        logger.exception("No se pudo guardar el análisis en caché")
    return analisis


def sugerir_cierre(ctx: ContextoIA, firma: str | None = None, extra: str = "") -> dict[str, Any]:
    """Genera una versión nueva de propuestas de cierre y la guarda junto a las anteriores."""
    prompt = get_prompt("patrimonial.cierre.caso")
    catalogos = (
        f"\n\n<catalogos>\nMadurez: {', '.join(MADUREZ)}\nConsecuencias: {', '.join(CONSECUENCIAS)}\n"
        f"Áreas responsables: {', '.join(AREAS)}\n</catalogos>"
    )
    if extra:
        catalogos += f"\n\n<trabajo_de_la_investigacion>\n{extra}\n</trabajo_de_la_investigacion>"
    contenido, fuentes = _contenido(
        ctx, "evidencia que sustenta o no la denuncia, causa raíz, responsables y medidas correctivas", catalogos
    )
    out = claude_client.generar_json(
        system=prompt.system, contenido=contenido, schema=SCHEMA_CIERRE,
        max_tokens=prompt.max_tokens, effort=prompt.effort,
    )
    version = {
        **out,
        "id": uuid.uuid4().hex[:12],
        "firma": firma,
        "decisiones": {},
        "fuentes": fuentes,
        "generadoEn": _now(),
        "modelo": claude_client.modelo(),
        "promptVersion": prompt.version,
    }
    try:
        redis = get_redis_binary_sync()
        redis.lpush(_cierre_key(ctx), json.dumps(version, ensure_ascii=False))
        redis.ltrim(_cierre_key(ctx), 0, VERSIONES_CIERRE - 1)
        redis.expire(_cierre_key(ctx), CACHE_TTL_SECONDS)
    except Exception:  # noqa: BLE001
        logger.exception("No se pudieron guardar las propuestas de cierre")
    return version


def _cierre_key(ctx: ContextoIA) -> str:
    return f"{settings.APP_SLUG}:cierre:propuestas:{ctx.entity_id}"


def versiones_cierre(ctx: ContextoIA) -> list[dict[str, Any]]:
    """Versiones de propuestas de cierre, la más reciente primero."""
    try:
        raw = get_redis_binary_sync().lrange(_cierre_key(ctx), 0, -1)
    except Exception:  # noqa: BLE001
        logger.exception("No se pudieron leer las propuestas de cierre")
        return []
    return [json.loads(x) for x in raw]


def decidir_cierre(ctx: ContextoIA, version_id: str, elemento: str, estado: str) -> list[dict[str, Any]]:
    """Marca un elemento de una versión como agregado a las conclusiones o descartado."""
    if estado not in ("agregada", "descartada"):
        raise ValueError("Estado no válido")
    redis = get_redis_binary_sync()
    versiones = versiones_cierre(ctx)
    for i, v in enumerate(versiones):
        if v.get("id") == version_id:
            v.setdefault("decisiones", {})[elemento] = estado
            redis.lset(_cierre_key(ctx), i, json.dumps(v, ensure_ascii=False))
            return versiones
    raise LookupError("La versión de propuestas ya no existe")
