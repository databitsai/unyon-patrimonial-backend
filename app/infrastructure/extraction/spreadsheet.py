"""Lectura de hojas de cálculo (xlsx/xlsm/xltx, xls, ods, csv/tsv) para la IA y el RAG.

Cada fila se convierte en un registro que se entiende solo ("Encabezado: valor · …") y las filas
se agrupan en bloques que repiten archivo, hoja y encabezados, para que cualquier fragmento que
recupere el RAG tenga contexto. Además se arma un resumen calculado por hoja (filas, columnas,
sumas, mínimos y máximos, valores frecuentes, negativos) que llega a todos los servicios de IA:
la búsqueda por similitud no sirve para preguntas de totales.
"""

from __future__ import annotations

import csv
import io
import re
import zipfile
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, time
from typing import Any

MAX_FILAS = 5000  # filas leídas en total (todas las hojas)
FILAS_POR_BLOQUE = 25
MAX_CARACTERES_BLOQUE = 3000
MAX_COLUMNAS = 60
EXTENSIONES = (".xlsx", ".xlsm", ".xltx", ".xltm", ".xls", ".ods", ".csv", ".tsv")
MIMES = (
    "application/vnd.openxmlformats-officedocument.spreadsheetml",
    "application/vnd.ms-excel",
    "application/vnd.oasis.opendocument.spreadsheet",
    "text/csv",
    "text/tab-separated-values",
)


@dataclass
class Hoja:
    nombre: str
    filas: list[list[Any]]  # incluye la fila de encabezados si se detectó


@dataclass
class Tabla:
    texto: str
    bloques: list[str]
    resumen: str
    hojas: int
    filas: int
    truncado: bool = False
    avisos: list[str] = field(default_factory=list)


def es_hoja_de_calculo(filename: str, content_type: str) -> bool:
    nombre = (filename or "").lower()
    ct = (content_type or "").lower()
    return nombre.endswith(EXTENSIONES) or any(ct.startswith(m) for m in MIMES)


# ------------------------------------------------------------------ lectores


def _leer_openpyxl(data: bytes) -> list[Hoja]:
    import openpyxl

    libro = openpyxl.load_workbook(io.BytesIO(data), data_only=True)  # data_only: valor calculado, no la fórmula
    hojas = []
    for ws in libro.worksheets:
        if ws.sheet_state != "visible":
            continue
        filas = [list(r) for r in ws.iter_rows(values_only=True)]
        # Celdas combinadas: el valor de la esquina se repite en todo el rango.
        for rango in ws.merged_cells.ranges:
            valor = ws.cell(rango.min_row, rango.min_col).value
            for r in range(rango.min_row, min(rango.max_row, len(filas)) + 1):
                fila = filas[r - 1]
                for c in range(rango.min_col, rango.max_col + 1):
                    if c - 1 < len(fila):
                        fila[c - 1] = valor
        hojas.append(Hoja(ws.title, filas))
    return hojas


def _leer_xls(data: bytes) -> list[Hoja]:
    import xlrd

    libro = xlrd.open_workbook(file_contents=data)
    hojas = []
    for sh in libro.sheets():
        if getattr(sh, "visibility", 0) != 0:
            continue
        filas = []
        for r in range(sh.nrows):
            fila = []
            for c in range(sh.ncols):
                celda = sh.cell(r, c)
                if celda.ctype == xlrd.XL_CELL_DATE:
                    try:
                        fila.append(xlrd.xldate_as_datetime(celda.value, libro.datemode))
                    except Exception:  # noqa: BLE001
                        fila.append(celda.value)
                elif celda.ctype == xlrd.XL_CELL_BOOLEAN:
                    fila.append(bool(celda.value))
                elif celda.ctype in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK, xlrd.XL_CELL_ERROR):
                    fila.append(None)
                else:
                    fila.append(celda.value)
            filas.append(fila)
        hojas.append(Hoja(sh.name, filas))
    return hojas


_ODS = {
    "table": "urn:oasis:names:tc:opendocument:xmlns:table:1.0",
    "office": "urn:oasis:names:tc:opendocument:xmlns:office:1.0",
    "text": "urn:oasis:names:tc:opendocument:xmlns:text:1.0",
}


