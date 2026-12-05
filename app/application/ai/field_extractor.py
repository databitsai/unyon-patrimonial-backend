"""Responsabilidad 1 de Claude: extracción estructurada de campos desde el texto de un documento.

Antes de los campos, Claude clasifica la naturaleza del documento. Solo un documento que NARRA los
hechos (denuncia, acta, declaración) puede proponer datos del caso; un reporte periódico (auditoría,
inventario, kardex) trae fechas y lugares propios del reporte, no de los hechos denunciados.
"""

from __future__ import annotations

from typing import Any

from app.application.ai.field_catalog import PerfilEntidad
from app.infrastructure.llm import claude_client
from app.infrastructure.llm.prompts import get_prompt

MAX_DOC_CHARS = 60000
NATURALEZAS = ("narra_hechos", "reporte_periodico", "identificacion", "otro")


def extraer_campos(
    *,
    perfil: PerfilEntidad,
    nombre_entidad: str,
    valores_actuales: dict[str, Any],
    texto: str,
    filename: str,
    tipo_documento: str,
) -> dict[str, Any]:
    """{"naturaleza", "periodo", "campos": [{campo, valor, evidencia, confianza}]}"""
    prompt = get_prompt("patrimonial.field_extraction")
    columnas = [c.columna for c in perfil.campos if c.columna in valores_actuales]
    catalogo = "\n".join(
        f"- {c.columna} ({c.etiqueta}): {c.descripcion}. Valor actual: {valores_actuales.get(c.columna) or '(vacío)'}"
        for c in perfil.campos
        if c.columna in valores_actuales
    )
    contenido = (
        f"Entidad: {perfil.etiqueta} «{nombre_entidad}»\n"
        f"Nombre del archivo: {filename}\n"
        f"Tipo de documento en la plataforma: {tipo_documento}\n\n"
        f"<campos>\n{catalogo}\n</campos>\n\n"
        f"<documento>\n{texto[:MAX_DOC_CHARS]}\n</documento>"
    )
    schema = {
        "type": "object",
        "properties": {
            "naturaleza": {"type": "string", "enum": list(NATURALEZAS)},
            "periodo": {"type": "string"},
            "campos": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "campo": {"type": "string", "enum": columnas},
                        "valor": {"type": "string"},
                        "evidencia": {"type": "string"},
                        "confianza": {"type": "string", "enum": ["alta", "media", "baja"]},
                    },
                    "required": ["campo", "valor", "evidencia", "confianza"],
                    "additionalProperties": False,
                },
            },
        },
        "required": ["naturaleza", "periodo", "campos"],
        "additionalProperties": False,
    }
    salida = claude_client.generar_json(
        system=prompt.system,
        contenido=contenido,
        schema=schema,
        max_tokens=prompt.max_tokens,
        effort=prompt.effort,
    )
    validas = set(columnas)
    naturaleza = salida.get("naturaleza")
    return {
        # Si el prompt de CORE es anterior y no clasifica, se trata como "otro" (no narra hechos).
        "naturaleza": naturaleza if naturaleza in NATURALEZAS else "otro",
        "periodo": str(salida.get("periodo") or "").strip(),
        "campos": [
            {k: str(v) for k, v in item.items()}
            for item in salida.get("campos") or []
            if isinstance(item, dict) and item.get("campo") in validas
        ],
    }
