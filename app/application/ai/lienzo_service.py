"""Lienzo de Análisis (pestaña Análisis): tablero de hipótesis, línea de tiempo por
persona, matriz de contradicciones, solidez de hechos, pendientes para cerrar y mapa
de vínculos.

Servicio NUEVO y autocontenido: reutiliza el context_builder, Claude, el RAG y Redis
ya existentes SIN modificarlos. Es solo lectura: se genera con IA, se cachea en Redis
y se vuelve a pedir con POST cuando el investigador quiere refrescarlo. El mapa de
vínculos es determinista (se arma de la BD, sin IA).
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from typing import Any

from supabase import Client

from app.config.settings import settings
from app.application.ai.context_builder import ContextoIA
from app.application.ai.planeacion_service import firma
from app.infrastructure.cache.redis_client import get_redis_binary_sync
from app.infrastructure.llm import claude_client
from app.infrastructure.llm.prompts import _REGLAS_BASE
from app.infrastructure.rag import core_unyon
from app.infrastructure.rag.retrieval import format_context
from app.infrastructure.repositories.supabase_caso_repository import SupabaseCasoRepository

logger = logging.getLogger(__name__)

CACHE_TTL_SECONDS = 60 * 60 * 24 * 30
PROMPT_VERSION = "lienzo.2026-11-26.1"  # pendientesCierre: "Listo" solo con evidencia (entrevistas, asignación)


# ------------------------------------------------------------ JSON schema helpers


def _obj(props: dict[str, Any]) -> dict[str, Any]:
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


def _arr(items: dict[str, Any]) -> dict[str, Any]:
    return {"type": "array", "items": items}


_S = {"type": "string"}
_I = {"type": "integer"}

SCHEMA_LIENZO = _obj({
    # Personas del caso: el modelo DEBE usar los id del roster que recibe.
    "personas": _arr(_obj({"id": _S, "nombre": _S, "rol": _S})),
    # Tablero de hipótesis.
    "hipotesis": _arr(_obj({
        "id": _S,            # "L1", "L2"...
        "tema": _S,          # "Represalia por las quejas"
        "enunciado": _S,     # la hipótesis en una frase
        "sustento": _I,      # 0-100, qué tanto la evidencia la respalda
        "aFavor": _arr(_S),
        "enContra": _arr(_S),
        "faltaProbar": _arr(_S),
    })),
    # Línea de tiempo por persona.
    "lineaTiempo": _arr(_obj({
        "fecha": _S,         # AAAA-MM-DD cuando conste; si es aproximada, texto
        "personaId": _S,     # referencia a personas[].id; "" si el evento no se vincula a una persona
        "tipo": {"type": "string", "enum": ["hecho", "doc", "decl"]},
        # Categoría del formato de Investigaciones (lámina "Timeline de hechos y diligencias").
        "categoria": {"type": "string", "enum": ["origen", "hecho", "evidencia", "quiebre", "efecto", "corte"]},
        "texto": _S,
        "fuente": _S,
    })),
    # Matriz de contradicciones: qué dice cada persona sobre cada hecho.
    "matrizContradicciones": _obj({
        "hechos": _arr(_S),
        "personaIds": _arr(_S),
        "valores": _arr(_arr({"type": "string", "enum": ["si", "no", "duda", "sin_dato"]})),
    }),
    # Solidez de cada hecho.
    "solidezHechos": _arr(_obj({
        "hecho": _S,
        "fuentesIndependientes": _I,
        "etiqueta": {"type": "string", "enum": ["Sólido", "Parcial", "Débil"]},
    })),
    # Qué falta para cerrar.
    "pendientesCierre": _arr(_obj({
        "titulo": _S,
        "nota": _S,
        "impacto": {"type": "string", "enum": ["Crítico", "Importante", "Listo"]},
    })),
})


SYSTEM_LIENZO = _REGLAS_BASE + """

