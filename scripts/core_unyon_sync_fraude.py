"""Da de alta en CORE-UNYON la app `predicciones_fraude` (Predicciones fraude) con su servicio y prompts.

Fuente: docs/core-unyon/fraude/prompts/<prompt>.md y <prompt>.<subprompt>.md

Uso:  py -m scripts.core_unyon_sync_fraude --sql docs/core-unyon/fraude/core_unyon_fraude.sql
          genera el SQL para el SQL Editor del Supabase de CORE-UNYON (crea la app si no existe)
      py -m scripts.core_unyon_sync_fraude --dry-run     muestra lo que haría por API
      py -m scripts.core_unyon_sync_fraude               aplica por API (la app ya debe existir)
Por API lee APP_CORE_UNYON_API_URL / APP_FRAUDE_CORE_UNYON_API_KEY de settings (.env).
Idempotente: solo crea versión nueva si el texto cambió.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import httpx

from app.config.settings import settings
from app.infrastructure.llm.fraude_prompts import SERVICIO, TIPOS_DOCUMENTO

CARPETA = Path(__file__).resolve().parents[1] / "docs" / "core-unyon" / "fraude" / "prompts"
APP_NOMBRE = "Predicciones fraude"
APP_DESCRIPCION = (
    "Predicciones de fraude por faltantes de inventario (Protección Patrimonial): análisis de documentos "
    "por tipo y predicción de riesgo con tipologías, banderas rojas y siguientes pasos."
)
SERVICIO_NOMBRE = "Predicción de fraude por faltantes"
NOMBRES = {
    "reglas_base": "Reglas base (parte compartida)",
    "catalogo_senales": "Catálogo de banderas rojas, tipologías y fundamentos (parte compartida)",
    "analisis_documento": "Análisis de documento",
    "prediccion_riesgo": "Predicción de riesgo del expediente",
}


def leer_prompts() -> list[dict]:
    prompts = []
    for archivo in sorted(CARPETA.glob("*.md")):
        partes = archivo.stem.split(".")
        prompt_key, sub = partes[0], (partes[1] if len(partes) > 1 else None)
        nombre = TIPOS_DOCUMENTO.get(sub, sub) if sub else NOMBRES.get(prompt_key, prompt_key)
        prompts.append({
            "service_key": SERVICIO, "prompt_key": prompt_key, "subprompt_key": sub, "name": nombre,
            "content": archivo.read_text(encoding="utf-8").strip(),
            "notes": f"Sincronizado desde unyon-patrimonial-backend ({archivo.name})",
        })
    # Raíces primero: el subprompt cuelga de su prompt.
    return sorted(prompts, key=lambda p: (p["subprompt_key"] is not None, p["prompt_key"], p["subprompt_key"] or ""))


def _sql_texto(valor: str | None) -> str:
    return "null" if valor is None else "'" + valor.replace("'", "''") + "'"


def generar_sql(prompts: list[dict], destino: Path) -> None:
    helper = (Path(__file__).resolve().parent / "core_unyon_upsert_prompt.sql").read_text(encoding="utf-8")
    app = settings.APP_FRAUDE_CORE_UNYON_APP_KEY
    lineas = [
        "-- Generado por scripts/core_unyon_sync_fraude.py: no editar a mano.",
        "-- Ejecutar completo (helper + llamadas) en el SQL Editor del Supabase de CORE-UNYON: primero DEV y luego PROD.",
        helper.strip(),
        "",
    ]
    for p in prompts:
        if "$p$" in p["content"]:
            raise ValueError(f"El prompt {p['prompt_key']} contiene $p$")
        raiz_nombre = NOMBRES.get(p["prompt_key"], p["prompt_key"])
        lineas.append(
            f"select pg_temp.upsert_prompt({_sql_texto(app)}, {_sql_texto(APP_NOMBRE)}, {_sql_texto(SERVICIO)}, "
            f"{_sql_texto(SERVICIO_NOMBRE)},\n  {_sql_texto(p['prompt_key'])}, {_sql_texto(raiz_nombre)}, "
            f"{_sql_texto(p['subprompt_key'])}, {_sql_texto(p['name'] if p['subprompt_key'] else None)},\n"
            f"$p${p['content']}$p$,\n  {_sql_texto(p['notes'])});\n"
        )
    lineas += [
        f"update public.apps set description = {_sql_texto(APP_DESCRIPCION)}, version = '1.0.0'",
        f"  where app_key = {_sql_texto(app)} and coalesce(description, '') = '';",
        "",
        "-- Verificación",
        "select service_key, prompt_key, subprompt_key, label, active_version",
        f"from public.v_prompt_catalog where app_key = {_sql_texto(app)}",
        "order by service_key, prompt_key, subprompt_key nulls first;",
        "",
    ]
    destino.write_text("\n".join(lineas), encoding="utf-8")
    print(f"SQL generado: {destino} ({len(prompts)} prompts)")


def sincronizar(prompts: list[dict], dry_run: bool) -> None:
    if not (settings.APP_CORE_UNYON_API_URL and settings.APP_FRAUDE_CORE_UNYON_API_KEY):
        raise SystemExit("Falta APP_CORE_UNYON_API_URL o APP_FRAUDE_CORE_UNYON_API_KEY en .env")
    body = {
        "app_key": settings.APP_FRAUDE_CORE_UNYON_APP_KEY,
        "services": [{"service_key": SERVICIO, "name": SERVICIO_NOMBRE}],
        "prompts": prompts,
        "activate": True,
        "dry_run": dry_run,
    }
    res = httpx.post(
        f"{settings.APP_CORE_UNYON_API_URL.rstrip('/')}/api/v1/prompts/sync",
        json=body, headers={"X-API-Key": settings.APP_FRAUDE_CORE_UNYON_API_KEY}, timeout=60,
    )
    if res.status_code == 404:
        raise SystemExit("CORE-UNYON 404: la app no existe. Créala en el panel o corre el SQL generado con --sql.")
    res.raise_for_status()
    for r in res.json()["results"]:
        print(json.dumps(r, ensure_ascii=False))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--sql", type=Path, help="Genera el SQL en esta ruta en lugar de llamar a la API")
    args = parser.parse_args()
    prompts = leer_prompts()
    if args.sql:
        generar_sql(prompts, args.sql)
    else:
        sincronizar(prompts, args.dry_run)


if __name__ == "__main__":
    main()
