"""metadata.extraction (BD) → ExtraccionDto (UI)."""

from __future__ import annotations

from typing import Any

from app.schemas.ia import CampoAplicadoDto, ConflictoCampoDto, ExtraccionDto

ESTADO_UI = {
    "PENDING": "pendiente",
    "PROCESSING": "procesando",
    "DONE": "completado",
    "FAILED": "error",
    "UNSUPPORTED": "no_soportado",
}


def _lista(valor: Any) -> list[dict[str, Any]]:
    return [x for x in valor if isinstance(x, dict)] if isinstance(valor, list) else []


def extraccion_dto(metadata: Any) -> ExtraccionDto | None:
    meta = metadata if isinstance(metadata, dict) else {}
    ext = meta.get("extraction")
    if not isinstance(ext, dict) or not ext.get("status"):
        return None
    campos = ext.get("fields") if isinstance(ext.get("fields"), dict) else {}
    return ExtraccionDto(
        estado=ESTADO_UI.get(str(ext["status"]).upper(), "pendiente"),  # type: ignore[arg-type]
        datos={str(k): str(v) for k, v in campos.items()},
        aplicados=[CampoAplicadoDto(**a) for a in _lista(ext.get("applied"))],
        conflictos=[ConflictoCampoDto(**c) for c in _lista(ext.get("conflicts"))],
        fragmentos=int(ext.get("chunks") or 0),
        motor=ext.get("engine"),
        error=ext.get("error"),
        avisos=[str(a) for a in (ext.get("apply_error"), ext.get("index_error")) if a],
        actualizadoEn=ext.get("finished_at") or ext.get("started_at") or ext.get("queued_at"),
    )
