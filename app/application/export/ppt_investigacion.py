"""Exporta el caso a una plantilla PPTX propia (ruta en APP_PPT_TEMPLATE_PATH).

La plantilla debe tener las 14 láminas en el orden de las constantes L_* y los cuadros con los
nombres/prefijos que busca _buscar(). Sin plantilla configurada, la exportación responde 503.

La plantilla no se modifica: se abre, se llenan sus cuadros y tablas con los datos del caso y,
cuando una tabla no cabe, la lámina se duplica como "(continuación)". El brief de involucrado
(lámina 11) se repite por persona. La lámina 9 (Plan de trabajo y control diario) queda pendiente
de revisión: se exporta sin datos.

Solo se exporta lo validado por el investigador en lo que propone la IA (síntesis, acciones
inmediatas y cadena causal aceptadas o editadas); el análisis (timeline, hipótesis, solidez) sale
del último lienzo generado.
"""

from __future__ import annotations

import io
import logging
import re
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Iterable

from lxml import etree
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.text import MSO_ANCHOR
from pptx.oxml.ns import qn
from pptx.util import Inches, Pt
from supabase import Client

from app.config.settings import settings
from app.application import plan_trabajo_service
from app.application.ai import lienzo_service, planeacion_service
from app.infrastructure.repositories.supabase_document_repository import SupabaseDocumentRepository

logger = logging.getLogger(__name__)

class PlantillaNoConfigurada(RuntimeError):
    """No hay plantilla PPTX configurada (APP_PPT_TEMPLATE_PATH vacía o el archivo no existe)."""


def plantilla() -> Path:
    ruta = settings.APP_PPT_TEMPLATE_PATH.strip()
    if not ruta or not Path(ruta).is_file():
        raise PlantillaNoConfigurada("Configura APP_PPT_TEMPLATE_PATH con la plantilla PPTX de exportación")
    return Path(ruta)


_PLATAFORMA = settings.APP_NAME
SIN_DATO = "—"
DECIDIDAS = ("accepted", "edited")

# Láminas de la plantilla (base 0).
L_PORTADA, L_DENUNCIA, L_RED, L_TIMELINE, L_HALLAZGOS, L_CONCLUSIONES = 0, 1, 2, 3, 4, 5
L_PLAN_ACCION, L_DASHBOARD, L_PLAN_TRABAJO, L_INVOLUCRADOS, L_BRIEF = 6, 7, 8, 9, 10
L_ENTREVISTAS, L_MATRIZ, L_EVIDENCIAS = 11, 12, 13

FILAS = {  # filas de datos por tabla (sin encabezado)
    L_DENUNCIA: 4,
    L_HALLAZGOS: 3,
    L_PLAN_ACCION: 4,
    L_INVOLUCRADOS: 5,
    L_ENTREVISTAS: 8,
    L_MATRIZ: 6,
}

ESTATUS_CASO = {
    "active": "En curso",
    "pending": "Pendiente",
    "complete": "Cerrado",
    "archived": "Archivado",
    "activo": "En curso",
    "pendiente": "Pendiente",
    "completo": "Cerrado",
    "archivado": "Archivado",
}
MADUREZ = ["Sustentado", "Parcialmente sustentado", "No sustentado"]


# ------------------------------------------------------------------ utilidades de texto


