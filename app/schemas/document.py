"""DTOs de documentos ligados a casos."""

from __future__ import annotations

from pydantic import BaseModel, Field

from app.schemas.ia import ExtraccionDto


class CaseDocumentDto(BaseModel):
    id: str
    case_id: str
    file_name: str
    original_file_name: str
    bucket_path: str
    content_type: str
    file_size: int
    created_at: str | None = None
    comment_id: str | None = None
    extraccion: ExtraccionDto | None = None


class ComentarioDto(BaseModel):
    id: str
    texto: str
    autor: str | None = None
    creadoEn: str | None = None
    archivos: list[CaseDocumentDto] = Field(default_factory=list)


class DocumentViewUrl(BaseModel):
    url: str
    expires_in: int