def _leer_ods(data: bytes) -> list[Hoja]:
    from lxml import etree

    with zipfile.ZipFile(io.BytesIO(data)) as z:
        raiz = etree.fromstring(z.read("content.xml"))
    t, o = "{%s}" % _ODS["table"], "{%s}" % _ODS["office"]
    estilo = "{urn:oasis:names:tc:opendocument:xmlns:style:1.0}"
    ocultos = {
        s.get(f"{estilo}name")
        for s in raiz.iter(f"{estilo}style")
        if any(p.get(f"{t}display") == "false" for p in s.iter(f"{estilo}table-properties"))
    }
    hojas = []
    for tabla in raiz.iter(f"{t}table"):
        if tabla.get(f"{t}style-name") in ocultos:
            continue
        filas: list[list[Any]] = []
        for tr in tabla.iter(f"{t}table-row"):
            fila: list[Any] = []
            for tc in tr:
                if tc.tag not in (f"{t}table-cell", f"{t}covered-table-cell"):
                    continue
                tipo = tc.get(f"{o}value-type")
                if tipo in ("float", "percentage", "currency"):
                    valor: Any = float(tc.get(f"{o}value") or 0)
                elif tipo == "date":
                    texto_fecha = tc.get(f"{o}date-value") or ""
                    try:
                        valor = datetime.fromisoformat(texto_fecha)
                    except ValueError:
                        valor = texto_fecha
                elif tipo == "boolean":
                    valor = tc.get(f"{o}boolean-value") == "true"
                else:
                    valor = "\n".join("".join(p.itertext()) for p in tc.iter("{%s}p" % _ODS["text"])) or None
                # Las celdas vacías al final se repiten miles de veces: se acota.
                repetir = min(int(tc.get(f"{t}number-columns-repeated") or 1), MAX_COLUMNAS)
                fila.extend([valor] * repetir)
            repetir_fila = int(tr.get(f"{t}number-rows-repeated") or 1)
            vacia = all(v in (None, "") for v in fila)
            for _ in range(1 if vacia else min(repetir_fila, MAX_FILAS)):
                filas.append(list(fila))
            if len(filas) > MAX_FILAS:
                break
        hojas.append(Hoja(tabla.get(f"{t}name") or f"Hoja {len(hojas) + 1}", filas))
    return hojas


def _decodificar(data: bytes) -> str:
    for cod in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            return data.decode(cod)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", "ignore")


def _leer_csv(data: bytes, filename: str) -> list[Hoja]:
    texto = _decodificar(data)
    muestra = texto[:20000]
    try:
        dialecto = csv.Sniffer().sniff(muestra, delimiters=",;\t|")
        delimitador = dialecto.delimiter
    except csv.Error:
        delimitador = "\t" if filename.lower().endswith(".tsv") else ","
    filas = [list(r) for r in csv.reader(io.StringIO(texto), delimiter=delimitador)]
    return [Hoja(re.sub(r"\.[^.]+$", "", filename) or "Datos", filas)]


def _leer(data: bytes, filename: str, content_type: str) -> list[Hoja]:
    nombre = filename.lower()
    ct = (content_type or "").lower()
    if nombre.endswith((".csv", ".tsv")) or ct.startswith(("text/csv", "text/tab-separated-values")):
        return _leer_csv(data, filename)
    if nombre.endswith(".ods") or "opendocument.spreadsheet" in ct:
        return _leer_ods(data)
    if nombre.endswith(".xls") or ct == "application/vnd.ms-excel":
        # Algunos ".xls" son en realidad xlsx renombrados.
        return _leer_openpyxl(data) if data[:2] == b"PK" else _leer_xls(data)
    return _leer_openpyxl(data)


# ------------------------------------------------------------------ normalización


def _formato(valor: Any) -> str:
    if valor is None:
        return ""
    if isinstance(valor, bool):
        return "Sí" if valor else "No"
    if isinstance(valor, datetime):
        return valor.strftime("%d/%m/%Y %H:%M") if (valor.hour or valor.minute) else valor.strftime("%d/%m/%Y")
    if isinstance(valor, date):
        return valor.strftime("%d/%m/%Y")
    if isinstance(valor, time):
        return valor.strftime("%H:%M")
    if isinstance(valor, float):
        if valor.is_integer():
            return str(int(valor))
        return f"{valor:.4f}".rstrip("0").rstrip(".")
    texto = re.sub(r"\s+", " ", str(valor)).strip()
    # CSV con fechas ISO a medianoche ("2026-10-01 0:00:00") → 01/10/2026
    m = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})(?:[ T]0?0:00(?::00)?)?", texto)
    return f"{m[3]}/{m[2]}/{m[1]}" if m else texto


