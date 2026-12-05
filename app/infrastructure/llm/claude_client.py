"""Cliente de Claude (API directa de Anthropic)."""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator
from typing import Any

import anthropic

from app.config.settings import settings

logger = logging.getLogger(__name__)

_client: anthropic.Anthropic | None = None


class ClaudeNoConfigurado(RuntimeError):
    pass


def configurado() -> bool:
    return bool(settings.APP_ANTHROPIC_API_KEY.strip())


def _get_client() -> anthropic.Anthropic:
    global _client
    if not configurado():
        raise ClaudeNoConfigurado("APP_ANTHROPIC_API_KEY no está configurada")
    if _client is None:
        _client = anthropic.Anthropic(api_key=settings.APP_ANTHROPIC_API_KEY, timeout=120)
    return _client


def _output_config(effort: str | None, schema: dict[str, Any] | None = None) -> dict[str, Any] | None:
    config: dict[str, Any] = {}
    if effort:
        config["effort"] = effort
    if schema:
        config["format"] = {"type": "json_schema", "schema": schema}
    return config or None


def _texto(res: Any) -> str:
    if getattr(res, "stop_reason", None) == "max_tokens":
        logger.warning("Respuesta de Claude truncada por max_tokens")
    return "".join(b.text for b in res.content if b.type == "text").strip()


def generar_json(
    *,
    system: str,
    contenido: str,
    schema: dict[str, Any],
    max_tokens: int = 2500,
    effort: str | None = None,
) -> dict[str, Any]:
    """Salida estructurada (structured outputs) validada contra `schema`."""
    extra: dict[str, Any] = {}
    config = _output_config(effort, schema)
    if config:
        extra["output_config"] = config
    res = _get_client().messages.create(
        model=settings.APP_CLAUDE_MODEL,
        max_tokens=max_tokens,
        system=system,
        messages=[{"role": "user", "content": contenido}],
        **extra,
    )
    texto = _texto(res)
    try:
        return json.loads(texto)
    except json.JSONDecodeError as exc:
        raise RuntimeError("Claude no devolvió un JSON válido") from exc


def generar_texto(
    *, system: str, contenido: str, max_tokens: int = 800, effort: str | None = None
) -> str:
    extra: dict[str, Any] = {}
    config = _output_config(effort)
    if config:
        extra["output_config"] = config
    res = _get_client().messages.create(
        model=settings.APP_CLAUDE_MODEL,
        max_tokens=max_tokens,
        system=system,
        messages=[{"role": "user", "content": contenido}],
        **extra,
    )
    return _texto(res)


def modelo() -> str:
    return settings.APP_CLAUDE_MODEL


MAX_VUELTAS_HERRAMIENTAS = 6


def stream_con_herramientas(
    *,
    system: str | list[dict[str, Any]],
    mensajes: list[dict[str, Any]],
    max_tokens: int,
    herramientas: list[dict[str, Any]],
    ejecutar: Any,
) -> Iterator[str]:
    """Streaming con ciclo de herramientas del cliente: transmite el texto y, cuando Claude pide una
    herramienta, ejecuta `ejecutar(nombre, entrada) -> dict` y continúa hasta la respuesta final."""
    conversacion = list(mensajes)
    for _ in range(MAX_VUELTAS_HERRAMIENTAS):
        with _get_client().messages.stream(
            model=settings.APP_CLAUDE_MODEL,
            max_tokens=max_tokens,
            system=system,
            messages=conversacion,
            tools=herramientas,
        ) as stream:
            yield from stream.text_stream
            final = stream.get_final_message()
        if final.stop_reason != "tool_use":
            if final.stop_reason == "max_tokens":
                logger.warning("Respuesta del chat truncada por max_tokens")
            return
        # Se regresa el contenido completo del asistente (incluye bloques de razonamiento y tool_use).
        conversacion.append({"role": "assistant", "content": final.content})
        resultados = []
        for bloque in final.content:
            if bloque.type != "tool_use":
                continue
            try:
                salida = ejecutar(bloque.name, bloque.input if isinstance(bloque.input, dict) else {})
                resultados.append(
                    {"type": "tool_result", "tool_use_id": bloque.id, "content": json.dumps(salida, ensure_ascii=False)}
                )
            except Exception as exc:  # noqa: BLE001
                logger.exception("Falló la herramienta %s", bloque.name)
                resultados.append(
                    {"type": "tool_result", "tool_use_id": bloque.id, "content": f"Error: {exc}", "is_error": True}
                )
        conversacion.append({"role": "user", "content": resultados})
    logger.warning("El chat alcanzó el máximo de vueltas de herramientas")


def stream_texto(
    *, system: str | list[dict[str, Any]], mensajes: list[dict[str, str]], max_tokens: int = 1500
) -> Iterator[str]:
    """`system` puede ser texto o bloques (para marcar con cache_control la parte estable)."""
    with _get_client().messages.stream(
        model=settings.APP_CLAUDE_MODEL,
        max_tokens=max_tokens,
        system=system,
        messages=mensajes,
    ) as stream:
        yield from stream.text_stream
