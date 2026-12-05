"""Cálculo exacto sobre las hojas de cálculo de un caso o colaborador (herramienta del chat).

Las cifras las calcula el backend, no el modelo: el chat pide «suma IMPORTE de los archivos
'ajuste', agrupado por AUTORIZADOR» y aquí se filtra, agrupa y suma sobre TODAS las filas.

Las filas de cada archivo se leen del archivo original en GCS (no se usa el OCR) y se guardan como
`_tabla.json` junto al archivo, para no volver a leer el Excel en cada pregunta.
"""

from __future__ import annotations

import json
import logging
import posixpath
import unicodedata
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from supabase import Client

from app.infrastructure.extraction import spreadsheet
from app.infrastructure.repositories.supabase_document_repository import SupabaseDocumentRepository
from app.infrastructure.storage import gcs_client

logger = logging.getLogger(__name__)

VERSION_TABLA = 1
MAX_GRUPOS = 50
MAX_FILAS_RESPUESTA = 30
OPERACIONES = ("suma", "conteo", "promedio", "minimo", "maximo", "filas")
OPERADORES = ("igual", "distinto", "contiene", "no_contiene", "mayor", "menor", "mayor_igual", "menor_igual", "vacio", "no_vacio")


def _norm(texto: Any) -> str:
    t = unicodedata.normalize("NFKD", str(texto or "")).encode("ascii", "ignore").decode().lower()
    return " ".join(t.replace("_", " ").split())


def _nombre(row: dict[str, Any]) -> str:
    meta = row.get("metadata") if isinstance(row.get("metadata"), dict) else {}
    return str(meta.get("original_file_name") or row.get("document_name") or "documento")


def es_hoja(row: dict[str, Any]) -> bool:
    return spreadsheet.es_hoja_de_calculo(_nombre(row), str(row.get("mime_type") or ""))


def ruta_tabla(storage_path: str) -> str:
    return f"{posixpath.dirname(storage_path)}/_tabla.json"


def preparar(storage_path: str, data: bytes, filename: str, mime: str) -> int:
    """Lee las filas del archivo y guarda `_tabla.json`. Regresa el número de filas."""
    hojas = spreadsheet.leer_estructura(data, filename, mime)
    contenido = {"version": VERSION_TABLA, "archivo": filename, "hojas": hojas}
    gcs_client.overwrite_bytes(
        ruta_tabla(storage_path), json.dumps(contenido, ensure_ascii=False).encode("utf-8"), "application/json"
    )
    return sum(len(h["filas"]) for h in hojas)


def _cargar(row: dict[str, Any]) -> dict[str, Any] | None:
    storage_path = str(row.get("storage_path") or "")
    if not storage_path:
        return None
    try:
        guardada = json.loads(gcs_client.download_bytes(ruta_tabla(storage_path)))
        if guardada.get("version") == VERSION_TABLA:
            return guardada
    except Exception:  # noqa: BLE001 - aún no existe: se arma del original
        pass
    try:
        data = gcs_client.download_bytes(storage_path)
        preparar(storage_path, data, _nombre(row), str(row.get("mime_type") or ""))
        return json.loads(gcs_client.download_bytes(ruta_tabla(storage_path)))
    except Exception:  # noqa: BLE001
        logger.exception("No se pudo leer la hoja de cálculo %s", row.get("id"))
        return None


