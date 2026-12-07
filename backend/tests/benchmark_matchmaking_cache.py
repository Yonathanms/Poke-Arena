"""Microbenchmark ASGI con repositorio doble y Redis real opcional en loopback."""

import argparse
import asyncio
import json
import logging
from collections import Counter
from dataclasses import replace
from importlib.util import module_from_spec, spec_from_file_location
from math import ceil
from pathlib import Path
from time import perf_counter_ns
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

from redis.asyncio import Redis
from redis.exceptions import ConnectionError as RedisConnectionError

from src.modules.partidas_emparejamiento.emparejamiento.services.emparejamiento_service import (
    EmparejamientoService,
)
from src.shared.cache import CachePort, InMemoryCacheAdapter
from src.shared.cache.redis_cache import RedisCacheAdapter

from .test_matchmaking_cache import Arnes, busqueda_prueba, cliente_prueba

REDIS_LOCAL = "redis://127.0.0.1:6379"
CALENTAMIENTO = 10


class CacheNula(InMemoryCacheAdapter):
    """Control de experimento que nunca conserva entradas."""

    async def set(self, key: str, value: str, ttl_seconds: int) -> None:
        return None


def construir_cache(backend: str) -> InMemoryCacheAdapter | RedisCacheAdapter:
    if backend == "nula":
        return CacheNula()
    if backend == "memoria":
        return InMemoryCacheAdapter()
    if backend == "redis":
        return RedisCacheAdapter(REDIS_LOCAL)
    cliente = MagicMock(spec=Redis)
    fallo = RedisConnectionError("fallo controlado")
    cliente.get = AsyncMock(side_effect=fallo)
    cliente.set = AsyncMock(side_effect=fallo)
    return RedisCacheAdapter("redis://unused", client=cliente)


def percentil(valores: list[float], p: int) -> float:
    return round(sorted(valores)[ceil(len(valores) * p / 100) - 1], 3)


async def medir(
    servicio: type[EmparejamientoService], backend: str, escenario: str, muestras: int
) -> dict[str, object]:
    cache = construir_cache(backend)
    puerto = MagicMock(spec=CachePort, wraps=cache)
    activa = escenario == "activa"
    fria = escenario == "terminal-fria"
    sin_etag = escenario == "terminal-caliente-sin-etag"
    fila = busqueda_prueba(status="SEARCHING" if activa else "CANCELLED")
    arnes = Arnes(fila, puerto)
    arnes.servicio = servicio(arnes.repo, arnes.partidas, arnes.bot, puerto)
    latencias: list[float] = []
    estados: Counter[int] = Counter()
    bytes_http = 0

    try:
        async with cliente_prueba(arnes, fila.user_id) as cliente:
            ruta = f"/api/v1/player/matchmaking/{fila.id}"
            inicial = await cliente.get(ruta)
            inicial.raise_for_status()
            for i in range(-CALENTAMIENTO, muestras):
                actual = replace(fila, id=str(uuid4())) if fria else fila
                arnes.fila = actual
                ruta = f"/api/v1/player/matchmaking/{actual.id}"
                etag = arnes.servicio._a_resultado(actual).etag if fria else inicial.headers["etag"]
                headers = None if sin_etag else {"If-None-Match": etag}
                if i == 0:
                    puerto.reset_mock()
                    arnes.repo.reset_mock()
                    metrics_base = cache.metrics.copy()
                inicio = perf_counter_ns()
                respuesta = await cliente.get(ruta, headers=headers)
                duracion = (perf_counter_ns() - inicio) / 1_000_000
                esperado = 200 if sin_etag else 304
                if respuesta.status_code != esperado:
                    raise RuntimeError(f"Medición interrumpida por HTTP {respuesta.status_code}")
                if i >= 0:
                    latencias.append(duracion)
                    estados[respuesta.status_code] += 1
                    bytes_http += len(respuesta.content)
        lecturas_busqueda = arnes.repo.obtener_busqueda_por_id_for_update.await_count
        hits_utiles = estados[304] - lecturas_busqueda if escenario == "terminal-caliente" else 0
        metrics = cache.metrics
        return {
            "backend": backend,
            "escenario": escenario,
            "n": muestras,
            "p50_ms": percentil(latencias, 50),
            "p95_ms": percentil(latencias, 95),
            "p99_ms": percentil(latencias, 99),
            "req_s_serial": round(1000 * muestras / sum(latencias), 1),
            "get_puerto": puerto.get.await_count,
            "set_puerto": puerto.set.await_count,
            "hits": int(metrics["hits"]) - int(metrics_base["hits"]),
            "misses": int(metrics["misses"]) - int(metrics_base["misses"]),
            "errores_cache": int(metrics["errors"]) - int(metrics_base["errors"]),
            "hits_utiles": hits_utiles,
            "lecturas_busqueda_doble": lecturas_busqueda,
            "heartbeats_doble": arnes.repo.refrescar_heartbeat.await_count,
            "http": dict(estados),
            "bytes_cuerpo_http": bytes_http,
        }
    finally:
        await cache.close()


def cargar_base(archivo: Path) -> type[EmparejamientoService]:
    modulo = spec_from_file_location(f"{EmparejamientoService.__module__}_base", archivo)
    if modulo is None or modulo.loader is None:
        raise ValueError("Se requiere un archivo Python del servicio base")
    instancia = module_from_spec(modulo)
    modulo.loader.exec_module(instancia)
    return instancia.EmparejamientoService


async def ejecutar(args: argparse.Namespace) -> None:
    servicios = [("actual", EmparejamientoService)]
    if args.servicio_base:
        servicios.insert(0, ("base", cargar_base(args.servicio_base)))
    backends = ["nula", "memoria"]
    if args.redis:
        async with Redis.from_url(REDIS_LOCAL, socket_timeout=0.15) as cliente:
            await cliente.ping()
        backends.append("redis")
    backends.append("fallo-inyectado")
    escenarios = ["activa", "terminal-fria", "terminal-caliente", "terminal-caliente-sin-etag"]
    # Mantiene el costo medido separado del dispositivo de escritura de logs.
    logging.getLogger("pokearena.cache.redis").setLevel(logging.ERROR)
    for nombre, servicio in servicios:
        for backend in backends:
            for escenario in escenarios:
                resultado = await medir(servicio, backend, escenario, args.muestras)
                print(json.dumps({"version": nombre, **resultado}))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--redis", action="store_true", help="Usa Redis declarado en loopback")
    parser.add_argument("--muestras", type=int, default=60, choices=range(1, 101), metavar="1..100")
    parser.add_argument("--servicio-base", type=Path, help="Archivo Python de la línea base")
    asyncio.run(ejecutar(parser.parse_args()))


if __name__ == "__main__":
    main()
