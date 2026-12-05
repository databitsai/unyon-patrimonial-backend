"""Alta de usuarios desde el panel de Usuarios (solo Administrador).

La cuenta se crea ya confirmada, activa y con su rol. La contraseña la elige la persona: el
backend genera un ENLACE de acceso (tipo recuperación) que el administrador le comparte por
Teams o correo. No se envía correo desde Supabase (evita su límite de envíos) y nadie conoce
la contraseña de otro: la inicial es aleatoria y nunca se muestra.

Requiere APP_SUPABASE_SERVICE_ROLE_KEY (Secret Manager). Sin ella responde 503.
"""

from __future__ import annotations

import logging
import re
import secrets
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from supabase import Client, create_client

from app.api.dependencies import get_current_user, get_db
from app.config.settings import settings

router = APIRouter(prefix="/usuarios", tags=["usuarios"])
logger = logging.getLogger(__name__)

CORREO = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class NuevoUsuarioBody(BaseModel):
    email: str
    nombre: str
    rolCode: str = "investigador"
    # Origen del frontend (p. ej. la URL del frontend en Vercel): a donde regresa el enlace para elegir contraseña.
    redirigirA: str | None = None


class EnlaceBody(BaseModel):
    redirigirA: str | None = None


def _admin_client() -> Client:
    if not settings.APP_SUPABASE_SERVICE_ROLE_KEY.strip():
        raise HTTPException(
            status_code=503,
            detail="Falta configurar la llave de administrador de Supabase (APP_SUPABASE_SERVICE_ROLE_KEY).",
        )
    return create_client(settings.APP_SUPABASE_URL, settings.APP_SUPABASE_SERVICE_ROLE_KEY)


def get_admin_user(user: dict = Depends(get_current_user), db: Client = Depends(get_db)) -> dict:
    """Solo el rol Administrador (leído del perfil, con respaldo en el JWT)."""
    perfil: dict[str, Any] = {}
    try:
        res = db.table("profiles").select("role_code, role_name").eq("id", user["id"]).limit(1).execute()
        perfil = (res.data or [{}])[0]
    except Exception:  # noqa: BLE001
        pass
    code = str(perfil.get("role_code") or user.get("role_code") or "").lower()
    name = str(perfil.get("role_name") or user.get("role_name") or "").lower()
    if code != "admin" and "admin" not in name:
        raise HTTPException(status_code=403, detail="Solo un Administrador puede dar de alta usuarios")
    return user


def _enlace(admin: Client, email: str, redirigir_a: str | None) -> str:
    opciones = {"redirect_to": redirigir_a} if redirigir_a else {}
    res = admin.auth.admin.generate_link({"type": "recovery", "email": email, "options": opciones})
    enlace = getattr(getattr(res, "properties", None), "action_link", None)
    if not enlace:
        raise RuntimeError("Supabase no regresó el enlace")
    return enlace


@router.post("", status_code=201)
def crear_usuario(body: NuevoUsuarioBody, _admin: dict = Depends(get_admin_user)) -> dict:
    email = body.email.strip().lower()
    nombre = " ".join(body.nombre.split())
    if not CORREO.match(email):
        raise HTTPException(status_code=422, detail="Correo no válido")
    if not nombre:
        raise HTTPException(status_code=422, detail="El nombre es obligatorio")
    admin = _admin_client()

    rol_res = admin.table("roles").select("id, code, name").eq("code", body.rolCode).limit(1).execute()
    if not rol_res.data:
        raise HTTPException(status_code=422, detail=f"Rol no válido: {body.rolCode}")
    rol = rol_res.data[0]
    metadata = {
        "full_name": nombre,
        "role_id": rol["id"],
        "role_code": rol["code"],
        "role_name": rol["name"],
        "is_active": True,
    }
    try:
        creado = admin.auth.admin.create_user(
            {
                "email": email,
                # Aleatoria y nunca mostrada: la persona elige la suya con el enlace.
                "password": secrets.token_urlsafe(32),
                "email_confirm": True,
                "user_metadata": metadata,
            }
        )
    except Exception as exc:  # noqa: BLE001
        texto = str(exc).lower()
        if "already" in texto or "registered" in texto or "exists" in texto:
            raise HTTPException(status_code=409, detail="Ya existe una cuenta con ese correo") from exc
        logger.exception("No se pudo crear el usuario %s", email)
        raise HTTPException(status_code=502, detail="No se pudo crear la cuenta en Supabase") from exc

    user_id = str(creado.user.id)
    try:
        admin.table("profiles").upsert(
            {
                "id": user_id,
                "email": email,
                "full_name": nombre,
                "role_id": rol["id"],
                "role_code": rol["code"],
                "role_name": rol["name"],
                "is_active": True,
            },
            on_conflict="id",
        ).execute()
    except Exception as exc:  # noqa: BLE001
        logger.exception("Cuenta %s creada pero sin perfil", email)
        raise HTTPException(status_code=502, detail="La cuenta se creó pero no se pudo guardar su perfil") from exc

    try:
        enlace = _enlace(admin, email, body.redirigirA)
    except Exception:  # noqa: BLE001
        logger.exception("No se pudo generar el enlace de acceso de %s", email)
        enlace = None
    return {"id": user_id, "email": email, "nombre": nombre, "rol": rol["name"], "enlace": enlace}


@router.post("/{user_id}/enlace")
def enlace_acceso(user_id: str, body: EnlaceBody, _admin: dict = Depends(get_admin_user)) -> dict:
    """Nuevo enlace para que la persona elija (o restablezca) su contraseña, sin enviar correo."""
    admin = _admin_client()
    try:
        usuario = admin.auth.admin.get_user_by_id(user_id).user
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=404, detail="Usuario no encontrado") from exc
    if not usuario or not usuario.email:
        raise HTTPException(status_code=404, detail="Usuario no encontrado")
    try:
        return {"email": usuario.email, "enlace": _enlace(admin, usuario.email, body.redirigirA)}
    except Exception as exc:  # noqa: BLE001
        logger.exception("No se pudo generar el enlace de %s", user_id)
        raise HTTPException(status_code=502, detail="No se pudo generar el enlace") from exc
