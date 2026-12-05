"""DTOs camelCase para lista y detalle de casos (UI Expedientes / DetalleCaso)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

EstadoCasoUi = Literal["activo", "pendiente", "completo", "archivado"]
PrioridadCasoUi = Literal["alta", "media", "baja"]


class CasoListItem(BaseModel):
    id: str
    numeroExpediente: str
    nombre: str = ""
    titulo: str = ""
    descripcion: str = ""
    colaborador: str = ""
    revisor: str = ""
    creadoPor: str = ""
    estado: EstadoCasoUi = "activo"
    prioridad: PrioridadCasoUi = "media"
    progreso: int = 0
    actualizado: str = ""
    denunciasVinculadas: int = 0
    employeeNumberRef: str | None = None
    investigadorId: str | None = None


class CasoParticipanteDto(BaseModel):
    id: str
    collaboratorId: str
    nombre: str = ""
    rol: str = "Testigo"
    isPrimary: bool = False
    numeroEmpleado: str | None = None


class InvestigadorDto(BaseModel):
    id: str
    nombre: str = ""
    email: str = ""
    rol: str = ""
    telefono: str = ""
    activo: bool = True


class AsignarInvestigadorBody(BaseModel):
    investigadorId: str | None = None


class VincularParticipanteBody(BaseModel):
    collaboratorId: str
    rol: str = "Testigo"


class CambiarRolParticipanteBody(BaseModel):
    rol: str


class CatalogItemDto(BaseModel):
    id: int
    code: str = ""
    name: str = ""


class CaseSubtypeDto(BaseModel):
    id: int
    caseTypeId: int
    code: str = ""
    name: str = ""
    description: str | None = None


class SitioDto(BaseModel):
    id: int
    nombre: str
    tipo: str | None = None
    empresa: str | None = None
    region: str | None = None


class RolParticipanteDto(BaseModel):
    id: int
    code: str = ""
    name: str = ""
    description: str | None = None
    involvement: str | None = None


class CreateCasoPlanBody(BaseModel):
    actionType: str = ""
    status: str = "PENDING"
    description: str | None = None


class CreateCasoParticipanteBody(BaseModel):
    collaboratorId: str
    rol: str


class DenunciaDto(BaseModel):
    """Detalle de la denuncia de origen; el resumen vive en cases.description."""

    medio: str | None = None
    mensaje: str | None = None
    empresa: str | None = None
    otraEmpresa: str | None = None
    ciudad: str | None = None
    area: str | None = None
    fechaHechos: str | None = None
    # Denuncia anónima: el denunciante no es un colaborador del catálogo (cases.complaint_anonymous).
    anonima: bool | None = None


class UpdateCasoBody(BaseModel):
    """Solo se actualizan los campos enviados."""

    caseName: str | None = None
    description: str | None = None
    caseTypeId: int | None = None
    caseSubtypeId: int | None = None
    siteId: int | None = None
    denuncia: DenunciaDto | None = None


class CreateCasoBody(BaseModel):
    """Alta MVP de caso alineada a public.cases (+ participantes/acciones opcionales)."""

    caseName: str = ""
    description: str | None = None
    caseTypeId: int | None = None
    caseSubtypeId: int | None = None
    siteId: int | None = None
    priorityId: int | None = 2
    investigadorId: str | None = None
    employeeNumberRef: str | None = None
    collaboratorId: str | None = None
    participantRole: str = "Imputado"
    participantes: list[CreateCasoParticipanteBody] = Field(default_factory=list)
    denuncia: DenunciaDto | None = None
    completedAt: str | None = None
    planes: list[CreateCasoPlanBody] = Field(default_factory=list)


class CasoDetalle(CasoListItem):
    investigador: str = ""
    investigadorId: str | None = None
    involucrados: list[CasoParticipanteDto] = Field(default_factory=list)
    creadoEn: str | None = None
    caseTypeId: int | None = None
    caseSubtypeId: int | None = None
    subtema: str | None = None
    siteId: int | None = None
    sitio: str | None = None
    region: str | None = None
    denuncia: DenunciaDto = Field(default_factory=DenunciaDto)
