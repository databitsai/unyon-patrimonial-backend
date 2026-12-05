"""Claude Context Builder: datos estructurados de BD + filtros de retrieval por entidad."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from supabase import Client

from app.application import diferencias_service
from app.application.mappers.involucrado_mapper import CODIGOS_CATALOGO, age_from_birth, full_name
from app.infrastructure.rag.models import EntityFilter
from app.infrastructure.repositories.supabase_caso_repository import SupabaseCasoRepository
from app.infrastructure.repositories.supabase_cierre_repository import SupabaseCierreRepository
from app.infrastructure.repositories.supabase_comentario_repository import (
    SupabaseComentarioRepository,
)
from app.infrastructure.repositories.supabase_document_repository import SupabaseDocumentRepository
from app.infrastructure.repositories.supabase_involucrado_repository import (
    SupabaseInvolucradoRepository,
)

logger = logging.getLogger(__name__)

ESTADO_EXTRACCION = {
    "PENDING": "en cola",
    "PROCESSING": "procesando",
    "DONE": "procesado",
    "FAILED": "con error",
    "UNSUPPORTED": "formato no soportado",
}
ESTADO_VALIDACION = {"APPROVED": "validado", "REJECTED": "rechazado", "PROCESSING": "por validar"}


@dataclass
class ContextoIA:
    entity_type: str
    entity_id: str
    nombre: str
    texto: str
    filtros: list[EntityFilter] = field(default_factory=list)
    documentos_total: int = 0
    documentos_indexados: int = 0
    documentos_pendientes: int = 0
    involucrados_total: int = 0
    # Estado real (caso): la IA no debe dar por hecho lo que estos datos contradicen.
    investigador_asignado: bool = True
    entrevistas_realizadas: int = 0
    entrevistas_por_hacer: int = 0


def _linea(etiqueta: str, valor: Any) -> str | None:
    if valor is None or (isinstance(valor, str) and not valor.strip()):
        return None
    return f"- {etiqueta}: {valor}"


def _recorte(texto: Any, n: int) -> str:
    t = " ".join(str(texto or "").split())
    return t if len(t) <= n else t[:n] + "…"


def _fecha(valor: Any) -> str:
    return str(valor)[:10] if valor else ""


def _anios_desde(valor: date | None) -> int | None:
    return age_from_birth(valor)


def _parse_fecha(valor: Any) -> date | None:
    try:
        return date.fromisoformat(str(valor)[:10]) if valor else None
    except ValueError:
        return None


def _documentos(rows: list[dict[str, Any]]) -> tuple[list[str], int, int]:
    lineas: list[str] = []
    indexados = pendientes = 0
    for r in rows:
        meta = r.get("metadata") if isinstance(r.get("metadata"), dict) else {}
        ext = meta.get("extraction") if isinstance(meta.get("extraction"), dict) else {}
        estado = str(ext.get("status") or "")
        if estado == "DONE" and ext.get("chunks"):
            indexados += 1
        elif estado in ("PENDING", "PROCESSING"):
            pendientes += 1
        partes = [meta.get("original_file_name") or r.get("document_name") or "documento"]
        codigo = meta.get("document_code")
        if codigo:
            partes.append(f"tipo: {CODIGOS_CATALOGO.get(codigo, codigo)}")
        if meta.get("validation_status"):
            partes.append(f"validación: {ESTADO_VALIDACION.get(meta['validation_status'], meta['validation_status'])}")
        if estado:
            partes.append(f"IA: {ESTADO_EXTRACCION.get(estado, estado)}")
        if r.get("uploaded_at"):
            partes.append(f"subido {_fecha(r['uploaded_at'])}")
        lineas.append("- " + " · ".join(partes))
        if estado == "DONE" and ext.get("tabla"):
            # Hojas de cálculo: el resumen calculado (sumas, conteos) para preguntas de totales.
            lineas.append("  Resumen calculado de la hoja de cálculo:")
            lineas.extend(f"  {l}" for l in str(ext["tabla"]).splitlines()[:30])
    return lineas, indexados, pendientes


def construir(db: Client, entity_type: str, entity_id: str) -> ContextoIA:
    if entity_type == "involucrado":
        return _contexto_involucrado(db, entity_id)
    if entity_type == "caso":
        return _contexto_caso(db, entity_id)
    raise ValueError(f"Entidad no soportada: {entity_type}")


def _casos_del_involucrado(db: Client, collaborator_id: str) -> list[str]:
    try:
        parts = (
            db.table("case_participants")
            .select("case_id")
            .eq("collaborator_id", collaborator_id)
            .execute()
        ).data or []
    except Exception:  # noqa: BLE001
        logger.exception("No se pudieron cargar los casos del involucrado %s", collaborator_id)
        return []
    repo = SupabaseCasoRepository(db)
    lineas: list[str] = []
    for case_id in {str(p["case_id"]) for p in parts if p.get("case_id")}:
        caso = repo.get_by_id(case_id)
        if caso is None:
            continue
        participantes = repo.list_participantes(case_id)
        rol = next((p["rol"] for p in participantes if p["collaborator_id"] == collaborator_id), "Participante")
        otros = [f"{p['nombre']} ({p['rol']})" for p in participantes if p["collaborator_id"] != collaborator_id]
        lineas.append(
            f"- {caso.case_number} «{caso.case_name}» · estado {caso.status} · tema {caso.type_name or 'sin tema'}"
            f" · su rol: {rol}. Resumen: {_recorte(caso.description, 300)}"
            + (f" Otros involucrados: {', '.join(otros)}." if otros else "")
        )
    return lineas


def _contexto_involucrado(db: Client, collaborator_id: str) -> ContextoIA:
    inv = SupabaseInvolucradoRepository(db).get_by_id(collaborator_id)
    if inv is None:
        raise LookupError("Involucrado no encontrado")
    nombre = full_name(inv)
    docs = SupabaseDocumentRepository(db).list_by_collaborator(collaborator_id)
    lineas_docs, indexados, pendientes = _documentos(docs)
    antiguedad = _anios_desde(inv.hire_date)

    datos = [
        _linea("Número de empleado", inv.employee_number),
        _linea("Puesto", inv.position_name),
        _linea("Tipo de puesto", inv.employee_type),
        _linea("Área", inv.area),
        _linea("Sede", inv.site_name),
        _linea("Jefe inmediato", inv.supervisor_name),
        _linea("Personas a cargo", inv.people_in_charge or None),
        _linea(
            "Fecha de ingreso",
            f"{_fecha(inv.hire_date)} (antigüedad aprox. {antiguedad} años)" if inv.hire_date else None,
        ),
        _linea(
            "Fecha de nacimiento",
            f"{_fecha(inv.birth_date)} (edad {age_from_birth(inv.birth_date)} años)" if inv.birth_date else None,
        ),
        _linea("Sexo", inv.gender),
        _linea("Lugar de origen", inv.place_of_origin),
        _linea("Estudios", inv.education_level),
        _linea("Estado civil", inv.marital_status),
        _linea("Hijos", inv.children_summary),
        _linea("Domicilio", inv.address),
        _linea("CURP", inv.curp),
        _linea("RFC", inv.rfc),
        _linea(
            "Empleo anterior",
            " · ".join(
                p
                for p in [inv.previous_company, inv.previous_position, inv.previous_period, inv.previous_exit_reason]
                if p
            )
            or None,
        ),
        _linea("Conflicto de interés declarado", inv.conflict_of_interest),
        _linea("Redes sociales", inv.social_networks),
        _linea("Estatus", "activo" if inv.active else "inactivo"),
    ]
    casos = _casos_del_involucrado(db, collaborator_id)
    texto = "\n".join(
        [
            f"Fecha de hoy: {date.today().isoformat()}",
            f"# Involucrado: {nombre} (involucrado {collaborator_id})",
            "## Datos registrados",
            *[d for d in datos if d],
            f"## Casos relacionados ({len(casos)})",
            *(casos or ["- Sin casos vinculados"]),
            f"## Documentos del expediente ({len(docs)})",
            *(lineas_docs or ["- Sin documentos"]),
        ]
    )
    return ContextoIA(
        entity_type="involucrado",
        entity_id=collaborator_id,
        nombre=nombre,
        texto=texto,
        filtros=[EntityFilter("involucrado", (collaborator_id,))],
        documentos_total=len(docs),
        documentos_indexados=indexados,
        documentos_pendientes=pendientes,
    )


def _contexto_caso(db: Client, case_id: str) -> ContextoIA:
    repo = SupabaseCasoRepository(db)
    caso = repo.get_by_id(case_id)
    if caso is None:
        raise LookupError("Caso no encontrado")
    extra = repo.get_detalle_extra(case_id)
    denuncia = extra.get("denuncia") or {}
    participantes = repo.list_participantes(case_id)
    docs = SupabaseDocumentRepository(db).list_by_case(case_id)
    lineas_docs, indexados, pendientes = _documentos(docs)

    perfiles: dict[str, dict[str, Any]] = {}
    ids = [p["collaborator_id"] for p in participantes if p.get("collaborator_id")]
    if ids:
        try:
            res = (
                db.table("collaborators")
                .select(
                    "id, position_name, area, site_name, gender, birth_date, marital_status, children_summary, "
                    "education_level, hire_date, supervisor_name"
                )
                .in_("id", ids)
                .execute()
            )
            perfiles = {str(r["id"]): r for r in res.data or []}
        except Exception:  # noqa: BLE001
            logger.exception("No se pudieron cargar los perfiles de involucrados del caso %s", case_id)

    lineas_personas = []
    for p in participantes:
        perfil = perfiles.get(p["collaborator_id"], {})
        nacimiento = _parse_fecha(perfil.get("birth_date"))
        ingreso = _parse_fecha(perfil.get("hire_date"))
        detalle = " · ".join(
            x
            for x in [
                perfil.get("position_name"),
                perfil.get("area"),
                perfil.get("gender"),
                f"{age_from_birth(nacimiento)} años ({_fecha(nacimiento)})" if nacimiento else None,
                " y ".join(v for v in [perfil.get("marital_status"), perfil.get("children_summary")] if v) or None,
                f"escolaridad {perfil['education_level']}" if perfil.get("education_level") else None,
                f"antigüedad {age_from_birth(ingreso)} años (ingreso {_fecha(ingreso)})" if ingreso else None,
                f"jefe directo {perfil['supervisor_name']}" if perfil.get("supervisor_name") else None,
            ]
            if x
        )
        lineas_personas.append(
            f"- {p['nombre']} (involucrado {p['collaborator_id']}) — {p['rol']}"
            f"{' (principal)' if p['is_primary'] else ''}"
            + (f" · {detalle}" if detalle else "")
        )

    docs_personas: list[str] = []
    doc_repo = SupabaseDocumentRepository(db)
    for p in participantes:
        try:
            lineas, _, _ = _documentos(doc_repo.list_by_collaborator(p["collaborator_id"]))
        except Exception:  # noqa: BLE001
            lineas = []
        docs_personas += [f"{linea} · de {p['nombre']}" for linea in lineas]

    try:
        comentarios = SupabaseComentarioRepository(db).list_by_case(case_id)[:10]
    except Exception:  # noqa: BLE001
        comentarios = []
    try:
        cierre = SupabaseCierreRepository(db).get_closure(case_id) or {}
    except Exception:  # noqa: BLE001
        cierre = {}

    diferencias = diferencias_service.texto_para_ia(db, case_id)
    lineas_entrevistas, realizadas, por_hacer = _estado_entrevistas(db, case_id, participantes)

    datos = [
        _linea("Folio", caso.case_number),
        _linea("Estado", caso.status),
        _linea("Prioridad", caso.priority_name),
        _linea("Tema", caso.type_name),
        _linea("Subtema", extra.get("subtema")),
        _linea("Sitio", " · ".join(x for x in [extra.get("sitio"), extra.get("region")] if x) or None),
        _linea("Fecha de alta", _fecha(caso.created_at)),
        # Explícito aunque no haya: si no, la IA suponía que la asignación ya estaba hecha.
        _linea("Investigador", caso.reviewer_name or "Sin asignar"),
        _linea("Resumen de la denuncia", caso.description),
        _linea(
            "Denunciante",
            "Anónimo: no hay datos personales del denunciante ni es un colaborador del catálogo"
            if denuncia.get("anonima")
            else None,
        ),
        _linea("Medio de denuncia", denuncia.get("medio")),
        _linea("Fecha aproximada de los hechos", denuncia.get("fechaHechos")),
        _linea("Empresa", denuncia.get("empresa")),
        _linea("Otra empresa", denuncia.get("otraEmpresa")),
        _linea("Ciudad", denuncia.get("ciudad")),
        _linea("Área", denuncia.get("area")),
        _linea("Mensaje original", _recorte(denuncia.get("mensaje"), 2500) or None),
    ]
    conclusion = [
        _linea("Tema investigado", cierre.get("investigated_topic")),
        _linea("Conclusión", _recorte(cierre.get("conclusion"), 1200) or None),
        _linea("Consecuencia", cierre.get("consequence")),
        _linea("Cerrado el", _fecha(cierre.get("closed_at")) or None),
    ]
    lineas_comentarios = [
        f"- {_fecha(c.get('created_at'))} · {c.get('created_by_name') or 'Investigador'}: {_recorte(c.get('body'), 400)}"
        for c in comentarios
    ]
    texto = "\n".join(
        [
            f"Fecha de hoy: {date.today().isoformat()}",
            f"# Caso: {caso.case_name} (caso {case_id})",
            "## Datos del caso",
            *[d for d in datos if d],
            f"## Involucrados ({len(participantes)})",
            *(lineas_personas or ["- Sin involucrados vinculados"]),
            f"## Entrevistas ({realizadas} realizadas de {por_hacer} por hacer)",
            *(lineas_entrevistas or ["- Ninguna entrevista registrada"]),
            f"## Actualizaciones del investigador (últimas {len(lineas_comentarios)})",
            *(lineas_comentarios or ["- Sin actualizaciones"]),
            *(["## Cierre", *[c for c in conclusion if c]] if any(conclusion) else []),
            f"## Documentos del caso ({len(docs)})",
            *(lineas_docs or ["- Sin documentos"]),
            f"## Documentos de los involucrados ({len(docs_personas)})",
            *(docs_personas or ["- Sin documentos"]),
            # Lo que un documento dice distinto a lo registrado y nadie ha decidido: son hechos en disputa.
            *(["## Diferencias sin resolver entre documentos y datos registrados", *diferencias] if diferencias else []),
        ]
    )
    return ContextoIA(
        entity_type="caso",
        entity_id=case_id,
        nombre=caso.case_name or caso.case_number,
        texto=texto,
        filtros=[EntityFilter("caso", (case_id,)), EntityFilter("involucrado", tuple(ids))],
        documentos_total=len(docs),
        documentos_indexados=indexados,
        documentos_pendientes=pendientes,
        involucrados_total=len(participantes),
        investigador_asignado=bool(getattr(caso, "reviewer_user_id", None) or caso.reviewer_name),
        entrevistas_realizadas=realizadas,
        entrevistas_por_hacer=por_hacer,
    )


_ESTATUS_ENTREVISTA = {"done": "realizada", "plan": "programada", "omit": "omitida"}


def _estado_entrevistas(
    db: Client, case_id: str, participantes: list[dict[str, Any]]
) -> tuple[list[str], int, int]:
    """Estado de entrevista de cada involucrado (y de las agregadas a mano), con el mismo conteo que el KPI
    "Entrevistas" de Planeación: por hacer = involucrados + manuales − omitidas."""
    try:
        filas = (
            db.table("case_interviews").select("collaborator_id, person_name, person_role, status").eq("case_id", case_id).execute().data
            or []
        )
    except Exception:  # noqa: BLE001
        logger.exception("No se pudieron leer las entrevistas del caso %s", case_id)
        filas = []
    por_persona = {str(f["collaborator_id"]): f for f in filas if f.get("collaborator_id")}
    manuales = [f for f in filas if not f.get("collaborator_id")]
    lineas = [
        f"- {p['nombre']} ({p['rol']}): "
        + _ESTATUS_ENTREVISTA.get(str((por_persona.get(str(p["collaborator_id"])) or {}).get("status")), "sin programar")
        for p in participantes
    ]
    lineas += [
        f"- {f.get('person_name') or 'Persona'} ({f.get('person_role') or 'sin rol'}): "
        + _ESTATUS_ENTREVISTA.get(str(f.get("status")), "sin programar")
        for f in manuales
    ]
    realizadas = sum(1 for f in filas if f.get("status") == "done")
    omitidas = sum(1 for f in filas if f.get("status") == "omit")
    por_hacer = max(0, len(participantes) + len(manuales) - omitidas)
    return lineas, realizadas, por_hacer
