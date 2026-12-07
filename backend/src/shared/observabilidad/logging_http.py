"""Middleware ASGI transversal de logging HTTP con correlación end-to-end.

Registra cada solicitud HTTP (excluyendo ``/metrics``) con campos alineados a
Prometheus/Grafana (``method``, ``path``, ``status_code``, ``status_class``,
``duration_ms``) y propaga ``X-Correlation-ID`` mediante ``contextvars``.
"""

from re import fullmatch
from time import perf_counter
from typing import Any
from uuid import uuid4

from fastapi import FastAPI

from .logging_app import (
    establecer_correlation_id,
    obtener_logger,
    restaurar_correlation_id,
)

# Excluye /metrics del logging HTTP para evitar ruido por el scraping periódico de Prometheus.
_RUTA_EXCLUIDA = "/metrics"
# Valida X-Correlation-ID entrante (alfanumérico seguro) para prevenir inyección en logs.
_PATRON_CORRELACION = r"^[A-Za-z0-9._-]{1,64}$"

logger_http = obtener_logger("http")


def _extraer_correlation_id(scope: dict[str, Any]) -> str:
    """Reutiliza X-Correlation-ID entrante si es seguro, o genera un UUID nuevo."""
    for clave, valor in scope.get("headers") or ():
        if clave.lower() == b"x-correlation-id":
            candidato = str(valor.decode("latin-1", errors="ignore")).strip()
            if fullmatch(_PATRON_CORRELACION, candidato):
                return candidato
            break
    return str(uuid4())


def _resolver_ruta(scope: dict[str, Any]) -> str:
    """Usa la plantilla de ruta (como Prometheus) o el path real si no emparejó."""
    ruta = scope.get("route")
    plantilla = getattr(ruta, "path", None)
    if isinstance(plantilla, str) and plantilla:
        return plantilla
    return str(scope.get("path", "unmatched"))


def _clase_estado(status_code: int) -> str:
    if 100 <= status_code <= 599:
        return f"{status_code // 100}xx"
    return "unknown"


class LoggingHttpMiddleware:
    """Middleware ASGI puro que registra solicitudes HTTP y propaga correlation_id."""

    def __init__(self, app: Any, ruta_excluida: str = _RUTA_EXCLUIDA) -> None:
        self._app = app
        self._ruta_excluida = ruta_excluida

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        # Ignora eventos no-HTTP (lifespan/websockets) y el endpoint interno /metrics.
        if scope.get("type") != "http" or scope.get("path") == self._ruta_excluida:
            await self._app(scope, receive, send)
            return

        metodo = str(scope.get("method", "UNKNOWN")).upper()
        # Reutiliza el correlation_id si el cliente envió uno válido; si no, genera un UUID.
        correlacion = _extraer_correlation_id(scope)
        token = establecer_correlation_id(correlacion)
        inicio = perf_counter()
        status_code = 500

        async def _send_wrapper(message: dict[str, Any]) -> None:
            # Intercepta el inicio de la respuesta ASGI para leer el código HTTP real y
            # devolver X-Correlation-ID al cliente (trazabilidad de extremo a extremo).
            nonlocal status_code
            if message.get("type") == "http.response.start":
                status_code = int(message.get("status", 500))
                headers = list(message.get("headers", []))
                tiene_header = any(k.lower() == b"x-correlation-id" for k, _ in headers)
                if not tiene_header:
                    headers.append((b"x-correlation-id", correlacion.encode("ascii")))
                    message = {**message, "headers": headers}
            await send(message)

        try:
            await self._app(scope, receive, _send_wrapper)
        finally:
            # Se ejecuta siempre (incluso si hay excepción) para registrar duración y severidad:
            # >=500 -> ERROR, >=400 -> WARNING, 2xx/3xx -> INFO.
            duracion_ms = round(max(0.0, perf_counter() - inicio) * 1000, 2)
            ruta = _resolver_ruta(scope)
            clase = _clase_estado(status_code)
            datos: dict[str, Any] = {
                "event": "http_request",
                "method": metodo,
                "path": ruta,
                "status_code": status_code,
                "status_class": clase,
                "duration_ms": duracion_ms,
                "correlation_id": correlacion,
            }
            if status_code >= 500:
                logger_http.error("Solicitud HTTP con error de servidor", extra={"datos": datos})
            elif status_code >= 400:
                logger_http.warning("Solicitud HTTP rechazada", extra={"datos": datos})
            else:
                logger_http.info("Solicitud HTTP completada", extra={"datos": datos})
            # Limpia el ContextVar al terminar el request para evitar fugas entre peticiones.
            restaurar_correlation_id(token)


def registrar_logging_http(app: FastAPI) -> None:
    """Registra el middleware ASGI de logging HTTP en la aplicación FastAPI."""
    app.add_middleware(LoggingHttpMiddleware)
