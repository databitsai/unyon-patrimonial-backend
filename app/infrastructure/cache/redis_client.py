import redis
import redis.asyncio as aioredis

from app.config.settings import settings

_pool: aioredis.ConnectionPool | None = None
_sync_binary: redis.Redis | None = None


def get_redis_binary_sync() -> redis.Redis:
    """Cliente síncrono sin decode: los vectores se guardan como bytes FLOAT32."""
    global _sync_binary
    if _sync_binary is None:
        _sync_binary = redis.Redis.from_url(settings.APP_REDIS_URL, decode_responses=False)
    return _sync_binary


def get_redis_pool() -> aioredis.ConnectionPool:
    global _pool
    if _pool is None:
        _pool = aioredis.ConnectionPool.from_url(
            settings.APP_REDIS_URL,
            decode_responses=True,
        )
    return _pool


async def get_redis_client() -> aioredis.Redis:
    return aioredis.Redis(connection_pool=get_redis_pool())