def _fecha(valor: Any, formato: str = "%d/%m/%Y") -> str:
    if not valor:
        return ""
    if isinstance(valor, (date, datetime)):
        return valor.strftime(formato)
    texto = str(valor)
    for patron in ("%Y-%m-%dT%H:%M:%S.%f%z", "%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(texto.replace("Z", "+00:00")[: 32], patron).strftime(formato)
        except ValueError:
            continue
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", texto)
    return datetime(int(m[1]), int(m[2]), int(m[3])).strftime(formato) if m else texto


def _corta(texto: Any, n: int) -> str:
    t = re.sub(r"\s+", " ", str(texto or "")).strip()
    return t if len(t) <= n else t[: n - 1].rstrip() + "…"


def _edad(nacimiento: Any) -> str:
    if not nacimiento:
        return ""
    try:
        d = datetime.strptime(str(nacimiento)[:10], "%Y-%m-%d").date()
    except ValueError:
        return ""
    hoy = date.today()
    return str(hoy.year - d.year - ((hoy.month, hoy.day) < (d.month, d.day)))


def _paginas(items: list[Any], por_pagina: int) -> list[list[Any]]:
    if not items:
        return [[]]
    return [items[i : i + por_pagina] for i in range(0, len(items), por_pagina)]


# ------------------------------------------------------------------ utilidades de PPTX


def _formas(contenedor: Iterable[Any]) -> Iterable[Any]:
    for s in contenedor:
        yield s
        if s.shape_type == 6:  # grupo
            yield from _formas(s.shapes)


def _buscar(slide: Any, prefijo: str, n: int = 0) -> Any | None:
    """n-ésima forma cuyo texto (sin espacios extra) empieza con prefijo."""
    vistos = 0
    for s in _formas(slide.shapes):
        if s.has_text_frame and re.sub(r"\s+", " ", s.text_frame.text).strip().startswith(prefijo):
            if vistos == n:
                return s
            vistos += 1
    return None


def _modelo_formato(txBody: Any) -> tuple[Any, Any]:
    """(pPr, rPr) del primer párrafo con texto, para conservar fuente, tamaño y color."""
    ppr = rpr = None
    for p in txBody.findall(qn("a:p")):
        r = p.find(qn("a:r"))
        if r is not None:
            return p.find(qn("a:pPr")), r.find(qn("a:rPr"))
        if ppr is None:
            ppr = p.find(qn("a:pPr"))
            end = p.find(qn("a:endParaRPr"))
            if end is not None:
                rpr = etree.Element(qn("a:rPr"), dict(end.attrib))
                rpr.extend(deepcopy(list(end)))
    return ppr, rpr


def _escribir(txBody: Any, lineas: list[str], modelo: tuple[Any, Any] | None = None) -> None:
    ppr, rpr = modelo or _modelo_formato(txBody)
    for p in txBody.findall(qn("a:p")):
        txBody.remove(p)
    for linea in lineas or [""]:
        p = etree.SubElement(txBody, qn("a:p"))
        if ppr is not None:
            p.append(deepcopy(ppr))
        r = etree.SubElement(p, qn("a:r"))
        if rpr is not None:
            r.append(deepcopy(rpr))
        etree.SubElement(r, qn("a:t")).text = linea


def _poner(shape: Any, texto: str | list[str]) -> None:
    if shape is None:
        return
    lineas = texto if isinstance(texto, list) else str(texto).split("\n")
    _escribir(shape.text_frame._txBody, lineas)
    shape.text_frame.word_wrap = True


def _poner_en(slide: Any, prefijo: str, texto: str | list[str], n: int = 0) -> None:
    forma = _buscar(slide, prefijo, n)
    if forma is None:
        logger.warning("Formato de investigación: no se encontró '%s'", prefijo)
    _poner(forma, texto)


def _tabla(slide: Any) -> Any | None:
    for s in _formas(slide.shapes):
        if getattr(s, "has_table", False) and s.has_table:
            return s.table
    return None


def _llenar_tabla(tabla: Any, filas: list[list[str]], desde: int = 1) -> None:
    """Llena las filas de datos; las sobrantes quedan vacías. Toma el formato de la primera fila de datos."""
    if tabla is None:
        return
    modelos = []
    for c in range(len(tabla.columns)):
        modelo = _modelo_formato(tabla.cell(desde, c).text_frame._txBody)
        if modelo[1] is None:  # celda sin formato propio: el del encabezado sin negritas
            ppr, rpr = _modelo_formato(tabla.cell(0, c).text_frame._txBody)
            if rpr is not None:
                rpr = deepcopy(rpr)
                rpr.set("b", "0")
                for fill in rpr.findall(qn("a:solidFill")):
                    rpr.remove(fill)
            modelo = (ppr, rpr)
        modelos.append(modelo)
    for i in range(desde, len(tabla.rows)):
        datos = filas[i - desde] if i - desde < len(filas) else []
        for c in range(len(tabla.columns)):
            valor = datos[c] if c < len(datos) else ""
            _escribir(tabla.cell(i, c).text_frame._txBody, str(valor or "").split("\n"), modelos[c])


def _duplicar(prs: Any, indice: int, destino: int) -> None:
    """Copia la lámina `indice` (formas, imágenes y fondo) y la coloca en la posición `destino`."""
    origen = prs.slides[indice]
    nueva = prs.slides.add_slide(origen.slide_layout)
    for s in list(nueva.shapes):
        s._element.getparent().remove(s._element)
    mapa: dict[str, str] = {}
    for rel in origen.part.rels.values():
        if rel.reltype.endswith(("/slideLayout", "/notesSlide")):
            continue
        if rel.is_external:
            mapa[rel.rId] = nueva.part.relate_to(rel.target_ref, rel.reltype, is_external=True)
        else:
            mapa[rel.rId] = nueva.part.relate_to(rel._target, rel.reltype)
    arbol = nueva.shapes._spTree
    for el in origen.shapes._spTree.iterchildren():
        if el.tag in (qn("p:nvGrpSpPr"), qn("p:grpSpPr")):
            continue
        copia = deepcopy(el)
        for nodo in copia.iter():
            for attr in (qn("r:embed"), qn("r:link"), qn("r:id")):
                valor = nodo.get(attr)
                if valor and valor in mapa:
                    nodo.set(attr, mapa[valor])
        arbol.append(copia)
    bg = origen._element.cSld.find(qn("p:bg"))
    if bg is not None:
        nueva._element.cSld.insert(0, deepcopy(bg))
    lista = prs.slides._sldIdLst
    ultimo = lista[-1]
    lista.remove(ultimo)
    lista.insert(destino, ultimo)


def _titulo_continuacion(slide: Any, pagina: int) -> None:
    if pagina == 0 or slide.shapes.title is None:
        return
    titulo = slide.shapes.title
    _poner(titulo, f"{titulo.text_frame.text.strip()} (continuación)")


# ------------------------------------------------------------------ datos del caso


@dataclass
class Datos:
    caso: dict[str, Any]
    personas: list[dict[str, Any]] = field(default_factory=list)
    perfiles: dict[str, dict[str, Any]] = field(default_factory=dict)
    antecedentes: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    documentos: list[dict[str, Any]] = field(default_factory=list)
    nombres_usuarios: dict[str, str] = field(default_factory=dict)
    cierre: dict[str, Any] = field(default_factory=dict)
    planes: list[dict[str, Any]] = field(default_factory=list)
    entrevistas: list[dict[str, Any]] = field(default_factory=list)
    actividades: list[dict[str, Any]] = field(default_factory=list)
    sintesis: str = ""
    acciones: dict[str, dict[str, Any]] = field(default_factory=dict)
    cadena: dict[str, Any] = field(default_factory=dict)
    lienzo: dict[str, Any] = field(default_factory=dict)


def _seguro(nombre: str, fn: Any, defecto: Any) -> Any:
    try:
        return fn()
    except Exception:  # noqa: BLE001
        logger.exception("Exportación PPT: no se pudo cargar %s", nombre)
        return defecto


def _decididas(db: Client, case_id: str, seccion: str) -> dict[str, dict[str, Any]]:
    estado = planeacion_service.estado(db, case_id, seccion)
    return {i["itemKey"]: i["contenido"] for i in estado["items"] if i["estado"] in DECIDIDAS}


def cargar(db: Client, detalle: dict[str, Any]) -> Datos:
    case_id = detalle["id"]
    d = Datos(caso=detalle)
    d.personas = detalle.get("involucrados") or []
    ids = [p["collaboratorId"] for p in d.personas if p.get("collaboratorId")]
    if ids:
        res = _seguro("colaboradores", lambda: db.table("collaborators").select("*").in_("id", ids).execute().data, [])
        d.perfiles = {str(r["id"]): r for r in res or []}
    red = _seguro("antecedentes", lambda: lienzo_service.red_vinculo(db, case_id), {})
    d.antecedentes = {a["collaboratorId"]: a["casos"] for a in (red or {}).get("antecedentes", [])}
    d.documentos = _seguro("documentos", lambda: SupabaseDocumentRepository(db).list_by_case(case_id), [])
    usuarios = {str(x.get("uploaded_by")) for x in d.documentos if x.get("uploaded_by")}
    if usuarios:
        perf = _seguro(
            "usuarios", lambda: db.table("profiles").select("id, full_name").in_("id", list(usuarios)).execute().data, []
        )
        d.nombres_usuarios = {str(p["id"]): p.get("full_name") or "" for p in perf or []}
    cierre = _seguro(
        "cierre", lambda: db.table("case_closures").select("*").eq("case_id", case_id).limit(1).execute().data, []
    )
    d.cierre = (cierre or [{}])[0] if cierre else {}
    d.planes = _seguro(
        "planes", lambda: db.table("case_actions").select("*").eq("case_id", case_id).order("created_at").execute().data, []
    ) or []
    d.entrevistas = _seguro("entrevistas", lambda: plan_trabajo_service.listar_entrevistas(db, case_id), [])
    d.actividades = _seguro("plan de trabajo", lambda: plan_trabajo_service.listar_plan(db, case_id), [])
    sintesis = _seguro("síntesis", lambda: _decididas(db, case_id, "sintesis"), {})
    d.sintesis = (sintesis.get("sintesis") or {}).get("texto") or ""
    d.acciones = _seguro("acciones inmediatas", lambda: _decididas(db, case_id, "acciones_inmediatas"), {})
    d.cadena = _seguro("cadena causal", lambda: _decididas(db, case_id, "causa_raiz"), {}).get("cadena") or {}
    ctx = SimpleNamespace(entity_type="caso", entity_id=case_id)
    d.lienzo = _seguro("lienzo", lambda: lienzo_service.obtener(ctx), None) or {}  # type: ignore[arg-type]
    return d


def _perfil(d: Datos, persona: dict[str, Any]) -> dict[str, Any]:
    return d.perfiles.get(str(persona.get("collaboratorId")), {})


def _rol(persona: dict[str, Any]) -> str:
    return str(persona.get("rol") or "").strip()


def _con_rol(d: Datos, *claves: str) -> list[dict[str, Any]]:
    return [p for p in d.personas if any(c in _rol(p).lower() for c in claves)]


# ------------------------------------------------------------------ láminas


def _portada(slide: Any, d: Datos) -> None:
    c = d.caso
    _poner_en(slide, "Folio:", [f"Folio: \t{c.get('numeroExpediente') or SIN_DATO}", f"Sitio: \t{c.get('sitio') or SIN_DATO}"])


def _denuncia(slide: Any, d: Datos, pagina: list[dict[str, Any]], primera: bool) -> None:
    c = d.caso
    _poner_en(slide, "25250", c.get("numeroExpediente") or SIN_DATO)
    _poner_en(slide, "Planta Noreste / Norte", " / ".join(x for x in (c.get("sitio"), c.get("region")) if x) or SIN_DATO)
    _poner_en(slide, "01/01/2026", _fecha(c.get("creadoEn")) or SIN_DATO)
    _poner_en(slide, "[Describir quién reporta", _corta(d.sintesis or c.get("descripcion") or SIN_DATO, 700))

    lineas = []
    for key, titulo in (
        ("proteccion", "Medida de protección"),
        ("resguardo", "Resguardo de evidencia"),
        ("escalamiento", "Escalamiento especializado"),
        ("no_aplica", "No aplica"),
    ):
        a = d.acciones.get(key)
        marcada = bool(a and a.get("propone", True))
        detalle = _corta(a.get("detalle") or a.get("porQue") or "", 110) if marcada and a else ""
        lineas.append(f"{'☒' if marcada else '☐'} {titulo}" + (f" · {detalle}" if detalle else ""))
    _poner_en(slide, "□ Medida de protección", lineas)

    filas = []
    for p in pagina:
        perfil = _perfil(d, p)
        filas.append([
            p.get("nombre") or "",
            _rol(p),
            perfil.get("position_name") or "",
            _fecha(perfil.get("hire_date")),
        ])
    _llenar_tabla(_tabla(slide), filas)

    hipotesis = d.lienzo.get("hipotesis") or []
    lineas_inv = [f"{h.get('id') or ''} {h.get('enunciado') or h.get('tema') or ''}".strip() for h in hipotesis[:4]]
    if not lineas_inv:
        lineas_inv = [" / ".join(x for x in (c.get("titulo"), c.get("subtema")) if x) or SIN_DATO]
    _poner_en(slide, "Acoso sexual por parte de cliente", [_corta(x, 150) for x in lineas_inv] if primera else [""])


def _red(slide: Any, d: Datos) -> None:
    principal = next((p for p in d.personas if p.get("isPrimary")), None) or (_con_rol(d, "denunciado") or [None])[0]
    jefe = (_con_rol(d, "jefe") or [None])[0]
    testigos = _con_rol(d, "testigo")
    otros = [p for p in d.personas if p not in (principal, jefe) and p not in testigos]

    # (marcador del subtítulo, etiqueta del nodo, persona). La etiqueta (ACTOR PRINCIPAL, JEFATURA…)
    # se reemplaza por el nombre y el subtítulo por puesto · área. Los nodos sin persona quedan en "—".
    asignacion = [
        ("[Puesto · área]", "ACTOR PRINCIPAL", principal),
        ("[Relación jerárquica]", "JEFATURA", jefe),
        ("[Relación operativa]", "COLABORADOR", otros[0] if otros else None),
        ("[Relación externa]", "PROVEEDOR", otros[1] if len(otros) > 1 else None),
        ("[Información clave]", "TESTIGO", testigos[0] if testigos else None),
        ("[Corroboración]", "TESTIGO", testigos[1] if len(testigos) > 1 else None),
    ]
    for sub, etiqueta, persona in asignacion:
        if not persona:
            _poner_en(slide, sub, SIN_DATO)
            continue
        perfil = _perfil(d, persona)
        detalle = " · ".join(x for x in (perfil.get("position_name"), perfil.get("area")) if x) or _rol(persona)
        _poner_en(slide, sub, _corta(detalle, 34))
        # Si la etiqueta se repite (TESTIGO), la primera ya pudo cambiarse por un nombre: siempre la primera libre.
        _poner_en(slide, etiqueta, _corta(persona.get("nombre"), 22).upper())
    _poner_en(slide, "[Consultada]", SIN_DATO)
    if principal:
        _poner_en(slide, "P01 · [Nombre / rol]", _corta(f"P01 · {principal.get('nombre')} / {_rol(principal)}", 48))
    riesgo = "Represalia" if principal and _perfil(d, principal).get("people_in_charge") else SIN_DATO
    _poner_en(slide, "[Manipulación / represalia / conflicto]", riesgo)


TIMELINE = [
    ("origen", "[Evento que da origen al caso]"),
    ("hecho", "[Qué ocurrió · lugar · participantes]"),
    ("evidencia", "[Documento, registro o testimonio]"),
    ("quiebre", "[Cambio de patrón, alcance o riesgo]"),
    ("efecto", "[Impacto observable o respuesta]"),
    ("corte", "[Último hecho validado]"),
]


def _timeline(slide: Any, d: Datos) -> None:
    eventos = list(d.lienzo.get("lineaTiempo") or [])
    if eventos and not any(e.get("categoria") for e in eventos):  # lienzos anteriores a las categorías
        for i, e in enumerate(eventos):
            e["categoria"] = (
                "origen" if i == 0 else "corte" if i == len(eventos) - 1 else "hecho" if e.get("tipo") == "hecho" else "evidencia"
            )
    nombres = {p.get("id"): p.get("nombre") for p in d.lienzo.get("personas") or []}
    for n, (cat, marcador) in enumerate(TIMELINE):
        e = next((x for x in eventos if x.get("categoria") == cat), None)
        _poner_en(slide, "[DD/MM]", _fecha(e.get("fecha"), "%d/%m") if e else SIN_DATO, 0)
        if e:
            persona = nombres.get(e.get("personaId"))
            texto = _corta(e.get("texto"), 70) + (f" ({_corta(persona, 22)})" if persona else "")
        else:
            texto = "Sin evento registrado"
        _poner_en(slide, marcador, texto)


def _filas_hallazgos(d: Datos) -> list[list[str]]:
    texto = str(d.cierre.get("conclusion") or "").strip()
    tema = d.cierre.get("investigated_topic") or d.caso.get("titulo") or ""
    madurez = d.cierre.get("maturity") or ""
    partes = [p.strip() for p in re.split(r"\n(?=\s*\d+\.\d+)", texto) if p.strip()] if texto else []
    filas = []
    for i, parte in enumerate(partes, 1):
        m = re.match(r"\s*(\d+\.\d+)\s*(.*)", parte, re.S)
        numero, cuerpo = (m[1], m[2]) if m else (f"1.{i}", parte)
        conclusion = madurez
        m2 = re.match(r"([^—:\-]{3,60})\s*[—\-]\s*(Sustentad[oa]|Parcialmente sustentad[oa]|No sustentad[oa])[:\s]*(.*)", cuerpo, re.S)
        if m2:
            tema_fila, conclusion, cuerpo = m2[1].strip(), m2[2], m2[3]
        else:
            tema_fila = tema
        filas.append([numero, _corta(tema_fila, 60), _corta(cuerpo, 380), conclusion])
    if not filas and (d.cadena or d.cierre):
        hallazgo = d.cadena.get("factores") or d.cadena.get("causaRaiz") or ""
        filas.append(["1.1", _corta(tema, 60), _corta(hallazgo, 380) or SIN_DATO, madurez or SIN_DATO])
    return filas


def _conclusiones(slide: Any, d: Datos) -> None:
    for campo, marcador in (
        ("evento", "[Hecho acreditado]"),
        ("causaDirecta", "[Acción / condición inmediata]"),
        ("factores", "[Proceso · control · liderazgo · cultura"),
        ("causaRaiz", "[Falla sistémica que debe corregirse]"),
    ):
        _poner_en(slide, marcador, _corta(d.cadena.get(campo) or SIN_DATO, 170))
    conclusion = [x.strip() for x in str(d.cierre.get("conclusion") or "").splitlines() if x.strip()]
    _poner_en(slide, "[Redactar en 3 a 5 líneas", [_corta(x, 260) for x in conclusion[:5]] or ["Pendiente de conclusión."])
    madurez = d.cierre.get("maturity") or ""
    numero = MADUREZ.index(madurez) + 1 if madurez in MADUREZ else 0
    _poner_en(slide, "01", f"{numero:02d}" if numero else SIN_DATO)
    _poner_en(slide, "[Sustentada, No sustentada", madurez or "Por definir")


def _bloques_plan_accion(d: Datos) -> list[tuple[str, str, list[list[str]]]]:
    """Bloques de la tabla: (tema, asunto, hasta 2 compromisos). La plantilla trae 2 bloques por lámina;
    los compromisos se agrupan por causa raíz (asunto investigado)."""
    tema = d.cierre.get("investigated_topic") or d.caso.get("titulo") or ""
    grupos: dict[str, list[list[str]]] = {}
    for p in d.planes:
        grupos.setdefault(str(p.get("root_cause") or "").strip(), []).append([
            _corta(p.get("activity") or p.get("description") or p.get("action_type") or "", 160),
            p.get("responsible_area") or "",
            _corta(p.get("responsible") or "", 60),
            _fecha(p.get("due_date")) or "Continuo",
        ])
    bloques = []
    for n, (causa, filas) in enumerate(grupos.items(), 1):
        for k in range(0, len(filas), 2):
            bloques.append((f"{n}. {_corta(tema, 45)}", f"{n}.1 {_corta(causa or 'Sin causa raíz', 60)}", filas[k : k + 2]))
    return bloques


def _plan_accion(slide: Any, bloques: list[tuple[str, str, list[list[str]]]]) -> None:
    tabla = _tabla(slide)
    if tabla is None:
        return
    etiquetas = [_modelo_formato(tabla.cell(0, c).text_frame._txBody) for c in (0, 1)]
    datos = [_modelo_formato(tabla.cell(1, c).text_frame._txBody) for c in range(2, 6)]
    for b, fila_inicio in enumerate((1, 3)):  # bloque 1: filas 0-2 (encabezado + 2); bloque 2: filas 3-4
        tema, asunto, filas = bloques[b] if b < len(bloques) else ("", "", [])
        celda_etiqueta = 0 if b == 0 else 3
        _escribir(tabla.cell(celda_etiqueta, 0).text_frame._txBody, [tema], etiquetas[0])
        _escribir(tabla.cell(celda_etiqueta, 1).text_frame._txBody, [asunto], etiquetas[1])
        for k in range(2):
            fila = filas[k] if k < len(filas) else ["", "", "", ""]
            for c in range(4):
                _escribir(tabla.cell(fila_inicio + k, c + 2).text_frame._txBody, [fila[c]], datos[c])


def _dashboard(slide: Any, d: Datos) -> None:
    c = d.caso
    estatus = ESTATUS_CASO.get(str(c.get("estado") or "").lower()) or str(c.get("estado") or "").capitalize() or "En curso"
    _poner_en(
        slide,
        "FOLIO [00000]",
        f"FOLIO  {c.get('numeroExpediente') or SIN_DATO}   |   SITIO  {_corta(c.get('sitio') or SIN_DATO, 22)}   |   ESTATUS  {estatus}",
    )
    total_ent = len([e for e in d.entrevistas if e.get("estatus") != "omit"])
    hechas = len([e for e in d.entrevistas if e.get("estatus") == "done"])
    docs = len(d.documentos)
    procesados = len([x for x in d.documentos if ((x.get("metadata") or {}).get("extraction") or {}).get("status") in ("done", "completed", "COMPLETED", "DONE")])
    solidez = d.lienzo.get("solidezHechos") or []
    solidos = len([s for s in solidez if s.get("etiqueta") == "Sólido"])
    planes = len(d.planes)
    completos = len([p for p in d.planes if str(p.get("status") or "").upper() == "COMPLETED"])

    def pct(a: int, b: int) -> str:
        return f"{round(100 * a / b)}%" if b else "0%"

    _poner_en(slide, "00%", f"{int(c.get('progreso') or 0)}%", 0)
    _poner_en(slide, "0 / 0", f"{hechas} / {total_ent}")
    _poner_en(slide, "00%", pct(procesados, docs), 0)
    _poner_en(slide, "000%", pct(solidos, len(solidez)))
    _poner_en(slide, "00%", pct(completos, planes), 0)
    pendientes = total_ent - hechas
    for valor in (
        "Completa" if d.sintesis and d.personas else "Incompleta",
        "Ninguna" if total_ent and not pendientes else f"{pendientes} pend." if total_ent else "Sin planear",
        "Por evaluar",
        f"{completos}/{planes}" if planes else "Sin acciones",
    ):
        _poner_en(slide, "[Estatus]", valor, 0)
    _poner_en(slide, "[ALTO / MEDIO / BAJO]", "Por definir")
    siguiente = "Seguimiento" if d.cierre.get("closed_at") else "Cierre" if d.cierre.get("conclusion") else "Por definir"
    _poner_en(slide, "[Comité/ Cierre / Seguimiento]", siguiente)


def _plan_trabajo(slide: Any) -> None:
    """Pendiente de revisión: se exporta sin datos (solo se limpian los de ejemplo)."""
    for marcador in ("[00%]", "[00]", "[00/00/000]", "[ Crítica/Alta/Medio / Baja]"):
        _poner_en(slide, marcador, "")
    tabla = _tabla(slide)
    if tabla is not None:
        _llenar_tabla(tabla, [[str(i)] for i in range(1, len(tabla.rows))])


def _filas_involucrados(d: Datos) -> list[list[str]]:
    filas = []
    for p in d.personas:
        perfil = _perfil(d, p)
        filas.append([
            p.get("nombre") or "",
            perfil.get("position_name") or "",
            perfil.get("area") or "",
            perfil.get("marital_status") or perfil.get("civil_status") or "",
            _edad(perfil.get("birth_date")),
            _fecha(perfil.get("hire_date")),
            _rol(p),
        ])
    return filas


def _brief(slide: Any, d: Datos, persona: dict[str, Any] | None) -> None:
    perfil = _perfil(d, persona) if persona else {}
    nombre = (persona or {}).get("nombre") or SIN_DATO
    _poner_en(slide, "[Nombre completo]", nombre)
    _poner_en(
        slide,
        "[Puesto] · [Área]",
        " · ".join(x for x in (perfil.get("position_name"), perfil.get("area")) if x) or _rol(persona or {}) or SIN_DATO,
    )
    _poner_en(
        slide,
        "F. ingreso:",
        [
            f"F. ingreso: {_fecha(perfil.get('hire_date'), '%d/%m/%Y') or SIN_DATO}",
            f"Nómina: {perfil.get('employee_number') or SIN_DATO}",
            f"Sede: {d.caso.get('sitio') or SIN_DATO}",
            f"Líder: {perfil.get('supervisor_name') or SIN_DATO}",
        ],
    )
    edad = _edad(perfil.get("birth_date"))
    _poner_en(
        slide,
        "Ingeniero en electrónica",
        [
            perfil.get("education_level") or "Escolaridad: " + SIN_DATO,
            f"Edad: {edad + ' años' if edad else SIN_DATO}",
            f"Origen: {perfil.get('place_of_origin') or SIN_DATO}",
            f"Rol en el caso: {_rol(persona or {}) or SIN_DATO}",
        ],
    )
    anterior = [
        f"Empresa: {perfil.get('previous_company') or SIN_DATO}",
        f"Puesto: {perfil.get('previous_position') or SIN_DATO}",
    ]
    _poner_en(slide, "Empresa: Consorcio Red Uno", anterior)
    _poner_en(slide, "Empresa: MM Redes", "")
    _poner_en(slide, "Evaluación médica", ["Evaluación médica", f"Relevante: Sin información en {_PLATAFORMA}"])
    _poner_en(slide, "Evaluación socioeconómica", ["Evaluación socioeconómica:", f"Relevante: Sin información en {_PLATAFORMA}"])
    _poner_en(slide, "Evaluación honestidad", ["Evaluación honestidad/confianza:", f"Relevante: Sin información en {_PLATAFORMA}"])
    previos = d.antecedentes.get(str((persona or {}).get("collaboratorId")), [])
    consecuencias = [
        _corta(f"{x.get('caseNumber')} · {x.get('rol')} · {ESTATUS_CASO.get(str(x.get('status')).lower(), x.get('status'))}", 60)
        for x in previos[:4]
    ]
    _poner_en(slide, "Acta administrativa", [f"Casos previos en {_PLATAFORMA}:"] + consecuencias if consecuencias else [f"Sin casos previos en {_PLATAFORMA}"])
    # Redes sociales: el dato va a la derecha de cada logo de la plantilla (Facebook, X, Instagram, TikTok).
    redes = perfil.get("social_networks") or {}
    iconos = sorted(
        (s for s in _formas(slide.shapes) if s.shape_type == 13 and s.name in ("Picture 44", "Picture 45", "Picture 47", "Picture 49")),
        key=lambda s: s.top,
    )
    for icono, red in zip(iconos, ("facebook", "x", "instagram", "tiktok")):
        caja = slide.shapes.add_textbox(icono.left + icono.width + Inches(0.1), icono.top, Inches(3.4), icono.height)
        caja.text_frame.word_wrap = True
        caja.text_frame.vertical_anchor = MSO_ANCHOR.MIDDLE
        run = caja.text_frame.paragraphs[0].add_run()
        run.text = _corta(redes.get(red) or SIN_DATO, 60)
        run.font.size = Pt(10)
        run.font.color.rgb = RGBColor(0x2E, 0x27, 0x23)
    # Expediente laboral: la plataforma aún no registra estos documentos; las palomitas de la plantilla
    # darían por entregado algo que no consta.
    for s in list(_formas(slide.shapes)):
        if s.shape_type == 13 and s.name == "Picture 2":
            s._element.getparent().remove(s._element)
    _poner_en(
        slide,
        "Contrato",
        [f"{x}: —" for x in ("Contrato", "Aviso de privacidad", "Acuerdo de confidencialidad", "Compromiso CGC", "Conflicto de interés", "Seguros")],
    )


def _filas_entrevistas(d: Datos) -> list[list[str]]:
    por_id = {p.get("collaboratorId"): p for p in d.personas}
    filas = []
    for e in d.entrevistas:
        if e.get("estatus") == "omit":
            continue
        persona = por_id.get(e.get("collaboratorId")) or {}
        perfil = _perfil(d, persona) if persona else {}
        nombre = persona.get("nombre") or e.get("nombre") or ""
        fecha = _fecha(e.get("fecha")) + (f" {e['hora']}" if e.get("hora") else "")
        aspectos = e.get("aspectos") or ("Planeada" if e.get("estatus") == "plan" else "")
        filas.append([nombre, perfil.get("position_name") or e.get("rol") or _rol(persona), fecha, e.get("modalidad") or "", _corta(aspectos, 260)])
    return filas


def _entrevistas_contadores(slide: Any, d: Datos) -> None:
    vigentes = [e for e in d.entrevistas if e.get("estatus") != "omit"]
    hechas = len([e for e in vigentes if e.get("estatus") == "done"])
    for valor in (len(vigentes), hechas, len(vigentes) - hechas):
        _poner_en(slide, "[00]", f"{valor:02d}", 0)


def _filas_matriz(d: Datos) -> list[list[str]]:
    filas = []
    for i, doc in enumerate(reversed(d.documentos), 1):
        meta = doc.get("metadata") or {}
        subido = _fecha(doc.get("uploaded_at"))
        filas.append([
            f"E{i:02d}",
            _corta(doc.get("document_name") or "", 70),
            _corta(meta.get("source") or meta.get("fuente") or f"Expediente {_PLATAFORMA}", 40),
            _fecha(meta.get("requested_at")) or "",
            subido,
            f"{_PLATAFORMA} (resguardo en nube)",
            _corta(d.nombres_usuarios.get(str(doc.get("uploaded_by"))) or "", 40),
            subido,
        ])
    return filas


def _evidencias(slide: Any, d: Datos) -> None:
    nombres = [f"• {_corta(x.get('document_name'), 70)}" for x in reversed(d.documentos[-18:])] or ["Sin evidencias cargadas."]
    _poner_en(slide, "[Imágenes, escrítos", nombres)
    solidez = [
        f"• {_corta(s.get('hecho'), 80)} — {s.get('etiqueta')} ({s.get('fuentesIndependientes')} fuentes)"
        for s in (d.lienzo.get("solidezHechos") or [])[:12]
    ] or ["Sin análisis de solidez de hechos."]
    _poner_en(slide, "[Tablas/Gráficas", ["Solidez de cada hecho"] + solidez)


# ------------------------------------------------------------------ armado


def generar(d: Datos) -> bytes:
    prs = Presentation(str(plantilla()))

    paginas = {
        L_DENUNCIA: _paginas(d.personas, FILAS[L_DENUNCIA]),
        L_HALLAZGOS: _paginas(_filas_hallazgos(d), FILAS[L_HALLAZGOS]),
        L_PLAN_ACCION: _paginas(_bloques_plan_accion(d), 2),
        L_INVOLUCRADOS: _paginas(_filas_involucrados(d), FILAS[L_INVOLUCRADOS]),
        L_BRIEF: [[p] for p in d.personas] or [[]],
        L_ENTREVISTAS: _paginas(_filas_entrevistas(d), FILAS[L_ENTREVISTAS]),
        L_MATRIZ: _paginas(_filas_matriz(d), FILAS[L_MATRIZ]),
    }

    # Duplicar de atrás hacia adelante para que los índices de la plantilla no se muevan.
    for indice in sorted(paginas, reverse=True):
        for k in range(1, len(paginas[indice])):
            _duplicar(prs, indice, indice + k)

    # Índice real de cada lámina de la plantilla después de las copias.
    inicio: dict[int, int] = {}
    desplazamiento = 0
    for indice in range(len(prs.slides)):
        if indice > L_EVIDENCIAS:
            break
        inicio[indice] = indice + desplazamiento
        desplazamiento += len(paginas.get(indice, [[]])) - 1

    s = prs.slides
    _portada(s[inicio[L_PORTADA]], d)
    for k, pagina in enumerate(paginas[L_DENUNCIA]):
        slide = s[inicio[L_DENUNCIA] + k]
        _denuncia(slide, d, pagina, k == 0)
        _titulo_continuacion(slide, k)
    _red(s[inicio[L_RED]], d)
    _timeline(s[inicio[L_TIMELINE]], d)
    for indice in (L_HALLAZGOS, L_INVOLUCRADOS):
        for k, filas in enumerate(paginas[indice]):
            slide = s[inicio[indice] + k]
            _llenar_tabla(_tabla(slide), filas)
            _titulo_continuacion(slide, k)
    for k, bloques in enumerate(paginas[L_PLAN_ACCION]):
        slide = s[inicio[L_PLAN_ACCION] + k]
        _plan_accion(slide, bloques)
        _titulo_continuacion(slide, k)
    _conclusiones(s[inicio[L_CONCLUSIONES]], d)
    _dashboard(s[inicio[L_DASHBOARD]], d)
    _plan_trabajo(s[inicio[L_PLAN_TRABAJO]])
    for k, pagina in enumerate(paginas[L_BRIEF]):
        _brief(s[inicio[L_BRIEF] + k], d, pagina[0] if pagina else None)
    for k, filas in enumerate(paginas[L_ENTREVISTAS]):
        slide = s[inicio[L_ENTREVISTAS] + k]
        _entrevistas_contadores(slide, d)
        _llenar_tabla(_tabla(slide), filas)
        _titulo_continuacion(slide, k)
    for k, filas in enumerate(paginas[L_MATRIZ]):
        slide = s[inicio[L_MATRIZ] + k]
        _llenar_tabla(_tabla(slide), filas)
        _titulo_continuacion(slide, k)
    _evidencias(s[inicio[L_EVIDENCIAS]], d)

    salida = io.BytesIO()
    prs.save(salida)
    return salida.getvalue()
