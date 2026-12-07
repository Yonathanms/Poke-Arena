"""Pruebas unitarias puras (sin bases de datos) para la instrumentación Prometheus."""

import pytest
from fastapi import FastAPI, Response
from httpx import ASGITransport, AsyncClient
from prometheus_client import CollectorRegistry

from src.shared.observabilidad import registrar_observabilidad


def _crear_app_prueba(
    *,
    proveedor_cache: list[dict[str, int | str]] | None = None,
) -> tuple[FastAPI, CollectorRegistry]:
    registry = CollectorRegistry()
    app = FastAPI()
    datos_cache = proveedor_cache or []
    registrar_observabilidad(
        app,
        registry=registry,
        proveedor_cache=lambda: datos_cache,
    )

    @app.get("/api/v1/demo/items/{item_id}")
    async def obtener_item(item_id: str) -> dict[str, str]:
        return {"id": item_id}

    @app.get("/api/v1/demo/not-modified")
    async def no_modificado() -> Response:
        return Response(status_code=304)

    @app.get("/api/v1/demo/boom")
    async def fallar() -> None:
        raise RuntimeError("fallo simulado")

    return app, registry


@pytest.mark.asyncio
async def test_metrics_registra_rps_latencia_y_normaliza_rutas() -> None:
    app, _ = _crear_app_prueba()
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        assert (await client.get("/api/v1/demo/items/abc-123")).status_code == 200
        assert (await client.get("/api/v1/demo/items/xyz-999")).status_code == 200
        assert (await client.get("/api/v1/demo/not-modified")).status_code == 304
        assert (await client.get("/ruta-inexistente-98765")).status_code == 404
        assert (await client.get("/api/v1/demo/boom")).status_code == 500

        res = await client.get("/metrics")
        assert res.status_code == 200
        assert "text/plain" in res.headers["content-type"]
        assert res.headers.get("cache-control") == "no-store"

        body = res.text
        # Las dos llamadas con IDs distintos colapsan a la misma plantilla de ruta.
        assert (
            'pokearena_http_requests_total{method="GET",path="/api/v1/demo/items/{item_id}",'
            'status_class="2xx",status_code="200"} 2.0' in body
        )
        assert "abc-123" not in body
        assert "xyz-999" not in body
        assert (
            'pokearena_http_requests_total{method="GET",path="/api/v1/demo/not-modified",'
            'status_class="3xx",status_code="304"} 1.0' in body
        )
        assert (
            'pokearena_http_requests_total{method="GET",path="unmatched",'
            'status_class="4xx",status_code="404"} 1.0' in body
        )
        assert (
            'pokearena_http_requests_total{method="GET",path="/api/v1/demo/boom",'
            'status_class="5xx",status_code="500"} 1.0' in body
        )
        # Histograma de latencia presente y /metrics excluido de las métricas HTTP.
        assert (
            'pokearena_http_request_duration_seconds_count{method="GET",'
            'path="/api/v1/demo/items/{item_id}",status_class="2xx"} 2.0' in body
        )
        assert 'path="/metrics"' not in body
        # En reposo, solicitudes en progreso vuelve a 0.
        assert 'pokearena_http_requests_in_progress{method="GET"} 0.0' in body


@pytest.mark.asyncio
async def test_metrics_exporta_contadores_de_cache() -> None:
    app, _ = _crear_app_prueba(
        proveedor_cache=[
            {"backend": "redis", "hits": 12, "misses": 3, "errors": 1},
            {"backend": "memory", "hits": 4, "misses": 2, "errors": 0},
        ]
    )
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        res = await client.get("/metrics")
        assert res.status_code == 200
        body = res.text
        assert 'pokearena_cache_hits_total{backend="redis"} 12.0' in body
        assert 'pokearena_cache_misses_total{backend="redis"} 3.0' in body
        assert 'pokearena_cache_errors_total{backend="redis"} 1.0' in body
        assert 'pokearena_cache_hits_total{backend="memory"} 4.0' in body
        assert 'pokearena_cache_misses_total{backend="memory"} 2.0' in body
