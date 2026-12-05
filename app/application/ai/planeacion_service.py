"""Propuestas del agente para la pestaña Planeación: síntesis objetiva de la denuncia y
acciones inmediatas / protección (4 zonas, cada una con su prompt en CORE-UNYON).

Ciclo de una propuesta:
- generar  → Claude con el contexto del caso + fragmentos del RAG; queda como BORRADOR en Redis.
- decidir  → aceptar / editar / descartar: se guarda en `case_ai_proposals` y pertenece al caso.
- deshacer → borra la decisión; la propuesta vuelve a ser borrador.
Regenerar nunca pisa lo ya decidido: solo cambia el borrador.
"""

from __future__ import annotations

import hashlib
import json
import logging
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from supabase import Client

from app.config.settings import settings
from app.application.ai.context_builder import ContextoIA
from app.infrastructure.cache.redis_client import get_redis_binary_sync
from app.infrastructure.llm import claude_client
from app.infrastructure.llm.prompts import get_prompt
from app.infrastructure.rag import core_unyon
from app.infrastructure.rag.retrieval import format_context

logger = logging.getLogger(__name__)

TABLA = "case_ai_proposals"
BORRADOR_TTL_SECONDS = 60 * 60 * 24 * 30
ESTADOS_DECISION = ("accepted", "edited", "discarded")
CAMPOS_EDITABLES = {
    "sintesis": ("texto",),
    "acciones_inmediatas": ("titulo", "detalle", "porQue", "requiere"),
    "causa_raiz": ("evento", "causaDirecta", "factores", "causaRaiz"),
}

_S = {"type": "string"}


def _obj(props: dict[str, Any]) -> dict[str, Any]:
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


SCHEMA_SINTESIS = _obj({"texto": _S, "fuentes": {"type": "array", "items": _S}})
SCHEMA_ACCION = _obj({
    "propone": {"type": "boolean"},
    "titulo": _S,
    "detalle": _S,
    "porQue": _S,
    "fuentes": {"type": "array", "items": _S},
})
SCHEMA_CAUSA = _obj({
    "evento": _S,
    "causaDirecta": _S,
    "factores": _S,
    "causaRaiz": _S,
    "porQue": _S,
    "solidez": {"type": "string", "enum": ["Sustentada", "Parcial", "Preliminar"]},
    "fuentes": {"type": "array", "items": _S},
})


@dataclass(frozen=True)
class Item:
    key: str
    prompt_key: str
    schema: dict[str, Any]
    titulo: str


SECCIONES: dict[str, tuple[Item, ...]] = {
    "sintesis": (Item("sintesis", "patrimonial.planeacion.sintesis", SCHEMA_SINTESIS, "Síntesis objetiva de la denuncia"),),
    "acciones_inmediatas": (
        Item("proteccion", "patrimonial.planeacion.acciones.proteccion", SCHEMA_ACCION, "Medida de protección"),
        Item("resguardo", "patrimonial.planeacion.acciones.resguardo", SCHEMA_ACCION, "Resguardo de evidencia"),
        Item("escalamiento", "patrimonial.planeacion.acciones.escalamiento", SCHEMA_ACCION, "Escalamiento especializado"),
        Item("no_aplica", "patrimonial.planeacion.acciones.no_aplica", SCHEMA_ACCION, "No aplica"),
    ),
    "causa_raiz": (Item("cadena", "patrimonial.cierre.causa_raiz", SCHEMA_CAUSA, "Causa raíz"),),
}

