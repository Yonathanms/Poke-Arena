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
