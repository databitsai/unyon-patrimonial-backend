"""Dashboard general con datos reales (sin IA): qué necesita atención hoy, cómo va la operación
y qué patrones de riesgo hay. Se calcula con el JWT del usuario, así que solo cuenta los casos
que RLS le deja ver. Cada bloque es tolerante: si una tabla falla, ese bloque sale vacío.
"""

from __future__ import annotations

import json
import logging
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable

from supabase import Client

from app.config.settings import settings
from app.application.ai.field_catalog import PERFIL_CASO, comparable, equivalentes

TIPO_CAMPO_CASO = {c.columna: c.tipo for c in PERFIL_CASO.campos}

logger = logging.getLogger(__name__)

ABIERTOS = {"ACTIVE", "PENDING"}
ESTADO_UI = {"ACTIVE": "activo", "PENDING": "pendiente", "COMPLETE": "completo", "ARCHIVED": "archivado"}
DIAS_SIN_MOVIMIENTO = 14
DIAS_CASO_ANTIGUO = 60
HORIZONTE_DIAS = 3
CHUNK = 150


@dataclass
class Filtros:
    desde: date | None = None
    hasta: date | None = None
    region: str | None = None
    sitio_id: int | None = None
    tema_id: int | None = None
    investigador_id: str | None = None


def _fecha(valor: Any) -> date | None:
    texto = str(valor or "")[:10]
    try:
        return date.fromisoformat(texto) if texto else None
    except ValueError:
        return None


