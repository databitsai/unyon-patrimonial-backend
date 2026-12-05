"""Cliente GCS para el bucket privado de archivos de casos (ADC / Workload Identity, sin JSON keys)."""

from __future__ import annotations

from datetime import timedelta

import google.auth
from google.auth.transport.requests import Request
from google.cloud import storage

from app.config.settings import settings

_client: storage.Client | None = None


def _get_client() -> storage.Client:
    global _client
    if _client is None:
        _client = storage.Client(project=settings.APP_GCP_PROJECT_ID)
    return _client


def _bucket() -> storage.Bucket:
    return _get_client().bucket(settings.APP_GCS_BUCKET_CASES_FILES)


def bucket_name() -> str:
    return settings.APP_GCS_BUCKET_CASES_FILES


def upload_bytes(path: str, data: bytes, content_type: str) -> None:
    blob = _bucket().blob(path)
    # if_generation_match=0 evita sobrescribir un objeto existente.
    blob.upload_from_string(data, content_type=content_type, if_generation_match=0)


def overwrite_bytes(path: str, data: bytes, content_type: str) -> None:
    _bucket().blob(path).upload_from_string(data, content_type=content_type)


def download_bytes(path: str) -> bytes:
    return _bucket().blob(path).download_as_bytes()


def delete_object(path: str) -> None:
    _bucket().blob(path).delete()


def generate_view_url(path: str, filename: str) -> str:
    """Signed URL v4 de lectura temporal, firmada vía IAM SignBlob con las credenciales ADC."""
    credentials, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
    credentials.refresh(Request())
    signer_email = settings.APP_GCS_SIGNER_SERVICE_ACCOUNT or getattr(
        credentials, "service_account_email", None
    )
    return _bucket().blob(path).generate_signed_url(
        version="v4",
        expiration=timedelta(seconds=settings.APP_GCS_SIGNED_URL_TTL_SECONDS),
        method="GET",
        service_account_email=signer_email,
        access_token=credentials.token,
        response_disposition=f'inline; filename="{filename}"',
    )
