"""Features parametrizables: listado para todos; toggles solo Admin."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from supabase import Client

from app.api.dependencies import get_admin_user, get_current_user, get_db
from app.application import features_service

router = APIRouter(prefix="/features", tags=["features"])


class FeatureDto(BaseModel):
    key: str
    label: str
    description: str = ""
    category: str = "caso"
    min_plan: str = "free"
    enabled: bool = True
    sort_order: int = 0
    updated_at: str | None = None

    model_config = {"extra": "ignore"}


class FeatureUpdateBody(BaseModel):
    enabled: bool


@router.get("", response_model=list[FeatureDto])
def listar_features(
    _user: dict = Depends(get_current_user),
    db: Client = Depends(get_db),
) -> list[FeatureDto]:
    return [FeatureDto(**row) for row in features_service.listar(db)]


@router.patch("/{feature_key}", response_model=FeatureDto)
def actualizar_feature(
    feature_key: str,
    body: FeatureUpdateBody,
    _admin: dict = Depends(get_admin_user),
    db: Client = Depends(get_db),
) -> FeatureDto:
    try:
        row = features_service.actualizar(db, feature_key, body.enabled)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Feature desconocida") from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(
            status_code=502,
            detail="No se pudo actualizar la feature. ¿Corriste docs/sql/002_app_features.sql?",
        ) from exc
    return FeatureDto(**row)
