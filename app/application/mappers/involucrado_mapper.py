"""Mapeo entidad Involucrado → DTOs de API (camelCase / UI)."""

from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from datetime import date
from typing import Any

from app.application.mappers.ia_mapper import extraccion_dto
from app.core.entities.involucrado import Involucrado
from app.schemas.involucrado import (
    AnalisisDto,
    ArchivoDocumentoDto,
    CategoriaValidacionDto,
    DocumentoDto,
    EmpresaDto,
    EvaluacionDto,
    InvolucradoDetalle,
    InvolucradoListItem,
    ValidacionesResumen,
)

STATUS_UI = {
    "APPROVED": "validado",
    "PENDING": "pendiente",
    "PROCESSING": "procesando",
    "IN_REVIEW": "pendiente",
    "REJECTED": "rechazado",
    "NOT_APPLICABLE": "no_aplica",
}

# Misma estructura que la pantalla anterior de Involucrados.
# Si validation_types está vacío, este catálogo es el listado visible.
CATALOGO_DOCUMENTOS: list[tuple[str, str, str, list[str]]] = [
    (
        "expediente_base",
        "Expediente base",
        "Obligatorio",
        [
            "Contrato de trabajo vigente y firmado",
            "Solicitud de empleo",
            "CURP",
            "Constancia de Situación Fiscal (RFC)",
            "Acta de nacimiento",
            "Comprobante de domicilio",
            "Registro de beneficiarios",
            "Carta de confidencialidad firmada",
            "Código de Conducta firmado",
            "Carta de Conflicto de Intereses firmada",
        ],
    ),
    (
        "rh_compliance",
        "RH y Compliance",
        "Compliance/RH",
        [
            "Constancia de estudios",
            "Investigación laboral",
            "Pruebas de valores",
            "Examen médico",
        ],
    ),
    (
        "condicionales",
        "Condicionales",
        "Condicional",
        [
            "Licencia de manejo",
            "Carta de no antecedentes penales",
            "Carta de no adeudo emitida por INFONAVIT",
            "Acta de matrimonio",
        ],
    ),
]


def codigo_documento(nombre: str) -> str:
    """Slug estable del tipo de documento; el front lo calcula igual."""
    ascii_name = unicodedata.normalize("NFD", nombre).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "_", ascii_name.lower()).strip("_")


CODIGOS_CATALOGO: dict[str, str] = {
    codigo_documento(nombre): nombre
    for _key, _titulo, _clasif, docs in CATALOGO_DOCUMENTOS
    for nombre in docs
}


def archivo_dto(row: dict[str, Any]) -> ArchivoDocumentoDto:
    meta = row.get("metadata") if isinstance(row.get("metadata"), dict) else {}
    name = row.get("document_name") or ""
    return ArchivoDocumentoDto(
        id=str(row["id"]),
        nombre=meta.get("original_file_name") or name,
        contentType=row.get("mime_type") or "application/octet-stream",
        tamano=int(row.get("file_size_bytes") or 0),
        subidoEn=str(row["uploaded_at"]) if row.get("uploaded_at") else None,
        estado=STATUS_UI.get(str(meta.get("validation_status") or "").upper(), "procesando"),  # type: ignore[arg-type]
        validadoPor=meta.get("validated_by_name"),
        validadoEn=meta.get("validated_at"),
        codigo=meta.get("document_code"),
        extraccion=extraccion_dto(meta),
    )


def full_name(inv: Involucrado) -> str:
    parts = [inv.first_name, inv.paternal_last_name or "", inv.maternal_last_name or ""]
    return " ".join(p for p in parts if p).strip() or "Sin nombre"


def age_from_birth(birth: date | None) -> int | None:
    if not birth:
        return None
    today = date.today()
    years = today.year - birth.year
    if (today.month, today.day) < (birth.month, birth.day):
        years -= 1
    return years


def fmt_date(value: date | None) -> str | None:
    if not value:
        return None
    return value.strftime("%d/%m/%y")


def to_list_item(
    inv: Involucrado,
    resumen: dict[str, int] | None = None,
) -> InvolucradoListItem:
    r = resumen or {}
    return InvolucradoListItem(
        id=inv.id,
        nombre=full_name(inv),
        numeroEmpleado=inv.employee_number,
        area=inv.area,
        tipo=inv.position_name or inv.employee_type,
        edad=age_from_birth(inv.birth_date),
        estudios=inv.education_level,
        ingreso=fmt_date(inv.hire_date),
        domicilio=inv.address,
        validacionesResumen=ValidacionesResumen(
            total=int(r.get("total", 0)),
            validados=int(r.get("validados", 0)),
            pendientes=int(r.get("pendientes", 0)),
            rechazados=int(r.get("rechazados", 0)),
        ),
    )


