"""Responsabilidad 3 de Claude: chat contextual (BD + RAG) con memoria en Redis y fuentes."""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator
from datetime import datetime, timezone
from typing import Any

from supabase import Client

from app.config.settings import settings
from app.application import plan_trabajo_service
from app.application.ai import actividades_service, lienzo_service
from app.application.ai.context_builder import ContextoIA
from app.application.ai.documentos_contexto import DocumentosCompletos
from app.application.ai.tablas_service import HERRAMIENTA as HERRAMIENTA_TABLAS
from app.application.ai.tablas_service import TablasEntidad
from app.infrastructure.cache.redis_client import get_redis_binary_sync
from app.infrastructure.llm import claude_client
from app.infrastructure.llm.prompts import get_prompt
from app.infrastructure.rag import core_unyon
from app.infrastructure.rag.retrieval import format_context
from app.infrastructure.repositories.supabase_caso_repository import SupabaseCasoRepository
from app.infrastructure.repositories.supabase_cierre_repository import SupabaseCierreRepository

logger = logging.getLogger(__name__)

MAX_MENSAJES = 20
TURNOS_EN_PROMPT = 12
TTL_SECONDS = 60 * 60 * 24 * 7


def _key(entity_type: str, entity_id: str, user_id: str) -> str:
    return f"{settings.APP_SLUG}:chat:{entity_type}:{entity_id}:{user_id}"


def _sse(evento: dict[str, Any]) -> str:
    return f"data: {json.dumps(evento, ensure_ascii=False)}\n\n"


def historial(entity_type: str, entity_id: str, user_id: str) -> list[dict[str, Any]]:
    raw = get_redis_binary_sync().lrange(_key(entity_type, entity_id, user_id), 0, -1)
    return [json.loads(x) for x in raw]


def limpiar(entity_type: str, entity_id: str, user_id: str) -> None:
    get_redis_binary_sync().delete(_key(entity_type, entity_id, user_id))


def _guardar(ctx: ContextoIA, user_id: str, mensajes: list[dict[str, Any]]) -> None:
    key = _key(ctx.entity_type, ctx.entity_id, user_id)
    pipe = get_redis_binary_sync().pipeline()
    for m in mensajes:
        pipe.rpush(key, json.dumps(m, ensure_ascii=False))
    pipe.ltrim(key, -MAX_MENSAJES, -1)
    pipe.expire(key, TTL_SECONDS)
    pipe.execute()


def contexto_caso(db: Client, ctx: ContextoIA) -> str:
    """Lo capturado en Planeación, Análisis y Cierre, para que el chat responda sobre todo el caso."""
    case_id = ctx.entity_id
    partes: list[str] = []
    try:
        participantes = SupabaseCasoRepository(db).list_participantes(case_id)
        partes.append(plan_trabajo_service.resumen_para_ia(db, case_id, participantes))
    except Exception:  # noqa: BLE001
        logger.exception("Chat: no se pudo leer plan/entrevistas del caso %s", case_id)
    try:
        partes.append(actividades_service.aceptado(db, case_id))
    except Exception:  # noqa: BLE001
        logger.exception("Chat: no se pudieron leer las propuestas decididas del caso %s", case_id)
    try:
        repo = SupabaseCierreRepository(db)
        cierre = repo.get_closure(case_id) or {}
        lineas = [
            f"{etiqueta}: {cierre[campo]}"
            for campo, etiqueta in (
                ("investigated_topic", "Tema investigado"),
                ("maturity", "Madurez"),
                ("identified_topic", "Tema identificado"),
                ("conclusion", "Conclusión"),
                ("consequence", "Consecuencia"),
            )
            if cierre.get(campo)
        ]
        lineas += [
            f"- Plan de acción: {a.get('activity') or a.get('action_type')} · {a.get('responsible') or 'sin responsable'}"
            f" · compromiso {a.get('due_date') or 'sin fecha'} · {a.get('status')}"
            for a in repo.list_actions(case_id)
        ]
        if lineas:
            partes.append("<cierre_del_caso>\n" + "\n".join(lineas) + "\n</cierre_del_caso>")
    except Exception:  # noqa: BLE001
        logger.exception("Chat: no se pudo leer el cierre del caso %s", case_id)
    lienzo = lienzo_service.obtener(ctx) or {}
    hipotesis = [
        f"- {h.get('id')} {h.get('tema')}: {h.get('enunciado')} ({h.get('sustento')}% sustentada)"
        for h in lienzo.get("hipotesis") or []
    ]
    if hipotesis:
        partes.append("<lineas_de_investigacion>\n" + "\n".join(hipotesis) + "\n</lineas_de_investigacion>")
    return "\n\n".join(p for p in partes if p)


