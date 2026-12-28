"""Predicciones de fraude por faltantes (prompts en CORE-UNYON, app `predicciones_fraude`, servicio `prediccion`).

Dos pasos, ambos en segundo plano con el JWT del usuario:
1. Cada documento: archivo → texto (OCR / hoja de cálculo) → analisis_documento[/tipo] → JSON por documento.
2. El expediente: análisis de todos los documentos → prediccion_riesgo → score, tipologías, señales y pasos.
El paso 2 recibe los análisis ya estructurados, no el texto completo, para cruzar muchos documentos.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from typing import Any

from app.config.settings import settings
from app.infrastructure.database.supabase_client import get_user_client
from app.infrastructure.extraction.text_extractor import extract_text
from app.infrastructure.llm import claude_client, fraude_prompts
from app.infrastructure.repositories.supabase_fraude_repository import SupabaseFraudeRepository
from app.infrastructure.storage import gcs_client

logger = logging.getLogger(__name__)

TIPOS_DETECTABLES = [t for t in fraude_prompts.TIPOS_DOCUMENTO if t != "auto"] + ["otro"]
# Sin estos tipos no se puede medir el inventario: la predicción queda con confianza baja.
TIPOS_INVENTARIO = {"hoja_carga", "liquidacion", "devoluciones_mermas", "inventario_ajustes", "factura_entrega"}
NIVELES = ((75, "critico"), (50, "alto"), (25, "medio"), (0, "bajo"))

_S = {"type": "string"}
_LS = {"type": "array", "items": _S}
_FUERZA = {"type": "string", "enum": ["alta", "media", "baja"]}


def _obj(props: dict[str, Any]) -> dict[str, Any]:
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


def _lista(props: dict[str, Any]) -> dict[str, Any]:
    return {"type": "array", "items": _obj(props)}


SCHEMA_DOCUMENTO = _obj({
    "tipo_documento": {"type": "string", "enum": TIPOS_DETECTABLES},
    "periodo": _S,
    "resumen": _S,
    "entidades": _obj({
        "rutas": _LS, "unidades": _LS, "skus": _LS, "lugares": _LS,
        "personas": _lista({"referencia": _S, "rol": _S}),
    }),
    "cifras": _lista({"concepto": _S, "valor": _S, "unidad": _S, "fecha": _S, "evidencia": _S}),
    "hechos": _lista({"fecha": _S, "hora": _S, "descripcion": _S, "evidencia": _S}),
    "senales": _lista({"codigo": _S, "descripcion": _S, "evidencia": _S, "fuerza": _FUERZA}),
    "inconsistencias": _lista({"descripcion": _S, "evidencia": _S}),
    "datos_para_cruce": _lista({"dato": _S, "valor": _S, "cruzar_con": _S}),
    "calidad": _obj({"legibilidad": _FUERZA, "completo": {"type": "boolean"}, "observaciones": _S}),
    "instrucciones_sospechosas": _S,
})

SCHEMA_PREDICCION = _obj({
    "score": {"type": "integer"},
    "nivel": {"type": "string", "enum": ["bajo", "medio", "alto", "critico"]},
    "confianza": _FUERZA,
    "titular": _S,
    "resumen": _S,
    "hipotesis": _lista({
        "tipo": {"type": "string", "enum": ["fraude", "negligencia", "error", "no_concluyente"]},
        "peso": {"type": "integer"},
        "fundamento": _S,
    }),
    "tipologias": _lista({"codigo": _S, "nombre": _S, "probabilidad": _FUERZA, "evidencia": _LS, "documentos": _LS}),
    "senales": _lista({"codigo": _S, "descripcion": _S, "documentos": _LS, "evidencia": _S, "fuerza": _FUERZA}),
    "diamante": _obj({"presion": _S, "oportunidad": _S, "racionalizacion": _S, "capacidad": _S}),
    "cruces": _lista({
        "descripcion": _S,
        "resultado": {"type": "string", "enum": ["consistente", "inconsistente", "no_verificable"]},
        "documentos": _LS,
    }),
    "linea_tiempo": _lista({"fecha": _S, "evento": _S, "documento": _S}),
    "datos_faltantes": _lista({"dato": _S, "por_que": _S, "fuente": _S}),
    "siguientes_pasos": _lista({
        "accion": _S, "prioridad": _FUERZA, "responsable": _S, "plazo_dias": {"type": "integer"},
    }),
    "preguntas_entrevista": _lista({"rol": _S, "pregunta": _S, "objetivo": _S}),
    "limitaciones": _LS,
})


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _atributo(valor: str) -> str:
    return valor.replace('"', "'").replace("<", "").replace(">", "")


def _contexto(analisis: dict[str, Any]) -> str:
    return (
        f"<contexto_caso>\nExpediente: {analisis.get('name') or ''}\n"
        f"Lo que sabe el investigador: {analisis.get('context') or 'Sin contexto adicional.'}\n</contexto_caso>"
    )


# ------------------------------------------------------------------------------- paso 1
def procesar_documentos(token: str, analysis_id: str, document_ids: list[str]) -> None:
    db = get_user_client(token)
    repo = SupabaseFraudeRepository(db)
    analisis = repo.obtener(analysis_id, con_resultado=False)
    if not analisis:
        logger.warning("Expediente de fraude %s no encontrado", analysis_id)
        return
    for document_id in document_ids:
        _procesar_documento(repo, analisis, document_id)


def _procesar_documento(repo: SupabaseFraudeRepository, analisis: dict[str, Any], document_id: str) -> None:
    try:
        doc = repo.documento(document_id)
        if not doc:
            return
        repo.actualizar_documento(document_id, {"status": "procesando", "error": None})
        cambios = _analizar_documento(analisis, doc)
    except Exception as exc:  # noqa: BLE001
        logger.exception("No se pudo analizar el documento de fraude %s", document_id)
        cambios = {"status": "error", "error": str(exc)[:500]}
    try:
        repo.actualizar_documento(document_id, cambios)
    except Exception:  # noqa: BLE001
        logger.exception("No se pudo guardar el análisis del documento %s", document_id)


def _analizar_documento(analisis: dict[str, Any], doc: dict[str, Any]) -> dict[str, Any]:
    data = gcs_client.download_bytes(doc["storage_path"])
    tipo = doc.get("declared_type") or "auto"
    pista = fraude_prompts.TIPOS_DOCUMENTO.get(tipo, "Documento de un expediente de faltantes de inventario")
    extraido = extract_text(data, doc.get("mime_type") or "", doc["file_name"], pista)
    if not extraido.supported:
        return {"status": "no_soportado", "error": "Formato no soportado: usa PDF, imagen, texto o una hoja de cálculo"}
    texto = extraido.text.strip()
    if extraido.resumen:
        texto = f"Resumen calculado de la tabla:\n{extraido.resumen}\n\nFilas:\n{texto}"
    limite = settings.APP_FRAUDE_MAX_CARACTERES_DOC
    truncado = len(texto) > limite

    prompt = fraude_prompts.obtener("analisis_documento", None if tipo == "auto" else tipo)
    marca_truncado = ' truncado="si"' if truncado else ""
    contenido = (
        f"{_contexto(analisis)}\n\n"
        f'<documento nombre="{_atributo(doc["file_name"])}" tipo_declarado="{tipo}" motor="{extraido.engine}"'
        f"{marca_truncado}>\n{texto[:limite]}\n</documento>"
    )
    salida = claude_client.generar_json(
        system=prompt.system, contenido=contenido, schema=SCHEMA_DOCUMENTO,
        max_tokens=prompt.max_tokens, effort=prompt.effort,
    )
    return {
        "status": "listo",
        "error": None,
        "detected_type": salida.get("tipo_documento"),
        "analysis": salida,
        "text_chars": len(texto),
        "text_truncated": truncado,
        "ocr_engine": extraido.engine,
        "prompt_version": prompt.version,
    }


# ------------------------------------------------------------------------------- paso 2
def nivel_por_score(score: int) -> str:
    return next(nivel for minimo, nivel in NIVELES if score >= minimo)


def _cobertura(documentos: list[dict[str, Any]]) -> str:
    presentes = sorted({d.get("detected_type") or d.get("declared_type") or "otro" for d in documentos})
    faltan = [t for t in TIPOS_DETECTABLES if t not in presentes and t != "otro"]
    nombres = fraude_prompts.TIPOS_DOCUMENTO
    return (
        "<cobertura>\n"
        f"Documentos analizados: {len(documentos)}\n"
        f"Tipos presentes: {', '.join(nombres.get(t, t) for t in presentes) or 'ninguno'}\n"
        f"Tipos ausentes: {', '.join(nombres.get(t, t) for t in faltan) or 'ninguno'}\n"
        f"Hay datos para medir inventario: {'sí' if TIPOS_INVENTARIO & set(presentes) else 'no'}\n"
        "</cobertura>"
    )


def predecir(token: str, analysis_id: str) -> None:
    db = get_user_client(token)
    repo = SupabaseFraudeRepository(db)
    try:
        analisis = repo.obtener(analysis_id, con_resultado=False)
        if not analisis:
            return
        documentos = [d for d in repo.documentos(analysis_id) if d.get("status") == "listo" and d.get("analysis")]
        if not documentos:
            raise RuntimeError("No hay documentos analizados en el expediente")
        prompt = fraude_prompts.obtener("prediccion_riesgo")
        bloques = "\n".join(
            f'<documento nombre="{_atributo(d["file_name"])}">\n'
            f"{json.dumps(d['analysis'], ensure_ascii=False)}\n</documento>"
            for d in documentos
        )
        contenido = f"{_contexto(analisis)}\n\n{_cobertura(documentos)}\n\n<documentos>\n{bloques}\n</documentos>"
        salida = claude_client.generar_json(
            system=prompt.system, contenido=contenido, schema=SCHEMA_PREDICCION,
            max_tokens=prompt.max_tokens, effort=prompt.effort,
        )
        score = max(0, min(100, int(salida.get("score") or 0)))
        salida["score"] = score
        salida["nivel"] = nivel_por_score(score)
        salida["documentos_usados"] = [d["file_name"] for d in documentos]
        cambios = {
            "status": "lista",
            "score": score,
            "level": salida["nivel"],
            "result": salida,
            "error": None,
            "prompt_version": prompt.version,
            "model": claude_client.modelo(),
            "predicted_at": _now(),
        }
    except Exception as exc:  # noqa: BLE001
        logger.exception("No se pudo generar la predicción del expediente %s", analysis_id)
        cambios = {"status": "error", "error": str(exc)[:500]}
    try:
        repo.actualizar(analysis_id, cambios)
    except Exception:  # noqa: BLE001
        logger.exception("No se pudo guardar la predicción del expediente %s", analysis_id)
