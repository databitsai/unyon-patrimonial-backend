from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from supabase import Client

from app.api.dependencies import get_current_user, get_db, get_writer_user
from app.application.mappers.involucrado_mapper import to_detalle, to_list_item
from app.infrastructure.repositories.supabase_document_repository import SupabaseDocumentRepository
from app.infrastructure.repositories.supabase_involucrado_repository import (
    SupabaseInvolucradoRepository,
)
from app.schemas.involucrado import CreateInvolucradoBody, InvolucradoDetalle, InvolucradoListItem

router = APIRouter(prefix="/involucrados", tags=["involucrados"])
logger = logging.getLogger(__name__)

ROLE_CODE = {
    "Principal": "DENUNCIADO_DIRECTO",
    "Imputado": "DENUNCIADO_DIRECTO",
    "Testigo": "TESTIGO",
}


REDES = ("facebook", "instagram", "tiktok", "x")


class RedesSocialesBody(BaseModel):
    """Usuario o enlace del perfil en cada red; vacío = no tiene o no se sabe."""

    facebook: str | None = None
    instagram: str | None = None
    tiktok: str | None = None
    x: str | None = None


def _redes(row: dict[str, Any] | None) -> dict[str, str]:
    guardadas = (row or {}).get("social_networks") or {}
    return {r: str(guardadas.get(r) or "") for r in REDES}


@router.get("/{involucrado_id}/redes-sociales")
def obtener_redes_sociales(
    involucrado_id: str,
    _user: dict = Depends(get_current_user),
    db: Client = Depends(get_db),
) -> dict[str, str]:
    try:
        res = db.table("collaborators").select("id, social_networks").eq("id", involucrado_id).limit(1).execute()
    except Exception as exc:  # noqa: BLE001
        logger.exception("No se pudieron leer las redes sociales del colaborador %s", involucrado_id)
        raise HTTPException(status_code=502, detail="No se pudieron leer las redes sociales") from exc
    if not res.data:
        raise HTTPException(status_code=404, detail="Colaborador no encontrado")
    return _redes(res.data[0])


@router.put("/{involucrado_id}/redes-sociales")
def guardar_redes_sociales(
    involucrado_id: str,
    body: RedesSocialesBody,
    _user: dict = Depends(get_writer_user),
    db: Client = Depends(get_db),
) -> dict[str, str]:
    datos = {r: (getattr(body, r) or "").strip()[:300] for r in REDES}
    try:
        res = (
            db.table("collaborators")
            .update({"social_networks": {k: v for k, v in datos.items() if v}})
            .eq("id", involucrado_id)
            .execute()
        )
    except Exception as exc:  # noqa: BLE001
        logger.exception("No se pudieron guardar las redes sociales del colaborador %s", involucrado_id)
        raise HTTPException(status_code=502, detail="No se pudieron guardar las redes sociales") from exc
    if not res.data:
        raise HTTPException(status_code=404, detail="Colaborador no encontrado o sin permiso para editarlo")
    return _redes(res.data[0])


def _split_nombre(nombre: str) -> tuple[str, str | None, str | None]:
    parts = [p for p in nombre.strip().split() if p]
    if not parts:
        return "Anónimo", None, None
    if len(parts) == 1:
        return parts[0], None, None
    if len(parts) == 2:
        return parts[0], parts[1], None
    return parts[0], parts[1], " ".join(parts[2:])


def _parse_date(value: str | None) -> str | None:
    if not value or not str(value).strip():
        return None
    text = str(value).strip()[:10]
    try:
        date.fromisoformat(text)
        return text
    except ValueError:
        return None


def _birth_from_age(edad: int | None) -> str | None:
    if edad is None or edad < 1 or edad > 120:
        return None
    approx = date.today() - timedelta(days=int(edad) * 365)
    return approx.isoformat()


def _documentos(db: Client, collaborator_id: str) -> list[dict[str, Any]]:
    try:
        return SupabaseDocumentRepository(db).list_by_collaborator(collaborator_id)
    except Exception:  # noqa: BLE001
        logger.exception("No se pudieron cargar documentos del colaborador %s", collaborator_id)
        return []


