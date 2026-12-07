"""Instrumentación Prometheus de tráfico HTTP y caché (capa transversal).

Expone métricas de requests por segundo (RPS), distribución de latencia (p50/p95/p99),
solicitudes concurrentes en vuelo y contadores de caché (ADR-003) en ``GET /metrics``.
Usa middleware ASGI puro para evitar sobrecarga sobre streaming y uploads multipart.
"""

from collections.abc import Callable, Iterator
from time import perf_counter
from typing import Any

from fastapi import FastAPI, Response
from prometheus_client import CONTENT_TYPE_LATEST, REGISTRY, CollectorRegistry, generate_latest
from prometheus_client.core import CounterMetricFamily
from prometheus_client.metrics import Counter, Gauge, Histogram
from prometheus_client.registry import Collector

from src.shared.cache import obtener_metricas_cache_activas

from .logging_app import obtener_logger

logger_metricas = obtener_logger("metricas")

# Rangos (en segundos) del histograma de latencia HTTP usados por Grafana para calcular p50/p95/p99.
BUCKETS_LATENCIA_HTTP: tuple[float, ...] = (
    0.005,
    0.01,
    0.025,
    0.05,
    0.1,
    0.25,
    0.5,
    1.0,
    2.5,
    5.0,
    10.0,
)

_RUTA_METRICAS = "/metrics"
_RUTA_NO_EMPAREJADA = "unmatched"


class _ColectorMetricasCache(Collector):
    """Expone hits, misses y errores de los adaptadores de caché activos en cada scrape."""

    def __init__(self, proveedor: Callable[[], list[dict[str, int | str]]]) -> None:
        self._proveedor = proveedor

    def collect(self) -> Iterator[CounterMetricFamily]:
        # Colector personalizado de Prometheus: cada vez que Prometheus consulta /metrics,
        # lee los contadores en memoria del adaptador de caché activo (Redis o InMemory) sin
        # abrir conexiones extra ni generar tráfico hacia Redis.
        acumulado: dict[str, dict[str, int]] = {}
        for snap in self._proveedor():
            backend = str(snap.get("backend", "unknown"))
            totales = acumulado.setdefault(backend, {"hits": 0, "misses": 0, "errors": 0})
            totales["hits"] += int(snap.get("hits", 0))
            totales["misses"] += int(snap.get("misses", 0))
            totales["errors"] += int(snap.get("errors", 0))

        hits = CounterMetricFamily(
            "pokearena_cache_hits",
            "Total de aciertos del caché de aplicación (ADR-003).",
            labels=["backend"],
        )
        misses = CounterMetricFamily(
            "pokearena_cache_misses",
            "Total de fallos de lectura (miss) del caché de aplicación (ADR-003).",
            labels=["backend"],
        )
        errors = CounterMetricFamily(
            "pokearena_cache_errors",
            "Total de errores Fail-Open del caché de aplicación (ADR-003).",
            labels=["backend"],
        )

        for backend, valores in sorted(acumulado.items()):
            hits.add_metric([backend], float(valores["hits"]))
            misses.add_metric([backend], float(valores["misses"]))
            errors.add_metric([backend], float(valores["errors"]))

        yield hits
        yield misses
        yield errors


class _MetricasHttp:
    """Agrupa instrumentos Prometheus vinculados a un CollectorRegistry específico."""

    def __init__(self, registry: CollectorRegistry) -> None:
        # 1) Counter: total acumulado de peticiones (permite calcular RPS y tasa de error 5xx).
        self.requests_total = Counter(
            "pokearena_http_requests_total",
            "Total de solicitudes HTTP procesadas por la API.",
            labelnames=("method", "path", "status_code", "status_class"),
            registry=registry,
        )
        # 2) Histogram: tiempos de respuesta por bucket (permite calcular latencias p50/p95/p99).
        self.request_duration = Histogram(
            "pokearena_http_request_duration_seconds",
            "Duración en segundos de las solicitudes HTTP procesadas por la API.",
            labelnames=("method", "path", "status_class"),
            buckets=BUCKETS_LATENCIA_HTTP,
            registry=registry,
        )
        # 3) Gauge: sube al entrar una petición y baja al salir (requests concurrentes en vuelo).
        self.requests_in_progress = Gauge(
            "pokearena_http_requests_in_progress",
            "Solicitudes HTTP en curso dentro de la API.",
            labelnames=("method",),
            registry=registry,
        )