def _norm(value: str) -> str:
    return " ".join(value.lower().strip().split())


def _clasificar(nombre: str, code: str = "") -> tuple[str, str, str]:
    target = _norm(nombre)
    code_n = _norm(code)
    for key, titulo, clasif, docs in CATALOGO_DOCUMENTOS:
        for doc in docs:
            if target == _norm(doc) or code_n == _norm(doc):
                return key, titulo, clasif
    blob = f"{target} {code_n}"
    if any(word in blob for word in ("licencia", "penal", "infonavit", "matrimonio")):
        return "condicionales", "Condicionales", "Condicional"
    if any(word in blob for word in ("estudio", "médico", "medico", "valores", "compliance", "investigación laboral", "investigacion laboral")):
        return "rh_compliance", "RH y Compliance", "Compliance/RH"
    return "expediente_base", "Expediente base", "Obligatorio"


def _status_de(row: dict[str, Any] | None) -> str:
    if not row:
        return "pendiente"
    return STATUS_UI.get(str(row.get("status") or "").upper(), "pendiente")


def _catalogo_vacio() -> list[CategoriaValidacionDto]:
    return [
        CategoriaValidacionDto(
            key=key,
            titulo=titulo,
            clasificacion=clasif,  # type: ignore[arg-type]
            documentos=[
                DocumentoDto(
                    nombre=nombre,
                    estado="pendiente",
                    nota="",
                    clasificacion=clasif,  # type: ignore[arg-type]
                    codigo=codigo_documento(nombre),
                )
                for nombre in docs
            ],
        )
        for key, titulo, clasif, docs in CATALOGO_DOCUMENTOS
    ]


def build_validaciones(
    type_rows: list[dict[str, Any]] | None,
    raw_rows: list[dict[str, Any]] | None,
    document_rows: list[dict[str, Any]] | None = None,
) -> list[CategoriaValidacionDto]:
    """Catálogo de documentos del involucrado.

    Siempre se muestra el catálogo completo (el mismo de Abuso de poder) para
    todos los casos/involucrados. El estado se toma de participant_validations
    cuando hay match por validation_type_id o por nombre.
    """
    types = type_rows or []
    rows = raw_rows or []
    by_type: dict[int, dict[str, Any]] = {}
    for row in rows:
        type_id = row.get("validation_type_id")
        if type_id is None:
            continue
        by_type[int(type_id)] = row

    # Estados/notas indexados por nombre normalizado (desde BD).
    status_by_name: dict[str, tuple[str, str]] = {}
    for tipo in types:
        nombre = str(tipo.get("name") or tipo.get("code") or "")
        if not nombre:
            continue
        type_id = tipo.get("id")
        match = by_type.get(int(type_id)) if type_id is not None else None
        nota = ""
        if match and match.get("review_notes"):
            nota = str(match.get("review_notes"))
        elif tipo.get("description"):
            nota = str(tipo.get("description"))
        status_by_name[_norm(nombre)] = (_status_de(match), nota)

    for row in rows:
        vt = row.get("validation_types") or {}
        if isinstance(vt, list):
            vt = vt[0] if vt else {}
        nombre = ""
        if isinstance(vt, dict):
            nombre = str(vt.get("name") or vt.get("code") or "")
        if not nombre:
            continue
        key_n = _norm(nombre)
        if key_n not in status_by_name:
            status_by_name[key_n] = (
                STATUS_UI.get(str(row.get("status") or "").upper(), "pendiente"),
                str(row.get("review_notes") or ""),
            )

    archivos_por_codigo: dict[str, list[ArchivoDocumentoDto]] = defaultdict(list)
    for row in document_rows or []:
        meta = row.get("metadata") if isinstance(row.get("metadata"), dict) else {}
        codigo = meta.get("document_code")
        if codigo:
            archivos_por_codigo[str(codigo)].append(archivo_dto(row))

    catalog = _catalogo_vacio()
    for cat in catalog:
        for doc in cat.documentos:
            overlay = status_by_name.get(_norm(doc.nombre))
            if overlay:
                doc.estado = overlay[0]  # type: ignore[assignment]
                if overlay[1]:
                    doc.nota = overlay[1]
            archivos = sorted(
                archivos_por_codigo.get(doc.codigo, []),
                key=lambda a: a.subidoEn or "",
                reverse=True,
            )
            if archivos:
                doc.archivos = archivos
                # El archivo más reciente define el estado del documento.
                doc.estado = archivos[0].estado
    return catalog


