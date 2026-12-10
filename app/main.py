"""FastAPI entry point. El nombre visible sale de APP_NAME."""

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request

from app import __version__
from app.api.v1.router import router as v1_router
from app.api.v1.endpoints.health import router as health_router
from app.config.settings import settings
from app.infrastructure.rag import core_unyon, redis_store

logger = logging.getLogger(__name__)


class APIVersionHeaderMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        response = await call_next(request)
        response.headers["X-API-Version"] = __version__
        return response


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Con CORE-UNYON activo, el índice lo administra CORE-UNYON.
    if not core_unyon.enabled():
        try:
            redis_store.ensure_index()
        except Exception:  # noqa: BLE001
            logger.exception("No se pudo verificar el índice RAG en Redis")
    yield


app = FastAPI(
    title=f"{settings.APP_NAME} API",
    version=__version__,
    lifespan=lifespan,
)

app.add_middleware(APIVersionHeaderMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://localhost:5174",
        "http://127.0.0.1:5174",
        "http://localhost:3000",
        "http://127.0.0.1:3000",
        *settings.cors_origins,
    ],
    # Previews de Vercel (*.vercel.app) + regex opcional de env.
    allow_origin_regex=settings.APP_CORS_ORIGIN_REGEX or r"https://.*\.vercel\.app$",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    # Para que el navegador lea el nombre de los archivos exportados (PPTX).
    expose_headers=["Content-Disposition"],
)
app.include_router(health_router)
app.include_router(v1_router)


@app.get("/")
def root() -> dict:
    return {"service": f"{settings.APP_NAME} API", "version": __version__}
