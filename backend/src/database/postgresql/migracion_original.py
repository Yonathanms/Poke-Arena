"""Autoriza una sola arista del corte original y comprueba su estado transaccional."""

from contextvars import ContextVar
from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.engine import Connection

from alembic.config import Config
from alembic import command
from alembic.script import ScriptDirectory
from alembic.util import CommandError
from src.database.postgresql.destino_original import IDENTIDAD_SQL, identidad_original_valida
from src.database.postgresql.revisiones import REVISIONES_CORTE_ORIGINAL
from src.shared.config import REPOSITORY_ROOT, MigrationSettings
from src.shared.destinos_originales import (
    ROL_MIGRADOR_ORIGINAL,
    ROL_SQL_ORIGINAL,
    impedir_originales_en_pruebas,
)


class MigracionOriginalRechazada(RuntimeError):
    """Rechazo anticipado con diagnóstico apto para la terminal del operador."""


@dataclass(frozen=True, slots=True)
class PlanMigracionOriginal:
    """Vincula un solo salto aprobado a la Config creada por el punto de entrada."""

    config: Config
    origen: str
    destino: str



@dataclass(slots=True)
class _AutorizacionOriginal:
    """Permite invalidar el plan también en contextos asíncronos copiados."""

    plan: PlanMigracionOriginal
    vigente: bool = True


_autorizacion_original: ContextVar[_AutorizacionOriginal | None] = ContextVar(
    "autorizacion_migracion_original", default=None,
)
_RECURSO_LOCK_ORIGINAL = "pokearena:alembic-original"
_LOCK_TIMEOUT_LOCAL = "3s"


def obtener_plan_original(config: Config) -> PlanMigracionOriginal | None:
    """La identidad de Config evita que opciones públicas habiliten el corte."""
    autorizacion = _autorizacion_original.get()
    if autorizacion is not None and autorizacion.vigente and autorizacion.plan.config is config:
        return autorizacion.plan
    return None


def _derivar_transiciones(config: Config) -> dict[str, str]:
    """Confirma los padres del DAG sin ampliar el corte si se agregan revisiones."""
    aprobadas = REVISIONES_CORTE_ORIGINAL
    try:
        script = ScriptDirectory.from_config(config)
        revision = script.get_revision(aprobadas[0])
        if (
            revision.revision != aprobadas[0]
            or revision.dependencies
            or not isinstance(revision.down_revision, str)
        ):
            raise MigracionOriginalRechazada("El origen del corte no es lineal.")

        transiciones: dict[str, str] = {}
        for destino in aprobadas[1:]:
            siguiente = script.get_revision(destino)
            if (
                siguiente.revision != destino
                or siguiente.down_revision != revision.revision
                or siguiente.dependencies
                or revision.nextrev != {destino}
            ):
                raise MigracionOriginalRechazada("El DAG difiere del tramo lineal aprobado.")
            transiciones[siguiente.revision] = revision.revision
            revision = siguiente
        return transiciones
    except CommandError:
        raise MigracionOriginalRechazada("No se pudo resolver el DAG del corte original.") from None


def ejecutar_upgrade_original(destino: str) -> None:
    """Delimita la autorización a un upgrade, incluso si falla la conexión o el DDL."""
    if not MigrationSettings().ORIGINAL_MIGRATION_ENABLED:
        raise MigracionOriginalRechazada(
            "El upgrade original exige ORIGINAL_MIGRATION_ENABLED=true."
        )
    impedir_originales_en_pruebas()
    anterior = _autorizacion_original.get()
    if anterior is not None and anterior.vigente:
        raise MigracionOriginalRechazada("Ya existe una migración original en este contexto.")
    config = Config(str(REPOSITORY_ROOT / "backend" / "alembic.ini"))
    origen = _derivar_transiciones(config).get(destino)
    if origen is None:
        raise MigracionOriginalRechazada("Indique el ID completo de un destino del corte aprobado.")

    autorizacion = _AutorizacionOriginal(PlanMigracionOriginal(config, origen, destino))
    token = _autorizacion_original.set(autorizacion)
    try:
        command.upgrade(config, destino)
    finally:
        autorizacion.vigente = False
        _autorizacion_original.reset(token)


def verificar_origen_original(connection: Connection, plan: PlanMigracionOriginal) -> None:
    """Bloquea a migradores cooperantes antes de leer el padre real bajo READ COMMITTED."""
    connection.execute(
        text("SELECT set_config('lock_timeout', :timeout, true)"),
        {"timeout": _LOCK_TIMEOUT_LOCAL},
    )
    identidad = tuple(connection.execute(IDENTIDAD_SQL).one())
    if not identidad_original_valida(identidad, ROL_MIGRADOR_ORIGINAL):
        raise MigracionOriginalRechazada("La conexión original no usa el migrador dedicado.")
    if not connection.scalar(
        text("""
            SELECT session_user = current_user AND inet_server_addr() IS NOT NULL
              AND EXISTS (SELECT FROM pg_roles WHERE rolname = :rol_api)
        """),
        {"rol_api": ROL_SQL_ORIGINAL},
    ):
        raise MigracionOriginalRechazada(
            "Se requiere una sesión TCP propia y el rol separado de API."
        )

    # Se libera con commit o rollback. Otros escritores requieren una ventana acordada.
    if not connection.scalar(
        text("SELECT pg_try_advisory_xact_lock(hashtextextended(:recurso, 0))"),
        {"recurso": _RECURSO_LOCK_ORIGINAL},
    ):
        raise MigracionOriginalRechazada("El lock del corte original está ocupado.")
    if connection.scalar(text("SELECT to_regclass('public.alembic_version')")) is None:
        raise MigracionOriginalRechazada("La tabla public.alembic_version no existe.")
    revisiones = connection.scalars(
        text("SELECT version_num FROM public.alembic_version LIMIT 2")
    ).all()
    if len(revisiones) != 1:
        raise MigracionOriginalRechazada(
            "public.alembic_version debe contener exactamente una fila."
        )
    if revisiones[0] != plan.origen:
        raise MigracionOriginalRechazada(f"La revisión aplicada debe ser {plan.origen}.")
