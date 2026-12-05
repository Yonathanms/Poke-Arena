"""Capa transversal de observabilidad (métricas Prometheus y logging estructurado)."""

from .logging_app import JsonConsoleFormatter, configurar_logging_consola, obtener_logger
from .metricas import BUCKETS_LATENCIA_HTTP, ObservabilidadHttpMiddleware, registrar_observabilidad

__all__ = [
    "BUCKETS_LATENCIA_HTTP",
    "JsonConsoleFormatter",
    "ObservabilidadHttpMiddleware",
    "configurar_logging_consola",
    "obtener_logger",
    "registrar_observabilidad",
]
