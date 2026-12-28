from fastapi import APIRouter

from app.api.v1.endpoints import (
    analisis_caso,
    bitacora,
    cases,
    cierre,
    dashboard,
    documents,
    features,
    fraude,
    ia,
    involucrados,
    lienzo,
    manuscritos,
    planeacion,
    usuarios,
)

router = APIRouter(prefix="/api/v1")
router.include_router(cases.router)
router.include_router(cierre.router)
router.include_router(documents.router)
router.include_router(ia.router)
router.include_router(involucrados.router)
router.include_router(lienzo.router)
router.include_router(planeacion.router)
router.include_router(dashboard.router)
router.include_router(analisis_caso.router)
router.include_router(usuarios.router)
router.include_router(manuscritos.router)
router.include_router(bitacora.router)
router.include_router(features.router)
router.include_router(fraude.router)
