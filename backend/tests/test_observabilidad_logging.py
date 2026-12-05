"""Pruebas unitarias puras (sin bases de datos) para el piloto de logging JSON en consola."""

import io
import json
from types import SimpleNamespace
from typing import Any

import pytest

from src.shared.observabilidad import configurar_logging_consola, obtener_logger


def test_logging_consola_emite_json_estructurado_y_sin_duplicados() -> None:
    buffer = io.StringIO()
    configurar_logging_consola(nivel="INFO", stream=buffer, pretty=False)
    # Llamar dos veces no debe duplicar handlers ni líneas.
    configurar_logging_consola(nivel="INFO", stream=buffer, pretty=False)

    logger = obtener_logger("health")
    logger.info(
        "Health check completado",
        extra={
            "datos": {
                "event": "health_check_ok",
                "method": "GET",
                "path": "/api/v1/health",
                "status_code": 200,
                "status_class": "2xx",
                "duration_ms": 4.5,
            }
        },
    )

    lineas = [linea for linea in buffer.getvalue().splitlines() if linea.strip()]
    assert len(lineas) == 1

    registro = json.loads(lineas[0])
    assert registro["level"] == "INFO"
    assert registro["service"] == "pokearena-api"
    assert registro["logger"] == "pokearena.health"
    assert registro["message"] == "Health check completado"
    assert registro["event"] == "health_check_ok"
    assert registro["method"] == "GET"
    assert registro["path"] == "/api/v1/health"
    assert registro["status_code"] == 200
    assert registro["status_class"] == "2xx"
    assert registro["duration_ms"] == 4.5
    assert registro["timestamp"].endswith("Z")


def test_logging_consola_pretty_incluye_encabezado_y_json_indentado() -> None:
    buffer = io.StringIO()
    configurar_logging_consola(nivel="INFO", stream=buffer, pretty=True)

    logger = obtener_logger("health")
    logger.info(
        "Health check completado",
        extra={"datos": {"event": "health_check_ok", "status_code": 200}},
    )

    salida = buffer.getvalue()
    assert "====[LOG | INFO | health_check_ok]====" in salida
    json_texto = salida.split("====[LOG | INFO | health_check_ok]====", maxsplit=1)[1].strip()
    registro = json.loads(json_texto)
    assert registro["event"] == "health_check_ok"
    assert registro["status_code"] == 200


