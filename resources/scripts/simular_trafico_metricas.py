#!/usr/bin/env python3
"""Generador ligero de tráfico HTTP de solo lectura para poblar métricas en Prometheus/Grafana.

Uso básico:
    python resources/scripts/simular_trafico_metricas.py --duration 30 --concurrency 5

Con sesión Bearer opcional (ejercita también rutas autenticadas y caché/ETag):
    python resources/scripts/simular_trafico_metricas.py --duration 30 --token "<TOKEN>"
"""

import argparse
import asyncio
import math
import time
from collections import Counter

import httpx


def _percentil(ordenados: list[float], p: float) -> float:
    if not ordenados:
        return 0.0
    indice = min(len(ordenados) - 1, max(0, math.ceil(len(ordenados) * p) - 1))
    return ordenados[indice]


def _construir_rutas(con_token: bool, incluir_404: bool) -> list[str]:
    rutas = ["/api/v1/health"]
    if con_token:
        rutas.extend([
            "/api/v1/content/cards?limite=15&pagina=1",
            "/api/v1/player/matchmaking/current",
            "/api/v1/player/matches/active",
        ])
    if incluir_404:
        rutas.append("/api/v1/observabilidad-probe-404")
    return rutas


async def _worker(
    worker_id: int,
    client: httpx.AsyncClient,
    rutas: list[str],
    fin: float,
    pausa_segundos: float,
    latencias: list[float],
    estados: Counter[str],
) -> None:
    indice = worker_id
    while time.monotonic() < fin:
        ruta = rutas[indice % len(rutas)]
        indice += 1
        inicio = time.perf_counter()
        try:
            respuesta = await client.get(ruta)
            estados[str(respuesta.status_code)] += 1
        except httpx.HTTPError:
            estados["NETWORK_ERROR"] += 1
        finally:
            latencias.append(time.perf_counter() - inicio)
        if pausa_segundos > 0:
            await asyncio.sleep(pausa_segundos)


async def ejecutar_simulacion(
    *,
    base_url: str,
    duracion: int,
    concurrencia: int,
    delay_ms: int,
    token: str | None,
    incluir_404: bool,
) -> int:
    rutas = _construir_rutas(con_token=bool(token), incluir_404=incluir_404)
    headers: dict[str, str] = {"Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"

    latencias: list[float] = []
    estados: Counter[str] = Counter()
    pausa_segundos = max(0.0, delay_ms / 1000.0)

    print("=" * 64)
    print("  SIMULADOR DE TRÁFICO HTTP — POKÉ-ARENA (SOLO LECTURA)")
    print("=" * 64)
    print(f"  Destino     : {base_url}")
    print(f"  Duración    : {duracion} s | Concurrencia: {concurrencia} | Pausa: {delay_ms} ms")
    print(f"  Rutas       : {', '.join(rutas)}")
    print("=" * 64)

    inicio_global = time.monotonic()
    fin = inicio_global + duracion
    timeout = httpx.Timeout(5.0, connect=2.0)

    async with httpx.AsyncClient(
        base_url=base_url.rstrip("/"),
        headers=headers,
        timeout=timeout,
    ) as client:
        tareas = [
            asyncio.create_task(
                _worker(i, client, rutas, fin, pausa_segundos, latencias, estados)
            )
            for i in range(concurrencia)
        ]
        await asyncio.gather(*tareas)

    transcurrido = max(0.001, time.monotonic() - inicio_global)
    total = len(latencias)
    rps = total / transcurrido
    ordenadas = sorted(latencias)

    print("\nResumen de la ejecución:")
    print(f"  • Solicitudes totales : {total}")
    print(f"  • Duración real       : {transcurrido:.2f} s")
    print(f"  • RPS promedio        : {rps:.2f} req/s")
    if ordenadas:
        print(
            "  • Latencia (ms)       : "
            f"min={ordenadas[0] * 1000:.1f} | "
            f"p50={_percentil(ordenadas, 0.50) * 1000:.1f} | "
            f"p95={_percentil(ordenadas, 0.95) * 1000:.1f} | "
            f"p99={_percentil(ordenadas, 0.99) * 1000:.1f} | "
            f"max={ordenadas[-1] * 1000:.1f}"
        )
    print(f"  • Códigos HTTP        : {dict(sorted(estados.items()))}")
    return 0 if estados.get("NETWORK_ERROR", 0) < total else 1


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Genera tráfico HTTP de solo lectura para visualizar métricas en Grafana."
    )
    parser.add_argument(
        "--url",
        default="http://127.0.0.1:8000",
        help="URL base de la API FastAPI (default: http://127.0.0.1:8000)",
    )
    parser.add_argument(
        "--duration",
        type=int,
        default=30,
        help="Duración total en segundos (default: 30)",
    )
    parser.add_argument(
        "--concurrency",
        type=int,
        default=4,
        help="Número de workers concurrentes (default: 4)",
    )
    parser.add_argument(
        "--delay-ms",
        type=int,
        default=150,
        help="Pausa entre solicitudes por worker en milisegundos (default: 150)",
    )
    parser.add_argument(
        "--token",
        default=None,
        help="Token Bearer opcional para ejercitar rutas protegidas",
    )
    parser.add_argument(
        "--include-404",
        action="store_true",
        help="Incluye solicitudes a una ruta inexistente para observar códigos 404",
    )
    args = parser.parse_args()

    exit_code = asyncio.run(
        ejecutar_simulacion(
            base_url=args.url,
            duracion=max(1, args.duration),
            concurrencia=max(1, args.concurrency),
            delay_ms=max(0, args.delay_ms),
            token=args.token,
            incluir_404=args.include_404,
        )
    )
    raise SystemExit(exit_code)


if __name__ == "__main__":
    main()