FORMATO_RESPUESTA = """
Formato de tus respuestas (el investigador las lee en un chat angosto):
- Empieza con la respuesta directa en 1 o 2 líneas; si es una cifra, la cifra en negritas.
- Después, como máximo 3 viñetas cortas con lo indispensable (de dónde sale, qué incluye).
- Una sola salvedad, solo si cambia la lectura del dato, en una línea.
- No pidas disculpas ni corrijas respuestas anteriores salvo que el usuario lo pida; responde la pregunta actual.
- No repitas la pregunta, no agregues introducciones ni cierres; ofrece el detalle en una frase final solo si hay más.
- Máximo ~120 palabras salvo que pidan detalle, tabla o desglose."""

INSTRUCCION_DOCUMENTOS = """
<documentos_del_expediente> trae el TEXTO COMPLETO de los documentos de texto ya leídos (denuncias, actas,
correos, declaraciones, reportes en PDF o imagen). Es tu fuente principal: búscalo ahí antes de decir que algo
no consta, y cita el archivo entre corchetes con su nombre exacto, p. ej. [Inv a rutas Ago`26.pdf].
Si un documento aparece en la lista de omitidos, solo tienes fragmentos de él: dilo."""

INSTRUCCION_TABLAS = """
<hojas_de_calculo> lista las hojas de cálculo (Excel/CSV) del expediente con sus columnas y número de filas.
Su contenido NO está en el texto: para cualquier cifra, total, conteo, filtro o fila de una hoja de cálculo usa
la herramienta consultar_tablas, que calcula de forma exacta sobre todas las filas. Nunca sumes a mano.
- Usa los nombres de columna tal como aparecen en la lista. Si la pregunta es amplia ("total de los ajustes"),
  filtra por nombre de archivo (archivos="ajuste") y, si sirve, agrupa por "archivo" o por una columna.
- En la respuesta da la cifra y, en una línea, de dónde sale: «Calculado por la plataforma: suma de IMPORTE en 43
  archivos (12,480 filas)». Si la herramienta reporta archivos sin la columna, menciónalo en una línea."""