Tarea: construye el "Lienzo de Análisis" del caso para que el investigador razone sobre la evidencia.
Devuelve SOLO el JSON del esquema. Reglas por bloque:
- personas: una por cada entrada de <personas_del_caso>. Copia su id EXACTAMENTE (lo usarás en personaId y personaIds).
- hipotesis: una por línea de investigación plausible ("L1", "L2"...). "sustento" (0-100) es qué tanto la evidencia la respalda,
  NO un juicio de culpabilidad. "aFavor"/"enContra" citan evidencia concreta; "faltaProbar" es lo que falta verificar.
- lineaTiempo: la cronología del CASO (no de una persona): eventos con fecha que consten en los datos o documentos, en
  orden cronológico. tipo="doc" si viene de un documento, "decl" si es una declaración o entrevista, "hecho" si es el
  suceso narrado. personaId: el id de la persona que el evento menciona o involucra de forma explícita (debe existir en
  personas); si el evento no se vincula a una persona concreta (p. ej. una auditoría, un registro o un faltante sin
  responsable identificado), usa "". Nunca asignes una persona solo para llenar el campo.
  categoria (formato de Investigaciones): "origen" el hecho inicial que da origen al caso; "hecho" un evento relevante
  (qué ocurrió, lugar, participantes); "evidencia" una corroboración (documento, registro o testimonio); "quiebre" un hito
  crítico (cambio de patrón, alcance o riesgo); "efecto" una consecuencia (impacto observable o respuesta); "corte" el
  último hecho validado (estado actual). Usa "origen" y "corte" una sola vez.
- matrizContradicciones: una fila por hecho en disputa; para cada persona usa "si" (lo afirma), "no" (lo niega),
  "duda" (no recuerda / es ambiguo), "sin_dato" (no declaró sobre ese hecho). "valores" es una matriz [hecho][persona].
- solidezHechos: por cada hecho clave, cuántas fuentes INDEPENDIENTES lo respaldan y una etiqueta (Sólido/Parcial/Débil).
- pendientesCierre: lo que falta para cerrar, ordenado por impacto (Crítico/Importante/Listo).
  "Listo" SOLO si <datos_estructurados> muestra que ya está hecho: una entrevista es Listo únicamente si en
  "## Entrevistas" esa persona aparece como "realizada"; la asignación es Listo únicamente si "Investigador" tiene
  un nombre (no "Sin asignar"). Si no consta, usa Crítico o Importante; nunca supongas que algo ya se hizo.
Si el contexto trae "Diferencias sin resolver" entre documentos y datos registrados, trátalas como hechos en disputa: inclúyelas en la matriz\n  (quién sostiene cada versión) y en la solidez de los hechos.\nNo inventes nombres, fechas ni fuentes: si un bloque no tiene sustento en la evidencia, devuélvelo como lista vacía."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _key(ctx: ContextoIA) -> str:
    return f"{settings.APP_SLUG}:lienzo:{ctx.entity_type}:{ctx.entity_id}"


def _roster(participantes: list[dict[str, Any]]) -> str:
    """Lista de personas con su id real para que Claude use los mismos id."""
    if not participantes:
        return "<personas_del_caso>\n(sin involucrados vinculados)\n</personas_del_caso>"
    lineas = [
        f"- id={p.get('collaborator_id')} · {p.get('nombre')} · {p.get('rol')}"
        + (" (principal)" if p.get("is_primary") else "")
        for p in participantes
    ]
    return "<personas_del_caso>\n" + "\n".join(lineas) + "\n</personas_del_caso>"


def _contenido(ctx: ContextoIA, participantes: list[dict[str, Any]]) -> tuple[str, list[dict[str, str]]]:
    consulta = (
        "hechos denunciados, declaraciones de cada persona, fechas y cronología, contradicciones entre "
        "versiones, evidencias que sustentan o no cada hecho y pendientes de la investigación"
    )
    try:
        fragmentos = core_unyon.buscar(f"{ctx.nombre}: {consulta}", ctx.filtros, 12)
    except Exception:  # noqa: BLE001
        logger.exception("Retrieval fallido para el lienzo del caso %s", ctx.entity_id)
        fragmentos = []
    fuentes: dict[str, dict[str, str]] = {}
    for f in fragmentos:
        fuentes.setdefault(f.document_id, {"documentId": f.document_id, "filename": f.filename})
    contenido = (
        f"{_roster(participantes)}\n\n"
        f"<datos_estructurados>\n{ctx.texto}\n</datos_estructurados>\n\n"
        f"<fragmentos_documentos>\n{format_context(fragmentos, max_chars=20000) or '(sin documentos indexados)'}\n"
        f"</fragmentos_documentos>"
    )
    return contenido, list(fuentes.values())


