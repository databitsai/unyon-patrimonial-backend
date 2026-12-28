"""Features parametrizables (app_features). Base para membresía."""

from __future__ import annotations

import logging
from typing import Any

from supabase import Client

logger = logging.getLogger(__name__)

# Catálogo en código: si la tabla aún no existe o falta una fila, se usa este default.
CATALOGO: list[dict[str, Any]] = [
    {
        "key": "caso.ai_overview",
        "label": "AI Overview",
        "description": "Resumen automático del caso con IA al abrir el expediente.",
        "category": "caso",
        "min_plan": "free",
        "enabled": True,
        "sort_order": 10,
    },
    {
        "key": "caso.chat_ia",
        "label": "Chat con IA",
        "description": "Asistente de chat sobre el caso (consume tokens).",
        "category": "caso",
        "min_plan": "free",
        "enabled": True,
        "sort_order": 20,
    },
    {
        "key": "caso.planeacion_ia",
        "label": "Planeación con IA",
        "description": "Propuestas y sugerencias de plan de trabajo / entrevistas.",
        "category": "caso",
        "min_plan": "free",
        "enabled": True,
        "sort_order": 30,
    },
    {
        "key": "caso.analisis_riesgo",
        "label": "Análisis de riesgo",
        "description": "Pestaña Análisis de Riesgo y lienzo de vínculos.",
        "category": "caso",
        "min_plan": "free",
        "enabled": True,
        "sort_order": 40,
    },
    {
        "key": "caso.investigacion",
        "label": "Investigacion (fuentes / ERP)",
        "description": "Pestana Investigacion: tablero de fuentes, cruces de info, patrones extranos y ERP/SAD simulado.",
        "category": "caso",
        "min_plan": "free",
        "enabled": True,
        "sort_order": 45,
    },
    {
        "key": "caso.cierre_ia",
        "label": "Cierre / causa raíz IA",
        "description": "Sugerencias de causa raíz y propuestas de cierre con IA.",
        "category": "caso",
        "min_plan": "free",
        "enabled": True,
        "sort_order": 50,
    },
    {
        "key": "caso.export_ppt",
        "label": "Exportar PPT",
        "description": "Exportación del caso a presentación PowerPoint.",
        "category": "caso",
        "min_plan": "free",
        "enabled": True,
        "sort_order": 60,
    },
    {
        "key": "app.predicciones_fraude",
        "label": "Predicciones de fraude",
        "description": "Sección para cargar documentos (cargas, liquidaciones, devoluciones, siniestros, GPS, asistencia…) y obtener una predicción de riesgo de fraude por faltantes con IA.",
        "category": "app",
        "min_plan": "free",
        "enabled": True,
        "sort_order": 10,
    },
]

_KEYS = {f["key"] for f in CATALOGO}


def listar(db: Client) -> list[dict[str, Any]]:
    """Lista features: filas de BD mezcladas con el catálogo (defaults)."""
    por_key = {f["key"]: dict(f) for f in CATALOGO}
    try:
        res = (
            db.table("app_features")
            .select("key, label, description, category, min_plan, enabled, sort_order, updated_at")
            .execute()
        )
        for row in res.data or []:
            key = str(row.get("key") or "")
            if not key:
                continue
            base = por_key.get(key, {"key": key, "min_plan": "free", "sort_order": 100})
            por_key[key] = {
                **base,
                "label": row.get("label") or base.get("label") or key,
                "description": row.get("description") if row.get("description") is not None else base.get("description", ""),
                "category": row.get("category") or base.get("category") or "caso",
                "min_plan": row.get("min_plan") or base.get("min_plan") or "free",
                "enabled": bool(row.get("enabled")),
                "sort_order": int(row.get("sort_order") if row.get("sort_order") is not None else base.get("sort_order") or 0),
                "updated_at": str(row["updated_at"]) if row.get("updated_at") else None,
            }
    except Exception:  # noqa: BLE001 — tabla aún no migrada
        logger.warning("No se pudo leer app_features; se usan defaults del catálogo", exc_info=True)

    return sorted(por_key.values(), key=lambda x: (str(x.get("category") or ""), int(x.get("sort_order") or 0), str(x["key"])))


def enabled(db: Client, key: str) -> bool:
    """True si la feature está activa. Desconocida o sin tabla = activa (no rompe deploys)."""
    if key not in _KEYS and not key:
        return True
    try:
        res = db.table("app_features").select("enabled").eq("key", key).limit(1).execute()
        if not res.data:
            # Sin fila: default del catálogo o True
            for f in CATALOGO:
                if f["key"] == key:
                    return bool(f["enabled"])
            return True
        return bool(res.data[0].get("enabled"))
    except Exception:  # noqa: BLE001
        logger.warning("No se pudo consultar feature %s; se asume activa", key, exc_info=True)
        return True


def actualizar(db: Client, key: str, enabled_flag: bool) -> dict[str, Any]:
    if key not in _KEYS:
        raise KeyError(key)
    res = (
        db.table("app_features")
        .update({"enabled": enabled_flag})
        .eq("key", key)
        .execute()
    )
    if not res.data:
        # Fila ausente: insertar desde catálogo
        seed = next(f for f in CATALOGO if f["key"] == key)
        db.table("app_features").upsert(
            {
                "key": key,
                "label": seed["label"],
                "description": seed["description"],
                "category": seed["category"],
                "min_plan": seed["min_plan"],
                "sort_order": seed["sort_order"],
                "enabled": enabled_flag,
            }
        ).execute()
        res = db.table("app_features").select("*").eq("key", key).limit(1).execute()
    row = (res.data or [{}])[0]
    return {
        "key": key,
        "label": row.get("label"),
        "description": row.get("description") or "",
        "category": row.get("category") or "caso",
        "min_plan": row.get("min_plan") or "free",
        "enabled": bool(row.get("enabled")),
        "sort_order": int(row.get("sort_order") or 0),
        "updated_at": str(row["updated_at"]) if row.get("updated_at") else None,
    }
