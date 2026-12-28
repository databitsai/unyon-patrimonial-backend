from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

# Raíz del backend (donde vive `.env`), independiente del cwd al lanzar uvicorn.
_BACKEND_ROOT = Path(__file__).resolve().parents[2]
_ENV_FILE = _BACKEND_ROOT / ".env"


class Settings(BaseSettings):
    """Configuración por variables de entorno (o `.env` en local). Ver `.env.example`.

    Ningún valor por defecto apunta a infraestructura real: proyecto, bucket, URLs y llaves
    se inyectan por ambiente (Cloud Run + Secret Manager en dev).
    """

    model_config = SettingsConfigDict(
        env_file=str(_ENV_FILE) if _ENV_FILE.is_file() else ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    APP_ENV: str = "development"

    # Marca: nombre visible de la plataforma (textos de la API, prompts de la IA y exportaciones).
    APP_NAME: str = "Plataforma de Investigaciones"
    # Identificador interno (prefijo de llaves en Redis, claves de prompts, app_key en CORE-UNYON).
    # Cambiarlo invalida la caché existente en Redis; no es visible para el usuario.
    APP_SLUG: str = "patrimonial"

    # CORS: orígenes del frontend separados por coma (además de localhost) y regex opcional.
    APP_CORS_ORIGINS: str = ""
    APP_CORS_ORIGIN_REGEX: str = ""

    # Supabase
    APP_SUPABASE_URL: str = ""
    APP_SUPABASE_KEY: str = ""
    # Llave de administrador (service role): SOLO para dar de alta usuarios desde el panel de Usuarios.
    APP_SUPABASE_SERVICE_ROLE_KEY: str = ""
    # OCR de cartas escritas a mano (unyon-ocr-handwrite). Vacío = simulación.
    APP_OCR_HANDWRITE_URL: str = ""
    APP_OCR_HANDWRITE_API_KEY: str = ""
    # Sin GPU tarda ~95 s por carta (+~60 s en frío): siempre en segundo plano.
    APP_OCR_HANDWRITE_TIMEOUT_SECONDS: int = 900
    # pulir=true pasa cada página por Claude en el servicio de OCR.
    APP_OCR_HANDWRITE_PULIR: bool = False

    # Redis
    APP_REDIS_URL: str = "redis://localhost:6379"

    # GCP Storage
    APP_GCP_PROJECT_ID: str = ""
    APP_GCS_BUCKET_CASES_FILES: str = ""
    APP_GCS_SIGNED_URL_TTL_SECONDS: int = 900
    # Service account email used to sign URLs via IAM SignBlob (ADC/Workload Identity).
    APP_GCS_SIGNER_SERVICE_ACCOUNT: str = ""

    # OCR externo (PaddleOCR + EasyOCR + extracción estructurada)
    APP_OCR_URL: str = ""
    # Token del cliente en el OCR (header X-API-Key). Secret Manager: APP_OCR_API_KEY.
    APP_OCR_API_KEY: str = ""
    APP_OCR_TIMEOUT_SECONDS: int = 600
    APP_OCR_MAX_CONCURRENCY: int = 2

    # Claude (Anthropic)
    APP_ANTHROPIC_API_KEY: str = ""
    APP_CLAUDE_MODEL: str = "claude-sonnet-5-5"

    # Embeddings (OpenAI) + índice vectorial en Redis
    APP_OPENAI_API_KEY: str = ""
    APP_EMBEDDING_MODEL: str = "text-embedding-3-small"
    # Cambiarlo obliga a borrar el índice y reindexar.
    APP_EMBEDDING_DIMENSIONS: int = 1536
    APP_RAG_INDEX: str = "rag_chunks_idx"

    # Exportación a PPTX: plantilla propia (ruta en disco). Vacía o inexistente = exportación deshabilitada.
    APP_PPT_TEMPLATE_PATH: str = ""

    # CORE-UNYON (URL vacía = todo deshabilitado)
    APP_CORE_UNYON_API_URL: str = ""
    APP_CORE_UNYON_API_KEY: str = ""
    APP_CORE_UNYON_APP_KEY: str = "patrimonial"
    APP_CORE_UNYON_PROMPTS_ENABLED: bool = False
    APP_CORE_UNYON_PROMPTS_TTL_SECONDS: int = 300
    APP_CORE_UNYON_RAG_ENABLED: bool = False
    APP_CORE_UNYON_RAG_PURPOSE: str = "documentos"

    # Predicciones de fraude: app propia en CORE-UNYON (como SIGMA y Home Health). Usa la misma URL
    # de CORE-UNYON con su propia llave, porque cada llave solo da acceso a su app.
    APP_FRAUDE_CORE_UNYON_APP_KEY: str = "predicciones_fraude"
    APP_FRAUDE_CORE_UNYON_API_KEY: str = ""
    APP_FRAUDE_MAX_DOCUMENTOS: int = 30
    # Caracteres del texto de cada documento que lee la IA (el resto se corta y se avisa).
    APP_FRAUDE_MAX_CARACTERES_DOC: int = 60000

    @property
    def cors_origins(self) -> list[str]:
        return [o.strip() for o in self.APP_CORS_ORIGINS.split(",") if o.strip()]


settings = Settings()
