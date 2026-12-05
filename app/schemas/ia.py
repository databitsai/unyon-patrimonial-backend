"""DTOs del enriquecimiento con IA: procesamiento de documentos, overview y chat."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

EstadoExtraccion = Literal["pendiente", "procesando", "completado", "error", "no_soportado"]


class CampoAplicadoDto(BaseModel):
    campo: str
    columna: str
    valor: str


class ConflictoCampoDto(BaseModel):
    campo: str
    columna: str
    actual: str
    propuesto: str
    evidencia: str = ""


class ExtraccionDto(BaseModel):
    estado: EstadoExtraccion
    datos: dict[str, str] = Field(default_factory=dict)
    aplicados: list[CampoAplicadoDto] = Field(default_factory=list)
    conflictos: list[ConflictoCampoDto] = Field(default_factory=list)
    fragmentos: int = 0
    motor: str | None = None
    error: str | None = None
    avisos: list[str] = Field(default_factory=list)
    actualizadoEn: str | None = None


class FuenteDto(BaseModel):
    documentId: str
    filename: str
    entityType: str | None = None


class OverviewDto(BaseModel):
    texto: str
    fuentes: list[FuenteDto] = Field(default_factory=list)
    generadoEn: str
    modelo: str
    promptVersion: str | None = None
    documentosTotal: int = 0
    documentosIndexados: int = 0
    documentosPendientes: int = 0


class OverviewRespuesta(BaseModel):
    overview: OverviewDto | None = None
    desactualizado: bool = False
    documentosTotal: int = 0
    documentosIndexados: int = 0
    documentosPendientes: int = 0
    iaConfigurada: bool = True


class ChatBody(BaseModel):
    mensaje: str = Field(min_length=1, max_length=2000)


class ChatMensajeDto(BaseModel):
    rol: Literal["user", "assistant"]
    contenido: str
    fecha: str | None = None
    fuentes: list[FuenteDto] = Field(default_factory=list)


class DocumentoIndexadoDto(BaseModel):
    documentId: str
    filename: str
    entityType: str
    entityId: str
    chunks: int


class ProcesarRespuesta(BaseModel):
    encolados: int
