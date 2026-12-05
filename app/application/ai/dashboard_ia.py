"""Resumen ejecutivo del dashboard con IA (prompt en CORE-UNYON: dashboard/resumen_ejecutivo).

Se genera a partir de las cifras ya calculadas por dashboard_service (no lee expedientes) y se
cachea en Redis por usuario + filtros + día, para no llamar a Claude en cada visita.
"""

from __future__ import annotations

import hashlib
import json
import logging
from datetime import datetime, timezone
from typing import Any

from app.config.settings import settings
from app.infrastructure.cache.redis_client import get_redis_binary_sync
from app.infrastructure.llm import claude_client
from app.infrastructure.llm.prompts import get_prompt

logger = logging.getLogger(__name__)

TTL_SECONDS = 60 * 60 * 24 * 2
_S = {"type": "string"}
_LS = {"type": "array", "items": _S}
SCHEMA = {
    "type": "object",
    "properties": {"titular": _S, "puntos": _LS, "alertas": _LS, "recomendaciones": _LS},
    "required": ["titular", "puntos", "alertas", "recomendaciones"],
    "additionalProperties": False,
}


def _key(user_id: str, filtros: dict[str, Any]) -> str:
    huella = hashlib.sha1(json.dumps(filtros, sort_keys=True, default=str).encode()).hexdigest()[:12]
    dia = datetime.now(timezone.utc).date().isoformat()
    return f"{settings.APP_SLUG}:dashboard:resumen:{user_id}:{huella}:{dia}"


def _indicadores(datos: dict[str, Any]) -> dict[str, Any]:
    """Lo que ve la IA: cifras y tops, sin listas largas de casos."""
    md = datos.get("miDia", {})
    pat = datos.get("patrones", {})
    return {
        "kpis": datos.get("kpis"),
        "pendientesHoy": {k: len(v) for k, v in md.items()},
        "casosSinMovimiento": [{"folio": x["folio"], "dias": x["dias"]} for x in md.get("sinMovimiento", [])[:5]],
        "antiguedad": datos.get("operacion", {}).get("antiguedad"),
        "cargaPorInvestigador": datos.get("operacion", {}).get("carga"),
        "cumplimientoPorArea": datos.get("operacion", {}).get("cumplimiento"),
        "region": pat.get("region"),
        "sitio": pat.get("sitio"),
        "tema": pat.get("tema"),
        "subtema": pat.get("subtema"),
        "medio": pat.get("medio"),
        "madurez": pat.get("madurez"),
        "reincidencia": [
            {"nombre": r["nombre"], "casos": len(r["casos"]), "comoDenunciado": r["comoDenunciado"]}
            for r in pat.get("reincidencia", [])
        ],
        "alertas": [a["texto"] for a in datos.get("alertas", [])],
    }


def firma(datos: dict[str, Any]) -> str:
    """Huella de las cifras del dashboard: si cambian (nuevo caso, documento, avance…), el resumen quedó viejo."""
    return hashlib.sha256(json.dumps(_indicadores(datos), sort_keys=True, default=str).encode()).hexdigest()


def obtener(user_id: str, filtros: dict[str, Any]) -> dict[str, Any] | None:
    try:
        raw = get_redis_binary_sync().get(_key(user_id, filtros))
    except Exception:  # noqa: BLE001
        logger.exception("No se pudo leer el resumen del dashboard")
        return None
    return json.loads(raw) if raw else None


def generar(user_id: str, filtros: dict[str, Any], datos: dict[str, Any]) -> dict[str, Any]:
    prompt = get_prompt("patrimonial.dashboard.resumen")
    contenido = (
        f"<filtros>\n{json.dumps(filtros, ensure_ascii=False, default=str)}\n</filtros>\n\n"
        f"<indicadores>\n{json.dumps(_indicadores(datos), ensure_ascii=False, default=str)}\n</indicadores>"
    )
    out = claude_client.generar_json(
        system=prompt.system, contenido=contenido, schema=SCHEMA, max_tokens=prompt.max_tokens, effort=prompt.effort
    )
    resumen = {
        **out,
        "generadoEn": datetime.now(timezone.utc).isoformat(),
        "promptVersion": prompt.version,
        "modelo": claude_client.modelo(),
        "firma": firma(datos),
    }
    try:
        get_redis_binary_sync().set(_key(user_id, filtros), json.dumps(resumen, ensure_ascii=False), ex=TTL_SECONDS)
    except Exception:  # noqa: BLE001
        logger.exception("No se pudo guardar el resumen del dashboard")
    return resumen
