import logging
import re

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from supabase import Client

from app.api.dependencies import get_current_user, get_db, get_revisor_user, get_writer_user, require_feature
from app.api.v1.endpoints.bitacora import (
    CASO_CERRADO,
    CASO_CREADO,
    CASO_MODIFICADO,
    COLABORADOR_AGREGADO,
    COLABORADOR_QUITADO,
    DOCUMENTO_SUBIDO,
    INVESTIGADOR_ASIGNADO,
    etiqueta_caso,
    registrar_actividad,
)
from app.application.export import ppt_investigacion
from app.application.mappers.caso_mapper import to_detalle, to_list_item
from app.core.entities.caso import Caso
from app.infrastructure.repositories.supabase_caso_repository import (
    DENUNCIA_COLUMNS,
    SupabaseCasoRepository,
)
from app.infrastructure.repositories.supabase_involucrado_repository import (
    SupabaseInvolucradoRepository,
)
from app.schemas.caso import (
    AsignarInvestigadorBody,
    CambiarRolParticipanteBody,
    CaseSubtypeDto,
    CatalogItemDto,
    CasoDetalle,
    CasoListItem,
    CasoParticipanteDto,
    CreateCasoBody,
    DenunciaDto,
    InvestigadorDto,
    RolParticipanteDto,
    SitioDto,
    UpdateCasoBody,
    VincularParticipanteBody,
)

router = APIRouter(prefix="/cases", tags=["cases"])
logger = logging.getLogger(__name__)

ROL_PRINCIPAL = "DENUNCIADO_DIRECTO"

# Nombres legibles de los campos editables, para la bitácora.
CAMPO_LEGIBLE = {
    "caseName": "título",
    "description": "resumen",
    "caseTypeId": "tema",
    "caseSubtypeId": "subtema",
    "siteId": "sitio",
    "denuncia": "datos de la denuncia",
}


def _nombre_persona(persona) -> str:
    partes = (persona.first_name, persona.paternal_last_name, persona.maternal_last_name)
    return " ".join(p.strip() for p in partes if p and p.strip())

# Etiquetas anteriores -> code oficial de participant_roles.
ROLE_CODE = {
    "Principal": ROL_PRINCIPAL,
    "Imputado": ROL_PRINCIPAL,
    "denunciado": ROL_PRINCIPAL,
    "Testigo": "TESTIGO",
    "involucrado": "TESTIGO",
    "Denunciante": "DENUNCIANTE",
    "denunciante": "DENUNCIANTE",
}


def _role_code(label: str) -> str:
    label = label.strip()
    return ROLE_CODE.get(label, label.upper())

ACTION_STATUS = {
    "Pendiente": "PENDING",
    "En proceso": "IN_PROGRESS",
    "Completado": "COMPLETED",
    "Cancelado": "CANCELLED",
    "PENDING": "PENDING",
    "IN_PROGRESS": "IN_PROGRESS",
    "COMPLETED": "COMPLETED",
    "CANCELLED": "CANCELLED",
}


def _participantes_dto(repo: SupabaseCasoRepository, case_id: str) -> list[CasoParticipanteDto]:
    raw_parts = repo.list_participantes(case_id)
    return [
        CasoParticipanteDto(
            id=p["id"],
            collaboratorId=p["collaborator_id"],
            nombre=p["nombre"],
            rol=p["rol"],
            isPrimary=p["is_primary"],
            numeroEmpleado=p.get("numero_empleado"),
        )
        for p in raw_parts
    ]


def _detalle(repo: SupabaseCasoRepository, item: Caso) -> CasoDetalle:
    base = to_detalle(item, _participantes_dto(repo, item.id))
    extra = repo.get_detalle_extra(item.id)
    if "denuncia" in extra:
        extra["denuncia"] = DenunciaDto(**extra["denuncia"])
    return base.model_copy(update=extra)