# ------------------------------------------------------------ IA (solo lectura, cacheado)


def corregir_pendientes(pendientes: list[dict[str, Any]], ctx: ContextoIA) -> list[dict[str, Any]]:
    """Red de seguridad sobre la IA: un pendiente no puede quedar "Listo" si los datos reales lo contradicen
    (p. ej. «Entrevistar al denunciante» con 0 entrevistas realizadas, o «Confirmar asignación» sin investigador)."""
    corregidos: list[dict[str, Any]] = []
    for p in pendientes:
        p = dict(p)
        texto = f"{p.get('titulo') or ''} {p.get('nota') or ''}".lower()
        if p.get("impacto") == "Listo":
            if "asign" in texto and not ctx.investigador_asignado:
                p["impacto"] = "Crítico"
                p["nota"] = "El caso aún no tiene investigador asignado."
            elif "entrevist" in texto and ctx.entrevistas_realizadas < ctx.entrevistas_por_hacer:
                p["impacto"] = "Importante"
                p["nota"] = (
                    f"Entrevistas realizadas: {ctx.entrevistas_realizadas} de {ctx.entrevistas_por_hacer}."
                )
        corregidos.append(p)
    return corregidos


def obtener(ctx: ContextoIA) -> dict[str, Any] | None:
    try:
        raw = get_redis_binary_sync().get(_key(ctx))
    except Exception:  # noqa: BLE001
        logger.exception("No se pudo leer el lienzo en caché")
        return None
    if not raw:
        return None
    lienzo = json.loads(raw)
    # También sobre lo guardado: el estado real pudo cambiar después de generarlo.
    lienzo["pendientesCierre"] = corregir_pendientes(lienzo.get("pendientesCierre") or [], ctx)
    return lienzo


def generar(ctx: ContextoIA, participantes: list[dict[str, Any]]) -> dict[str, Any]:
    contenido, fuentes = _contenido(ctx, participantes)
    descartadas = _hipotesis_descartadas(ctx)
    if descartadas:
        contenido += (
            "\n\n<hipotesis_descartadas_por_el_investigador>\n"
            + "\n".join(f"- {d}" for d in descartadas)
            + "\n</hipotesis_descartadas_por_el_investigador>\nNo vuelvas a proponer estas hipótesis."
        )
    out = claude_client.generar_json(
        system=SYSTEM_LIENZO,
        contenido=contenido,
        schema=SCHEMA_LIENZO,
        max_tokens=10000,
        effort="low",
    )
    descartadas_norm = {d.strip().lower() for d in descartadas}
    lienzo = {
        "personas": out.get("personas") or [],
        "hipotesis": [
            h for h in out.get("hipotesis") or [] if str(h.get("enunciado") or "").strip().lower() not in descartadas_norm
        ],
        "lineaTiempo": out.get("lineaTiempo") or [],
        "matrizContradicciones": out.get("matrizContradicciones")
        or {"hechos": [], "personaIds": [], "valores": []},
        "solidezHechos": out.get("solidezHechos") or [],
        "pendientesCierre": corregir_pendientes(out.get("pendientesCierre") or [], ctx),
        "fuentes": fuentes,
        "documentosTotal": ctx.documentos_total,
        "documentosIndexados": ctx.documentos_indexados,
        "documentosPendientes": ctx.documentos_pendientes,
        "generadoEn": _now(),
        "modelo": claude_client.modelo(),
        "promptVersion": PROMPT_VERSION,
        "firma": firma(ctx),
    }
    try:
        get_redis_binary_sync().set(_key(ctx), json.dumps(lienzo, ensure_ascii=False), ex=CACHE_TTL_SECONDS)
    except Exception:  # noqa: BLE001
        logger.exception("No se pudo guardar el lienzo en caché")
    return lienzo