def _group_validaciones(raw_rows: list[dict[str, Any]]) -> list[CategoriaValidacionDto]:
    groups: dict[str, CategoriaValidacionDto] = {}

    for row in raw_rows:
        vt = row.get("validation_types") or {}
        if isinstance(vt, list):
            vt = vt[0] if vt else {}

        category = (vt.get("category") if isinstance(vt, dict) else None) or "general"
        title = (vt.get("name") if isinstance(vt, dict) else None) or f"Tipo {row.get('validation_type_id')}"
        code = (vt.get("code") if isinstance(vt, dict) else None) or str(row.get("validation_type_id") or category)

        clasif = "Obligatorio"
        cat_lower = str(category).lower()
        if "compliance" in cat_lower or "rh" in cat_lower:
            clasif = "Compliance/RH"
        elif "condicional" in cat_lower or "conditional" in cat_lower:
            clasif = "Condicional"

        if category not in groups:
            groups[category] = CategoriaValidacionDto(
                key=str(category),
                titulo=str(category).replace("_", " ").title(),
                clasificacion=clasif,  # type: ignore[arg-type]
                documentos=[],
            )

        status = STATUS_UI.get(str(row.get("status") or "").upper(), "pendiente")
        groups[category].documentos.append(
            DocumentoDto(
                nombre=str(title),
                estado=status,  # type: ignore[arg-type]
                nota=row.get("review_notes") or "",
                clasificacion=clasif,  # type: ignore[arg-type]
            )
        )

    return list(groups.values())


def _map_evaluaciones(raw: list[dict[str, Any]] | None) -> list[EvaluacionDto]:
    out: list[EvaluacionDto] = []
    for item in raw or []:
        if not isinstance(item, dict):
            continue
        out.append(
            EvaluacionDto(
                titulo=str(item.get("titulo") or item.get("title") or ""),
                relevante=str(item.get("relevante") or item.get("relevant") or ""),
                detalle=str(item.get("detalle") or item.get("detail") or ""),
            )
        )
    return out


def to_detalle(
    inv: Involucrado,
    resumen: dict[str, int] | None = None,
    validacion_rows: list[dict[str, Any]] | None = None,
    validation_types: list[dict[str, Any]] | None = None,
    document_rows: list[dict[str, Any]] | None = None,
) -> InvolucradoDetalle:
    base = to_list_item(inv, resumen)
    antecedentes: list[EmpresaDto] = []
    if inv.previous_company or inv.previous_position:
        antecedentes.append(
            EmpresaDto(
                nombre=inv.previous_company or "",
                puesto=inv.previous_position or "",
                periodo=inv.previous_period or "",
                motivoSalida=inv.previous_exit_reason or "",
            )
        )

    analisis = AnalisisDto(
        puesto=inv.position_name or inv.employee_type or "",
        area=inv.area or "",
        fechaIngreso=fmt_date(inv.hire_date) or "",
        nomina=inv.employee_number or "",
        sede=inv.site_name or "",
        lider=inv.supervisor_name or "",
        edad=age_from_birth(inv.birth_date),
        direccion=inv.address or "",
        estadoCivil=inv.marital_status or "",
        hijos=inv.children_summary or "",
        formacion=inv.education_level or "",
        antecedentesLaborales=antecedentes,
        evaluaciones=_map_evaluaciones(inv.evaluations),
        redesSociales=inv.social_networks or "",
        conflictoInteres=inv.conflict_of_interest or "",
        curp=inv.curp or "",
        rfc=inv.rfc or "",
    )

    return InvolucradoDetalle(
        **base.model_dump(),
        sede=inv.site_name,
        lider=inv.supervisor_name,
        estadoCivil=inv.marital_status,
        hijos=inv.children_summary,
        conflictoInteres=inv.conflict_of_interest,
        gender=inv.gender,
        active=inv.active,
        validaciones=build_validaciones(validation_types, validacion_rows, document_rows),
        analisis=analisis,
    )