def _validar_subtipo(repo: SupabaseCasoRepository, case_type_id: int | None, subtype_id: int) -> None:
    try:
        subtipos = repo.list_case_subtypes()
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=f"No se pudieron cargar los subtemas: {exc}") from exc
    subtipo = next((s for s in subtipos if s["id"] == subtype_id), None)
    if subtipo is None or subtipo["caseTypeId"] != case_type_id:
        raise HTTPException(status_code=400, detail="El subtema no corresponde al tema seleccionado")


def _denuncia_payload(denuncia: DenunciaDto) -> dict[str, str | bool | None]:
    data = denuncia.model_dump()
    payload: dict[str, str | bool | None] = {
        col: ((data.get(campo) or "").strip() or None) for campo, col in DENUNCIA_COLUMNS.items()
    }
    if denuncia.anonima is not None:
        payload["complaint_anonymous"] = denuncia.anonima
    return payload


@router.get("/", response_model=list[CasoListItem])
def list_cases(
    q: str | None = Query(default=None, description="Buscar por folio, nombre o descripción"),
    investigadorId: str | None = Query(
        default=None,
        description="Si se envía, solo casos asignados a ese investigador (profiles.id)",
    ),
    db: Client = Depends(get_db),
) -> list[CasoListItem]:
    repo = SupabaseCasoRepository(db)
    try:
        items = repo.list_all(q=q, investigador_id=investigadorId)
        return [to_list_item(i) for i in items]
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(
            status_code=502,
            detail=f"No se pudieron cargar los casos: {exc}",
        ) from exc


@router.get("/investigadores", response_model=list[InvestigadorDto])
def list_investigadores(db: Client = Depends(get_db)) -> list[InvestigadorDto]:
    repo = SupabaseCasoRepository(db)
    try:
        return [InvestigadorDto(**row) for row in repo.list_investigadores()]
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(
            status_code=502,
            detail=f"No se pudieron cargar los investigadores: {exc}",
        ) from exc


@router.get("/tipos", response_model=list[CatalogItemDto])
def list_case_types(db: Client = Depends(get_db)) -> list[CatalogItemDto]:
    repo = SupabaseCasoRepository(db)
    try:
        return [CatalogItemDto(**row) for row in repo.list_case_types()]
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(
            status_code=502,
            detail=f"No se pudieron cargar los tipos de caso: {exc}",
        ) from exc


@router.get("/subtipos", response_model=list[CaseSubtypeDto])
def list_case_subtypes(db: Client = Depends(get_db)) -> list[CaseSubtypeDto]:
    try:
        rows = SupabaseCasoRepository(db).list_case_subtypes()
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(
            status_code=502,
            detail=f"No se pudieron cargar los subtemas: {exc}",
        ) from exc
    return [CaseSubtypeDto(**row) for row in rows]


@router.get("/sitios", response_model=list[SitioDto])
def list_sites(db: Client = Depends(get_db)) -> list[SitioDto]:
    try:
        rows = SupabaseCasoRepository(db).list_sites()
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(
            status_code=502,
            detail=f"No se pudieron cargar los sitios: {exc}",
        ) from exc
    return [SitioDto(**row) for row in rows]


@router.get("/roles-participante", response_model=list[RolParticipanteDto])
def list_participant_roles(db: Client = Depends(get_db)) -> list[RolParticipanteDto]:
    try:
        rows = SupabaseInvolucradoRepository(db).list_participant_roles()
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(
            status_code=502,
            detail=f"No se pudieron cargar los roles de participante: {exc}",
        ) from exc
    return [RolParticipanteDto(**row) for row in rows]