def desactualizado(ctx: ContextoIA, lienzo: dict[str, Any] | None) -> bool:
    """True si el caso cambió desde que se generó (datos, involucrados, documentos…).
    Los lienzos anteriores a la firma cuentan como desactualizados."""
    # También cuando cambió el prompt (p. ej. las categorías del timeline del formato).
    return bool(lienzo) and (lienzo.get("firma") != firma(ctx) or lienzo.get("promptVersion") != PROMPT_VERSION)


def _descartadas_key(ctx: ContextoIA) -> str:
    return f"{_key(ctx)}:hipotesis_descartadas"


def _hipotesis_descartadas(ctx: ContextoIA) -> list[str]:
    try:
        raw = get_redis_binary_sync().lrange(_descartadas_key(ctx), 0, -1)
    except Exception:  # noqa: BLE001
        logger.exception("No se pudieron leer las hipótesis descartadas")
        return []
    return [x.decode() if isinstance(x, bytes) else x for x in raw]


def borrar_hipotesis(ctx: ContextoIA, hipotesis_id: str) -> dict[str, Any]:
    """Quita una hipótesis del tablero; al regenerar, la IA no la vuelve a proponer."""
    lienzo = obtener(ctx)
    hipotesis = next((h for h in (lienzo or {}).get("hipotesis") or [] if h.get("id") == hipotesis_id), None)
    if lienzo is None or hipotesis is None:
        raise LookupError("Hipótesis no encontrada")
    lienzo["hipotesis"] = [h for h in lienzo["hipotesis"] if h.get("id") != hipotesis_id]
    redis = get_redis_binary_sync()
    redis.set(_key(ctx), json.dumps(lienzo, ensure_ascii=False), ex=CACHE_TTL_SECONDS)
    enunciado = str(hipotesis.get("enunciado") or hipotesis.get("tema") or "").strip()
    if enunciado:
        redis.rpush(_descartadas_key(ctx), enunciado)
        redis.expire(_descartadas_key(ctx), CACHE_TTL_SECONDS)
    return lienzo


# ------------------------------------------------------------ Mapa de vínculos (determinista)


def red_vinculo(db: Client, case_id: str) -> dict[str, Any]:
    """Mapa de vínculos + antecedentes, armado desde la BD (sin IA).

    Reutiliza SupabaseCasoRepository.list_participantes (solo lectura) y consulta
    directamente collaborators / case_participants para área, jefe y casos previos.
    """
    repo = SupabaseCasoRepository(db)
    participantes = repo.list_participantes(case_id)
    collab_ids = [p["collaborator_id"] for p in participantes if p.get("collaborator_id")]

    perfiles: dict[str, dict[str, Any]] = {}
    if collab_ids:
        try:
            res = (
                db.table("collaborators")
                .select("id, area, supervisor_name, position_name")
                .in_("id", collab_ids)
                .execute()
            )
            perfiles = {str(r["id"]): r for r in res.data or []}
        except Exception:  # noqa: BLE001
            logger.exception("No se pudieron cargar perfiles para la red de vínculos %s", case_id)

    nombre_por_id = {p["collaborator_id"]: p["nombre"] for p in participantes}
    nodos = [
        {
            "id": p["collaborator_id"],
            "nombre": p["nombre"],
            "rol": p["rol"],
            "area": (perfiles.get(p["collaborator_id"], {}) or {}).get("area"),
            "puesto": (perfiles.get(p["collaborator_id"], {}) or {}).get("position_name"),
            "jefe": (perfiles.get(p["collaborator_id"], {}) or {}).get("supervisor_name"),
            "esPrincipal": bool(p.get("is_primary")),
        }
        for p in participantes
    ]

    aristas: list[dict[str, Any]] = []

    # reporta_a: si el jefe directo de una persona coincide por nombre con otra del caso.
    nombres = {p["nombre"].strip().lower(): p["collaborator_id"] for p in participantes if p.get("nombre")}
    for p in participantes:
        jefe = str((perfiles.get(p["collaborator_id"], {}) or {}).get("supervisor_name") or "").strip()
        destino = nombres.get(jefe.lower()) if jefe else None
        if destino and destino != p["collaborator_id"]:
            aristas.append(
                {"origen": p["collaborator_id"], "destino": destino, "tipo": "reporta_a", "detalle": jefe}
            )

    # mismo_area: pares de personas con la misma área.
    por_area: dict[str, list[str]] = {}
    for p in participantes:
        area = str((perfiles.get(p["collaborator_id"], {}) or {}).get("area") or "").strip()
        if area:
            por_area.setdefault(area.lower(), []).append(p["collaborator_id"])
    for area_ids in por_area.values():
        for i in range(len(area_ids)):
            for j in range(i + 1, len(area_ids)):
                aristas.append(
                    {"origen": area_ids[i], "destino": area_ids[j], "tipo": "mismo_area", "detalle": None}
                )

    antecedentes = _antecedentes(db, case_id, collab_ids, nombre_por_id)
    return {"nodos": nodos, "aristas": aristas, "antecedentes": antecedentes}


