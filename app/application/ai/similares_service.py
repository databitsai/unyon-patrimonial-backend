"""Casos similares a uno dado, para encontrar patrones entre investigaciones.

Combina señales estructurales (BD: comparten una persona, mismo subtema en el mismo sitio) con
similitud de texto (RAG: fragmentos de otros casos parecidos a la denuncia de este). Solo considera
los casos que el usuario puede ver (RLS). Se cachea en Redis por caso + firma del caso.
"""

from __future__ import annotations

import json
import logging
from collections import defaultdict
from typing import Any

from supabase import Client

from app.config.settings import settings
from app.application.ai.context_builder import ContextoIA
from app.application.ai.planeacion_service import firma
from app.infrastructure.cache.redis_client import get_redis_binary_sync
from app.infrastructure.rag import core_unyon
from app.infrastructure.rag.models import EntityFilter

logger = logging.getLogger(__name__)

TTL_SECONDS = 60 * 60 * 6
# Solo relatos con al menos 70% de similitud (pedido del cliente: los de menos confundían).
MIN_SIMILITUD = 0.70
MAX_RESULTADOS = 8
_ETIQUETAS_TEXTO = ("Resumen de la denuncia:", "Mensaje original:", "Subtema:", "Tema:")


def _consulta(ctx: ContextoIA) -> str:
    lineas = [l.split(":", 1)[1].strip() for l in ctx.texto.splitlines() if l.startswith(_ETIQUETAS_TEXTO)]
    return (" ".join(lineas) or ctx.nombre)[:1500]


def _cache_key(case_id: str) -> str:
    # v4: umbral de 70%, sin denunciantes y sin extractos; las cachés anteriores se ignoran.
    return f"{settings.APP_SLUG}:similares:v4:caso:{case_id}"


def buscar(db: Client, ctx: ContextoIA, *, usar_cache: bool = True) -> list[dict[str, Any]]:
    case_id = ctx.entity_id
    huella = firma(ctx)
    if usar_cache:
        try:
            raw = get_redis_binary_sync().get(_cache_key(case_id))
            if raw:
                guardado = json.loads(raw)
                if guardado.get("firma") == huella:
                    return guardado["similares"]
        except Exception:  # noqa: BLE001
            logger.exception("No se pudo leer la caché de casos similares")

    casos = db.table("cases").select("id, case_number, case_name, status, case_subtype_id, site_id, created_at").execute().data or []
    por_id = {str(c["id"]): c for c in casos}
    actual = por_id.get(case_id) or {}
    otros = [cid for cid in por_id if cid != case_id]
    if not otros:
        return []

    razones: dict[str, list[dict[str, str]]] = defaultdict(list)
    puntaje: dict[str, float] = defaultdict(float)

    # 1) Personas en común (con su rol en cada caso).
    try:
        parts = db.table("case_participants").select("case_id, collaborator_id, role_id").execute().data or []
        catalogo = db.table("participant_roles").select("id, code, name").execute().data or []
        roles = {r["id"]: r.get("name") or r.get("code") for r in catalogo}
        # Confidencialidad: la participación como denunciante no se usa ni se muestra en otros casos.
        denunciante = {r["id"] for r in catalogo if str(r.get("code") or "").upper() == "DENUNCIANTE"}
        parts = [p for p in parts if p.get("role_id") not in denunciante]
        mias = {str(p["collaborator_id"]): roles.get(p.get("role_id"), "Participante") for p in parts if str(p.get("case_id")) == case_id and p.get("collaborator_id")}
        if mias:
            colabs = db.table("collaborators").select("id, first_name, paternal_last_name, maternal_last_name").in_("id", list(mias)).execute().data or []
            nombres = {str(r["id"]): " ".join(x for x in [r.get("first_name"), r.get("paternal_last_name"), r.get("maternal_last_name")] if x) for r in colabs}
            for p in parts:
                otro, cid = str(p.get("case_id")), str(p.get("collaborator_id") or "")
                if otro != case_id and otro in por_id and cid in mias:
                    rol_alla = roles.get(p.get("role_id"), "Participante")
                    razones[otro].append({"tipo": "persona", "texto": f"Comparte a {nombres.get(cid, 'una persona')} (aquí {mias[cid]}, allá {rol_alla})"})
                    puntaje[otro] += 3
    except Exception:  # noqa: BLE001
        logger.exception("Casos similares: no se pudieron comparar las personas")

    # 2) Mismo subtema en el mismo sitio.
    for cid in otros:
        c = por_id[cid]
        if actual.get("case_subtype_id") and c.get("case_subtype_id") == actual.get("case_subtype_id"):
            if actual.get("site_id") and c.get("site_id") == actual.get("site_id"):
                razones[cid].append({"tipo": "patron", "texto": "Mismo subtema en el mismo sitio"})
                puntaje[cid] += 2
            else:
                puntaje[cid] += 0.5

    # 3) Texto parecido (RAG sobre los documentos de los otros casos).
    fragmento: dict[str, dict[str, Any]] = {}
    try:
        chunks = core_unyon.buscar(_consulta(ctx), [EntityFilter("caso", tuple(otros))], 24)
        for ch in chunks:
            if ch.entity_type != "caso" or ch.entity_id not in por_id or ch.score < MIN_SIMILITUD:
                continue
            previo = fragmento.get(ch.entity_id)
            if not previo or ch.score > previo["score"]:
                fragmento[ch.entity_id] = {"score": ch.score, "texto": ch.content[:280], "documento": ch.filename}
        for cid, f in fragmento.items():
            razones[cid].append({"tipo": "texto", "texto": f"{round(f['score'] * 100)}% de similitud con este relato"})
            puntaje[cid] += 1 + 2 * f["score"]
    except Exception:  # noqa: BLE001
        logger.exception("Casos similares: búsqueda de texto fallida")

    similares = [
        {
            "caseId": cid,
            "folio": por_id[cid].get("case_number") or "",
            "titulo": por_id[cid].get("case_name") or "",
            "estado": (por_id[cid].get("status") or "").lower(),
            "razones": razones[cid],
            "similitud": round(fragmento[cid]["score"], 2) if cid in fragmento else None,
            # Sin extractos: el texto de otro caso no se muestra fuera de él (confidencialidad).
            "fragmento": None,
            "documento": None,
            "puntaje": round(puntaje[cid], 2),
        }
        for cid in razones
        if razones[cid]
    ]
    similares.sort(key=lambda s: -s["puntaje"])
    similares = similares[:MAX_RESULTADOS]
    try:
        get_redis_binary_sync().set(
            _cache_key(case_id), json.dumps({"firma": huella, "similares": similares}, ensure_ascii=False), ex=TTL_SECONDS
        )
    except Exception:  # noqa: BLE001
        logger.exception("No se pudo guardar la caché de casos similares")
    return similares