@router.post("/", response_model=CasoDetalle, status_code=201)
def create_case(
    body: CreateCasoBody,
    db: Client = Depends(get_db),
    user: dict = Depends(get_current_user),
) -> CasoDetalle:
    """Crea un caso MVP y opcionalmente vincula participante + planes de acción."""
    caso_repo = SupabaseCasoRepository(db)
    inv_repo = SupabaseInvolucradoRepository(db)

    case_name = (body.caseName or "").strip()
    description = (body.description or "").strip() or None
    if not case_name:
        # fallback: usar tipo o descripción corta
        case_name = (description or "Nuevo caso")[:120]

    emp_ref = (body.employeeNumberRef or "").strip() or None
    investigador_id = (body.investigadorId or "").strip() or None
    collaborator_id = (body.collaboratorId or "").strip() or None
    created_by = str(user.get("id") or "").strip() or None

    # (collaborator_id, role_code, is_primary); se valida antes de crear el caso para no dejarlo a medias.
    participantes: list[tuple[str, str, bool]] = []
    for p in body.participantes:
        cid = p.collaboratorId.strip()
        role_code = _role_code(p.rol)
        if not cid or not role_code:
            raise HTTPException(status_code=400, detail="Participante no válido: falta persona o rol")
        participantes.append((cid, role_code, role_code == ROL_PRINCIPAL))
    if len({cid for cid, _, _ in participantes}) != len(participantes):
        raise HTTPException(
            status_code=400, detail="Una misma persona no puede tener dos roles en el caso"
        )
    for code in {code for _, code, _ in participantes}:
        try:
            role_id = inv_repo.find_role_id(code)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=502, detail=f"No se pudieron cargar los roles: {exc}") from exc
        if role_id is None:
            raise HTTPException(
                status_code=400,
                detail=f"El rol {code} no existe en participant_roles",
            )

    if body.caseSubtypeId is not None:
        _validar_subtipo(caso_repo, body.caseTypeId, body.caseSubtypeId)

    payload = {
        "case_name": case_name,
        "description": description,
        "case_type_id": body.caseTypeId,
        "priority_id": body.priorityId if body.priorityId is not None else 2,
        "reviewer_user_id": investigador_id,
        "employee_number_ref": emp_ref,
        "created_by": created_by,
        "status": "ACTIVE",
        "progress": 0,
        "linked_reports_count": 0,
    }
    if body.caseSubtypeId is not None:
        payload["case_subtype_id"] = body.caseSubtypeId
    if body.siteId is not None:
        payload["site_id"] = body.siteId
    if body.denuncia is not None:
        # Solo campos con valor: el alta no falla si las columnas de denuncia aún no existen.
        payload.update({k: v for k, v in _denuncia_payload(body.denuncia).items() if v})
    if body.completedAt:
        payload["completed_at"] = body.completedAt

    try:
        item = caso_repo.create_case(payload)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=f"No se pudo crear el caso: {exc}") from exc

    # Resolver colaborador por nómina si no vino id.
    if not participantes and not collaborator_id and emp_ref:
        collaborator_id = caso_repo.find_collaborator_id_by_employee_number(emp_ref)

    if not participantes and collaborator_id:
        role_code = _role_code(body.participantRole or "Imputado")
        participantes.append((collaborator_id, role_code, role_code == ROL_PRINCIPAL))

    for cid, role_code, is_primary in participantes:
        try:
            inv_repo.link_to_case(item.id, cid, role_code, is_primary=is_primary)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(
                status_code=502,
                detail=f"Caso creado, pero no se pudo vincular involucrado: {exc}",
            ) from exc

    actions_payload: list[dict] = []
    for plan in body.planes or []:
        action_type = (plan.actionType or "").strip()
        desc = (plan.description or "").strip()
        if not action_type and not desc:
            continue
        status = ACTION_STATUS.get((plan.status or "PENDING").strip(), "PENDING")
        actions_payload.append(
            {
                "action_type": action_type or "ACCION",
                "status": status,
                "description": desc or None,
            }
        )
    if actions_payload:
        try:
            caso_repo.create_case_actions(item.id, actions_payload)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(
                status_code=502,
                detail=f"Caso creado, pero no se pudieron guardar planes: {exc}",
            ) from exc

    refreshed = caso_repo.get_by_id(item.id) or item
    registrar_actividad(
        db, user, CASO_CREADO,
        caso_id=refreshed.id, objetivo_tipo="caso", objetivo_id=refreshed.id,
        objetivo=etiqueta_caso(refreshed.case_number, refreshed.case_name),
        detalles={"participantes": len(participantes)},
    )
    return _detalle(caso_repo, refreshed)