def _antecedentes(
    db: Client, case_id: str, collab_ids: list[str], nombre_por_id: dict[str, str]
) -> list[dict[str, Any]]:
    """Casos previos (distintos al actual) donde aparece cada involucrado."""
    if not collab_ids:
        return []
    try:
        parts = (
            db.table("case_participants")
            .select("case_id, collaborator_id, role_id")
            .in_("collaborator_id", collab_ids)
            .execute()
        ).data or []
    except Exception:  # noqa: BLE001
        logger.exception("No se pudieron cargar antecedentes para el caso %s", case_id)
        return []

    por_persona: dict[str, list[dict[str, Any]]] = {}
    case_ids: set[str] = set()
    role_ids: set[int] = set()
    for p in parts:
        cid = str(p.get("case_id") or "")
        collab = str(p.get("collaborator_id") or "")
        if not cid or not collab or cid == str(case_id):
            continue
        por_persona.setdefault(collab, []).append({"case_id": cid, "role_id": p.get("role_id")})
        case_ids.add(cid)
        if p.get("role_id") is not None:
            role_ids.add(int(p["role_id"]))

    if not case_ids:
        return []

    casos: dict[str, dict[str, Any]] = {}
    try:
        cres = (
            db.table("cases")
            .select("id, case_number, case_name, status")
            .in_("id", list(case_ids))
            .execute()
        )
        casos = {str(c["id"]): c for c in cres.data or []}
    except Exception:  # noqa: BLE001
        logger.exception("No se pudieron cargar los casos de antecedentes %s", case_id)

    roles: dict[int, str] = {}
    if role_ids:
        try:
            rres = (
                db.table("participant_roles")
                .select("id, name, code")
                .in_("id", list(role_ids))
                .execute()
            )
            roles = {int(r["id"]): r.get("name") or r.get("code") or "Participante" for r in rres.data or []}
        except Exception:  # noqa: BLE001
            roles = {}

    salida: list[dict[str, Any]] = []
    for collab, refs in por_persona.items():
        lista = []
        for ref in refs:
            caso = casos.get(ref["case_id"])
            if not caso:
                continue
            rid = ref.get("role_id")
            lista.append(
                {
                    "caseNumber": caso.get("case_number") or "",
                    "caseName": caso.get("case_name") or "",
                    "status": caso.get("status") or "",
                    "rol": roles.get(int(rid)) if rid is not None else "Participante",
                }
            )
        if lista:
            salida.append(
                {"collaboratorId": collab, "nombre": nombre_por_id.get(collab, ""), "casos": lista}
            )
    return salida
