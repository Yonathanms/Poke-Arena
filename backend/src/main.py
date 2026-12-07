"""Punto de entrada FastAPI y composición de los módulos HTTP."""

from src.shared.azure_keyvault import cargar_secretos_azure

cargar_secretos_azure()

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from time import perf_counter
from typing import Any

from fastapi import FastAPI, status
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text

from src.database.mongodb.connection import (
    close_mongo_connection,
    get_mongo_db,
    verificar_mongo_original,
)
from src.database.postgresql.destino_original import IDENTIDAD_SQL, destino_original_activo
from src.database.postgresql.revisiones import REVISION_TIPO_CUENTA
from src.modules.catalogo.catalogo_module import router_cartas, router_ubicaciones
from src.modules.identidad import identidad_module
from src.modules.jugadores.jugadores_module import (
    crear_router_decks_jugador,
    provisionar_google,
    requerir_jugador_habilitado,
    router_coleccion,
    router_paquete,
)
from src.modules.partidas_emparejamiento.partidas_emparejamiento_module import (
    crear_routers_partidas_emparejamiento,
    crear_verificador_deck_en_uso,
)
from src.shared.cache import close_cache, get_cache
from src.shared.config import get_settings
from src.shared.http_module import registrar_errores
from src.shared.observabilidad import (
    configurar_logging,
    obtener_logger,
    registrar_logging_http,
    registrar_observabilidad,
)

logger_health = obtener_logger("health")


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    """Ciclo de vida de FastAPI con worker reconciliador periódico SQL -> MongoDB."""
    import asyncio

    from src.database.outbox_worker import iniciar_bucle_reconciliacion
    from src.database.postgresql.connection import engine

    detener_reconciliador = asyncio.Event()
    tarea_reconciliador: asyncio.Task[None] | None = None

    try:
        settings = get_settings()
        if settings.ORIGINAL_RUNTIME == "api":
            async with engine.connect() as conn:
                identidad = tuple((await conn.execute(IDENTIDAD_SQL)).one())
                if (
                    not destino_original_activo(identidad, "api")
                    or await conn.scalar(text("SELECT version_num FROM alembic_version"))
                    != REVISION_TIPO_CUENTA
                ):
                    raise ValueError("destino_postgresql_original_no_autorizado")
            await verificar_mongo_original("api")

        tarea_reconciliador = asyncio.create_task(
            iniciar_bucle_reconciliacion(
                detener_reconciliador,
                settings.RECONCILIATION_INTERVAL_SECONDS,
            )
        )
        yield
    finally:
        detener_reconciliador.set()
        if tarea_reconciliador is not None:
            tarea_reconciliador.cancel()
            try:
                await asyncio.wait_for(tarea_reconciliador, timeout=2.0)
            except (asyncio.CancelledError, TimeoutError, Exception):
                pass
        await close_cache()
        await close_mongo_connection()
        await engine.dispose()


def crear_app() -> FastAPI:
    """Registra módulos y políticas HTTP sin abrir conexiones."""
    settings = get_settings()
    settings.verificar_destinos("api")
    if settings.ORIGINAL_RUNTIME == "api" and (
        not settings.GOOGLE_OAUTH_CLIENT_ID
        or not (settings.admin_google_subjects or settings.admin_emails)
    ):
        raise ValueError("configuracion_administrativa_original_incompleta")
    app = FastAPI(
        title=settings.APP_NAME,
        version="1.0.0",
        description="API Monolítica Modular Hexagonal — Poké-Arena",
        lifespan=lifespan,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=False,
        allow_methods=["GET", "POST", "PUT", "DELETE"],
        allow_headers=["Authorization", "Content-Type", "Idempotency-Key", "If-None-Match"],
        expose_headers=["X-Correlation-ID", "Retry-After", "ETag", "X-Match-ID"],
    )
    # --- Estrategia transversal de manejo de errores y observabilidad (Sprint 4) ---
    # 1) Handlers globales RFC 7807 (4xx/422/500) con mensajes seguros y correlation_id.
    registrar_errores(app)
    # 2) Configura el logger JSON (consola, archivo rotativo en LOG_DIR o ambos según .env).
    configurar_logging(
        salida=settings.LOG_OUTPUT,
        nivel=settings.LOG_LEVEL,
        log_dir=settings.LOG_DIR,
        archivo=settings.LOG_FILE_NAME,
        max_bytes=settings.LOG_MAX_BYTES,
        backup_count=settings.LOG_BACKUP_COUNT,
        pretty_console=settings.LOG_CONSOLE_PRETTY,
    )
    # 3) Middleware ASGI que genera/propaga X-Correlation-ID y registra cada request HTTP.
    registrar_logging_http(app)
    # 4) Middleware Prometheus + endpoint GET /metrics (RPS, latencia, cache hit-rate).
    if settings.METRICS_ENABLED:
        registrar_observabilidad(app)
    app.include_router(
        identidad_module.crear_router_identidad(provisionar_google), prefix=settings.API_V1_PREFIX
    )
    app.include_router(router_paquete, prefix=settings.API_V1_PREFIX)
    app.include_router(router_coleccion, prefix=settings.API_V1_PREFIX)
    app.include_router(
        crear_router_decks_jugador(crear_verificador_deck_en_uso),
        prefix=settings.API_V1_PREFIX,
    )
    router_emparejamiento, router_partidas = crear_routers_partidas_emparejamiento(
        requerir_jugador_habilitado
    )
    app.include_router(router_emparejamiento, prefix=settings.API_V1_PREFIX)
    app.include_router(router_partidas, prefix=settings.API_V1_PREFIX)
    app.include_router(
        router_cartas(
            identidad_module.requerir_administrador,
            identidad_module.requerir_jugador,
        ),
        prefix=settings.API_V1_PREFIX,
    )
    app.include_router(
        router_ubicaciones(
            identidad_module.requerir_administrador,
            identidad_module.requerir_jugador,
        ),
        prefix=settings.API_V1_PREFIX,
    )
    app.add_api_route(
        f"{settings.API_V1_PREFIX}/health",
        health_check,
        methods=["GET"],
        tags=["System"],
        status_code=status.HTTP_200_OK,
        summary="Verificar estado del sistema y conexiones a bases de datos",
    )
    return app


