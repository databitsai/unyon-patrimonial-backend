"""Levanta/actualiza en CORE-UNYON los prompts de la plataforma a partir de las constantes de prompts.py.

Uso:  py -m scripts.core_unyon_sync_prompts --dry-run     (muestra lo que haría)
      py -m scripts.core_unyon_sync_prompts               (aplica)
Lee APP_CORE_UNYON_API_URL / APP_CORE_UNYON_API_KEY de settings (.env).
Idempotente: solo crea versión nueva si el texto cambió.
"""

import argparse
import json

import httpx

from app.config.settings import settings
from app.infrastructure.llm.prompts import _CORE_UNYON, _REGISTRO

NOMBRES = {
    ("ia", "field_extraction", None): "Extracción de campos",
    ("ia", "overview_involucrado", None): "AI Overview · Involucrado",
    ("ia", "overview_caso", None): "AI Overview · Caso",
    ("ia", "chat_involucrado", None): "Chat contextual · Involucrado",
    ("ia", "chat_caso", None): "Chat contextual · Caso",
    ("planeacion", "sintesis", None): "Síntesis objetiva de la denuncia",
    ("planeacion", "acciones_inmediatas", None): "Acciones inmediatas / protección",
    ("planeacion", "acciones_inmediatas", "proteccion"): "Medida de protección",
    ("planeacion", "acciones_inmediatas", "resguardo"): "Resguardo de evidencia",
    ("planeacion", "acciones_inmediatas", "escalamiento"): "Escalamiento especializado",
    ("planeacion", "acciones_inmediatas", "no_aplica"): "No aplica",
    ("planeacion", "actividades_sugeridas", None): "Actividades sugeridas del plan de trabajo",
    ("planeacion", "guia_entrevista", None): "Guía de entrevista",
    ("dashboard", "resumen_ejecutivo", None): "Resumen ejecutivo del dashboard",
    ("cierre", "causa_raiz", None): "Cadena causal / causa raíz",
}

SERVICIOS = {
    "ia": "Inteligencia artificial",
    "planeacion": "Planeación del caso",
    "dashboard": "Dashboard general",
    "cierre": "Cierre del caso",
}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument(
        "--servicio", action="append", help="Solo sincroniza estos servicios (p. ej. --servicio planeacion)"
    )
    parser.add_argument(
        "--clave", action="append", help="Solo sincroniza estos prompts (p. ej. --clave patrimonial.field_extraction)"
    )
    args = parser.parse_args()
    mapa = {
        k: v
        for k, v in _CORE_UNYON.items()
        if (not args.servicio or v[0] in args.servicio) and (not args.clave or k in args.clave)
    }

    prompts = []
    for key, (service, prompt_key, sub) in mapa.items():
        base = _REGISTRO[key]
        prompts.append({
            "service_key": service, "prompt_key": prompt_key, "subprompt_key": sub,
            "name": NOMBRES.get((service, prompt_key, sub)), "content": base.system,
            "notes": f"Sincronizado desde {settings.APP_NAME} ({key} {base.version})",
        })
    # Prompts raíz agrupadores (sin contenido) con nombre legible.
    for service, prompt_key, sub in {(s, p, None) for s, p, sub in mapa.values() if sub}:
        prompts.append({"service_key": service, "prompt_key": prompt_key, "name": NOMBRES.get((service, prompt_key, None))})

    body = {
        "app_key": settings.APP_CORE_UNYON_APP_KEY,
        "services": [
            {"service_key": s, "name": SERVICIOS.get(s, s)} for s in sorted({s for s, _, _ in mapa.values()})
        ],
        "prompts": prompts,
        "activate": True,
        "dry_run": args.dry_run,
    }
    res = httpx.post(
        f"{settings.APP_CORE_UNYON_API_URL.rstrip('/')}/api/v1/prompts/sync",
        json=body, headers={"X-API-Key": settings.APP_CORE_UNYON_API_KEY}, timeout=30,
    )
    res.raise_for_status()
    for r in res.json()["results"]:
        print(json.dumps(r, ensure_ascii=False))


if __name__ == "__main__":
    main()
