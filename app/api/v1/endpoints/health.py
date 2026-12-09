from fastapi import APIRouter, Depends
from supabase import Client
import redis as redis_sync

from app import __version__
from app.api.dependencies import get_db
from app.config.settings import settings

router = APIRouter(tags=["health"])


@router.get("/health")
def health(db: Client = Depends(get_db)) -> dict:
    try:
        result = (
            db.table("app_info")
            .select("application_code,environment")
            .limit(1)
            .execute()
        )
        app_info = result.data[0] if result.data else {}
    except Exception as exc:  # noqa: BLE001
        app_info = {"application_code": None, "environment": f"supabase_error:{exc}"}

    try:
        r = redis_sync.from_url(settings.APP_REDIS_URL, decode_responses=True)
        redis_info = r.info("server")
        redis_version = redis_info.get("redis_version")
        redis_status = "ok"
    except Exception:
        redis_version = None
        redis_status = "unavailable"

    return {
        "status": "ok",
        "version": __version__,
        "supabase_env_app_id": app_info.get("application_code"),
        "supabase_env": app_info.get("environment"),
        "redis_status": redis_status,
        "redis_version": redis_version,
    }