@dataclass
class TablasEntidad:
    """Hojas de cálculo de un caso o colaborador, cargadas al primer uso."""

    db: Client
    entity_type: str
    entity_id: str
    _tablas: list[dict[str, Any]] | None = field(default=None, init=False)

    def _documentos(self) -> list[dict[str, Any]]:
        repo = SupabaseDocumentRepository(self.db)
        rows = repo.list_by_case(self.entity_id) if self.entity_type == "caso" else repo.list_by_collaborator(self.entity_id)
        return [r for r in rows if es_hoja(r)]

    def tablas(self) -> list[dict[str, Any]]:
        if self._tablas is None:
            docs = self._documentos()
            with ThreadPoolExecutor(max_workers=8) as pool:
                cargadas = list(pool.map(_cargar, docs))
            self._tablas = [
                {**t, "documentId": str(d["id"]), "archivo": _nombre(d)} for d, t in zip(docs, cargadas) if t
            ]
        return self._tablas

    # -------------------------------------------------------------- consulta

    def consultar(self, entrada: dict[str, Any]) -> dict[str, Any]:
        """Ejecuta la consulta de la herramienta `consultar_tablas` y regresa un resultado verificable."""
        operacion = str(entrada.get("operacion") or "suma")
        if operacion not in OPERACIONES:
            return {"error": f"Operación no válida: {operacion}. Usa una de {', '.join(OPERACIONES)}."}
        columna = str(entrada.get("columna") or "").strip()
        agrupar = str(entrada.get("agrupar_por") or "").strip()
        filtro_archivo = _norm(entrada.get("archivos"))
        filtro_hoja = _norm(entrada.get("hoja"))
        filtros = [f for f in entrada.get("filtros") or [] if isinstance(f, dict)]
        limite = max(1, min(int(entrada.get("limite") or MAX_FILAS_RESPUESTA), MAX_GRUPOS))
        if operacion not in ("conteo", "filas") and not columna:
            return {"error": "Indica la columna numérica para la operación."}

        archivos_usados: list[str] = []
        sin_columna: list[str] = []
        valores_por_grupo: dict[str, list[float]] = defaultdict(list)
        conteo_por_grupo: dict[str, int] = defaultdict(int)
        filas_encontradas: list[dict[str, Any]] = []
        filas_total = 0
        no_numericos = 0

        hojas_repetidas: list[str] = []
        for t in self.tablas():
            if filtro_archivo and filtro_archivo not in _norm(t["archivo"]):
                continue
            uso_archivo = False
            repetidas = _hojas_repetidas(t.get("hojas") or [])
            for h in t.get("hojas") or []:
                if filtro_hoja and filtro_hoja not in _norm(h["hoja"]):
                    continue
                if h["hoja"] in repetidas:
                    hojas_repetidas.append(f"{t['archivo']} · {h['hoja']}")
                    continue
                idx = {_norm(c): i for i, c in enumerate(h["columnas"])}
                i_col = idx.get(_norm(columna)) if columna else None
                if columna and i_col is None and operacion not in ("conteo", "filas"):
                    sin_columna.append(f"{t['archivo']} · {h['hoja']}")
                    continue
                i_grupo = idx.get(_norm(agrupar)) if agrupar and _norm(agrupar) not in ("archivo", "hoja") else None
                if agrupar and i_grupo is None and _norm(agrupar) not in ("archivo", "hoja"):
                    sin_columna.append(f"{t['archivo']} · {h['hoja']} (sin columna «{agrupar}»)")
                    continue
                filtros_idx = []
                faltan = False
                for f in filtros:
                    i = idx.get(_norm(f.get("columna")))
                    if i is None:
                        faltan = True
                        break
                    filtros_idx.append((i, str(f.get("operador") or "igual"), f.get("valor")))
                if faltan:
                    sin_columna.append(f"{t['archivo']} · {h['hoja']} (sin columna del filtro)")
                    continue
                for n, valores in h["filas"]:
                    if not all(_cumple(valores[i] if i < len(valores) else "", op, v) for i, op, v in filtros_idx):
                        continue
                    filas_total += 1
                    uso_archivo = True
                    if _norm(agrupar) == "archivo":
                        grupo = t["archivo"]
                    elif _norm(agrupar) == "hoja":
                        grupo = f"{t['archivo']} · {h['hoja']}"
                    elif i_grupo is not None:
                        grupo = (valores[i_grupo] if i_grupo < len(valores) else "") or "(vacío)"
                    else:
                        grupo = "total"
                    conteo_por_grupo[grupo] += 1
                    if i_col is not None:
                        num = spreadsheet.numero(valores[i_col] if i_col < len(valores) else "")
                        if num is None:
                            no_numericos += 1
                        else:
                            valores_por_grupo[grupo].append(num)
                    if operacion == "filas" and len(filas_encontradas) < limite:
                        filas_encontradas.append(
                            {
                                "archivo": t["archivo"],
                                "hoja": h["hoja"],
                                "fila": n,
                                "datos": {c: valores[i] for i, c in enumerate(h["columnas"]) if i < len(valores) and valores[i]},
                            }
                        )
            if uso_archivo:
                archivos_usados.append(t["archivo"])

        resultado: dict[str, Any] = {
            "calculado_por": "la plataforma (backend), sobre todas las filas de los archivos",
            "operacion": operacion,
            "columna": columna or None,
            "filtros": filtros,
            "archivos_considerados": len(archivos_usados),
            "filas_consideradas": filas_total,
        }
        if len(archivos_usados) <= 60:
            resultado["archivos"] = archivos_usados
        if hojas_repetidas:
            resultado["hojas_omitidas_por_repetir_filas_de_otra_hoja"] = hojas_repetidas[:30]
        if sin_columna:
            resultado["omitidos_por_no_tener_la_columna"] = sin_columna[:30]
        if no_numericos:
            resultado["celdas_no_numericas_ignoradas"] = no_numericos
        if operacion == "filas":
            resultado["filas"] = filas_encontradas
            return resultado

        grupos = []
        for g in conteo_por_grupo:
            nums = valores_por_grupo.get(g, [])
            if operacion == "conteo":
                valor: float | None = conteo_por_grupo[g]
            elif not nums:
                valor = None
            elif operacion == "suma":
                valor = round(sum(nums), 2)
            elif operacion == "promedio":
                valor = round(sum(nums) / len(nums), 2)
            elif operacion == "minimo":
                valor = min(nums)
            else:
                valor = max(nums)
            grupos.append({"grupo": g, "valor": valor, "filas": conteo_por_grupo[g]})
        if agrupar:
            desc = entrada.get("orden") != "asc"
            grupos.sort(key=lambda x: (x["valor"] is None, -(x["valor"] or 0) if desc else (x["valor"] or 0)))
            resultado["agrupado_por"] = agrupar
            resultado["grupos"] = grupos[:limite]
            if len(grupos) > limite:
                resultado["grupos_no_mostrados"] = len(grupos) - limite
            if operacion in ("suma", "conteo"):
                resultado["total_general"] = round(sum(x["valor"] or 0 for x in grupos), 2)
        else:
            resultado["resultado"] = grupos[0]["valor"] if grupos else None
        return resultado

    def ficha(self) -> str:
        """Lista de hojas de cálculo con columnas y número de filas (va al contexto del chat)."""
        lineas = []
        for t in self.tablas():
            for h in t.get("hojas") or []:
                lineas.append(f"- {t['archivo']} · hoja «{h['hoja']}» · {len(h['filas'])} filas · columnas: {', '.join(h['columnas'])}")
        return "\n".join(lineas)


