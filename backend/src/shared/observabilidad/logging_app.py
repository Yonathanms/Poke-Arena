"""Configuración mínima de logging estructurado en JSON hacia consola.

Piloto inicial bajo el namespace ``pokearena``: emite una línea JSON por evento
con campos alineados a las etiquetas de Prometheus/Grafana (``method``, ``path``,
``status_code``, ``status_class``, ``duration_ms``) para correlacionar métricas y logs.
"""

import json
import logging
import sys
from contextvars import ContextVar, Token
from datetime import UTC, datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, Literal, TextIO

NAMESPACE_LOGGER = "pokearena"
NOMBRE_SERVICIO = "pokearena-api"
SalidaLogging = Literal["console", "file", "both"]

_correlation_id_ctx: ContextVar[str | None] = ContextVar(
    "pokearena_correlation_id",
    default=None,
)


def obtener_correlation_id() -> str | None:
    """Devuelve el correlation_id activo en el contexto de la solicitud actual."""
    return _correlation_id_ctx.get()


def establecer_correlation_id(valor: str | None) -> Token[str | None]:
    """Asocia un correlation_id al contexto asíncrono actual."""
    return _correlation_id_ctx.set(valor)


def restaurar_correlation_id(token: Token[str | None]) -> None:
    """Restaura el correlation_id previo al finalizar la solicitud."""
    _correlation_id_ctx.reset(token)


class JsonConsoleFormatter(logging.Formatter):
    """Formatea registros en JSON (bonito con encabezado en consola o 1 línea para archivos)."""

    def __init__(self, *, pretty: bool = True) -> None:
        super().__init__()
        self._pretty = pretty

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

        correlacion = _correlation_id_ctx.get()
        if correlacion and "correlation_id" not in payload:
            payload["correlation_id"] = correlacion

        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)

        if not self._pretty:
            return json.dumps(payload, ensure_ascii=False, default=str)

        etiqueta = str(payload.get("event") or record.name)
        encabezado = f"====[LOG | {record.levelname} | {etiqueta}]===="
        cuerpo = json.dumps(payload, ensure_ascii=False, indent=2, default=str)
        return f"\n{encabezado}\n{cuerpo}"


class _FiltroAccesoMetricas(logging.Filter):
    """Oculta scrapes exitosos (200) de GET /metrics en uvicorn.access; deja pasar errores."""

    def filter(self, record: logging.LogRecord) -> bool:
        mensaje = record.getMessage()
        return not ('"GET /metrics ' in mensaje and " 200" in mensaje)


def _silenciar_scrapes_metricas_ok() -> None:
    """Aplica el filtro de /metrics sobre uvicorn.access sin duplicarlo."""
    logger_acceso = logging.getLogger("uvicorn.access")
    if not any(isinstance(f, _FiltroAccesoMetricas) for f in logger_acceso.filters):
        logger_acceso.addFilter(_FiltroAccesoMetricas())


def configurar_logging(
    *,
    salida: SalidaLogging = "console",
    nivel: str = "INFO",
    log_dir: str | Path | None = None,
    archivo: str = "pokearena.jsonl",
    max_bytes: int = 10_485_760,
    backup_count: int = 5,
    pretty_console: bool = True,
    stream: TextIO | None = None,
) -> logging.Logger:
    """Configura el logger ``pokearena`` para consola, archivo dedicado o ambos (idempotente)."""
    logger_raiz = logging.getLogger(NAMESPACE_LOGGER)
    nivel_numerico = getattr(logging, nivel.upper(), logging.INFO)
    logger_raiz.setLevel(nivel_numerico)
    logger_raiz.propagate = False

    for handler_previo in list(logger_raiz.handlers):
        logger_raiz.removeHandler(handler_previo)
        handler_previo.close()

    if salida in {"console", "both"}:
        handler_consola = logging.StreamHandler(stream or sys.stdout)
        handler_consola.setLevel(nivel_numerico)
        handler_consola.setFormatter(JsonConsoleFormatter(pretty=pretty_console))
        logger_raiz.addHandler(handler_consola)

    if salida in {"file", "both"}:
        if not log_dir:
            raise ValueError("log_dir es obligatorio cuando salida es 'file' o 'both'")
        directorio_logs = Path(log_dir)
        directorio_logs.mkdir(parents=True, exist_ok=True)
        ruta_archivo = directorio_logs / archivo
        handler_archivo = RotatingFileHandler(
            filename=ruta_archivo,
            maxBytes=max_bytes,
            backupCount=backup_count,
            encoding="utf-8",
        )
        handler_archivo.setLevel(nivel_numerico)
        # En archivo siempre 1 línea JSON compacta (NDJSON) para ingesta por herramientas futuras.
        handler_archivo.setFormatter(JsonConsoleFormatter(pretty=False))
        logger_raiz.addHandler(handler_archivo)

    _silenciar_scrapes_metricas_ok()
    return logger_raiz


def configurar_logging_consola(
    nivel: str = "INFO",
    stream: TextIO | None = None,
    *,
    pretty: bool = True,
) -> logging.Logger:
    """Atajo para configurar únicamente salida JSON a consola."""
    return configurar_logging(
        salida="console",
        nivel=nivel,
        pretty_console=pretty,
        stream=stream,
    )


def obtener_logger(nombre: str) -> logging.Logger:
    """Devuelve un logger hijo del namespace ``pokearena``."""
    prefijo = f"{NAMESPACE_LOGGER}."
    if nombre == NAMESPACE_LOGGER or nombre.startswith(prefijo):
        nombre_completo = nombre
    else:
        nombre_completo = f"{prefijo}{nombre}"
    return logging.getLogger(nombre_completo)