def _resolver_ruta(scope: dict[str, Any]) -> str:
    """Resuelve la plantilla de ruta para acotar cardinalidad en Prometheus."""
    # Usa "/content/cards/{card_id}" en vez de "/content/cards/uuid-real" para evitar explosión
    # de series temporales distintas por cada ID en Prometheus.
    ruta = scope.get("route")
    plantilla = getattr(ruta, "path", None)
    if isinstance(plantilla, str) and plantilla:
        return plantilla
    return _RUTA_NO_EMPAREJADA


def _clase_estado(status_code: int) -> str:
    if 100 <= status_code <= 599:
        return f"{status_code // 100}xx"
    return "unknown"


class ObservabilidadHttpMiddleware:
    """Middleware ASGI puro que mide RPS, latencia y concurrencia HTTP."""

    def __init__(
        self,
        app: Any,
        metricas: _MetricasHttp,
        ruta_excluida: str = _RUTA_METRICAS,
    ) -> None:
        self._app = app
        self._metricas = metricas
        self._ruta_excluida = ruta_excluida

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http" or scope.get("path") == self._ruta_excluida:
            await self._app(scope, receive, send)
            return

        metodo = str(scope.get("method", "UNKNOWN")).upper()
        inicio = perf_counter()
        status_code = 500
        self._metricas.requests_in_progress.labels(method=metodo).inc()

        async def _send_wrapper(message: dict[str, Any]) -> None:
            nonlocal status_code
            if message.get("type") == "http.response.start":
                status_code = int(message.get("status", 500))
            await send(message)

        try:
            await self._app(scope, receive, _send_wrapper)
        finally:
            duracion = max(0.0, perf_counter() - inicio)
            self._metricas.requests_in_progress.labels(method=metodo).dec()
            ruta = _resolver_ruta(scope)
            clase = _clase_estado(status_code)
            self._metricas.requests_total.labels(
                method=metodo,
                path=ruta,
                status_code=str(status_code),
                status_class=clase,
            ).inc()
            self._metricas.request_duration.labels(
                method=metodo,
                path=ruta,
                status_class=clase,
            ).observe(duracion)


_metricas_globales: _MetricasHttp | None = None
_colector_cache_registrado = False


def _obtener_metricas_globales() -> _MetricasHttp:
    global _metricas_globales, _colector_cache_registrado
    if _metricas_globales is None:
        _metricas_globales = _MetricasHttp(REGISTRY)
    if not _colector_cache_registrado:
        REGISTRY.register(_ColectorMetricasCache(obtener_metricas_cache_activas))
        _colector_cache_registrado = True
    return _metricas_globales


def registrar_observabilidad(
    app: FastAPI,
    *,
    registry: CollectorRegistry | None = None,
    proveedor_cache: Callable[[], list[dict[str, int | str]]] | None = None,
) -> None:
    """Registra el middleware HTTP Prometheus y el endpoint GET /metrics en FastAPI."""
    if registry is None:
        reg_efectivo = REGISTRY
        metricas = _obtener_metricas_globales()
    else:
        reg_efectivo = registry
        metricas = _MetricasHttp(reg_efectivo)
        reg_efectivo.register(
            _ColectorMetricasCache(proveedor_cache or obtener_metricas_cache_activas)
        )

    app.add_middleware(ObservabilidadHttpMiddleware, metricas=metricas)

    # Expone GET /metrics en formato de texto Prometheus (oculto en Swagger/OpenAPI).
    # El contenedor de Prometheus hace scraping de este endpoint cada 5 segundos.
    @app.get(_RUTA_METRICAS, include_in_schema=False)
    async def exportar_metricas() -> Response:
        try:
            return Response(
                content=generate_latest(reg_efectivo),
                media_type=CONTENT_TYPE_LATEST,
                headers={"Cache-Control": "no-store"},
            )
        except Exception as exc:
            logger_metricas.error(
                "Fallo al exportar métricas Prometheus en /metrics",
                exc_info=exc,
                extra={
                    "datos": {
                        "event": "metrics_export_error",
                        "method": "GET",
                        "path": _RUTA_METRICAS,
                        "status_code": 500,
                        "status_class": "5xx",
                        "error_type": type(exc).__name__,
                    }
                },
            )
            raise