def _pares(columnas: list[str], valores: list[str]) -> frozenset[tuple[str, str]]:
    return frozenset((_norm(c), _norm(v)) for c, v in zip(columnas, valores) if _norm(v))


def _hojas_repetidas(hojas: list[dict[str, Any]]) -> set[str]:
    """Hojas cuyas filas ya están todas en una hoja anterior del mismo archivo (copias o recortes,
    p. ej. «Sheet2» idéntica a «Sheet1»): sumarlas contaría dos veces lo mismo."""
    repetidas: set[str] = set()
    vistas: list[frozenset[tuple[str, str]]] = []
    exactas: set[frozenset[tuple[str, str]]] = set()
    for h in hojas:
        filas = [_pares(h["columnas"], v) for _, v in h["filas"]]
        filas = [f for f in filas if f]
        if filas and vistas:
            if all(f in exactas for f in filas):
                repetidas.add(h["hoja"])
                continue
            # Recorte con menos columnas: cada fila contenida en alguna fila ya vista.
            if len(filas) <= 500 and all(any(f <= v for v in vistas) for f in filas):
                repetidas.add(h["hoja"])
                continue
        vistas.extend(filas)
        exactas.update(filas)
    return repetidas


def _fecha(texto: str) -> datetime | None:
    for patron in ("%d/%m/%Y %H:%M", "%d/%m/%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(texto.strip(), patron)
        except ValueError:
            continue
    return None


def _cumple(celda: str, operador: str, valor: Any) -> bool:
    celda_n, valor_n = _norm(celda), _norm(valor)
    if operador == "vacio":
        return not celda_n
    if operador == "no_vacio":
        return bool(celda_n)
    if operador == "contiene":
        return valor_n in celda_n
    if operador == "no_contiene":
        return valor_n not in celda_n
    if operador in ("igual", "distinto"):
        a, b = spreadsheet.numero(celda), spreadsheet.numero(valor)
        iguales = (a == b) if a is not None and b is not None else celda_n == valor_n
        return iguales if operador == "igual" else not iguales
    # Comparaciones: número, o fecha dd/mm/aaaa
    a, b = spreadsheet.numero(celda), spreadsheet.numero(valor)
    if a is None or b is None:
        fa, fb = _fecha(celda), _fecha(str(valor or ""))
        if fa is None or fb is None:
            return False
        a, b = fa.timestamp(), fb.timestamp()
    return {"mayor": a > b, "menor": a < b, "mayor_igual": a >= b, "menor_igual": a <= b}.get(operador, False)


HERRAMIENTA = {
    "name": "consultar_tablas",
    "description": (
        "Calcula de forma EXACTA sobre las filas de las hojas de cálculo (Excel/CSV) del expediente: suma, conteo, "
        "promedio, mínimo, máximo o listar filas, con filtros y agrupación. Úsala SIEMPRE que la respuesta dependa "
        "de cifras o filas de una hoja de cálculo; no sumes a mano. Puedes llamarla varias veces (p. ej. total y "
        "luego desglose). Las columnas disponibles están en <hojas_de_calculo>."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "operacion": {"type": "string", "enum": list(OPERACIONES), "description": "Qué calcular; 'filas' lista filas que cumplen los filtros."},
            "columna": {"type": "string", "description": "Columna numérica para suma/promedio/minimo/maximo (nombre exacto de la lista)."},
            "archivos": {"type": "string", "description": "Texto que debe contener el nombre del archivo (p. ej. 'ajuste', 'pedido octubre'); vacío = todos."},
            "hoja": {"type": "string", "description": "Texto que debe contener el nombre de la hoja; vacío = todas."},
            "filtros": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "columna": {"type": "string"},
                        "operador": {"type": "string", "enum": list(OPERADORES)},
                        "valor": {"type": "string", "description": "Número, texto o fecha dd/mm/aaaa."},
                    },
                    "required": ["columna", "operador", "valor"],
                },
            },
            "agrupar_por": {"type": "string", "description": "Columna para desglosar, o 'archivo' / 'hoja'; vacío = sin desglose."},
            "orden": {"type": "string", "enum": ["desc", "asc"], "description": "Orden de los grupos por valor (por defecto desc)."},
            "limite": {"type": "integer", "description": "Máximo de grupos o filas a devolver (1-50)."},
        },
        "required": ["operacion"],
    },
}
