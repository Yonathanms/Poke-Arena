"""Capa transversal de observabilidad (métricas Prometheus y logging estructurado)."""

from .logging_app import (
    JsonConsoleFormatter,
    configurar_logging,
    configurar_logging_consola,
    establecer_correlation_id,
    obtener_correlation_id,
    obtener_logger,
    restaurar_correlation_id,
)
from .logging_http import LoggingHttpMiddleware, registrar_logging_http
from .metricas import BUCKETS_LATENCIA_HTTP, ObservabilidadHttpMiddleware, registrar_observabilidad

__all__ = [
    "BUCKETS_LATENCIA_HTTP",
    "JsonConsoleFormatter",
    "LoggingHttpMiddleware",
    "ObservabilidadHttpMiddleware",
    "configurar_logging",
    "configurar_logging_consola",
    "establecer_correlation_id",
    "obtener_correlation_id",
    "obtener_logger",
    "registrar_logging_http",
    "registrar_observabilidad",
    "restaurar_correlation_id",
]