@pytest.mark.asyncio
async def test_health_check_loguea_ok_y_degradado_en_json(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import src.database.postgresql.connection as pg_conn
    import src.main as main_mod

    buffer = io.StringIO()
    configurar_logging_consola(nivel="INFO", stream=buffer, pretty=False)

    settings_fake = SimpleNamespace(
        ENVIRONMENT="test",
        API_V1_PREFIX="/api/v1",
        REDIS_URL=None,
    )
    monkeypatch.setattr(main_mod, "get_settings", lambda: settings_fake)

    class _ConnOk:
        async def __aenter__(self) -> "_ConnOk":
            return self

        async def __aexit__(self, *_: Any) -> None:
            return None

        async def execute(self, _: Any) -> None:
            return None

    class _EngineOk:
        def connect(self) -> _ConnOk:
            return _ConnOk()

    class _MongoOk:
        async def command(self, _: str) -> dict[str, int]:
            return {"ok": 1}

    monkeypatch.setattr(pg_conn, "engine", _EngineOk())
    monkeypatch.setattr(main_mod, "get_mongo_db", lambda: _MongoOk())

    resultado_ok = await main_mod.health_check()
    assert resultado_ok["status"] == "healthy"

    lineas_ok = [json.loads(linea) for linea in buffer.getvalue().splitlines() if linea.strip()]
    assert len(lineas_ok) == 1
    assert lineas_ok[0]["level"] == "INFO"
    assert lineas_ok[0]["event"] == "health_check_ok"
    assert lineas_ok[0]["method"] == "GET"
    assert lineas_ok[0]["path"] == "/api/v1/health"
    assert lineas_ok[0]["status_code"] == 200
    assert lineas_ok[0]["status_class"] == "2xx"
    assert isinstance(lineas_ok[0]["duration_ms"], float)

    # Ahora simulamos fallo de PostgreSQL (sin exponer credenciales en el log).
    buffer.truncate(0)
    buffer.seek(0)

    class _EngineFail:
        def connect(self) -> Any:
            raise ConnectionError("postgresql://secret_user:secret_pass@localhost/db")

    monkeypatch.setattr(pg_conn, "engine", _EngineFail())

    resultado_degradado = await main_mod.health_check()
    assert resultado_degradado["status"] == "degraded"

    salida_bruta = buffer.getvalue()
    assert "secret_pass" not in salida_bruta
    assert "secret_user" not in salida_bruta

    lineas_fail = [json.loads(linea) for linea in salida_bruta.splitlines() if linea.strip()]
    assert len(lineas_fail) == 2
    assert lineas_fail[0]["level"] == "ERROR"
    assert lineas_fail[0]["event"] == "health_dependency_error"
    assert lineas_fail[0]["dependency"] == "postgres"
    assert lineas_fail[0]["error_type"] == "ConnectionError"

    assert lineas_fail[1]["level"] == "WARNING"
    assert lineas_fail[1]["event"] == "health_check_degraded"
    assert lineas_fail[1]["health_status"] == "degraded"


@pytest.mark.asyncio
async def test_middleware_http_y_errores_rfc7807_comparten_correlation_id() -> None:
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient
    from pydantic import BaseModel

    from src.shared.http_module import problema, registrar_errores
    from src.shared.observabilidad import registrar_logging_http

    buffer = io.StringIO()
    configurar_logging_consola(nivel="INFO", stream=buffer, pretty=False)

    app = FastAPI()
    registrar_errores(app)
    registrar_logging_http(app)

    class _Entrada(BaseModel):
        nombre: str

    @app.get("/api/v1/demo/items/{item_id}")
    async def ok_item(item_id: str) -> dict[str, str]:
        return {"id": item_id}

    @app.post("/api/v1/demo/validar")
    async def validar(body: _Entrada) -> dict[str, str]:
        return {"nombre": body.nombre}

    @app.get("/api/v1/demo/conflicto")
    async def conflicto() -> None:
        raise problema(409, "cubos_insuficientes", "No tienes cubos.")

    @app.get("/api/v1/demo/caido")
    async def caido() -> None:
        raise problema(503, "servicio_no_disponible", "Dependencia no disponible.")

    @app.get("/api/v1/demo/boom")
    async def boom() -> None:
        raise RuntimeError("fallo inesperado")

    @app.get("/metrics")
    async def metricas() -> dict[str, str]:
        return {"ok": "1"}

    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        r_ok = await client.get("/api/v1/demo/items/abc-123")
        assert r_ok.status_code == 200
        assert "x-correlation-id" in r_ok.headers

        r_val = await client.post("/api/v1/demo/validar", json={})
        assert r_val.status_code == 422

        r_409 = await client.get("/api/v1/demo/conflicto")
        assert r_409.status_code == 409

        r_503 = await client.get("/api/v1/demo/caido")
        assert r_503.status_code == 503

        r_500 = await client.get("/api/v1/demo/boom")
        assert r_500.status_code == 500

        r_metrics = await client.get("/metrics")
        assert r_metrics.status_code == 200

    registros = [json.loads(linea) for linea in buffer.getvalue().splitlines() if linea.strip()]

    # /metrics no debe generar logs HTTP.
    assert all(r.get("path") != "/metrics" for r in registros)

    # 200 OK -> INFO con plantilla de ruta y mismo correlation_id que el header.
    log_ok = next(
        r for r in registros if r.get("event") == "http_request" and r.get("status_code") == 200
    )
    assert log_ok["level"] == "INFO"
    assert log_ok["path"] == "/api/v1/demo/items/{item_id}"
    assert log_ok["correlation_id"] == r_ok.headers["x-correlation-id"]

    # 422 -> WARNING de validación + WARNING del middleware con mismo correlation_id.
    cid_422 = r_val.headers["x-correlation-id"]
    log_val = next(r for r in registros if r.get("event") == "validation_error")
    assert log_val["level"] == "WARNING"
    assert log_val["error_code"] == "solicitud_invalida"
    assert log_val["correlation_id"] == cid_422

    # 409 -> WARNING con error_code y mismo correlation_id.
    cid_409 = r_409.headers["x-correlation-id"]
    log_409 = next(
        r for r in registros if r.get("event") == "http_error" and r.get("status_code") == 409
    )
    assert log_409["level"] == "WARNING"
    assert log_409["error_code"] == "cubos_insuficientes"
    assert log_409["correlation_id"] == cid_409

    # 503 -> ERROR con error_code y mismo correlation_id.
    cid_503 = r_503.headers["x-correlation-id"]
    log_503 = next(
        r for r in registros if r.get("event") == "http_error" and r.get("status_code") == 503
    )
    assert log_503["level"] == "ERROR"
    assert log_503["error_code"] == "servicio_no_disponible"
    assert log_503["correlation_id"] == cid_503

    # 500 -> ERROR con traceback y error_type.
    log_500 = next(r for r in registros if r.get("event") == "unhandled_exception")
    assert log_500["level"] == "ERROR"
    assert log_500["error_type"] == "RuntimeError"
    assert "RuntimeError: fallo inesperado" in log_500["exception"]
    assert log_500["correlation_id"] == r_500.headers["x-correlation-id"]


@pytest.mark.asyncio
async def test_filtro_metrics_oculta_200_y_alerta_si_falla_exportacion(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import logging

    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient
    from prometheus_client import CollectorRegistry

    import src.shared.observabilidad.metricas as metricas_mod
    from src.shared.observabilidad import registrar_observabilidad

    buffer = io.StringIO()
    configurar_logging_consola(nivel="INFO", stream=buffer, pretty=False)

    # El filtro en uvicorn.access oculta GET /metrics 200, pero deja pasar errores 500.
    logger_acceso = logging.getLogger("uvicorn.access")
    rec_ok = logging.LogRecord(
        "uvicorn.access",
        logging.INFO,
        "",
        0,
        '127.0.0.1:1234 - "GET /metrics HTTP/1.1" 200',
        (),
        None,
    )
    rec_err = logging.LogRecord(
        "uvicorn.access",
        logging.INFO,
        "",
        0,
        '127.0.0.1:1234 - "GET /metrics HTTP/1.1" 500',
        (),
        None,
    )
    assert all(f.filter(rec_ok) for f in logger_acceso.filters) is False
    assert all(f.filter(rec_err) for f in logger_acceso.filters) is True

    # Si /metrics falla internamente, debe emitir un log ERROR de alerta.
    app = FastAPI()
    registrar_observabilidad(app, registry=CollectorRegistry(), proveedor_cache=list)

    def _fallar_exportacion(_: Any) -> bytes:
        raise RuntimeError("registro prometheus dañado")

    monkeypatch.setattr(metricas_mod, "generate_latest", _fallar_exportacion)

    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        res = await client.get("/metrics")
        assert res.status_code == 500

    registros = [json.loads(linea) for linea in buffer.getvalue().splitlines() if linea.strip()]
    alerta = next(r for r in registros if r.get("event") == "metrics_export_error")
    assert alerta["level"] == "ERROR"
    assert alerta["path"] == "/metrics"
    assert alerta["error_type"] == "RuntimeError"
    assert "registro prometheus dañado" in alerta["exception"]


def test_logging_archivo_escribe_ndjson_en_directorio_dedicado_y_rota(tmp_path: Any) -> None:
    from pathlib import Path

    from src.shared.observabilidad import configurar_logging

    dir_logs = Path(tmp_path) / "logs_dedicados"
    assert not dir_logs.exists()

    buffer_consola = io.StringIO()
    configurar_logging(
        salida="file",
        nivel="INFO",
        log_dir=dir_logs,
        archivo="pokearena.jsonl",
        max_bytes=500,
        backup_count=2,
        stream=buffer_consola,
    )

    try:
        logger = obtener_logger("archivo_test")
        for idx in range(6):
            logger.info(
                "Evento de prueba en archivo",
                extra={"datos": {"event": "test_file_event", "seq": idx}},
            )
    finally:
        # Cierra el archivo antes de leer/limpiar en Windows.
        configurar_logging(salida="console", stream=buffer_consola)

    # En modo file puro no se debe escribir nada en consola.
    assert buffer_consola.getvalue() == ""

    archivo_principal = dir_logs / "pokearena.jsonl"
    assert archivo_principal.exists()
    # Con max_bytes=500 y 6 eventos JSON debe haber rotado al menos a .1.
    assert (dir_logs / "pokearena.jsonl.1").exists()

    contenido = archivo_principal.read_text(encoding="utf-8")
    assert "====[LOG" not in contenido
    lineas = [linea for linea in contenido.splitlines() if linea.strip()]
    assert len(lineas) >= 1
    ultimo = json.loads(lineas[-1])
    assert ultimo["event"] == "test_file_event"
    assert ultimo["logger"] == "pokearena.archivo_test"


def test_logging_both_escribe_consola_bonita_y_archivo_ndjson(tmp_path: Any) -> None:
    from pathlib import Path

    from src.shared.observabilidad import configurar_logging

    dir_logs = Path(tmp_path) / "logs_both"
    buffer_consola = io.StringIO()
    configurar_logging(
        salida="both",
        nivel="INFO",
        log_dir=dir_logs,
        archivo="pokearena.jsonl",
        pretty_console=True,
        stream=buffer_consola,
    )

    try:
        obtener_logger("both_test").warning(
            "Evento simultáneo",
            extra={"datos": {"event": "dual_output", "status_code": 409}},
        )
    finally:
        configurar_logging(salida="console", stream=io.StringIO())

    # Consola: formato pretty con encabezado.
    assert "====[LOG | WARNING | dual_output]====" in buffer_consola.getvalue()

    # Archivo: 1 línea NDJSON compacta sin encabezado.
    lineas_archivo = (dir_logs / "pokearena.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lineas_archivo) == 1
    registro = json.loads(lineas_archivo[0])
    assert registro["event"] == "dual_output"
    assert registro["status_code"] == 409
