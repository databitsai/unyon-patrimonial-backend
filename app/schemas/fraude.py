from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class TipoDocumentoDto(BaseModel):
    clave: str
    nombre: str


class CrearAnalisisBody(BaseModel):
    nombre: str = Field(min_length=3, max_length=160)
    contexto: str = Field(default="", max_length=4000)
    caso_id: str | None = None


class EditarAnalisisBody(BaseModel):
    nombre: str | None = Field(default=None, min_length=3, max_length=160)
    contexto: str | None = Field(default=None, max_length=4000)


class DocumentoFraudeDto(BaseModel):
    id: str
    nombre: str
    tamano: int
    tipo_declarado: str
    tipo_detectado: str | None = None
    estado: str
    error: str | None = None
    caracteres: int | None = None
    truncado: bool = False
    motor: str | None = None
    analisis: dict[str, Any] | None = None
    prompt_version: str | None = None
    subido_por: str | None = None
    subido_en: str | None = None


class AnalisisResumenDto(BaseModel):
    id: str
    nombre: str
    contexto: str = ""
    caso_id: str | None = None
    estado: str
    score: int | None = None
    nivel: str | None = None
    error: str | None = None
    documentos: int = 0
    creado_por: str | None = None
    creado_en: str | None = None
    predicho_en: str | None = None


class AnalisisDetalleDto(AnalisisResumenDto):
    resultado: dict[str, Any] | None = None
    prompt_version: str | None = None
    modelo: str | None = None
    lista_documentos: list[DocumentoFraudeDto] = []


class VerDocumentoDto(BaseModel):
    url: str
