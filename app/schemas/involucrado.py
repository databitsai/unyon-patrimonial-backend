"""DTOs camelCase para lista y detalle de involucrados."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from app.schemas.ia import ExtraccionDto


EstadoValidacion = Literal["pendiente", "procesando", "validado", "rechazado", "no_aplica"]
ClasificacionDoc = Literal["Obligatorio", "Compliance/RH", "Condicional"]


class ValidacionesResumen(BaseModel):
    total: int = 0
    validados: int = 0
    pendientes: int = 0
    rechazados: int = 0


class ArchivoDocumentoDto(BaseModel):
    id: str
    nombre: str
    contentType: str = "application/octet-stream"
    tamano: int = 0
    subidoEn: str | None = None
    estado: EstadoValidacion = "procesando"
    validadoPor: str | None = None
    validadoEn: str | None = None
    codigo: str | None = None
    extraccion: ExtraccionDto | None = None


class DocumentoDto(BaseModel):
    nombre: str
    estado: EstadoValidacion
    nota: str = ""
    clasificacion: ClasificacionDoc = "Obligatorio"
    codigo: str = ""
    archivos: list[ArchivoDocumentoDto] = Field(default_factory=list)


class ValidarDocumentoBody(BaseModel):
    estado: Literal["validado", "rechazado"]


class CategoriaValidacionDto(BaseModel):
    key: str
    titulo: str
    clasificacion: ClasificacionDoc
    documentos: list[DocumentoDto] = Field(default_factory=list)


class EmpresaDto(BaseModel):
    nombre: str = ""
    puesto: str = ""
    periodo: str = ""
    motivoSalida: str = ""


class EvaluacionDto(BaseModel):
    titulo: str = ""
    relevante: str = ""
    detalle: str = ""


class AnalisisDto(BaseModel):
    puesto: str = ""
    area: str = ""
    fechaIngreso: str = ""
    nomina: str = ""
    sede: str = ""
    lider: str = ""
    edad: int | None = None
    direccion: str = ""
    estadoCivil: str = ""
    hijos: str = ""
    formacion: str = ""
    antecedentesLaborales: list[EmpresaDto] = Field(default_factory=list)
    evaluaciones: list[EvaluacionDto] = Field(default_factory=list)
    redesSociales: str = ""
    conflictoInteres: str = ""
    curp: str = ""
    rfc: str = ""


class InvolucradoListItem(BaseModel):
    id: str
    nombre: str
    numeroEmpleado: str | None = None
    area: str | None = None
    tipo: str | None = None
    edad: int | None = None
    estudios: str | None = None
    ingreso: str | None = None
    domicilio: str | None = None
    validacionesResumen: ValidacionesResumen = Field(default_factory=ValidacionesResumen)


class InvolucradoDetalle(InvolucradoListItem):
    sede: str | None = None
    lider: str | None = None
    estadoCivil: str | None = None
    hijos: str | None = None
    conflictoInteres: str | None = None
    gender: str | None = None
    active: bool = True
    validaciones: list[CategoriaValidacionDto] = Field(default_factory=list)
    analisis: AnalisisDto = Field(default_factory=AnalisisDto)


class CreateInvolucradoBody(BaseModel):
    """Alta de involucrado (collaborators) y vínculo opcional a un caso."""

    nombre: str = ""
    anonimo: bool = False
    rol: str = "Testigo"
    edad: int | None = None
    fechaNacimiento: str | None = None
    numeroEmpleado: str | None = None
    estudios: str | None = None
    domicilio: str | None = None
    fechaIngreso: str | None = None
    orgTipo: str | None = None
    orgPuesto: str | None = None
    orgSupervisor: str | None = None
    orgPersonasCargo: int | None = None
    famPareja: str | None = None
    famHijos: str | None = None
    caseId: str | None = None