def responder(
    ctx: ContextoIA,
    user_id: str,
    pregunta: str,
    extra: str = "",
    documentos: DocumentosCompletos | None = None,
    tablas: TablasEntidad | None = None,
) -> Iterator[str]:
    """Genera eventos SSE: delta* → fuentes → done (o error)."""
    prompt = get_prompt(f"patrimonial.chat.{ctx.entity_type}")
    try:
        # El nombre de la entidad mejora la similitud en preguntas genéricas ("¿qué evidencia hay?").
        fragmentos = core_unyon.buscar(f"{ctx.nombre}: {pregunta}", ctx.filtros, 8)
    except Exception:  # noqa: BLE001
        logger.exception("Retrieval fallido para el chat de %s %s", ctx.entity_type, ctx.entity_id)
        fragmentos = []

    try:
        previos = historial(ctx.entity_type, ctx.entity_id, user_id)[-TURNOS_EN_PROMPT:]
    except Exception:  # noqa: BLE001
        logger.exception("No se pudo leer el historial del chat")
        previos = []
    if previos and previos[0].get("rol") != "user":
        previos = previos[1:]
    mensajes = [{"role": m["rol"], "content": m["contenido"]} for m in previos]
    mensajes.append(
        {
            "role": "user",
            "content": (
                f"<fragmentos_documentos>\n{format_context(fragmentos) or '(sin fragmentos relevantes)'}\n"
                f"</fragmentos_documentos>\n\nPregunta: {pregunta}"
            ),
        }
    )
    variable = f"<datos_estructurados>\n{ctx.texto}\n</datos_estructurados>"
    if extra:
        variable += f"\n\n<trabajo_de_la_investigacion>\n{extra}\n</trabajo_de_la_investigacion>"
    # Lo estable primero y con caché (instrucciones + documentos completos); los datos del caso, que
    # cambian más seguido, después. Así cada pregunta paga ~10% por los documentos ya cacheados.
    try:
        ficha_tablas = tablas.ficha() if tablas else ""
    except Exception:  # noqa: BLE001
        logger.exception("No se pudieron cargar las hojas de cálculo de %s %s", ctx.entity_type, ctx.entity_id)
        ficha_tablas = ""

    estable = f"{prompt.system}\n{FORMATO_RESPUESTA}"
    if documentos and documentos.texto:
        omitidos = (
            "\n<documentos_omitidos_por_tamano>\n" + "\n".join(f"- {n}" for n in documentos.omitidos) + "\n</documentos_omitidos_por_tamano>"
            if documentos.omitidos
            else ""
        )
        estable += f"\n{INSTRUCCION_DOCUMENTOS}\n\n<documentos_del_expediente>\n{documentos.texto}\n</documentos_del_expediente>{omitidos}"
    if ficha_tablas:
        estable += f"\n{INSTRUCCION_TABLAS}\n\n<hojas_de_calculo>\n{ficha_tablas}\n</hojas_de_calculo>"
    system: list[dict[str, Any]] = [
        {"type": "text", "text": estable, "cache_control": {"type": "ephemeral"}},
        {"type": "text", "text": variable},
    ]

    # Archivos que la herramienta usó, para mostrarlos como fuentes.
    usados: set[str] = set()

    def ejecutar(nombre: str, entrada: dict[str, Any]) -> dict[str, Any]:
        if nombre != "consultar_tablas" or tablas is None:
            return {"error": f"Herramienta desconocida: {nombre}"}
        salida = tablas.consultar(entrada)
        usados.update(salida.get("archivos") or [])
        return salida

    respuesta = ""
    try:
        if ficha_tablas:
            flujo = claude_client.stream_con_herramientas(
                system=system,
                mensajes=mensajes,
                max_tokens=prompt.max_tokens,
                herramientas=[HERRAMIENTA_TABLAS],
                ejecutar=ejecutar,
            )
        else:
            flujo = claude_client.stream_texto(system=system, mensajes=mensajes, max_tokens=prompt.max_tokens)
        for delta in flujo:
            respuesta += delta
            yield _sse({"type": "delta", "text": delta})
    except Exception:  # noqa: BLE001
        logger.exception("Claude falló en el chat de %s %s", ctx.entity_type, ctx.entity_id)
        yield _sse({"type": "error", "message": "No se pudo generar la respuesta. Intenta de nuevo."})
        return

    # Fuentes = documentos recuperados que la respuesta efectivamente cita.
    fuentes: dict[str, dict[str, str]] = {}
    for f in fragmentos:
        if f"[{f.filename}]" in respuesta:
            fuentes.setdefault(
                f.document_id,
                {"documentId": f.document_id, "filename": f.filename, "entityType": f.entity_type},
            )
    for d in (documentos.incluidos if documentos else []):
        if f"[{d['filename']}]" in respuesta:
            fuentes.setdefault(d["documentId"], {**d, "entityType": ctx.entity_type})
    if usados and tablas is not None:
        for t in tablas.tablas():
            if t["archivo"] in usados and len(fuentes) < 25:
                fuentes.setdefault(
                    t["documentId"], {"documentId": t["documentId"], "filename": t["archivo"], "entityType": ctx.entity_type}
                )
    lista_fuentes = list(fuentes.values())
    yield _sse({"type": "fuentes", "fuentes": lista_fuentes})

    ahora = datetime.now(timezone.utc).isoformat()
    try:
        _guardar(
            ctx,
            user_id,
            [
                {"rol": "user", "contenido": pregunta, "fecha": ahora},
                {"rol": "assistant", "contenido": respuesta, "fecha": ahora, "fuentes": lista_fuentes},
            ],
        )
    except Exception:  # noqa: BLE001
        logger.exception("No se pudo guardar el historial del chat")
    yield _sse({"type": "done"})
