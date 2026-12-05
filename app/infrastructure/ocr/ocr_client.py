"""Cliente del servicio OCR externo: recibe un PDF y el JSON de campos a extraer."""

from __future__ import annotations

import io
import json
import os
import re
import threading
from typing import Any

import httpx

from app.config.settings import settings

# El OCR es lento y corre en una sola VM: se limita la concurrencia por instancia.
_semaforo = threading.BoundedSemaphore(max(1, settings.APP_OCR_MAX_CONCURRENCY))

IMAGE_TYPES = ("image/jpeg", "image/png", "image/webp", "image/tiff", "image/bmp", "image/gif")


class OcrError(RuntimeError):
    pass


def configurado() -> bool:
    return bool(settings.APP_OCR_URL.strip())


def a_pdf(data: bytes, content_type: str) -> bytes | None:
    """PDF tal cual; imágenes se convierten a PDF. Otros formatos no los acepta el OCR."""
    ct = (content_type or "").lower()
    if ct == "application/pdf" or data[:5] == b"%PDF-":
        return data
    if ct not in IMAGE_TYPES:
        return None
    from PIL import Image, ImageSequence

    with Image.open(io.BytesIO(data)) as img:
        paginas = [p.convert("RGB") for p in ImageSequence.Iterator(img)]
    out = io.BytesIO()
    paginas[0].save(out, format="PDF", save_all=True, append_images=paginas[1:])
    return out.getvalue()


def extraer(pdf: bytes, nombre_archivo: str, campos: dict[str, str]) -> dict[str, Any]:
    if not configurado():
        raise OcrError("APP_OCR_URL no está configurado")
    stem = os.path.splitext(nombre_archivo)[0] or "documento"
    url = settings.APP_OCR_URL.rstrip("/") + "/ocr/extract"
    timeout = httpx.Timeout(settings.APP_OCR_TIMEOUT_SECONDS, connect=15)
    headers = {"X-API-Key": settings.APP_OCR_API_KEY} if settings.APP_OCR_API_KEY else {}
    with _semaforo:
        try:
            res = httpx.post(
                url,
                files={"file": (f"{stem}.pdf", pdf, "application/pdf")},
                data={"fields": json.dumps(campos, ensure_ascii=False)},
                headers=headers,
                timeout=timeout,
            )
        except httpx.HTTPError as exc:
            raise OcrError(f"No se pudo contactar el OCR: {exc}") from exc
    try:
        payload = res.json()
    except ValueError as exc:
        raise OcrError(f"Respuesta no válida del OCR (HTTP {res.status_code})") from exc
    if res.status_code >= 400:
        raise OcrError(str(payload.get("error") or f"HTTP {res.status_code}"))
    return payload


def limpiar_texto(texto: str) -> str:
    """Quita las anotaciones del OCR: '(confianza: 0.99)', banners '====' y tiempos de página."""
    texto = re.sub(r"\s*\(confianza:\s*[\d.]+\)", "", texto)
    texto = re.sub(r"^=+\s*$", "", texto, flags=re.MULTILINE)
    texto = re.sub(r"^PAGINA\s+(\d+).*$", r"--- Página \1 ---", texto, flags=re.MULTILINE)
    return re.sub(r"\n{3,}", "\n\n", texto).strip()


def mejor_texto(payload: dict[str, Any]) -> tuple[str, str]:
    """Texto del motor con más contenido (paddle o easyocr)."""
    candidatos = []
    for motor in ("paddle", "easyocr"):
        bloque = payload.get(motor) or {}
        texto = limpiar_texto(str(bloque.get("text") or ""))
        candidatos.append((len(texto), motor, texto))
    _, motor, texto = max(candidatos)
    return texto, motor
