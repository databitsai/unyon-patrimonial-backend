from time import monotonic
from typing import Annotated

import redis.asyncio as aioredis
from fastapi import Depends, Header, HTTPException
from supabase import Client

from app.infrastructure.cache.redis_client import get_redis_client
from app.infrastructure.database.supabase_client import get_supabase_client, get_user_client


def _bearer_token(authorization: str | None) -> str:
    if authorization and authorization.lower().startswith("bearer "):
        return authorization.split(" ", 1)[1].strip()
    return ""


_ACTIVAS: dict[str, tuple[bool, float]] = {}
_TTL_ACTIVA_S = 60.0


def _cuenta_activa(user_id: str, token: str, meta: dict) -> bool:
    """La cuenta está activa según su PERFIL (lo que cambia el botón Activar del panel de Usuarios).
    Los metadatos del JWT solo son respaldo: al registrarse quedan en is_active=false y el panel
    no puede cambiarlos, así que antes una cuenta activada seguía bloqueada en el backend."""
    ahora = monotonic()
    guardada = _ACTIVAS.get(user_id)
    if guardada and ahora - guardada[1] < _TTL_ACTIVA_S:
        return guardada[0]
    activa: bool | None = None
    try:
        res = get_user_client(token).table("profiles").select("is_active").eq("id", user_id).limit(1).execute()
        if res.data:
            activa = res.data[0].get("is_active") is not False
    except Exception:  # noqa: BLE001 - sin perfil legible: se usa el respaldo
        activa = None
    if activa is None:
        activa = meta.get("is_active") is not False
    _ACTIVAS[user_id] = (activa, ahora)
    return activa


def get_current_user(authorization: Annotated[str | None, Header()] = None) -> dict:
    """Valida el JWT de Supabase contra Auth y bloquea cuentas inactivas."""
    token = _bearer_token(authorization)
    if not token:
        raise HTTPException(status_code=401, detail="No autenticado")
    try:
        res = get_supabase_client().auth.get_user(token)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=401, detail="Sesión inválida o expirada") from exc
    user = res.user if res else None
    if user is None:
        raise HTTPException(status_code=401, detail="Sesión inválida o expirada")
    meta = user.user_metadata or {}
    if not _cuenta_activa(str(user.id), token, meta):
        raise HTTPException(status_code=403, detail="Cuenta inactiva")
    return {
        "id": str(user.id),
        "email": user.email,
        "full_name": meta.get("full_name"),
        "role_code": meta.get("role_code"),
        "role_name": meta.get("role_name"),
    }


def get_db(authorization: Annotated[str | None, Header()] = None) -> Client:
    """Cliente Supabase. Si el front manda el JWT del usuario, PostgREST respeta su sesión (RLS)."""
    token = _bearer_token(authorization)
    if not token:
        return get_supabase_client()
    return get_user_client(token)


def get_token(authorization: Annotated[str | None, Header()] = None) -> str:
    """JWT crudo del usuario, para tareas en segundo plano que escriben con su sesión."""
    return _bearer_token(authorization)


def _perfil(user: dict, db: Client) -> tuple[str, str, str]:
    """(role_code, role_name, full_name) del perfil, con respaldo en el JWT."""
    profile: dict = {}
    try:
        res = (
            db.table("profiles")
            .select("full_name, role_code, role_name")
            .eq("id", user["id"])
            .limit(1)
            .execute()
        )
        profile = (res.data or [{}])[0]
    except Exception:  # noqa: BLE001
        pass
    code = str(profile.get("role_code") or user.get("role_code") or "").strip().lower()
    name = str(profile.get("role_name") or user.get("role_name") or "").strip().lower()
    full_name = profile.get("full_name") or user.get("full_name") or user.get("email") or ""
    return code, name, full_name


def get_writer_user(
    user: dict = Depends(get_current_user),
    db: Client = Depends(get_db),
) -> dict:
    """Usuario con permiso de escritura: el rol responsable/coordinador es solo lectura."""
    code, name, full_name = _perfil(user, db)
    is_admin = code == "admin" or "admin" in name
    read_only = code in ("responsable", "coordinador") or "responsable" in name or "coordinador" in name
    if read_only and not is_admin:
        raise HTTPException(status_code=403, detail="Tu rol no permite modificar documentos")
    return {**user, "full_name": full_name}


def get_revisor_user(
    user: dict = Depends(get_current_user),
    db: Client = Depends(get_db),
) -> dict:
    """Solo Administrador o Revisor (asignar investigador, corregir/quitar participantes). docs/sql/001_esquema_inicial.sql."""
    code, name, full_name = _perfil(user, db)
    permitido = code in ("admin", "revisor") or "admin" in name or name == "revisor"
    if not permitido:
        raise HTTPException(status_code=403, detail="Solo un Revisor o un Administrador puede hacer este cambio")
    return {**user, "full_name": full_name}


def get_admin_user(
    user: dict = Depends(get_current_user),
    db: Client = Depends(get_db),
) -> dict:
    """Solo el rol Administrador."""
    code, name, full_name = _perfil(user, db)
    if code != "admin" and "admin" not in name:
        raise HTTPException(status_code=403, detail="Solo un Administrador puede hacer este cambio")
    return {**user, "full_name": full_name}


def require_feature(feature_key: str):
    """Dependencia: bloquea el endpoint si el admin desactivó la feature (no consume IA)."""

    def _check(
        _user: dict = Depends(get_current_user),
        db: Client = Depends(get_db),
    ) -> None:
        from app.application import features_service

        if not features_service.enabled(db, feature_key):
            raise HTTPException(
                status_code=403,
                detail=f"La función '{feature_key}' está desactivada para esta plataforma",
            )

    return _check


async def get_cache() -> aioredis.Redis:
    return await get_redis_client()