@router.get("/", response_model=list[InvolucradoListItem])
def list_involucrados(
    q: str | None = Query(default=None, description="Buscar por nombre o número de empleado"),
    db: Client = Depends(get_db),
) -> list[InvolucradoListItem]:
    repo = SupabaseInvolucradoRepository(db)
    try:
        items = repo.list_all(q=q)
        summaries = repo.validation_summary_by_collaborator_ids([i.id for i in items])
        return [to_list_item(i, summaries.get(i.id)) for i in items]
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(
            status_code=502,
            detail=f"No se pudieron cargar involucrados: {exc}",
        ) from exc


@router.post("/", response_model=InvolucradoDetalle, status_code=201)
def create_involucrado(
    body: CreateInvolucradoBody,
    db: Client = Depends(get_db),
) -> InvolucradoDetalle:
    repo = SupabaseInvolucradoRepository(db)

    if body.anonimo:
        first_name, paternal, maternal = "Anónimo", None, None
    else:
        nombre = (body.nombre or "").strip()
        if not nombre:
            raise HTTPException(status_code=400, detail="El nombre es obligatorio")
        first_name, paternal, maternal = _split_nombre(nombre)

    birth = _parse_date(body.fechaNacimiento) or _birth_from_age(body.edad)
    hire = _parse_date(body.fechaIngreso)
    employee_number = (body.numeroEmpleado or "").strip() or None

    payload = {
        "first_name": first_name,
        "paternal_last_name": paternal,
        "maternal_last_name": maternal,
        "employee_number": employee_number,
        "education_level": body.estudios or None,
        "address": body.domicilio or None,
        "birth_date": birth,
        "hire_date": hire,
        "employee_type": body.orgTipo or None,
        "position_name": body.orgPuesto or body.orgTipo or None,
        "supervisor_name": body.orgSupervisor or None,
        "people_in_charge": int(body.orgPersonasCargo or 0),
        "children_summary": body.famHijos or None,
        "marital_status": body.famPareja or None,
        "active": True,
    }

    try:
        existing = None
        if employee_number:
            existing = repo.find_by_employee_number(employee_number)
        item = existing if existing is not None else repo.create(payload)

        if body.caseId:
            role_code = ROLE_CODE.get(body.rol, (body.rol or "TESTIGO").upper())
            repo.link_to_case(
                body.caseId,
                item.id,
                role_code,
                is_primary=role_code == "DENUNCIADO_DIRECTO",
            )

        summaries = repo.validation_summary_by_collaborator_ids([item.id])
        validaciones = repo.list_validaciones_for_collaborator(item.id)
        tipos = repo.list_validation_types()
        return to_detalle(
            item, summaries.get(item.id), validaciones, tipos, _documentos(db, item.id)
        )
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(
            status_code=502,
            detail=f"No se pudo registrar el involucrado: {exc}",
        ) from exc


@router.get("/{involucrado_id}", response_model=InvolucradoDetalle)
def get_involucrado(
    involucrado_id: str,
    db: Client = Depends(get_db),
) -> InvolucradoDetalle:
    repo = SupabaseInvolucradoRepository(db)
    try:
        item = repo.get_by_id(involucrado_id)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(
            status_code=502,
            detail=f"No se pudo cargar el involucrado: {exc}",
        ) from exc

    if item is None:
        raise HTTPException(status_code=404, detail="Involucrado no encontrado")

    try:
        # Resumen, validaciones, catálogo y documentos en paralelo (antes ~4 round-trips en serie).
        with ThreadPoolExecutor(max_workers=4) as pool:
            fut_sum = pool.submit(repo.validation_summary_by_collaborator_ids, [item.id])
            fut_val = pool.submit(repo.list_validaciones_for_collaborator, item.id)
            fut_tipos = pool.submit(repo.list_validation_types)
            fut_docs = pool.submit(_documentos, db, item.id)
            summaries = fut_sum.result()
            validaciones = fut_val.result()
            tipos = fut_tipos.result()
            documentos = fut_docs.result()
        return to_detalle(item, summaries.get(item.id), validaciones, tipos, documentos)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(
            status_code=502,
            detail=f"No se pudo armar el detalle del involucrado: {exc}",
        ) from exc
