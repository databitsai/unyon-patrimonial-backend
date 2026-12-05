"""DTOs del cierre de caso: conclusiones y plan de acción."""

from __future__ import annotations

from pydantic import BaseModel, Field


class ConclusionBody(BaseModel):
    temaInvestigado: str | None = None
    madurez: str | None = None
    temaIdentificado: str | None = None
    conclusion: str | None = None
    consecuencia: str | None = None


class ConclusionDto(ConclusionBody):
    actualizadoEn: str | None = None
    cerradoEn: str | None = None
    cerradoPor: str | None = None


class PlanAccionBody(BaseModel):
    causaRaiz: str | None = None
    actividad: str = Field(min_length=1)
    responsable: str | None = None
    areaResponsable: str | None = None
    fechaCompromiso: str | None = None
    estatus: str = "Pendiente"


class PlanAccionPatch(BaseModel):
    estatus: str


class PlanAccionDto(BaseModel):
    id: str
    causaRaiz: str | None = None
    actividad: str = ""
    responsable: str | None = None
    areaResponsable: str | None = None
    fechaCompromiso: str | None = None
    estatus: str = "Pendiente"
    descripcion: str | None = None


class CierreDto(BaseModel):
    conclusion: ConclusionDto | None = None
    planes: list[PlanAccionDto] = Field(default_factory=list)
    cerrado: bool = False
