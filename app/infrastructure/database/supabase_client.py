from supabase import Client, create_client

from app.config.settings import settings

_client: Client | None = None


def get_supabase_client() -> Client:
    global _client
    if _client is None:
        _client = create_client(
            settings.APP_SUPABASE_URL,
            settings.APP_SUPABASE_KEY,
        )
    return _client


def get_user_client(token: str) -> Client:
    """Cliente con el JWT del usuario (RLS); también lo usan las tareas en segundo plano."""
    client = create_client(settings.APP_SUPABASE_URL, settings.APP_SUPABASE_KEY)
    client.postgrest.auth(token)
    return client