@router.patch("/{case_id}/investigador", response_model=CasoDetalle)
def asignar_investigador(
    case_id: str,
    body: AsignarInvestigadorBody,
    db: Client = Depends(get_db),
    user: dict = Depends(get_revisor_user),
) -> CasoDetalle:
    """Asigna (o quita, con null) el investigador del caso. Solo Investigador o Administrador."""
    repo = SupabaseCasoRepository(db)
    try:
        existing = repo.get_by_id(case_id)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=f"No se pudo cargar el caso: {exc}") from exc
    if existing is None:
        raise HTTPException(status_code=404, detail="Caso no encontrado")

    try:
        ok = repo.asignar_investigador(case_id, body.investigadorId)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(
            status_code=502,
            detail=f"No se pudo asignar el investigador: {exc}",
        ) from exc
    if not ok:
        raise HTTPException(status_code=404, detail="Investigador no encontrado")

    item = repo.get_by_id(case_id)
    if item is None:
        raise HTTPException(status_code=404, detail="Caso no encontrado")
    registrar_actividad(
        db, user, INVESTIGADOR_ASIGNADO,
        caso_id=case_id, objetivo_tipo="caso", objetivo_id=case_id,
        objetivo=etiqueta_caso(item.case_number, item.case_name),
        detalles={
            "investigador": (item.reviewer_name or "") if body.investigadorId else "",
            "anterior": existing.reviewer_name or "",
        },
    )
    return _detalle(repo, item)


@router.post("/{case_id}/participantes", response_model=CasoDetalle)
def vincular_participante(
    case_id: str,
    body: VincularParticipanteBody,
    db: Client = Depends(get_db),
    user: dict = Depends(get_current_user),
) -> CasoDetalle:
    """Vincula un involucrado existente (collaborators) al caso."""
    caso_repo = SupabaseCasoRepository(db)
    inv_repo = SupabaseInvolucradoRepository(db)

    try:
        existing = caso_repo.get_by_id(case_id)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=f"No se pudo cargar el caso: {exc}") from exc
    if existing is None:
        raise HTTPException(status_code=404, detail="Caso no encontrado")

    collaborator_id = (body.collaboratorId or "").strip()
    if not collaborator_id:
        raise HTTPException(status_code=400, detail="collaboratorId es obligatorio")

    try:
        persona = inv_repo.get_by_id(collaborator_id)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(
            status_code=502,
            detail=f"No se pudo validar el involucrado: {exc}",
        ) from exc
    if persona is None:
        raise HTTPException(status_code=404, detail="Involucrado no encontrado")

    role_label = (body.rol or "TESTIGO").strip()
    role_code = _role_code(role_label)
    try:
        role_id = inv_repo.find_role_id(role_code)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=f"No se pudieron cargar los roles: {exc}") from exc
    if role_id is None:
        raise HTTPException(status_code=400, detail=f"Rol de participante no válido: {role_label}")
    try:
        inv_repo.link_to_case(
            case_id,
            collaborator_id,
            role_code,
            is_primary=role_code == ROL_PRINCIPAL,
        )
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(
            status_code=502,
            detail=f"No se pudo vincular el involucrado: {exc}",
        ) from exc

    registrar_actividad(
        db, user, COLABORADOR_AGREGADO,
        caso_id=case_id, objetivo_tipo="colaborador", objetivo_id=collaborator_id,
        objetivo=_nombre_persona(persona),
        detalles={"rol": role_code, "caso": etiqueta_caso(existing.case_number, existing.case_name)},
    )
    item = caso_repo.get_by_id(case_id)
    if item is None:
        raise HTTPException(status_code=404, detail="Caso no encontrado")
    return _detalle(caso_repo, item)