async def health_check() -> dict[str, Any]:
    """Prueba motores y caché sin exponer diagnósticos ni secretos de conexión."""
    from src.database.postgresql.connection import engine

    inicio = perf_counter()
    settings = get_settings()
    ruta_health = f"{settings.API_V1_PREFIX}/health"
    health_status: dict[str, Any] = {
        "status": "healthy",
        "environment": settings.ENVIRONMENT,
        "databases": {},
    }

    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        health_status["databases"]["postgres"] = "connected"
    except Exception as exc:
        health_status["status"] = "degraded"
        health_status["databases"]["postgres"] = "error: conexión PostgreSQL no disponible"
        logger_health.error(
            "Fallo de conexión a PostgreSQL durante health check",
            extra={
                "datos": {
                    "event": "health_dependency_error",
                    "dependency": "postgres",
                    "error_type": type(exc).__name__,
                    "method": "GET",
                    "path": ruta_health,
                }
            },
        )

    try:
        mongo_db = get_mongo_db()
        await mongo_db.command("ping")
        health_status["databases"]["mongodb"] = "connected"
    except Exception as exc:
        health_status["status"] = "degraded"
        health_status["databases"]["mongodb"] = "error: conexión MongoDB no disponible"
        logger_health.error(
            "Fallo de conexión a MongoDB durante health check",
            extra={
                "datos": {
                    "event": "health_dependency_error",
                    "dependency": "mongodb",
                    "error_type": type(exc).__name__,
                    "method": "GET",
                    "path": ruta_health,
                }
            },
        )

    if settings.REDIS_URL:
        redis_ok = await get_cache().ping()
        health_status["cache"] = (
            "redis: connected" if redis_ok else "redis: unavailable (fail-open)"
        )
        if not redis_ok:
            logger_health.warning(
                "Redis no disponible durante health check (fail-open activo)",
                extra={
                    "datos": {
                        "event": "health_dependency_degraded",
                        "dependency": "redis",
                        "method": "GET",
                        "path": ruta_health,
                    }
                },
            )
    else:
        health_status["cache"] = "memory"

    duracion_ms = round((perf_counter() - inicio) * 1000, 2)
    evento_health = (
        "health_check_ok" if health_status["status"] == "healthy" else "health_check_degraded"
    )

    # Estos datos contemplan información similar a la que muestra grafana.
    datos_resumen: dict[str, Any] = {
        "event": evento_health,
        "method": "GET",
        "path": ruta_health,
        "status_code": status.HTTP_200_OK,
        "status_class": "2xx",
        "duration_ms": duracion_ms,
        "health_status": health_status["status"],
        "cache": health_status["cache"],
    }
    if health_status["status"] == "healthy":
        logger_health.info("Health check completado", extra={"datos": datos_resumen})
    else:
        logger_health.warning("Health check degradado", extra={"datos": datos_resumen})

    return health_status


app = crear_app()
