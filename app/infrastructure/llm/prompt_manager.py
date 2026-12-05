"""Prompts desde CORE-UNYON con caché en memoria y respaldo estático."""

from __future__ import annotations

import logging
import threading
import time

import httpx

from app.config.settings import settings

logger = logging.getLogger(__name__)

RETRY_SECONDS = 30
_lock = threading.Lock()
_cache: dict[tuple[str, str, str | None], tuple[str, str]] = {}
_loaded_at = 0.0
_retry_after = 0.0


def enabled() -> bool:
    return bool(
        settings.APP_CORE_UNYON_PROMPTS_ENABLED
        and settings.APP_CORE_UNYON_API_URL
        and settings.APP_CORE_UNYON_API_KEY
    )


def _refresh() -> None:
    global _loaded_at
    res = httpx.get(
        f"{settings.APP_CORE_UNYON_API_URL.rstrip('/')}/api/v1/prompts/catalog",
        params={"app_key": settings.APP_CORE_UNYON_APP_KEY, "include_content": "true"},
        headers={"X-API-Key": settings.APP_CORE_UNYON_API_KEY},
        timeout=5,
    )
    res.raise_for_status()
    fresh = {
        # content = texto final compuesto; composed_version cambia si cambia cualquier pieza usada.
        (r["service_key"], r["prompt_key"], r["subprompt_key"]): (r["content"], str(r["composed_version"]))
        for r in res.json()
        if r.get("content") and r["is_active"] and r["app_is_active"] and r["service_is_active"]
    }
    _cache.clear()
    _cache.update(fresh)
    _loaded_at = time.monotonic()
    logger.info("CORE-UNYON: %s prompts cargados", len(fresh))


def lookup(service_key: str, prompt_key: str, subprompt_key: str | None = None) -> tuple[str, str] | None:
    """(contenido, versión) activos, o None para usar el respaldo estático."""
    global _retry_after
    if not enabled():
        return None
    ttl = settings.APP_CORE_UNYON_PROMPTS_TTL_SECONDS
    now = time.monotonic()
    if now - _loaded_at > ttl and now >= _retry_after:
        with _lock:
            if time.monotonic() - _loaded_at > ttl:
                try:
                    _refresh()
                except Exception:  # noqa: BLE001
                    _retry_after = time.monotonic() + RETRY_SECONDS
                    logger.warning("CORE-UNYON no disponible; se usan prompts en caché/estáticos", exc_info=True)
    return _cache.get((service_key, prompt_key, subprompt_key))