def _participante_del_caso(caso_repo: SupabaseCasoRepository, case_id: str, collaborator_id: str) -> None:
    try:
        existing = caso_repo.get_by_id(case_id)
        participantes = caso_repo.list_participantes(case_id) if existing else []
    except Exception as exc:  # noqa: BLE001
        logger.exception("No se pudo cargar el caso %s", case_id)
        raise HTTPException(status_code=502, detail="No se pudo cargar el caso") from exc
    if existing is None:
        raise HTTPException(status_code=404, detail="Caso no encontrado")
    if not any(str(p.get("collaborator_id")) == collaborator_id for p in participantes):
        raise HTTPException(status_code=404, detail="El colaborador no está vinculado a este caso")


@router.patch("/{case_id}/participantes/{collaborator_id}", response_model=CasoDetalle)
def cambiar_rol_participante(
    case_id: str,
    collaborator_id: str,
    body: CambiarRolParticipanteBody,
    _user: dict = Depends(get_revisor_user),
    db: Client = Depends(get_db),
) -> CasoDetalle:
    """Corrige el rol de una persona en el caso (p. ej. Denunciado → Testigo). Solo Revisor/Administrador."""
    caso_repo = SupabaseCasoRepository(db)
    inv_repo = SupabaseInvolucradoRepository(db)
    _participante_del_caso(caso_repo, case_id, collaborator_id)

    role_code = _role_code(body.rol.strip())
    try:
        role_id = inv_repo.find_role_id(role_code)
    except Exception as exc:  # noqa: BLE001
        logger.exception("No se pudieron cargar los roles de participante")
        raise HTTPException(status_code=502, detail="No se pudieron cargar los roles") from exc
    if role_id is None:
        raise HTTPException(status_code=400, detail=f"Rol de participante no válido: {body.rol}")
    try:
        inv_repo.link_to_case(case_id, collaborator_id, role_code, is_primary=role_code == ROL_PRINCIPAL)
        item = caso_repo.get_by_id(case_id)
    except Exception as exc:  # noqa: BLE001
        logger.exception("No se pudo cambiar el rol de %s en el caso %s", collaborator_id, case_id)
        raise HTTPException(status_code=502, detail="No se pudo cambiar el rol") from exc
    if item is None:
        raise HTTPException(status_code=404, detail="Caso no encontrado")
    return _detalle(caso_repo, item)


@router.delete("/{case_id}/participantes/{collaborator_id}", response_model=CasoDetalle)
def quitar_participante(
    case_id: str,
    collaborator_id: str,
    user: dict = Depends(get_revisor_user),
    db: Client = Depends(get_db),
) -> CasoDetalle:
    """Quita a una persona del caso. El colaborador y sus documentos se conservan. Solo Revisor/Administrador."""
    caso_repo = SupabaseCasoRepository(db)
    _participante_del_caso(caso_repo, case_id, collaborator_id)
    try:
        persona = SupabaseInvolucradoRepository(db).get_by_id(collaborator_id)
    except Exception:  # noqa: BLE001 - solo para la etiqueta de la bitácora
        persona = None
    try:
        SupabaseInvolucradoRepository(db).unlink_from_case(case_id, collaborator_id)
        item = caso_repo.get_by_id(case_id)
    except Exception as exc:  # noqa: BLE001
        logger.exception("No se pudo quitar a %s del caso %s", collaborator_id, case_id)
        raise HTTPException(status_code=502, detail="No se pudo quitar al colaborador del caso") from exc
    if item is None:
        raise HTTPException(status_code=404, detail="Caso no encontrado")
    registrar_actividad(
        db, user, COLABORADOR_QUITADO,
        caso_id=case_id, objetivo_tipo="colaborador", objetivo_id=collaborator_id,
        objetivo=_nombre_persona(persona) if persona else None,
        detalles={"caso": etiqueta_caso(item.case_number, item.case_name)},
    )
    return _detalle(caso_repo, item)


