"""Campos REALES de cases / collaborators que la IA puede completar desde documentos."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from datetime import date
from typing import Any


@dataclass(frozen=True)
class CampoEntidad:
    columna: str
    etiqueta: str
    descripcion: str
    tipo: str = "texto"


@dataclass(frozen=True)
class PerfilEntidad:
    """Cómo se enriquece e indexa cada entidad de la plataforma."""

    entity_type: str
    etiqueta: str
    tabla: str
    campos: tuple[CampoEntidad, ...]


CAMPOS_INVOLUCRADO: tuple[CampoEntidad, ...] = (
    CampoEntidad("first_name", "Nombre(s)", "Nombre(s) de pila, sin apellidos", "nombre"),
    CampoEntidad("paternal_last_name", "Apellido paterno", "Primer apellido", "nombre"),
    CampoEntidad("maternal_last_name", "Apellido materno", "Segundo apellido", "nombre"),
    CampoEntidad("gender", "Sexo", "Masculino o Femenino", "sexo"),
    CampoEntidad("birth_date", "Fecha de nacimiento", "Fecha de nacimiento", "fecha"),
    CampoEntidad("place_of_origin", "Lugar de origen", "Lugar o entidad federativa de nacimiento"),
    CampoEntidad(
        "education_level",
        "Estudios",
        "Máximo nivel de estudios: Primaria, Secundaria, Preparatoria, Técnico, Licenciatura, Maestría o Doctorado",
        "estudios",
    ),
    CampoEntidad("hire_date", "Fecha de ingreso", "Fecha de ingreso a la empresa actual", "fecha"),
    CampoEntidad("position_name", "Puesto", "Puesto actual en la empresa"),
    CampoEntidad(
        "employee_type",
        "Tipo de puesto",
        "Nivel organizacional: OPERATIVO, SUPERVISOR, GERENTE, DIRECTOR, COORDINADOR u OTRO",
    ),
    CampoEntidad("area", "Área", "Área o departamento actual"),
    CampoEntidad("site_name", "Sede", "Sede, sucursal o centro de trabajo"),
    CampoEntidad("supervisor_name", "Jefe inmediato", "Nombre del jefe inmediato"),
    CampoEntidad("address", "Domicilio", "Domicilio particular completo"),
    CampoEntidad(
        "marital_status",
        "Estado civil",
        "Soltero(a), Casado(a), Divorciado(a), Unión libre o Viudo(a)",
        "estado_civil",
    ),
    CampoEntidad("children_summary", "Hijos", "Número y/o edades de los hijos"),
    CampoEntidad("previous_company", "Empresa anterior", "Empresa del empleo anterior"),
    CampoEntidad("previous_position", "Puesto anterior", "Puesto en el empleo anterior"),
    CampoEntidad("previous_period", "Periodo anterior", "Periodo del empleo anterior"),
    CampoEntidad("previous_exit_reason", "Motivo de salida", "Motivo de salida del empleo anterior"),
    CampoEntidad(
        "conflict_of_interest",
        "Conflicto de interés",
        "Conflicto de interés declarado (familiares en la empresa, relación con proveedores, etc.)",
    ),
    # Migración 006: si la columna aún no existe, se omite.
    CampoEntidad("curp", "CURP", "CURP de 18 caracteres", "curp"),
    CampoEntidad("rfc", "RFC", "RFC con homoclave", "rfc"),
)

CAMPOS_CASO: tuple[CampoEntidad, ...] = (
    CampoEntidad(
        "complaint_channel",
        "Medio de denuncia",
        "Medio por el que llegó la denuncia (Línea ética, Correo electrónico, Presencial, etc.)",
    ),
    CampoEntidad("complaint_event_date", "Fecha de los hechos", "Fecha aproximada de los hechos, como texto"),
    CampoEntidad("complaint_company", "Empresa", "Empresa donde ocurrieron los hechos"),
    CampoEntidad("complaint_other_company", "Otra empresa", "Otra empresa involucrada (proveedor, cliente)"),
    CampoEntidad("complaint_city", "Ciudad y país", "Ciudad y país donde ocurrieron los hechos"),
    CampoEntidad("complaint_area", "Área", "Área o departamento donde ocurrieron los hechos"),
    CampoEntidad(
        "complaint_message",
        "Mensaje de la denuncia",
        "Relato original de la denuncia; solo si el documento ES la denuncia original",
    ),
)

PERFIL_INVOLUCRADO = PerfilEntidad("involucrado", "Involucrado (colaborador)", "collaborators", CAMPOS_INVOLUCRADO)
PERFIL_CASO = PerfilEntidad("caso", "Caso de investigación", "cases", CAMPOS_CASO)
PERFILES = {p.entity_type: p for p in (PERFIL_INVOLUCRADO, PERFIL_CASO)}


# ---------------------------------------------------------------- normalización

_VACIOS = {"", "null", "none", "n/a", "na", "no aplica", "no disponible", "no especificado", "-", "--"}
_MESES = {
    "ene": 1, "feb": 2, "mar": 3, "abr": 4, "may": 5, "jun": 6,
    "jul": 7, "ago": 8, "sep": 9, "set": 9, "oct": 10, "nov": 11, "dic": 12,
}
_CURP_RE = re.compile(r"^[A-Z]{4}\d{6}[HMX][A-Z]{5}[A-Z0-9]\d$")
_RFC_RE = re.compile(r"^[A-ZÑ&]{3,4}\d{6}[A-Z0-9]{3}$")
_ESTUDIOS = [
    ("doctor", "Doctorado"),
    ("maestr", "Maestría"),
    ("licenci", "Licenciatura"),
    ("lic.", "Licenciatura"),
    ("ingenier", "Licenciatura"),
    ("tecnic", "Técnico"),
    ("bachiller", "Preparatoria"),
    ("preparatori", "Preparatoria"),
    ("secundari", "Secundaria"),
    ("primari", "Primaria"),
]
_ESTADO_CIVIL = [
    ("solter", "Soltero(a)"),
    ("casad", "Casado(a)"),
    ("divorci", "Divorciado(a)"),
    ("viud", "Viudo(a)"),
    ("union libre", "Unión libre"),
    ("concubin", "Unión libre"),
]


def sin_acentos(texto: str) -> str:
    return unicodedata.normalize("NFD", texto).encode("ascii", "ignore").decode().lower()


def limpiar(valor: Any) -> str | None:
    if valor is None or isinstance(valor, (dict, list)):
        return None
    texto = " ".join(str(valor).split())
    return None if texto.lower() in _VACIOS else texto


def _fecha(texto: str) -> str | None:
    t = sin_acentos(texto).replace(" del ", " ").replace(" de ", " ")
    m = re.search(r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})", t)
    if m:
        y, mo, d = int(m[1]), int(m[2]), int(m[3])
    else:
        m = re.search(r"(\d{1,2})[-/. ](\d{1,2}|[a-z]{3,})[-/. ](\d{2,4})", t)
        if not m:
            return None
        d, y = int(m[1]), int(m[3])
        mo = int(m[2]) if m[2].isdigit() else _MESES.get(m[2][:3], 0)
        if y < 100:
            y += 1900 if y > date.today().year % 100 else 2000
    try:
        valor = date(y, mo, d)
    except ValueError:
        return None
    return valor.isoformat() if 1900 <= valor.year <= date.today().year else None


def _catalogo(texto: str, opciones: list[tuple[str, str]]) -> str:
    t = sin_acentos(texto)
    return next((v for clave, v in opciones if clave in t), texto)


def normalizar(campo: CampoEntidad, valor: Any) -> str | None:
    texto = limpiar(valor)
    if texto is None:
        return None
    if campo.tipo == "nombre":
        return texto.title()[:120]
    if campo.tipo == "fecha":
        return _fecha(texto)
    if campo.tipo == "curp":
        curp = re.sub(r"\s", "", texto).upper()
        return curp if _CURP_RE.match(curp) else None
    if campo.tipo == "rfc":
        rfc = re.sub(r"[\s-]", "", texto).upper()
        return rfc if _RFC_RE.match(rfc) else None
    if campo.tipo == "sexo":
        t = sin_acentos(texto)
        if t in ("h", "hombre", "masculino"):
            return "Masculino"
        # Documentos mexicanos (CURP): "M" = mujer.
        if t in ("m", "mujer", "femenino", "f"):
            return "Femenino"
        return None
    if campo.tipo == "estudios":
        return _catalogo(texto, _ESTUDIOS)[:120]
    if campo.tipo == "estado_civil":
        return _catalogo(texto, _ESTADO_CIVIL)[:60]
    return texto[:2000] if campo.columna == "complaint_message" else texto[:255]


def comparable(valor: Any) -> str:
    return re.sub(r"[^a-z0-9]", "", sin_acentos(str(valor or "")))


def equivalentes(registrado: Any, documento: Any, tipo: str = "texto") -> bool:
    """¿Dicen lo mismo? En texto libre (lugar, área, empresa), uno con menos detalle que el otro no
    es una diferencia: «Monclova» y «Monclova, Coahuila, México» son el mismo lugar."""
    a, b = comparable(registrado), comparable(documento)
    if a == b:
        return True
    if tipo != "texto" or not a or not b:
        return False
    corto, largo = sorted((a, b), key=len)
    return len(corto) >= 4 and corto in largo
