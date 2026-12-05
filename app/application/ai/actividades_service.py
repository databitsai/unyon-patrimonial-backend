"""Sugerencias de la IA para la pestaña Planeación que no son de una sola pieza:

- Actividades sugeridas (hasta 4) para el plan de trabajo. Borrador en Redis; aceptar/editar
  crea la actividad real en case_work_plan (origin='ia') y la decisión queda en case_ai_proposals
  (section='actividades', item_key='act_<hash>'). Descartar también queda registrado.
- Guía de entrevista por involucrado: apoyo de trabajo (no es una decisión); se cachea en Redis.
"""

from __future__ import annotations

import hashlib
import json
import logging
from datetime import datetime, timezone
from typing import Any

from supabase import Client

from app.config.settings import settings
from app.application import plan_trabajo_service as plan
from app.application.ai import lienzo_service
from app.application.ai.context_builder import ContextoIA
from app.application.ai.planeacion_service import (
    contenido_caso,
    desactualizada,
    firma,
    guardar_borradores,
    guardar_firma,
    leer_borradores,
)
from app.infrastructure.cache.redis_client import get_redis_binary_sync
from app.infrastructure.llm import claude_client
from app.infrastructure.llm.prompts import get_prompt

logger = logging.getLogger(__name__)

SECCION = "actividades"
TABLA = "case_ai_proposals"
MAX_SUGERIDAS = 4
GUIA_TTL_SECONDS = 60 * 60 * 24 * 30
EDITABLES = ("actividad", "responsable", "entregable", "fecha")

_S = {"type": "string"}
_LS = {"type": "array", "items": _S}


def _obj(props: dict[str, Any]) -> dict[str, Any]:
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


SCHEMA_ACTIVIDADES = _obj({
    "actividades": {
        "type": "array",
        "items": _obj({"actividad": _S, "responsable": _S, "entregable": _S, "fecha": _S, "porQue": _S}),
    }
})
SCHEMA_GUIA = _obj({
    "objetivo": _S,
    "queAyudaAProbar": _LS,
    "tenALaMano": _LS,
    "bloques": {"type": "array", "items": _obj({"seccion": _S, "preguntas": {"type": "array", "items": _obj({"pregunta": _S, "porQue": _S})}})},
    "evitar": _LS,
})


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def aceptado(db: Client, case_id: str) -> str:
    """Síntesis y acciones inmediatas ya aceptadas por el investigador."""
    res = (
        db.table(TABLA)
        .select("section, item_key, content")
        .eq("case_id", case_id)
        .in_("section", ["sintesis", "acciones_inmediatas"])
        .in_("status", ["accepted", "edited"])
        .execute()
    )
    lineas = []
    for r in res.data or []:
        c = r.get("content") or {}
        if r["section"] == "sintesis" and c.get("texto"):
            lineas.append(f"Síntesis: {c['texto']}")
        elif c.get("titulo"):
            lineas.append(f"Acción inmediata decidida: {c['titulo']} · {c.get('detalle') or ''}")
    return "<decidido_por_el_investigador>\n" + "\n".join(lineas) + "\n</decidido_por_el_investigador>" if lineas else ""


# ------------------------------------------------------------ actividades sugeridas


def _decisiones(db: Client, case_id: str) -> dict[str, dict[str, Any]]:
    res = db.table(TABLA).select("*").eq("case_id", case_id).eq("section", SECCION).execute()
    return {r["item_key"]: r for r in res.data or []}


def estado(db: Client, case_id: str, firma_actual: str | None = None) -> dict[str, Any]:
    """Solo las sugerencias pendientes: las aceptadas ya son filas del plan; las descartadas se ocultan.
    `desactualizado`: el caso cambió desde la última sugerencia (None si no se calculó)."""
    borradores = leer_borradores(case_id, SECCION)
    decididas = _decisiones(db, case_id)
    items = [
        {"itemKey": k, "contenido": b.get("contenido") or {}, "generadoEn": b.get("generadoEn")}
        for k, b in borradores.items()
        if k not in decididas
    ]
    return {
        "items": items[:MAX_SUGERIDAS],
        "iaConfigurada": claude_client.configurado(),
        "desactualizado": desactualizada(case_id, SECCION, firma_actual) if firma_actual else None,
    }


def generar(db: Client, ctx: ContextoIA, participantes: list[dict[str, Any]]) -> dict[str, Any]:
    prompt = get_prompt("patrimonial.planeacion.actividades_sugeridas")
    extra = "\n\n".join(x for x in [aceptado(db, ctx.entity_id), plan.resumen_para_ia(db, ctx.entity_id, participantes)] if x)
    contenido = contenido_caso(
        ctx,
        participantes,
        "siguientes pasos de la investigación: expedientes, entrevistas pendientes, evidencia por solicitar, testigos",
        extra,
    )
    out = claude_client.generar_json(
        system=prompt.system, contenido=contenido, schema=SCHEMA_ACTIVIDADES,
        max_tokens=prompt.max_tokens, effort=prompt.effort,
    )
    decididas = _decisiones(db, ctx.entity_id)
    # Se reemplazan las sugerencias pendientes; las ya decididas no se tocan.
    borradores = {k: v for k, v in leer_borradores(ctx.entity_id, SECCION).items() if k in decididas}
    for a in (out.get("actividades") or [])[:MAX_SUGERIDAS]:
        texto = str(a.get("actividad") or "").strip()
        if not texto:
            continue
        key = "act_" + hashlib.sha1(texto.lower().encode("utf-8")).hexdigest()[:10]
        if key in decididas:
            continue
        borradores[key] = {
            "contenido": {**a, "fecha": plan.fecha_valida(a.get("fecha")) or ""},
            "promptKey": prompt.key,
            "promptVersion": prompt.version,
            "modelo": claude_client.modelo(),
            "generadoEn": _now(),
        }
    guardar_borradores(ctx.entity_id, SECCION, borradores)
    huella = firma(ctx)
    guardar_firma(ctx.entity_id, SECCION, huella)
    return estado(db, ctx.entity_id, huella)


