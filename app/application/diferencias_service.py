"""Diferencias entre lo que dicen los documentos y lo registrado en el caso o en sus involucrados.

Las detecta el procesamiento de documentos (documents.metadata.extraction.conflicts) y aquí se
juntan por caso para decidirlas: "aplicar" (usar el dato del documento) o "mantener" (conservar el
registrado). La decisión queda en case_ai_proposals (section='diferencias', item_key='<doc>:<columna>').
Una diferencia deja de estar pendiente si se decidió o si el valor registrado ya coincide.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

from supabase import Client

from app.application.ai.field_catalog import (
    PERFIL_CASO,
    PERFIL_INVOLUCRADO,
    PerfilEntidad,
    comparable,
    equivalentes,
    normalizar,
)

logger = logging.getLogger(__name__)

SECCION = "diferencias"
TABLA_DECISIONES = "case_ai_proposals"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _docs(db: Client, tabla_vinculo: str, campo: str, ids: list[str]) -> list[tuple[str, dict[str, Any]]]:
    """(id del dueño, documento) para los documentos ligados a esos casos o colaboradores."""
    if not ids:
        return []
    vinculos = db.table(tabla_vinculo).select(f"{campo}, document_id").in_(campo, ids).execute().data or []
    dueno = {str(v["document_id"]): str(v[campo]) for v in vinculos if v.get("document_id")}
    if not dueno:
        return []
    docs = (
        db.table("documents")
        .select("id, document_name, uploaded_at, metadata")
        .in_("id", list(dueno))
        .execute()
        .data
        or []
    )
    return [(dueno[str(d["id"])], d) for d in docs]


def _valores(db: Client, perfil: PerfilEntidad, ids: list[str]) -> dict[str, dict[str, Any]]:
    if not ids:
        return {}
    columnas = sorted({c.columna for c in perfil.campos})

    def leer(cols: list[str]) -> list[dict[str, Any]]:
        return db.table(perfil.tabla).select(", ".join(["id", *cols])).in_("id", ids).execute().data or []

    try:
        filas = leer(columnas)
    except Exception:  # noqa: BLE001
        # Columnas opcionales (migración 006) que quizá no existen.
        filas = leer([c for c in columnas if c not in ("curp", "rfc")])
    return {str(r["id"]): r for r in filas}


def listar(db: Client, case_id: str, *, incluir_resueltas: bool = False) -> list[dict[str, Any]]:
    participantes = (
        db.table("case_participants").select("collaborator_id").eq("case_id", case_id).execute().data or []
    )
    colab_ids = sorted({str(p["collaborator_id"]) for p in participantes if p.get("collaborator_id")})
    nombres = {
        str(r["id"]): " ".join(x for x in [r.get("first_name"), r.get("paternal_last_name"), r.get("maternal_last_name")] if x)
        for r in (
            db.table("collaborators").select("id, first_name, paternal_last_name, maternal_last_name").in_("id", colab_ids).execute().data
            if colab_ids
            else []
        )
        or []
    }
    fuentes = [("caso", PERFIL_CASO, d) for d in _docs(db, "case_documents", "case_id", [case_id])]
    fuentes += [("involucrado", PERFIL_INVOLUCRADO, d) for d in _docs(db, "collaborator_documents", "collaborator_id", colab_ids)]

    actuales = {
        "caso": _valores(db, PERFIL_CASO, [case_id]),
        "involucrado": _valores(db, PERFIL_INVOLUCRADO, colab_ids),
    }
    decisiones = {
        r["item_key"]: r
        for r in db.table(TABLA_DECISIONES).select("item_key, status, content, decided_by_name, decided_at").eq("case_id", case_id).eq("section", SECCION).execute().data
        or []
    }

    salida: list[dict[str, Any]] = []
    for entidad, perfil, (dueno, doc) in fuentes:
        meta = doc.get("metadata") if isinstance(doc.get("metadata"), dict) else {}
        ext = meta.get("extraction") if isinstance(meta.get("extraction"), dict) else {}
        for c in ext.get("conflicts") or []:
            columna = c.get("columna")
            campo = next((x for x in perfil.campos if x.columna == columna), None)
            if not campo:
                continue
            key = f"{doc['id']}:{columna}"
            actual = (actuales[entidad].get(dueno) or {}).get(columna)
            decision = decisiones.get(key)
            coincide = equivalentes(actual, c.get("propuesto"), campo.tipo)
            estado = (
                ("aplicada" if decision["status"] == "accepted" else "mantenida")
                if decision
                else ("coincide" if coincide else "pendiente")
            )
            if estado != "pendiente" and not incluir_resueltas:
                continue
            salida.append(
                {
                    "key": key,
                    "documentId": str(doc["id"]),
                    "documento": meta.get("original_file_name") or doc.get("document_name") or "Documento",
                    "subidoEn": doc.get("uploaded_at"),
                    "entidad": entidad,
                    "entityId": dueno,
                    "entidadNombre": "Caso" if entidad == "caso" else nombres.get(dueno, "Involucrado"),
                    "campo": c.get("campo") or campo.etiqueta,
                    "columna": columna,
                    "registrado": "" if actual is None else str(actual),
                    "documentoDice": str(c.get("propuesto") or ""),
                    "evidencia": c.get("evidencia") or "",
                    "estado": estado,
                    "decididoPor": (decision or {}).get("decided_by_name"),
                    "decididoEn": (decision or {}).get("decided_at"),
                }
            )
    salida.sort(key=lambda d: (d["estado"] != "pendiente", str(d.get("subidoEn") or "")), reverse=False)
    return salida


def decidir(db: Client, case_id: str, key: str, accion: str, user: dict[str, Any]) -> list[dict[str, Any]]:
    if accion not in ("aplicar", "mantener"):
        raise ValueError("Acción no válida")
    dif = next((d for d in listar(db, case_id, incluir_resueltas=True) if d["key"] == key), None)
    if dif is None:
        raise LookupError("Diferencia no encontrada")
    if accion == "aplicar":
        perfil = PERFIL_CASO if dif["entidad"] == "caso" else PERFIL_INVOLUCRADO
        campo = next(x for x in perfil.campos if x.columna == dif["columna"])
        valor = normalizar(campo, dif["documentoDice"])
        if not valor:
            raise ValueError("El valor del documento no es válido para este campo")
        res = db.table(perfil.tabla).update({dif["columna"]: valor}).eq("id", dif["entityId"]).execute()
        if not res.data:
            raise RuntimeError("Sin permiso para actualizar el dato")
    fila = {
        "case_id": case_id,
        "section": SECCION,
        "item_key": key,
        "status": "accepted" if accion == "aplicar" else "discarded",
        "content": {"campo": dif["campo"], "registrado": dif["registrado"], "documentoDice": dif["documentoDice"]},
        "original": {"documento": dif["documento"], "evidencia": dif["evidencia"]},
        "decided_by": user.get("id"),
        "decided_by_name": user.get("full_name") or user.get("email"),
        "decided_at": _now(),
    }
    db.table(TABLA_DECISIONES).upsert(fila, on_conflict="case_id,section,item_key").execute()
    return listar(db, case_id, incluir_resueltas=True)


def deshacer(db: Client, case_id: str, key: str) -> list[dict[str, Any]]:
    """Vuelve a dejar la diferencia como pendiente (no revierte un dato ya aplicado)."""
    db.table(TABLA_DECISIONES).delete().eq("case_id", case_id).eq("section", SECCION).eq("item_key", key).execute()
    return listar(db, case_id, incluir_resueltas=True)


def texto_para_ia(db: Client, case_id: str) -> list[str]:
    """Líneas para el contexto de la IA: diferencias aún sin resolver."""
    try:
        pendientes = listar(db, case_id)
    except Exception:  # noqa: BLE001
        logger.exception("No se pudieron leer las diferencias del caso %s", case_id)
        return []
    # El mismo dato puede venir en varios documentos: una línea por diferencia con todos sus documentos.
    grupos: dict[tuple[str, str, str], dict[str, Any]] = {}
    for d in pendientes:
        k = (d["entityId"], d["columna"], comparable(d["documentoDice"]))
        g = grupos.setdefault(k, {**d, "documentos": []})
        g["documentos"].append(d["documento"])
    return [
        f"- {g['entidadNombre']} · {g['campo']}: registrado «{g['registrado'] or 'vacío'}» vs. «{g['documentoDice']}» en {', '.join(g['documentos'])}"
        for g in grupos.values()
    ]
