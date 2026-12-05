"""Configuración mínima de logging estructurado en JSON hacia consola.

Piloto inicial bajo el namespace ``pokearena``: emite una línea JSON por evento
con campos alineados a las etiquetas de Prometheus/Grafana (``method``, ``path``,
``status_code``, ``status_class``, ``duration_ms``) para correlacionar métricas y logs.
"""

import json
import logging
import sys
from datetime import UTC, datetime
from typing import Any, TextIO

NAMESPACE_LOGGER = "pokearena"
NOMBRE_SERVICIO = "pokearena-api"


class JsonConsoleFormatter(logging.Formatter):
    """Formatea registros de logging como una línea JSON lista para consola o ingesta. El objetivo es APLANAR los datos."""

    def format(self, record: logging.LogRecord) -> str:
        marca_tiempo = (
            datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
        )
        payload: dict[str, Any] = {
            "timestamp": marca_tiempo,
            "level": record.levelname,
            "service": NOMBRE_SERVICIO,
            "logger": record.name,
            "message": record.getMessage(),
        }

        # Imagino que record trae un campo "datos"
        datos = getattr(record, "datos", None)

        # Confirmamos que datos es un diccionario
        if isinstance(datos, dict):
            payload.update(datos)

        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)

        return json.dumps(payload, ensure_ascii=False, default=str)


def configurar_logging_consola(
    nivel: str = "INFO",
    stream: TextIO | None = None,
) -> logging.Logger:
    """Configura el logger base ``pokearena`` con salida JSON en consola (idempotente)."""
    logger_raiz = logging.getLogger(NAMESPACE_LOGGER)
    nivel_numerico = getattr(logging, nivel.upper(), logging.INFO)
    logger_raiz.setLevel(nivel_numerico)
    logger_raiz.propagate = False

    # Indicamos que la salida va a consola
    handler = logging.StreamHandler(stream or sys.stdout)
    handler.setLevel(nivel_numerico)
    handler.setFormatter(JsonConsoleFormatter())

    logger_raiz.handlers.clear()
    logger_raiz.addHandler(handler)
    return logger_raiz


def obtener_logger(nombre: str) -> logging.Logger:
    """Devuelve un logger hijo del namespace ``pokearena``."""
    prefijo = f"{NAMESPACE_LOGGER}."
    if nombre == NAMESPACE_LOGGER or nombre.startswith(prefijo):
        nombre_completo = nombre
    else:
        nombre_completo = f"{prefijo}{nombre}"
    return logging.getLogger(nombre_completo)
