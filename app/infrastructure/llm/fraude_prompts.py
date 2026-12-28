"""Prompts de Predicciones de fraude desde CORE-UNYON (app `predicciones_fraude`).

Sigue la política vigente de CORE-UNYON (docs/INTEGRACION_PROMPTS.md): se pide la versión activa
en cada uso, sin caché ni texto de respaldo. Si no se obtiene, la operación falla de forma visible.
Los textos viven en CORE-UNYON; la fuente versionada para darlos de alta está en
docs/core-unyon/fraude/prompts/ (scripts/core_unyon_sync_fraude.py).
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass

import httpx

from app.config.settings import settings

logger = logging.getLogger(__name__)

SERVICIO = "prediccion"
INTENTOS = 3


class PromptNoDisponible(RuntimeError):
    """No se pudo obtener el prompt activo de CORE-UNYON."""


@dataclass(frozen=True)
class PromptFraude:
    system: str
    version: str
    max_tokens: int
    effort: str | None


# prompt_key → (max_tokens, effort). El texto viene de CORE-UNYON; estos parámetros se quedan aquí.
PARAMETROS: dict[str, tuple[int, str | None]] = {
    "analisis_documento": (6000, "low"),
    "prediccion_riesgo": (12000, "medium"),
}

# Variantes de analisis_documento (subprompts en CORE-UNYON). "auto" = sin subprompt: la IA clasifica.
TIPOS_DOCUMENTO: dict[str, str] = {
    "auto": "Detectar automáticamente",
    "hoja_carga": "Hoja de carga / salida de almacén",
    "liquidacion": "Liquidación de ruta / corte",
    "devoluciones_mermas": "Devoluciones y mermas",
    "factura_entrega": "Facturas / remisiones de entrega",
    "inventario_ajustes": "Inventario, conteos y ajustes",
    "siniestro": "Siniestro / denuncia de robo",
    "gps_rutas": "GPS / bitácora de ruta",
    "asistencia": "Asistencia / checador",
    "expediente_personal": "Expediente de personal",
    "clima_denuncias": "Clima laboral / línea ética",
}


def configurado() -> bool:
    return bool(
        settings.APP_CORE_UNYON_API_URL and settings.APP_FRAUDE_CORE_UNYON_API_KEY and settings.APP_FRAUDE_CORE_UNYON_APP_KEY
    )


def _resolver(prompt_key: str, subprompt_key: str | None) -> tuple[str, str]:
    if not configurado():
        raise PromptNoDisponible(
            "Falta APP_CORE_UNYON_API_URL / APP_FRAUDE_CORE_UNYON_API_KEY: los prompts de fraude solo viven en CORE-UNYON"
        )
    params = {"app_key": settings.APP_FRAUDE_CORE_UNYON_APP_KEY, "service_key": SERVICIO, "prompt_key": prompt_key}
    if subprompt_key:
        params["subprompt_key"] = subprompt_key
    url = f"{settings.APP_CORE_UNYON_API_URL.rstrip('/')}/api/v1/prompts/resolve"
    ultimo = ""
    for intento in range(1, INTENTOS + 1):
        try:
            res = httpx.get(url, params=params, headers={"X-API-Key": settings.APP_FRAUDE_CORE_UNYON_API_KEY}, timeout=10)
        except httpx.HTTPError as exc:
            ultimo = type(exc).__name__
        else:
            if res.status_code == 200:
                data = res.json()
                if data.get("missing_refs"):
                    raise PromptNoDisponible(f"Al prompt {prompt_key} le faltan partes en CORE-UNYON: {data['missing_refs']}")
                if not data.get("content"):
                    raise PromptNoDisponible(f"El prompt {prompt_key} no tiene contenido activo en CORE-UNYON")
                return data["content"], str(data["composed_version"])
            if res.status_code in (401, 403, 404, 409):
                raise PromptNoDisponible(f"CORE-UNYON {res.status_code} en {prompt_key}/{subprompt_key or '-'}: {res.text[:200]}")
            ultimo = f"HTTP {res.status_code}"
        if intento < INTENTOS:
            time.sleep(intento)
    raise PromptNoDisponible(f"CORE-UNYON no disponible tras {INTENTOS} intentos ({ultimo})")


def obtener(prompt_key: str, subprompt_key: str | None = None) -> PromptFraude:
    max_tokens, effort = PARAMETROS[prompt_key]
    try:
        texto, version = _resolver(prompt_key, subprompt_key)
    except PromptNoDisponible:
        logger.exception("Prompt de fraude no disponible: %s/%s", prompt_key, subprompt_key)
        raise
    return PromptFraude(system=texto, version=f"core-unyon.v{version}", max_tokens=max_tokens, effort=effort)
