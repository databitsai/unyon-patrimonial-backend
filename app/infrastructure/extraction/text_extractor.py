"""Extracción de texto genérica: texto plano directo; hojas de cálculo con su propio lector;
PDF e imágenes vía OCR."""

from __future__ import annotations

from dataclasses import dataclass

from app.infrastructure.extraction import spreadsheet
from app.infrastructure.ocr import ocr_client

TEXT_EXTENSIONS = (".txt", ".md", ".json")


@dataclass(frozen=True)
class ExtractedText:
    text: str
    engine: str
    pages: int | None = None
    supported: bool = True
    # Hojas de cálculo: fragmentos ya armados por filas (para el RAG), resumen calculado y lo
    # que se manda a la extracción de campos (resumen + primeras filas, no el archivo completo).
    bloques: tuple[str, ...] = ()
    resumen: str = ""
    texto_campos: str = ""
    filas: int | None = None
    avisos: tuple[str, ...] = ()


def extract_text(data: bytes, content_type: str, filename: str, document_hint: str) -> ExtractedText:
    ct = (content_type or "").lower()
    if spreadsheet.es_hoja_de_calculo(filename, ct):
        tabla = spreadsheet.leer_tabla(data, filename, ct)
        return ExtractedText(
            tabla.texto,
            "hoja de cálculo",
            pages=tabla.hojas,
            bloques=tuple(tabla.bloques),
            resumen=tabla.resumen,
            texto_campos=spreadsheet.texto_para_campos(tabla),
            filas=tabla.filas,
            avisos=tuple(tabla.avisos),
        )
    if ct.startswith("text/") or filename.lower().endswith(TEXT_EXTENSIONS):
        return ExtractedText(data.decode("utf-8", "ignore").strip(), "texto")
    pdf = ocr_client.a_pdf(data, ct)
    if pdf is None:
        return ExtractedText("", "ninguno", supported=False)
    # Los campos los extrae Claude; al OCR solo se le pide el texto con el contexto del documento.
    payload = ocr_client.extraer(pdf, filename, {"contexto_doc": document_hint})
    texto, motor = ocr_client.mejor_texto(payload)
    pages = payload.get("pages")
    return ExtractedText(texto, motor, int(pages) if isinstance(pages, int) else None)
