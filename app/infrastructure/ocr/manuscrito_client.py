"""Cliente de unyon-ocr-handwrite: lectura de cartas escritas a mano.

Contrato del servicio unyon-ocr-handwrite: POST {URL}/api/transcribir, header X-API-Key, multipart campo
`archivo` (PDF/JPG/PNG, máx. 25 MB y 20 páginas), query imagen=false&pulir=<APP_OCR_HANDWRITE_PULIR>. Por página regresa
`texto` (lectura fiel renglón por renglón), `renglones[].confianza` y, con pulir, `claude.texto_final`
y `claude.dudas`.

Sin APP_OCR_HANDWRITE_URL/API_KEY regresa una transcripción SIMULADA marcada `simulado=True`.
El servicio no guarda nada; con pulir=true la imagen de cada página se envía a la API de Anthropic.
"""

from __future__ import annotations

import logging
from typing import Any

import httpx

from app.config.settings import settings

logger = logging.getLogger(__name__)

MAX_BYTES = 25 * 1024 * 1024


class ManuscritoError(RuntimeError):
    """Error que se puede mostrar al usuario tal cual (`detail` del servicio o mensaje propio)."""


def configurado() -> bool:
    return bool(settings.APP_OCR_HANDWRITE_URL.strip() and settings.APP_OCR_HANDWRITE_API_KEY.strip())


def _llamar(data: bytes, mime: str, filename: str, pulir: bool) -> httpx.Response:
    return httpx.post(
        settings.APP_OCR_HANDWRITE_URL.rstrip("/") + "/api/transcribir",
        params={"imagen": "false", "pulir": "true" if pulir else "false"},
        headers={"X-API-Key": settings.APP_OCR_HANDWRITE_API_KEY},
        files={"archivo": (filename, data, mime or "application/octet-stream")},
        timeout=settings.APP_OCR_HANDWRITE_TIMEOUT_SECONDS,
    )


def _detalle(res: httpx.Response) -> str:
    try:
        return str(res.json().get("detail") or "")
    except ValueError:
        return ""


def transcribir(data: bytes, mime: str, filename: str) -> dict[str, Any]:
    """{"lineas": [{"texto","confianza"}], "interpretado", "confianza", "dudas", "paginas", "simulado", "motor"}"""
    if not configurado():
        return _simulado()

    pulir = settings.APP_OCR_HANDWRITE_PULIR
    res: httpx.Response | None = None
    for intento in range(2):  # 5xx o timeout: un reintento (arranque en frío)
        try:
            res = _llamar(data, mime, filename, pulir)
        except httpx.TimeoutException:
            if intento == 0:
                continue
            raise ManuscritoError("El servicio de lectura a mano tardó demasiado; intenta de nuevo en un momento.")
        except httpx.HTTPError as exc:
            if intento == 0:
                continue
            raise ManuscritoError("No se pudo contactar el servicio de lectura a mano.") from exc
        if res.status_code in (402, 429, 503) and pulir:
            # Claude sin saldo, saturado o sin llave: se lee sin pulir (lectura fiel, sin texto final).
            pulir = False
            continue
        if res.status_code >= 500 and intento == 0:
            continue
        break

    assert res is not None
    if res.status_code in (400, 413):
        raise ManuscritoError(_detalle(res) or "El archivo no se pudo leer.")
    if res.status_code == 401:
        logger.error("unyon-ocr-handwrite rechazó la llave (401): revisar APP_OCR_HANDWRITE_API_KEY")
        raise ManuscritoError("El servicio de lectura a mano no está bien configurado.")
    if res.status_code >= 400:
        logger.error("unyon-ocr-handwrite respondió %s: %s", res.status_code, _detalle(res))
        raise ManuscritoError(_detalle(res) or "El servicio de lectura a mano no está disponible; intenta más tarde.")

    paginas = res.json().get("paginas") or []
    lineas: list[dict[str, Any]] = []
    finales: list[str] = []
    dudas: list[str] = []
    for p in paginas:
        n = p.get("pagina")
        for r in p.get("renglones") or []:
            lineas.append({"texto": str(r.get("texto") or ""), "confianza": float(r.get("confianza") or 0), "pagina": n})
        claude = p.get("claude") or {}
        finales.append(str(claude.get("texto_final") or p.get("texto") or "").strip())
        dudas.extend(f"Pág. {n}: {d}" if len(paginas) > 1 else str(d) for d in claude.get("dudas") or [])
    confs = [l["confianza"] for l in lineas]
    return {
        "lineas": lineas,
        "interpretado": "\n\n".join(t for t in finales if t),
        "confianza": round(sum(confs) / len(confs), 2) if confs else 0.0,
        "dudas": dudas,
        "paginas": len(paginas),
        "pulido": pulir,
        "simulado": False,
        "motor": "unyon-ocr-handwrite" + (" + revisión con IA" if pulir else ""),
    }


def _simulado() -> dict[str, Any]:
    lineas = [
        {"texto": "Monclova Coah. a 14 de oct. del 2026", "confianza": 0.91},
        {"texto": "Por medio de la presente hago constar que el dia", "confianza": 0.88},
        {"texto": "lunes se realizo el conteo de producto en el almacen", "confianza": 0.84},
        {"texto": "y faltaron [¿12?] cajas de jamon y [¿salchicha?]", "confianza": 0.57},
        {"texto": "Se le aviso al jefe de almacen y no dio respuesta.", "confianza": 0.79},
        {"texto": "Firma: [ilegible]", "confianza": 0.32},
    ]
    return {
        "lineas": lineas,
        "interpretado": (
            "Monclova, Coahuila, a 14 de octubre de 2026. Por medio de la presente hago constar que el día lunes se "
            "realizó el conteo de producto en el almacén y faltaron 12 cajas de jamón y salchicha. Se le avisó al jefe "
            "de almacén y no dio respuesta. Firma ilegible."
        ),
        "confianza": round(sum(l["confianza"] for l in lineas) / len(lineas), 2),
        "dudas": ["Cantidad de cajas poco legible", "Firma ilegible"],
        "paginas": 1,
        "pulido": True,
        "simulado": True,
        "motor": "simulación (servicio de lectura a mano no configurado)",
    }