def _numero(valor: Any) -> float | None:
    if isinstance(valor, bool):
        return None
    if isinstance(valor, (int, float)):
        return float(valor)
    if isinstance(valor, str):
        t = valor.strip().replace("$", "").replace(" ", "")
        if re.fullmatch(r"-?\(?\d{1,3}(,\d{3})+(\.\d+)?\)?|-?\(?\d+(\.\d+)?\)?", t):
            negativo = t.startswith("(") and t.endswith(")")
            n = float(t.strip("()").replace(",", ""))
            return -n if negativo else n
    return None


def _encabezados(filas: list[list[Any]]) -> tuple[int, list[str]]:
    """(índice de la fila de encabezados o -1, nombres). Toma la primera fila, entre las 10 primeras,
    con al menos 2 celdas y mayoría de texto."""
    for i, fila in enumerate(filas[:10]):
        llenas = [v for v in fila if v not in (None, "")]
        distintas = {_formato(v) for v in llenas}
        # Un título en celdas combinadas repite el mismo texto: no es encabezado.
        if len(distintas) >= 2 and sum(isinstance(v, str) for v in llenas) >= len(llenas) * 0.6:
            nombres, vistos = [], Counter()
            for c, v in enumerate(fila[:MAX_COLUMNAS]):
                base = _formato(v) or f"Columna {c + 1}"
                vistos[base] += 1
                nombres.append(base if vistos[base] == 1 else f"{base} ({vistos[base]})")
            return i, nombres
    ancho = max((len(f) for f in filas[:50]), default=0)
    return -1, [f"Columna {c + 1}" for c in range(min(ancho, MAX_COLUMNAS))]


_ES_ID = re.compile(
    r"\b(id|sku|c[oó]digo|clave|folio|n[uú]m(ero)?|no\.?|n[oó]mina|cuenta|serie|imei|tel[eé]fono|cp|rfc|curp)\b", re.I
)


def _resumen_hoja(nombre: str, columnas: list[str], registros: list[list[Any]]) -> str:
    lineas = [f"Hoja «{nombre}»: {len(registros)} filas · columnas: {', '.join(c for c in columnas if c)}"]
    for c, col in enumerate(columnas):
        valores = [r[c] for r in registros if c < len(r) and r[c] not in (None, "")]
        if not valores:
            continue
        numeros = [n for n in (_numero(v) for v in valores) if n is not None]
        # SKU, folio, nómina…: son números pero no se suman.
        if numeros and _ES_ID.search(col) and len(set(numeros)) >= len(numeros) * 0.9:
            lineas.append(f"- {col}: {len(set(numeros))} valores distintos (identificador)")
            continue
        if len(numeros) >= max(3, len(valores) * 0.6):
            negativos = sum(1 for n in numeros if n < 0)
            linea = (
                f"- {col}: suma {_formato(round(sum(numeros), 2))} · mín {_formato(min(numeros))} · "
                f"máx {_formato(max(numeros))} · promedio {_formato(round(sum(numeros) / len(numeros), 2))}"
            )
            if negativos:
                linea += f" · {negativos} valores negativos"
            lineas.append(linea)
            continue
        textos = [_formato(v) for v in valores]
        conteo = Counter(textos)
        if 1 < len(conteo) <= 15 and len(conteo) < len(textos) * 0.5:
            top = ", ".join(f"{v} ({n})" for v, n in conteo.most_common(5))
            lineas.append(f"- {col}: {len(conteo)} valores distintos; más frecuentes: {top}")
        elif len(conteo) == len(textos) and len(textos) > 5:
            lineas.append(f"- {col}: {len(textos)} valores únicos (identificador)")
    return "\n".join(lineas)


def _bloque(encabezado: str, registros: list[tuple[int, list[Any]]], lineas: list[str], indices: list[int]) -> str:
    primera, ultima = registros[indices[0]][0], registros[indices[-1]][0]
    return f"{encabezado} · filas {primera}-{ultima}\n" + "\n".join(lineas[i][:MAX_CARACTERES_BLOQUE] for i in indices)