def _dt(valor: Any) -> datetime | None:
    texto = str(valor or "")
    if not texto:
        return None
    try:
        d = datetime.fromisoformat(texto.replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except ValueError:
        f = _fecha(texto)
        return datetime(f.year, f.month, f.day, tzinfo=timezone.utc) if f else None


def _seguro(etiqueta: str, fn: Callable[[], list[dict[str, Any]]]) -> list[dict[str, Any]]:
    try:
        return fn() or []
    except Exception:  # noqa: BLE001
        logger.exception("Dashboard: no se pudo leer %s", etiqueta)
        return []


def _por_casos(db: Client, tabla: str, columnas: str, ids: list[str], campo: str = "case_id") -> list[dict[str, Any]]:
    filas: list[dict[str, Any]] = []
    for i in range(0, len(ids), CHUNK):
        res = db.table(tabla).select(columnas).in_(campo, ids[i : i + CHUNK]).execute()
        filas.extend(res.data or [])
    return filas


def _catalogo(db: Client, tabla: str, columnas: str) -> dict[Any, dict[str, Any]]:
    return {r["id"]: r for r in _seguro(tabla, lambda: db.table(tabla).select(columnas).execute().data)}


def _top(contador: Counter, n: int = 10) -> list[dict[str, Any]]:
    return [{"etiqueta": k, "total": v} for k, v in contador.most_common(n) if k]


def _es_prioridad_alta(prioridad: dict[str, Any]) -> bool:
    """case_priority usa code HIGH y nombre "Alta" (antes se comparaba code == "alta" y siempre daba 0)."""
    code = str(prioridad.get("code") or "").strip().lower()
    nombre = str(prioridad.get("name") or "").strip().lower()
    return code in ("high", "alta") or nombre == "alta"


# Confidencialidad: el denunciante nunca se expone fuera de su caso (reincidencia, casos similares).
ROL_DENUNCIANTE = "DENUNCIANTE"


def armar(db: Client, filtros: Filtros, *, hoy: date | None = None) -> dict[str, Any]:
    hoy = hoy or datetime.now(timezone.utc).date()
    ahora = datetime.now(timezone.utc)

    columnas = (
        "id, case_number, case_name, status, reviewer_user_id, case_type_id, case_subtype_id, site_id, "
        "priority_id, created_at, completed_at, complaint_channel"
    )
    casos = _seguro("cases", lambda: db.table("cases").select(columnas).execute().data)
    sitios = _catalogo(db, "sites", "id, name, region")
    temas = _catalogo(db, "case_type", "id, name")
    subtemas = _catalogo(db, "case_subtype", "id, name")
    prioridades = _catalogo(db, "case_priority", "id, code, name")
    perfiles = _catalogo(db, "profiles", "id, full_name, email")

    # ----- filtros (el periodo aplica a la fecha de alta)
    def pasa(c: dict[str, Any]) -> bool:
        alta = _fecha(c.get("created_at"))
        sitio = sitios.get(c.get("site_id")) or {}
        if filtros.desde and (not alta or alta < filtros.desde):
            return False
        if filtros.hasta and (not alta or alta > filtros.hasta):
            return False
        if filtros.region and (sitio.get("region") or "") != filtros.region:
            return False
        if filtros.sitio_id and c.get("site_id") != filtros.sitio_id:
            return False
        if filtros.tema_id and c.get("case_type_id") != filtros.tema_id:
            return False
        if filtros.investigador_id and str(c.get("reviewer_user_id") or "") != filtros.investigador_id:
            return False
        return True

    todos = casos
    casos = [c for c in casos if pasa(c)]
    por_id = {str(c["id"]): c for c in casos}
    ids = list(por_id)
    abiertos = [c for c in casos if (c.get("status") or "ACTIVE").upper() in ABIERTOS]

    def ref(case_id: Any) -> dict[str, Any]:
        c = por_id.get(str(case_id)) or {}
        return {"caseId": str(case_id), "folio": c.get("case_number") or "", "titulo": c.get("case_name") or ""}

    plan = _seguro("case_work_plan", lambda: _por_casos(db, "case_work_plan", "id, case_id, activity, responsible, due_date, progress, updated_at", ids))
    entrevistas = _seguro(
        "case_interviews",
        lambda: _por_casos(db, "case_interviews", "case_id, collaborator_id, person_name, status, interview_date, interview_time, modality, updated_at", ids),
    )
    acciones = _seguro(
        "case_actions",
        lambda: _por_casos(db, "case_actions", "id, case_id, status, activity, description, responsible, responsible_area, due_date, created_at", ids),
    )
    cierres = _seguro("case_closures", lambda: _por_casos(db, "case_closures", "case_id, maturity, updated_at", ids))
    participantes = _seguro("case_participants", lambda: _por_casos(db, "case_participants", "case_id, collaborator_id, role_id", ids))
    comentarios = _seguro("case_comments", lambda: _por_casos(db, "case_comments", "case_id, created_at", ids))
    vinculos_doc = _seguro("case_documents", lambda: _por_casos(db, "case_documents", "case_id, document_id", ids))
    doc_case = {str(v["document_id"]): str(v["case_id"]) for v in vinculos_doc if v.get("document_id")}
    documentos = _seguro(
        "documents",
        lambda: _por_casos(db, "documents", "id, document_name, uploaded_at, metadata", list(doc_case), campo="id"),
    )
    roles = _catalogo(db, "participant_roles", "id, code, name")
    colab_ids = list({str(p["collaborator_id"]) for p in participantes if p.get("collaborator_id")})
    colaboradores = {
        str(r["id"]): r
        for r in _seguro(
            "collaborators",
            lambda: _por_casos(db, "collaborators", "id, first_name, paternal_last_name, maternal_last_name, position_name", colab_ids, campo="id"),
        )
    }

    def nombre_colab(cid: str) -> str:
        r = colaboradores.get(cid) or {}
        return " ".join(x for x in [r.get("first_name"), r.get("paternal_last_name"), r.get("maternal_last_name")] if x) or "Colaborador"

    # ----- último movimiento por caso
    ultimo: dict[str, datetime] = {}

    def mover(case_id: Any, cuando: Any) -> None:
        d = _dt(cuando)
        k = str(case_id)
        if d and (k not in ultimo or d > ultimo[k]):
            ultimo[k] = d

    for c in casos:
        mover(c["id"], c.get("created_at"))
    for fila, campo in [(plan, "updated_at"), (entrevistas, "updated_at"), (cierres, "updated_at"), (comentarios, "created_at"), (acciones, "created_at")]:
        for r in fila:
            mover(r.get("case_id"), r.get(campo))
    for d in documentos:
        mover(doc_case.get(str(d["id"])), d.get("uploaded_at"))

    # =============================================================== Mi día
    limite = hoy + timedelta(days=HORIZONTE_DIAS)
    abiertos_ids = {str(c["id"]) for c in abiertos}

    entrevistas_proximas = sorted(
        (
            {
                **ref(e["case_id"]),
                "persona": e.get("person_name") or nombre_colab(str(e.get("collaborator_id") or "")),
                "fecha": e.get("interview_date"),
                "hora": (str(e.get("interview_time") or "")[:5] or None),
                "modalidad": e.get("modality") or "",
            }
            for e in entrevistas
            if e.get("status") == "plan" and (f := _fecha(e.get("interview_date"))) and hoy <= f <= limite
        ),
        key=lambda x: (x["fecha"] or "", x["hora"] or ""),
    )
    actividades = sorted(
        (
            {
                **ref(a["case_id"]),
                "actividad": a.get("activity") or "",
                "responsable": a.get("responsible") or "",
                "fecha": a.get("due_date"),
                "avance": int(a.get("progress") or 0),
                "vencida": _fecha(a.get("due_date")) < hoy,
            }
            for a in plan
            if str(a.get("case_id")) in abiertos_ids
            and int(a.get("progress") or 0) < 100
            and (f := _fecha(a.get("due_date")))
            and f <= limite
        ),
        key=lambda x: x["fecha"] or "",
    )
    compromisos_vencidos = sorted(
        (
            {
                **ref(a["case_id"]),
                "actividad": a.get("activity") or a.get("description") or "",
                "area": a.get("responsible_area") or "",
                "responsable": a.get("responsible") or "",
                "fecha": a.get("due_date"),
            }
            for a in acciones
            if (a.get("status") or "PENDING").upper() not in ("COMPLETED", "CANCELLED")
            and (f := _fecha(a.get("due_date")))
            and f < hoy
        ),
        key=lambda x: x["fecha"] or "",
    )
    sin_movimiento = sorted(
        (
            {**ref(cid), "dias": (ahora - ultimo[cid]).days}
            for cid in abiertos_ids
            if cid in ultimo and (ahora - ultimo[cid]).days >= DIAS_SIN_MOVIMIENTO
        ),
        key=lambda x: -x["dias"],
    )
    docs_fallidos = [
        {**ref(doc_case.get(str(d["id"]))), "documento": d.get("document_name") or "Documento"}
        for d in documentos
        if str(((d.get("metadata") or {}).get("extraction") or {}).get("status") or "").upper() == "FAILED"
        and doc_case.get(str(d["id"])) in abiertos_ids
    ]

    # =============================================================== Operación
    edades = [(hoy - (_fecha(c.get("created_at")) or hoy)).days for c in abiertos]
    rangos = [("0-15 días", 0, 15), ("16-30 días", 16, 30), ("31-60 días", 31, 60), ("Más de 60 días", 61, 10**6)]
    antiguedad = [{"etiqueta": e, "total": sum(1 for d in edades if a <= d <= b)} for e, a, b in rangos]
    duraciones = [
        (_fecha(c.get("completed_at")) - _fecha(c.get("created_at"))).days
        for c in casos
        if _fecha(c.get("completed_at")) and _fecha(c.get("created_at"))
    ]

    plan_por_caso: dict[str, list[int]] = defaultdict(list)
    vencidas_por_caso: Counter = Counter()
    for a in plan:
        plan_por_caso[str(a["case_id"])].append(int(a.get("progress") or 0))
        if int(a.get("progress") or 0) < 100 and (f := _fecha(a.get("due_date"))) and f < hoy:
            vencidas_por_caso[str(a["case_id"])] += 1

    carga: dict[str, dict[str, Any]] = {}
    for c in abiertos:
        uid = str(c.get("reviewer_user_id") or "")
        p = perfiles.get(uid) or {}
        fila = carga.setdefault(
            uid or "sin_asignar",
            {"investigadorId": uid or None, "nombre": p.get("full_name") or p.get("email") or ("Sin asignar" if not uid else "Investigador"), "abiertos": 0, "vencidas": 0, "avances": []},
        )
        fila["abiertos"] += 1
        fila["vencidas"] += vencidas_por_caso[str(c["id"])]
        avances = plan_por_caso.get(str(c["id"]))
        if avances:
            fila["avances"].append(sum(avances) / len(avances))
    carga_lista = sorted(
        (
            {**{k: v for k, v in f.items() if k != "avances"}, "avancePlan": round(sum(f["avances"]) / len(f["avances"])) if f["avances"] else None}
            for f in carga.values()
        ),
        key=lambda x: -x["abiertos"],
    )

    cumplimiento: dict[str, Counter] = defaultdict(Counter)
    for a in acciones:
        area = a.get("responsible_area") or "Sin área"
        st = (a.get("status") or "PENDING").upper()
        if st == "CANCELLED":
            continue
        cumplimiento[area]["total"] += 1
        if st == "COMPLETED":
            cumplimiento[area]["completados"] += 1
        elif (f := _fecha(a.get("due_date"))) and f < hoy:
            cumplimiento[area]["vencidos"] += 1
    cumplimiento_lista = sorted(
        ({"area": k, "total": v["total"], "completados": v["completados"], "vencidos": v["vencidos"]} for k, v in cumplimiento.items()),
        key=lambda x: -x["total"],
    )

    # =============================================================== Patrones
    por_region: Counter = Counter()
    por_sitio: Counter = Counter()
    por_tema: Counter = Counter()
    por_subtema: Counter = Counter()
    por_medio: Counter = Counter()
    for c in casos:
        s = sitios.get(c.get("site_id")) or {}
        por_region[s.get("region") or "Sin región"] += 1
        por_sitio[s.get("name") or "Sin sitio"] += 1
        por_tema[(temas.get(c.get("case_type_id")) or {}).get("name") or "Sin tema"] += 1
        if c.get("case_subtype_id"):
            por_subtema[(subtemas.get(c.get("case_subtype_id")) or {}).get("name") or ""] += 1
        por_medio[c.get("complaint_channel") or "Sin dato"] += 1
    madurez = Counter((r.get("maturity") or "").strip() for r in cierres if (r.get("maturity") or "").strip())

    # Reincidencia: personas en 2+ casos (de los visibles), con su rol en cada uno.
    # Las participaciones como denunciante no se cuentan ni se muestran (confidencialidad).
    casos_de: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for p in participantes:
        cid = str(p.get("collaborator_id") or "")
        if not cid:
            continue
        rol = roles.get(p.get("role_id")) or {}
        if str(rol.get("code") or "").upper() == ROL_DENUNCIANTE:
            continue
        casos_de[cid].append({**ref(p["case_id"]), "rol": rol.get("name") or "Participante", "rolCode": rol.get("code") or ""})
    reincidencia = sorted(
        (
            {
                "collaboratorId": cid,
                "nombre": nombre_colab(cid),
                "puesto": (colaboradores.get(cid) or {}).get("position_name") or "",
                "casos": lst,
                "comoDenunciado": sum(1 for x in lst if x["rolCode"].startswith("DENUNCIADO")),
            }
            for cid, lst in casos_de.items()
            if len({x["caseId"] for x in lst}) >= 2
        ),
        key=lambda x: (-x["comoDenunciado"], -len(x["casos"])),
    )

    # =============================================================== Alertas (reglas, sin IA)
    alertas: list[dict[str, Any]] = []
    for r in reincidencia:
        if r["comoDenunciado"] >= 2:
            alertas.append({"tipo": "reincidencia", "nivel": "alta", "texto": f"{r['nombre']} aparece como denunciado en {r['comoDenunciado']} casos.", "casos": r["casos"]})
    hace90 = hoy - timedelta(days=90)
    recientes_sitio: Counter = Counter()
    for c in casos:
        if (f := _fecha(c.get("created_at"))) and f >= hace90 and c.get("site_id"):
            recientes_sitio[(sitios.get(c["site_id"]) or {}).get("name") or ""] += 1
    for sitio, n in recientes_sitio.items():
        if sitio and n >= 3:
            alertas.append({"tipo": "sitio", "nivel": "media", "texto": f"{n} denuncias en {sitio} en los últimos 90 días.", "casos": []})
    antiguos = [c for c in abiertos if (hoy - (_fecha(c.get("created_at")) or hoy)).days > DIAS_CASO_ANTIGUO]
    if antiguos:
        n = len(antiguos)
        texto = f"{n} caso abierto" if n == 1 else f"{n} casos abiertos"
        alertas.append({"tipo": "antiguedad", "nivel": "media", "texto": f"{texto} con más de {DIAS_CASO_ANTIGUO} días.", "casos": [ref(c["id"]) for c in antiguos[:10]]})
    if compromisos_vencidos:
        n = len(compromisos_vencidos)
        texto = "1 compromiso vencido" if n == 1 else f"{n} compromisos vencidos"
        alertas.append({"tipo": "compromisos", "nivel": "media", "texto": f"{texto} del plan de acción.", "casos": []})

    # =============================================================== Contradicciones
    # Diferencias documento vs. dato registrado del caso que nadie ha decidido.
    campos_caso = sorted({x.columna for x in PERFIL_CASO.campos})
    filas_caso = {
        str(r["id"]): r
        for r in _seguro("cases (campos de denuncia)", lambda: _por_casos(db, "cases", ", ".join(["id", *campos_caso]), ids, campo="id"))
    }
    decididas = {
        (str(r["case_id"]), r["item_key"])
        for r in _seguro(
            "case_ai_proposals (diferencias)",
            lambda: [x for x in _por_casos(db, "case_ai_proposals", "case_id, section, item_key", ids) if x.get("section") == "diferencias"],
        )
    }
    dif_por_caso: dict[str, list[dict[str, Any]]] = defaultdict(list)
    hace7 = ahora - timedelta(days=7)
    recientes_con_dif: set[str] = set()
    for d in documentos:
        cid = doc_case.get(str(d["id"]))
        ext = ((d.get("metadata") or {}).get("extraction") or {}) if isinstance(d.get("metadata"), dict) else {}
        for conf in ext.get("conflicts") or []:
            col = conf.get("columna")
            if not cid or col not in campos_caso or (cid, f"{d['id']}:{col}") in decididas:
                continue
            if equivalentes((filas_caso.get(cid) or {}).get(col), conf.get("propuesto"), TIPO_CAMPO_CASO.get(col, "texto")):
                continue
            # El mismo dato puede venir en varios documentos: cuenta una sola vez.
            if any(x["col"] == col and x["valor"] == comparable(conf.get("propuesto")) for x in dif_por_caso[cid]):
                continue
            dif_por_caso[cid].append({"campo": conf.get("campo") or col, "documento": d.get("document_name") or "Documento", "col": col, "valor": comparable(conf.get("propuesto"))})
            if (s := _dt(d.get("uploaded_at"))) and s >= hace7:
                recientes_con_dif.add(cid)
    diferencias = sorted(
        ({**ref(cid), "total": len(v), "ejemplo": f"{v[0]['campo']} · {v[0]['documento']}"} for cid, v in dif_por_caso.items()),
        key=lambda x: -x["total"],
    )
    for cid in recientes_con_dif:
        alertas.append({"tipo": "diferencia", "nivel": "media", "texto": f"Un documento reciente contradice datos registrados en {ref(cid)['folio']}.", "casos": [ref(cid)]})

    # Hechos en disputa: filas de la matriz del análisis donde una persona afirma y otra niega.
    disputa: list[dict[str, Any]] = []
    try:
        from app.infrastructure.cache.redis_client import get_redis_binary_sync

        claves = [f"{settings.APP_SLUG}:lienzo:caso:{cid}" for cid in ids]
        crudos = get_redis_binary_sync().mget(claves) if claves else []
        for cid, raw in zip(ids, crudos):
            if not raw:
                continue
            mx = (json.loads(raw).get("matrizContradicciones") or {})
            hechos = [h for h, fila in zip(mx.get("hechos") or [], mx.get("valores") or []) if "si" in fila and "no" in fila]
            if hechos:
                disputa.append({**ref(cid), "total": len(hechos), "ejemplo": hechos[0]})
    except Exception:  # noqa: BLE001
        logger.exception("Dashboard: no se pudieron leer los hechos en disputa")
    disputa.sort(key=lambda x: -x["total"])

    # Casos parecidos: mismo subtema en el mismo sitio.
    grupos: dict[tuple[Any, Any], list[dict[str, Any]]] = defaultdict(list)
    for c in casos:
        if c.get("case_subtype_id") and c.get("site_id"):
            grupos[(c["case_subtype_id"], c["site_id"])].append(ref(c["id"]))
    parecidos = sorted(
        (
            {
                "subtema": (subtemas.get(st) or {}).get("name") or "Subtema",
                "sitio": (sitios.get(si) or {}).get("name") or "Sitio",
                "casos": lst,
            }
            for (st, si), lst in grupos.items()
            if len(lst) >= 2
        ),
        key=lambda g: -len(g["casos"]),
    )

    prioridad_alta = sum(1 for c in abiertos if _es_prioridad_alta(prioridades.get(c.get("priority_id")) or {}))

    return {
        "generadoEn": ahora.isoformat(),
        "kpis": {
            "total": len(casos),
            "abiertos": len(abiertos),
            "prioridadAlta": prioridad_alta,
            "cerrados": sum(1 for c in casos if (c.get("status") or "").upper() == "COMPLETE"),
            "masDe60": len(antiguos),
            "diferenciasPendientes": sum(x["total"] for x in diferencias),
            "diasPromedioCierre": round(sum(duraciones) / len(duraciones)) if duraciones else None,
            "porEstado": [{"etiqueta": ESTADO_UI.get(k, k.lower()), "total": v} for k, v in Counter((c.get("status") or "ACTIVE").upper() for c in casos).items()],
        },
        "miDia": {
            "entrevistas": entrevistas_proximas[:15],
            "actividades": actividades[:15],
            "compromisosVencidos": compromisos_vencidos[:15],
            "sinMovimiento": sin_movimiento[:15],
            "documentosFallidos": docs_fallidos[:15],
            "diferencias": diferencias[:15],
        },
        "operacion": {"antiguedad": antiguedad, "carga": carga_lista, "cumplimiento": cumplimiento_lista},
        "patrones": {
            "region": _top(por_region),
            "sitio": _top(por_sitio),
            "tema": _top(por_tema),
            "subtema": _top(por_subtema),
            "medio": _top(por_medio),
            "madurez": _top(madurez),
            "reincidencia": reincidencia[:10],
            "hechosEnDisputa": disputa[:10],
            "parecidos": parecidos[:10],
        },
        "alertas": alertas,
        "opciones": {
            "regiones": sorted({s.get("region") for s in sitios.values() if s.get("region")}),
            "sitios": sorted(({"id": k, "nombre": v.get("name")} for k, v in sitios.items() if v.get("name")), key=lambda x: x["nombre"]),
            "temas": sorted(({"id": k, "nombre": v.get("name")} for k, v in temas.items() if v.get("name")), key=lambda x: x["nombre"]),
            "investigadores": sorted(
                ({"id": uid, "nombre": (perfiles.get(uid) or {}).get("full_name") or (perfiles.get(uid) or {}).get("email") or uid} for uid in {str(c.get("reviewer_user_id")) for c in todos if c.get("reviewer_user_id")}),
                key=lambda x: x["nombre"],
            ),
        },
    }