_CONSULTA = {
    "sintesis": "quién denuncia, qué hechos, contra quién, dónde, cuándo, afectación referida, reporte inicial y canalización",
    "acciones_inmediatas": (
        "relación jerárquica entre las partes, amenazas o riesgo de represalia, evidencia que puede perderse (mensajes, "
        "CCTV, correos, bitácoras), indicios de delito o violencia sexual, riesgo a la integridad física"
    ),
    "causa_raiz": (
        "hechos acreditados, cómo ocurrió, supervisión y controles existentes o ausentes, políticas, capacitación, "
        "antecedentes o reincidencia, testimonios que corroboran o contradicen"
    ),
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _redis_key(case_id: str, seccion: str) -> str:
    return f"{settings.APP_SLUG}:propuestas:caso:{case_id}:{seccion}"


def firma(ctx: ContextoIA) -> str:
    """Huella de la información del caso: si cambia (datos, involucrados, comentarios, documentos
    o su procesamiento) hay información nueva desde que se generaron las propuestas."""
    lineas: list[str] = []
    en_cierre = False
    for linea in ctx.texto.splitlines():
        if linea.startswith("## "):
            # La sección Cierre es el resultado del investigador, no evidencia nueva: guardar una
            # conclusión no debe marcar como desactualizadas las propuestas, el análisis ni el cierre.
            en_cierre = linea.strip().lower() == "## cierre"
        if en_cierre or linea.startswith("Fecha de hoy:"):
            continue
        lineas.append(linea)
    return hashlib.sha256("\n".join(lineas).encode("utf-8")).hexdigest()


def _firma_key(case_id: str, seccion: str) -> str:
    return f"{_redis_key(case_id, seccion)}:firma"


def _firma_guardada(case_id: str, seccion: str) -> str | None:
    try:
        raw = get_redis_binary_sync().get(_firma_key(case_id, seccion))
    except Exception:  # noqa: BLE001
        logger.exception("No se pudo leer la firma de las propuestas %s del caso %s", seccion, case_id)
        return None
    return raw.decode() if isinstance(raw, bytes) else raw


def guardar_firma(case_id: str, seccion: str, valor: str) -> None:
    """Huella del caso con la que se generó una sección (para saber si quedó desactualizada)."""
    try:
        get_redis_binary_sync().set(_firma_key(case_id, seccion), valor, ex=BORRADOR_TTL_SECONDS)
    except Exception:  # noqa: BLE001
        logger.exception("No se pudo guardar la firma de %s del caso %s", seccion, case_id)


def desactualizada(case_id: str, seccion: str, firma_actual: str) -> bool:
    guardada = _firma_guardada(case_id, seccion)
    return bool(guardada) and guardada != firma_actual


def _item(seccion: str, item_key: str) -> Item:
    for item in SECCIONES.get(seccion, ()):
        if item.key == item_key:
            return item
    raise LookupError(f"Elemento desconocido: {seccion}/{item_key}")


# ------------------------------------------------------------ contexto


def _roster(participantes: list[dict[str, Any]]) -> str:
    if not participantes:
        return "(sin involucrados vinculados)"
    return "\n".join(
        f"- {p.get('nombre')} · {p.get('rol')}" + (" (principal)" if p.get("is_primary") else "")
        for p in participantes
    )


def contenido_caso(ctx: ContextoIA, participantes: list[dict[str, Any]], consulta: str, extra: str = "") -> str:
    """Contexto para Claude: personas, datos del caso, extra y fragmentos del RAG que responden a consulta."""
    try:
        fragmentos = core_unyon.buscar(f"{ctx.nombre}: {consulta}", ctx.filtros, 10)
    except Exception:  # noqa: BLE001
        logger.exception("Retrieval fallido para el caso %s", ctx.entity_id)
        fragmentos = []
    partes = [
        f"<personas_del_caso>\n{_roster(participantes)}\n</personas_del_caso>",
        f"<datos_estructurados>\n{ctx.texto}\n</datos_estructurados>",
    ]
    if extra:
        partes.append(extra)
    partes.append(
        f"<fragmentos_documentos>\n{format_context(fragmentos, max_chars=16000) or '(sin documentos indexados)'}\n"
        "</fragmentos_documentos>"
    )
    return "\n\n".join(partes)


def _sintesis_aceptada(db: Client, case_id: str) -> str:
    res = (
        db.table(TABLA)
        .select("content")
        .eq("case_id", case_id)
        .eq("section", "sintesis")
        .in_("status", ["accepted", "edited"])
        .limit(1)
        .execute()
    )
    texto = ((res.data or [{}])[0].get("content") or {}).get("texto") if res.data else ""
    return f"<sintesis_aceptada_por_el_investigador>\n{texto}\n</sintesis_aceptada_por_el_investigador>" if texto else ""


# ------------------------------------------------------------ borradores (Redis)


def leer_borradores(case_id: str, seccion: str) -> dict[str, Any]:
    try:
        raw = get_redis_binary_sync().get(_redis_key(case_id, seccion))
    except Exception:  # noqa: BLE001
        logger.exception("No se pudieron leer los borradores %s del caso %s", seccion, case_id)
        return {}
    return json.loads(raw) if raw else {}


def guardar_borradores(case_id: str, seccion: str, borradores: dict[str, Any]) -> None:
    try:
        get_redis_binary_sync().set(
            _redis_key(case_id, seccion), json.dumps(borradores, ensure_ascii=False), ex=BORRADOR_TTL_SECONDS
        )
    except Exception:  # noqa: BLE001
        logger.exception("No se pudieron guardar los borradores %s del caso %s", seccion, case_id)


def _generar_item(item: Item, contenido: str) -> dict[str, Any]:
    prompt = get_prompt(item.prompt_key)
    out = claude_client.generar_json(
        system=prompt.system,
        contenido=contenido,
        schema=item.schema,
        max_tokens=prompt.max_tokens,
        effort=prompt.effort,
    )
    return {
        "contenido": out,
        "promptKey": prompt.key,
        "promptVersion": prompt.version,
        "modelo": claude_client.modelo(),
        "generadoEn": _now(),
    }


def generar(db: Client, ctx: ContextoIA, participantes: list[dict[str, Any]], seccion: str) -> dict[str, Any]:
    """Genera los borradores de la sección (en paralelo) y devuelve el estado combinado."""
    items = SECCIONES[seccion]
    extra = _sintesis_aceptada(db, ctx.entity_id) if seccion != "sintesis" else ""
    contenido = contenido_caso(ctx, participantes, _CONSULTA[seccion], extra)
    borradores = leer_borradores(ctx.entity_id, seccion)
    with ThreadPoolExecutor(max_workers=len(items)) as pool:
        futuros = {item.key: pool.submit(_generar_item, item, contenido) for item in items}
    errores = []
    for key, futuro in futuros.items():
        try:
            borradores[key] = futuro.result()
        except Exception:  # noqa: BLE001
            logger.exception("No se pudo generar la propuesta %s/%s del caso %s", seccion, key, ctx.entity_id)
            errores.append(key)
    if len(errores) == len(items):
        raise RuntimeError("No se pudo generar ninguna propuesta")
    guardar_borradores(ctx.entity_id, seccion, borradores)
    actual = firma(ctx)
    try:
        get_redis_binary_sync().set(_firma_key(ctx.entity_id, seccion), actual, ex=BORRADOR_TTL_SECONDS)
    except Exception:  # noqa: BLE001
        logger.exception("No se pudo guardar la firma de las propuestas %s del caso %s", seccion, ctx.entity_id)
    return estado(db, ctx.entity_id, seccion, actual)


# ------------------------------------------------------------ decisiones (BD)


def _decisiones(db: Client, case_id: str, seccion: str) -> dict[str, dict[str, Any]]:
    res = db.table(TABLA).select("*").eq("case_id", case_id).eq("section", seccion).execute()
    return {r["item_key"]: r for r in res.data or []}


def _vista(item: Item, borrador: dict[str, Any] | None, decision: dict[str, Any] | None) -> dict[str, Any]:
    if decision:
        estado_ = decision["status"]
        contenido = decision.get("content") or {}
    elif borrador:
        estado_ = "pendiente"
        contenido = borrador.get("contenido") or {}
    else:
        estado_ = "sin_generar"
        contenido = {}
    return {
        "itemKey": item.key,
        "titulo": item.titulo,
        "estado": estado_,
        "contenido": contenido,
        # Lo que propuso la IA; si hay un borrador más nuevo que la decisión, es ese.
        "propuesta": (borrador or {}).get("contenido") or (decision or {}).get("original"),
        "generadoEn": (borrador or {}).get("generadoEn") or (decision or {}).get("generated_at"),
        "promptVersion": (borrador or {}).get("promptVersion") or (decision or {}).get("prompt_version"),
        "decididoPor": (decision or {}).get("decided_by_name"),
        "decididoEn": (decision or {}).get("decided_at"),
    }


def estado(db: Client, case_id: str, seccion: str, firma_actual: str | None = None) -> dict[str, Any]:
    """`desactualizado`: True si el caso cambió desde la última generación; None si no se calculó
    (las respuestas de aceptar/descartar no reconstruyen el contexto del caso)."""
    borradores = leer_borradores(case_id, seccion)
    decisiones = _decisiones(db, case_id, seccion)
    desactualizado = None
    if firma_actual is not None:
        guardada = _firma_guardada(case_id, seccion)
        desactualizado = bool(guardada) and guardada != firma_actual
    return {
        "seccion": seccion,
        "items": [_vista(i, borradores.get(i.key), decisiones.get(i.key)) for i in SECCIONES[seccion]],
        "iaConfigurada": claude_client.configurado(),
        "desactualizado": desactualizado,
    }


def decidir(
    db: Client,
    case_id: str,
    seccion: str,
    item_key: str,
    status: str,
    contenido: dict[str, Any] | None,
    user: dict[str, Any],
) -> dict[str, Any]:
    if status not in ESTADOS_DECISION:
        raise ValueError(f"Estado no válido: {status}")
    _item(seccion, item_key)
    borrador = leer_borradores(case_id, seccion).get(item_key)
    previa = _decisiones(db, case_id, seccion).get(item_key)
    original = (borrador or {}).get("contenido") or (previa or {}).get("original")
    if original is None:
        raise LookupError("No hay propuesta que decidir: genera las propuestas primero")

    final = dict(original)
    if status == "edited":
        editables = CAMPOS_EDITABLES[seccion]
        cambios = {k: str(v).strip() for k, v in (contenido or {}).items() if k in editables and v is not None}
        if not any(cambios.values()):
            raise ValueError("La edición está vacía")
        final.update(cambios)

    fila = {
        "case_id": case_id,
        "section": seccion,
        "item_key": item_key,
        "status": status,
        "content": final,
        "original": original,
        "prompt_key": (borrador or {}).get("promptKey") or (previa or {}).get("prompt_key"),
        "prompt_version": (borrador or {}).get("promptVersion") or (previa or {}).get("prompt_version"),
        "model": (borrador or {}).get("modelo") or (previa or {}).get("model"),
        "generated_at": (borrador or {}).get("generadoEn") or (previa or {}).get("generated_at"),
        "decided_by": user.get("id"),
        "decided_by_name": user.get("full_name") or user.get("email"),
        "decided_at": _now(),
    }
    res = db.table(TABLA).upsert(fila, on_conflict="case_id,section,item_key").execute()
    if not res.data:
        raise RuntimeError("Sin permiso para guardar la decisión")
    return estado(db, case_id, seccion)


def deshacer(db: Client, case_id: str, seccion: str, item_key: str) -> dict[str, Any]:
    _item(seccion, item_key)
    previa = _decisiones(db, case_id, seccion).get(item_key)
    borradores = leer_borradores(case_id, seccion)
    if previa and item_key not in borradores and previa.get("original"):
        # El borrador ya expiró en Redis: se restaura con lo que propuso la IA.
        borradores[item_key] = {
            "contenido": previa["original"],
            "promptKey": previa.get("prompt_key"),
            "promptVersion": previa.get("prompt_version"),
            "modelo": previa.get("model"),
            "generadoEn": previa.get("generated_at"),
        }
        guardar_borradores(case_id, seccion, borradores)
    db.table(TABLA).delete().eq("case_id", case_id).eq("section", seccion).eq("item_key", item_key).execute()
    return estado(db, case_id, seccion)
