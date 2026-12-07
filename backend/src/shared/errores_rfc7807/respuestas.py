"""Respuesta uniforme de errores sin datos de entrada ni detalles internos."""

from http import HTTPStatus
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from src.shared.observabilidad import obtener_correlation_id, obtener_logger

MEDIA_TYPE = "application/problem+json"
logger = obtener_logger("http.errores")


def problema(
    status: int, codigo: str, mensaje: str, headers: dict[str, str] | None = None
) -> HTTPException:
    """Construye un error HTTP con código estable y mensaje público controlado."""
    return HTTPException(status, {"code": codigo, "detail": mensaje}, headers)


def _ruta_solicitud(request: Request) -> str:
    ruta = request.scope.get("route")
    plantilla = getattr(ruta, "path", None)
    if isinstance(plantilla, str) and plantilla:
        return plantilla
    return request.url.path


def _respuesta(
    status: int, codigo: str, mensaje: str, headers: dict[str, str] | None = None
) -> JSONResponse:
    # Construye una respuesta de error estándar RFC 7807 (application/problem+json).
    # Reutiliza el correlation_id del middleware para que el cliente y los logs compartan el ID.
    correlacion = obtener_correlation_id() or str(uuid4())
    return JSONResponse(
        status_code=status,
        media_type=MEDIA_TYPE,
        headers={**(headers or {}), "X-Correlation-ID": correlacion},
        content={
            "type": "about:blank",
            "title": HTTPStatus(status).phrase,
            "status": status,
            "detail": mensaje,
            "code": codigo,
            "correlation_id": correlacion,
        },
    )


async def _http(request: Request, exc: Exception) -> JSONResponse:
    # Handler para errores controlados de negocio/HTTP (400, 401, 403, 404, 409, etc.).
    # Registra WARNING en errores de cliente (4xx) y ERROR en fallos de servidor (5xx).
    assert isinstance(exc, StarletteHTTPException)
    detalle = exc.detail
    if isinstance(detalle, dict) and "code" in detalle and "detail" in detalle:
        codigo = str(detalle["code"])
        mensaje = str(detalle["detail"])
    else:
        codigo = "http_error"
        mensaje = "La solicitud no se completó."

    respuesta = _respuesta(exc.status_code, codigo, mensaje, dict(exc.headers or {}))
    datos = {
        "event": "http_error",
        "error_code": codigo,
        "method": request.method,
        "path": _ruta_solicitud(request),
        "status_code": exc.status_code,
        "status_class": f"{exc.status_code // 100}xx",
        "correlation_id": respuesta.headers["X-Correlation-ID"],
    }
    if exc.status_code >= 500:
        logger.error("Error HTTP controlado de servidor", extra={"datos": datos})
    elif exc.status_code >= 400:
        logger.warning("Error HTTP controlado de cliente", extra={"datos": datos})
    return respuesta


async def _validacion(request: Request, exc: Exception) -> JSONResponse:
    # Handler para errores de validación de Pydantic/FastAPI (422): oculta detalles internos
    # del esquema/payload y devuelve un mensaje seguro al cliente mientras registra WARNING.
    respuesta = _respuesta(
        422, "solicitud_invalida", "Verifica los campos y encabezados requeridos."
    )
    logger.warning(
        "Error de validación de solicitud",
        extra={
            "datos": {
                "event": "validation_error",
                "error_code": "solicitud_invalida",
                "method": request.method,
                "path": _ruta_solicitud(request),
                "status_code": 422,
                "status_class": "4xx",
                "correlation_id": respuesta.headers["X-Correlation-ID"],
            }
        },
    )
    return respuesta


async def _inesperado(request: Request, exc: Exception) -> JSONResponse:
    # Red de seguridad global (catch-all 500): nunca filtra stacktraces ni secretos al cliente,
    # pero sí registra el stacktrace completo (exc_info=exc) y correlation_id en el log del backend.
    respuesta = _respuesta(500, "error_interno", "La solicitud no se pudo completar.")
    logger.error(
        "Error HTTP inesperado",
        exc_info=exc,
        extra={
            "datos": {
                "event": "unhandled_exception",
                "error_code": "error_interno",
                "error_type": type(exc).__name__,
                "method": request.method,
                "path": _ruta_solicitud(request),
                "status_code": 500,
                "status_class": "5xx",
                "correlation_id": respuesta.headers["X-Correlation-ID"],
            }
        },
    )
    return respuesta


def registrar_errores(app: FastAPI) -> None:
    """Registra los handlers de FastAPI sin reutilizar datos sensibles de excepciones."""
    app.add_exception_handler(StarletteHTTPException, _http)
    app.add_exception_handler(RequestValidationError, _validacion)
    app.add_exception_handler(Exception, _inesperado)


def respuestas_documentadas(descripciones: dict[int, str]) -> dict[int | str, dict[str, object]]:
    """Describe los errores RFC 7807 en las operaciones OpenAPI que los usan."""
    esquema = {
        "type": "object",
        "required": ["type", "title", "status", "detail", "code", "correlation_id"],
        "properties": {
            "type": {"type": "string"},
            "title": {"type": "string"},
            "status": {"type": "integer"},
            "detail": {"type": "string"},
            "code": {"type": "string"},
            "correlation_id": {"type": "string", "format": "uuid"},
        },
    }
    return {
        status: {"description": descripcion, "content": {MEDIA_TYPE: {"schema": esquema}}}
        for status, descripcion in descripciones.items()
    }
