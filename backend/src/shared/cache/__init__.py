"""Fábrica compartida de caché por event loop (ADR-003)."""

import asyncio

from src.shared.config import get_settings

from .in_memory_cache import InMemoryCacheAdapter
from .ports import CachePort

_caches: dict[asyncio.AbstractEventLoop, CachePort] = {}


def get_cache() -> CachePort:
    """Devuelve el adaptador singleton para el event loop activo."""
    # Un adaptador por event loop evita choques de sockets asíncronos entre tests/workers.
    loop = asyncio.get_running_loop()
    if loop not in _caches:
        settings = get_settings()
        if settings.REDIS_URL:
            # Import perezoso: permite arrancar en modo InMemory aun sin el paquete redis instalado.
            from .redis_cache import RedisCacheAdapter

            _caches[loop] = RedisCacheAdapter(
                settings.REDIS_URL,
                timeout_seconds=settings.CACHE_TIMEOUT_SECONDS,
            )
        else:
            # Fallback automático en memoria cuando no se configura REDIS_URL.
            _caches[loop] = InMemoryCacheAdapter()
    return _caches[loop]


def obtener_metricas_cache_activas() -> list[dict[str, int | str]]:
    """Lee snapshots de métricas de los adaptadores activos sin abrir conexiones."""
    snapshots: list[dict[str, int | str]] = []
    for adaptador in list(_caches.values()):
        metricas = getattr(adaptador, "metrics", None)
        if isinstance(metricas, dict):
            snapshots.append(dict(metricas))
    return snapshots


async def close_cache() -> None:
    """Cierra el adaptador asociado al event loop actual. Admite llamadas repetidas."""
    cache = _caches.pop(asyncio.get_running_loop(), None)
    if cache is not None:
        await cache.close()


__all__ = [
    "CachePort",
    "InMemoryCacheAdapter",
    "close_cache",
    "get_cache",
    "obtener_metricas_cache_activas",
]