def leer_tabla(data: bytes, filename: str, content_type: str) -> Tabla:
    hojas = _leer(data, filename, content_type)
    textos, bloques, resumenes, avisos = [], [], [], []
    total = 0
    truncado = False
    for hoja in hojas:
        filas = [f[:MAX_COLUMNAS] for f in hoja.filas]
        while filas and all(v in (None, "") for v in filas[-1]):
            filas.pop()
        # Columnas vacías a la derecha (relleno de ODS/Excel): se recortan.
        ancho = max((max((c + 1 for c, v in enumerate(f) if v not in (None, "")), default=0) for f in filas), default=0)
        filas = [f[:ancho] for f in filas]
        if not any(any(v not in (None, "") for v in f) for f in filas):
            continue
        idx, columnas = _encabezados(filas)
        datos = filas[idx + 1 :]
        registros: list[tuple[int, list[Any]]] = []
        for n, fila in enumerate(datos, start=idx + 2):  # número de fila como en Excel
            if all(v in (None, "") for v in fila):
                continue
            if total >= MAX_FILAS:
                truncado = True
                break
            registros.append((n, fila))
            total += 1
        resumen = _resumen_hoja(hoja.nombre, columnas, [r for _, r in registros])
        resumenes.append(resumen)
        lineas = []
        for n, fila in registros:
            pares = [
                f"{columnas[c] if c < len(columnas) else f'Columna {c + 1}'}: {_formato(v)}"
                for c, v in enumerate(fila)
                if _formato(v)
            ]
            lineas.append(f"[{hoja.nombre} · fila {n}] " + " · ".join(pares))
        encabezado = f"Archivo {filename} · hoja «{hoja.nombre}» · columnas: {', '.join(columnas)}"
        bloques.append(f"{encabezado}\nRESUMEN CALCULADO\n{resumen}")
        # Bloques de filas completas: hasta 25 filas o ~3000 caracteres (tablas anchas), nunca a media fila.
        actual: list[int] = []
        largo = 0
        for i, linea in enumerate(lineas):
            if actual and (len(actual) >= FILAS_POR_BLOQUE or largo + len(linea) > MAX_CARACTERES_BLOQUE):
                bloques.append(_bloque(encabezado, registros, lineas, actual))
                actual, largo = [], 0
            actual.append(i)
            largo += len(linea)
        if actual:
            bloques.append(_bloque(encabezado, registros, lineas, actual))
        textos.append(f"## Hoja «{hoja.nombre}»\nResumen calculado:\n{resumen}\n\n" + "\n".join(lineas))
        if truncado:
            break
    if truncado:
        avisos.append(f"Se leyeron las primeras {MAX_FILAS} filas; el archivo tiene más.")
    resumen_total = "\n".join(resumenes)
    if truncado:
        resumen_total += f"\n(Se leyeron solo las primeras {MAX_FILAS} filas del archivo.)"
    return Tabla(
        texto="\n\n".join(textos).strip(),
        bloques=bloques,
        resumen=resumen_total,
        hojas=len(resumenes),
        filas=total,
        truncado=truncado,
        avisos=avisos,
    )


MAX_FILAS_CALCULO = 200_000  # para la herramienta de cálculo (no va al prompt)


def leer_estructura(data: bytes, filename: str, content_type: str) -> list[dict[str, Any]]:
    """Filas de cada hoja visible para CALCULAR (sumas, filtros, agrupaciones) en el backend:
    [{"hoja", "columnas": [...], "filas": [[n_fila_excel, [valor formateado, ...]], ...]}]."""
    salida: list[dict[str, Any]] = []
    total = 0
    for hoja in _leer(data, filename, content_type):
        filas = [f[:MAX_COLUMNAS] for f in hoja.filas]
        while filas and all(v in (None, "") for v in filas[-1]):
            filas.pop()
        ancho = max((max((c + 1 for c, v in enumerate(f) if v not in (None, "")), default=0) for f in filas), default=0)
        filas = [f[:ancho] for f in filas]
        if not any(any(v not in (None, "") for v in f) for f in filas):
            continue
        idx, columnas = _encabezados(filas)
        registros = []
        for n, fila in enumerate(filas[idx + 1 :], start=idx + 2):
            if all(v in (None, "") for v in fila):
                continue
            if total >= MAX_FILAS_CALCULO:
                break
            registros.append([n, [_formato(v) for v in fila]])
            total += 1
        salida.append({"hoja": hoja.nombre, "columnas": columnas, "filas": registros})
    return salida


def numero(valor: Any) -> float | None:
    """Número de una celda ya formateada ("1,234.50", "-48", "(12)", "$ 9.5"); None si no es número."""
    return _numero(valor)


def texto_para_campos(tabla: Tabla, filas: int = 40) -> str:
    """Lo que se manda a la extracción de campos: el resumen y las primeras filas (no el inventario completo)."""
    lineas = [l for l in tabla.texto.splitlines() if l.startswith("[")][:filas]
    return f"Hoja de cálculo ({tabla.filas} filas).\nResumen calculado:\n{tabla.resumen}\n\nPrimeras filas:\n" + "\n".join(lineas)