@router.patch("/{case_id}", response_model=CasoDetalle)
def actualizar_caso(
    case_id: str,
    body: UpdateCasoBody,
    user: dict = Depends(get_writer_user),
    db: Client = Depends(get_db),
) -> CasoDetalle:
    repo = SupabaseCasoRepository(db)
    try:
        existing = repo.get_by_id(case_id)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=f"No se pudo cargar el caso: {exc}") from exc
    if existing is None:
        raise HTTPException(status_code=404, detail="Caso no encontrado")

    fields = body.model_fields_set
    payload: dict = {}
    if "caseName" in fields:
        name = (body.caseName or "").strip()
        if not name:
            raise HTTPException(status_code=400, detail="El título no puede quedar vacío")
        payload["case_name"] = name[:120]
    if "description" in fields:
        payload["description"] = (body.description or "").strip() or None
    if "caseTypeId" in fields:
        if body.caseTypeId is None:
            raise HTTPException(status_code=400, detail="El tema es obligatorio")
        payload["case_type_id"] = body.caseTypeId
    if "caseSubtypeId" in fields:
        if body.caseSubtypeId is not None:
            tipo = body.caseTypeId if "caseTypeId" in fields else existing.case_type_id
            _validar_subtipo(repo, tipo, body.caseSubtypeId)
        payload["case_subtype_id"] = body.caseSubtypeId
    elif "caseTypeId" in fields and body.caseTypeId != existing.case_type_id:
        payload["case_subtype_id"] = None
    if "siteId" in fields:
        payload["site_id"] = body.siteId
    if body.denuncia is not None:
        payload.update(_denuncia_payload(body.denuncia))

    try:
        repo.update_case(case_id, payload)
        item = repo.get_by_id(case_id) or existing
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=f"No se pudo actualizar el caso: {exc}") from exc
    registrar_actividad(
        db, user, CASO_MODIFICADO,
        caso_id=case_id, objetivo_tipo="caso", objetivo_id=case_id,
        objetivo=etiqueta_caso(item.case_number, item.case_name),
        detalles={"campos": sorted(CAMPO_LEGIBLE.get(c, c) for c in fields)},
    )
    return _detalle(repo, item)


@router.get("/{case_id}/exportar/pptx")
def exportar_pptx(
    case_id: str,
    _user: dict = Depends(get_current_user),
    db: Client = Depends(get_db),
    _feature: None = Depends(require_feature("caso.export_ppt")),
) -> Response:
    """Caso llenado en el "Formato - Investigaciones" (PPTX)."""
    repo = SupabaseCasoRepository(db)
    try:
        item = repo.get_by_id(case_id)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=f"No se pudo cargar el caso: {exc}") from exc
    if item is None:
        raise HTTPException(status_code=404, detail="Caso no encontrado")
    try:
        detalle = _detalle(repo, item).model_dump()
        contenido = ppt_investigacion.generar(ppt_investigacion.cargar(db, detalle))
    except ppt_investigacion.PlantillaNoConfigurada as exc:
        raise HTTPException(status_code=503, detail="La exportación a PPTX no está configurada") from exc
    except Exception as exc:  # noqa: BLE001
        logger.exception("No se pudo exportar el caso %s a PPTX", case_id)
        raise HTTPException(status_code=502, detail="No se pudo generar la presentación") from exc
    folio = re.sub(r"[^A-Za-z0-9_-]+", "_", detalle.get("numeroExpediente") or case_id)
    return Response(
        content=contenido,
        media_type="application/vnd.openxmlformats-officedocument.presentationml.presentation",
        headers={"Content-Disposition": f'attachment; filename="Investigacion_{folio}.pptx"'},
    )


@router.get("/{case_id}", response_model=CasoDetalle)
def get_case(
    case_id: str,
    db: Client = Depends(get_db),
) -> CasoDetalle:
    repo = SupabaseCasoRepository(db)
    try:
        item = repo.get_by_id(case_id)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(
            status_code=502,
            detail=f"No se pudo cargar el caso: {exc}",
        ) from exc

    if item is None:
        raise HTTPException(status_code=404, detail="Caso no encontrado")

    try:
        return _detalle(repo, item)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(
            status_code=502,
            detail=f"No se pudo armar el detalle del caso: {exc}",
        ) from exc