def decidir(
    db: Client, case_id: str, item_key: str, status: str, contenido: dict[str, Any] | None, user: dict[str, Any]
) -> dict[str, Any]:
    if status not in ("accepted", "edited", "discarded"):
        raise ValueError(f"Estado no válido: {status}")
    borrador = leer_borradores(case_id, SECCION).get(item_key)
    if not borrador:
        raise LookupError("La sugerencia ya no existe: vuelve a generar las sugerencias")
    original = borrador.get("contenido") or {}
    final = dict(original)
    if status == "edited":
        final.update({k: str(v).strip() for k, v in (contenido or {}).items() if k in EDITABLES and v is not None})
        if not final.get("actividad"):
            raise ValueError("La actividad no puede ir vacía")

    fila = {
        "case_id": case_id,
        "section": SECCION,
        "item_key": item_key,
        "status": status,
        "content": final,
        "original": original,
        "prompt_key": borrador.get("promptKey"),
        "prompt_version": borrador.get("promptVersion"),
        "model": borrador.get("modelo"),
        "generated_at": borrador.get("generadoEn"),
        "decided_by": user.get("id"),
        "decided_by_name": user.get("full_name") or user.get("email"),
        "decided_at": _now(),
    }
    res = db.table(TABLA).upsert(fila, on_conflict="case_id,section,item_key").execute()
    if not res.data:
        raise RuntimeError("Sin permiso para guardar la decisión")
    if status != "discarded" and not plan.existe_propuesta_en_plan(db, case_id, item_key):
        plan.crear_actividad(db, case_id, final, user, origen="ia", propuesta_key=item_key)
    return estado(db, case_id)


# ------------------------------------------------------------ guía de entrevista


def _guia_key(case_id: str, collaborator_id: str) -> str:
    return f"{settings.APP_SLUG}:guia:caso:{case_id}:{collaborator_id}"


def obtener_guia(case_id: str, collaborator_id: str) -> dict[str, Any] | None:
    try:
        raw = get_redis_binary_sync().get(_guia_key(case_id, collaborator_id))
    except Exception:  # noqa: BLE001
        logger.exception("No se pudo leer la guía de entrevista")
        return None
    return json.loads(raw) if raw else None


def generar_guia(
    db: Client, ctx: ContextoIA, participantes: list[dict[str, Any]], collaborator_id: str
) -> dict[str, Any]:
    persona = next((p for p in participantes if str(p.get("collaborator_id")) == collaborator_id), None)
    if persona is None:
        raise LookupError("La persona no está vinculada a este caso")
    prompt = get_prompt("patrimonial.planeacion.guia_entrevista")
    lienzo = lienzo_service.obtener(ctx) or {}
    hipotesis = "\n".join(
        f"- {h.get('id')} {h.get('tema')}: {h.get('enunciado')} (falta probar: {'; '.join(h.get('faltaProbar') or []) or '—'})"
        for h in lienzo.get("hipotesis") or []
    )
    extra = "\n\n".join(
        x
        for x in [
            f"<persona_a_entrevistar>\n{persona.get('nombre')} · rol en el caso: {persona.get('rol')}\n</persona_a_entrevistar>",
            f"<lineas_de_investigacion>\n{hipotesis}\n</lineas_de_investigacion>" if hipotesis else "",
            plan.resumen_para_ia(db, ctx.entity_id, participantes),
        ]
        if x
    )
    contenido = contenido_caso(
        ctx, participantes, f"{persona.get('nombre')}: su participación, lo que vio, declaró o se le atribuye", extra
    )
    out = claude_client.generar_json(
        system=prompt.system, contenido=contenido, schema=SCHEMA_GUIA,
        max_tokens=prompt.max_tokens, effort=prompt.effort,
    )
    guia = {
        "guia": out,
        "generadoEn": _now(),
        "promptVersion": prompt.version,
        "modelo": claude_client.modelo(),
        "firma": firma(ctx),  # para regenerarla sola cuando cambie el caso
    }
    try:
        get_redis_binary_sync().set(
            _guia_key(ctx.entity_id, collaborator_id), json.dumps(guia, ensure_ascii=False), ex=GUIA_TTL_SECONDS
        )
    except Exception:  # noqa: BLE001
        logger.exception("No se pudo guardar la guía de entrevista")
    return guia
