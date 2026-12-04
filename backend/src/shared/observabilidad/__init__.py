"""Capa transversal de observabilidad (métricas Prometheus para Grafana)."""

from .metricas import BUCKETS_LATENCIA_HTTP, ObservabilidadHttpMiddleware, registrar_observabilidad

__all__ = [
    "BUCKETS_LATENCIA_HTTP",
    "ObservabilidadHttpMiddleware",
    "registrar_observabilidad",
]
