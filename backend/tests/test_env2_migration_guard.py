"""Ejercita el CLI y env.py con Alembic local y un engine completamente simulado."""

import runpy
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from contextvars import Context, copy_context
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from pydantic import ValidationError
from sqlalchemy.dialects.postgresql import dialect
from sqlalchemy.engine import Connection, make_url

from alembic import command
from alembic.config import Config
from alembic.runtime.environment import EnvironmentContext
from alembic.script import ScriptDirectory
from migrate_original import main
from src.database.postgresql import migracion_original
from src.database.postgresql.migracion_original import MigracionOriginalRechazada
from src.database.postgresql.revisiones import REVISIONES_CORTE_ORIGINAL
from src.shared.config import REPOSITORY_ROOT, MigrationOptIn, MigrationSettings
from src.shared.destinos_originales import PG_ORIGINAL, ROL_MIGRADOR_ORIGINAL, ROL_SQL_ORIGINAL

_BACKEND = REPOSITORY_ROOT / "backend"
_INI = str(_BACKEND / "alembic.ini")
_ENV = str(_BACKEND / "alembic" / "env.py")
_REV_014, _REV_015, _REV_016, _REV_017, _REV_018 = REVISIONES_CORTE_ORIGINAL
_IDENTIDAD_ORIGINAL = (PG_ORIGINAL[2], ROL_MIGRADOR_ORIGINAL, PG_ORIGINAL[1], *(False,) * 5)
_URL_ORIGINAL = (
    f"postgresql+asyncpg://{ROL_MIGRADOR_ORIGINAL}:env2-fixture@{PG_ORIGINAL[0]}"
    f":{PG_ORIGINAL[1]}/{PG_ORIGINAL[2]}"
)
_URL_AISLADA = "postgresql+asyncpg://migration:env2-fixture@127.0.0.1:25484/pokearena_alembic_test"


@pytest.fixture(autouse=True)
def bloquear_motores(monkeypatch: pytest.MonkeyPatch) -> Mock:
    """Ningún caso abre drivers ni lee la configuración privada de un operador."""
    monkeypatch.setitem(MigrationOptIn.model_config, "env_file", None)
    monkeypatch.setitem(MigrationSettings.model_config, "env_file", None)
    monkeypatch.setenv("MIGRATION_DATABASE_URL", _URL_ORIGINAL)
    monkeypatch.setenv("ORIGINAL_MIGRATION_ENABLED", "true")
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.setattr("logging.config.fileConfig", Mock())
    engine = Mock(side_effect=AssertionError("No se permite construir un motor real"))
    monkeypatch.setattr("sqlalchemy.ext.asyncio.async_engine_from_config", engine)
    return engine


@pytest.fixture
def upgrade_simulado(monkeypatch: pytest.MonkeyPatch) -> Mock:
    """Permite ejercitar la ruta oficial solo con el comando Alembic reemplazado."""
    monkeypatch.setattr(migracion_original, "impedir_originales_en_pruebas", lambda: None)
    monkeypatch.setattr(
        "src.shared.destinos_originales.impedir_originales_en_pruebas", lambda: None,
    )
    upgrade = Mock(side_effect=AssertionError("El caso debe configurar su doble de upgrade"))
    monkeypatch.setattr(command, "upgrade", upgrade)
    return upgrade


@dataclass
class TransaccionDoble:
    revisiones: list[str]
    identidad: tuple[object, ...] = _IDENTIDAD_ORIGINAL
    sesion_y_rol_api: bool = True
    lock_libre: bool = True
    tabla_version: bool = True
    fallo_ddl: bool = False
    eventos: list[str] = field(default_factory=list)
    conexiones: int = 0
    descartes: int = 0

    def ejecutar(self, sentencia: object) -> Mock:
        sql = str(sentencia)
        if sql.startswith("SET TRANSACTION"):
            assert sql == "SET TRANSACTION ISOLATION LEVEL READ COMMITTED"
            self.eventos.append("aislamiento")
        else:
            assert sql == "SET LOCAL search_path TO public"
            self.eventos.append("esquema")
        return Mock()

    def escalar(self, sentencia: object, parametros: dict[str, object] | None = None) -> object:
        sql = str(sentencia)
        if "session_user" in sql:
            assert "inet_server_addr()" in sql and parametros == {"rol_api": ROL_SQL_ORIGINAL}
            self.eventos.append("rol_api")
            return self.sesion_y_rol_api
        if "pg_try_advisory_xact_lock" in sql:
            assert parametros == {"recurso": "pokearena:alembic-original"}
            self.eventos.append("lock")
            return self.lock_libre
        assert sql == "SELECT to_regclass('public.alembic_version')"
        self.eventos.append("tabla_version")
        return "alembic_version" if self.tabla_version else None

    def conexion(self) -> Mock:
        resultado = Mock()
        resultado.one.return_value = self.identidad
        migracion = Mock(spec=Connection)
        migracion.dialect = dialect()
        migracion.in_transaction.return_value = False
        migracion.engine = SimpleNamespace(url=make_url(_URL_AISLADA))

        def ejecutar(
            sentencia: object, parametros: dict[str, object] | None = None
        ) -> Mock:
            sql = str(sentencia)
            if "current_database()" in sql:
                self.eventos.append("identidad")
                return resultado
            if "set_config" in sql:
                assert sql == "SELECT set_config('lock_timeout', :timeout, true)"
                assert parametros == {"timeout": "3s"}
                self.eventos.append("timeout")
                return Mock()
            return self.ejecutar(sentencia)

        def leer_revisiones(sentencia: object) -> Mock:
            assert str(sentencia) == "SELECT version_num FROM public.alembic_version LIMIT 2"
            self.eventos.append("revision")
            return Mock(all=Mock(return_value=self.revisiones.copy()))

        migracion.execute.side_effect = ejecutar
        migracion.scalar.side_effect = self.escalar
        migracion.scalars.side_effect = leer_revisiones
        return migracion

    @asynccontextmanager
    async def conectar(self) -> AsyncIterator[SimpleNamespace]:
        self.conexiones += 1

        async def run_sync(callback: object, **kwargs: bool) -> None:
            assert callable(callback)
            callback(self.conexion(), **kwargs)

        yield SimpleNamespace(run_sync=run_sync)

    async def dispose(self) -> None:
        self.descartes += 1


def _instalar_transaccion(
    monkeypatch: pytest.MonkeyPatch, engine: Mock, doble: TransaccionDoble
) -> None:
    @contextmanager
    def abrir(_context: EnvironmentContext) -> Iterator[None]:
        doble.eventos.append("begin")
        try:
            yield
        except Exception:
            doble.eventos.append("rollback")
            raise
        else:
            doble.eventos.append("commit")

    def simular_ddl(env: EnvironmentContext) -> None:
        if "lock" in doble.eventos:
            opts = env.get_context().opts
            assert opts["version_table_schema"] == "public"
            assert opts["transactional_ddl"] is True
            assert opts["transaction_per_migration"] is False
            assert doble.eventos[-1] == "revision"
            nuevo = opts["destination_rev"]
            # Inspección del DAG real. Solo se simula el cambio de fila.
            assert {
                r.revision for r in env.script.iterate_revisions(nuevo, doble.revisiones[0])
            } == {nuevo}
            if not doble.fallo_ddl:
                doble.revisiones[:] = [nuevo]
        doble.eventos.append("ddl_simulado")
        if doble.fallo_ddl:
            raise RuntimeError("fallo simulado durante DDL")

    monkeypatch.setattr(EnvironmentContext, "begin_transaction", abrir)
    monkeypatch.setattr(EnvironmentContext, "run_migrations", simular_ddl)
    engine.side_effect = None
    engine.return_value = SimpleNamespace(connect=doble.conectar, dispose=doble.dispose)


def _ejecutar_env(config: Config, destino: str, *, offline: bool = False) -> None:
    with EnvironmentContext(
        config, ScriptDirectory.from_config(config), destination_rev=destino, as_sql=offline,
    ):
        runpy.run_path(_ENV)


@pytest.mark.parametrize(("origen", "destino"), [
    (_REV_014, _REV_015), (_REV_015, _REV_016), (_REV_016, _REV_017), (_REV_017, _REV_018),
])
def test_cada_transicion_confirma_un_solo_paso_y_limpia_plan(
    monkeypatch: pytest.MonkeyPatch, bloquear_motores: Mock, upgrade_simulado: Mock,
    origen: str, destino: str,
) -> None:
    doble = TransaccionDoble([origen])
    _instalar_transaccion(monkeypatch, bloquear_motores, doble)
    configs: list[Config] = []

    def upgrade(config: Config, revision: str) -> None:
        configs.append(config)
        plan = migracion_original.obtener_plan_original(config)
        assert plan is not None and plan.config is config
        assert (plan.origen, plan.destino) == (origen, destino)
        assert migracion_original.obtener_plan_original(Config(_INI)) is None
        _ejecutar_env(config, revision)

    upgrade_simulado.side_effect = upgrade
    migracion_original.ejecutar_upgrade_original(destino)
    assert doble.eventos == [
        "begin", "aislamiento", "esquema", "timeout", "identidad", "rol_api", "lock",
        "tabla_version", "revision", "ddl_simulado", "commit",
    ]
    assert doble.revisiones == [destino]
    assert doble.conexiones == doble.descartes == 1
    assert migracion_original.obtener_plan_original(configs[0]) is None


@pytest.mark.parametrize(("origen", "destino"), [
    (_REV_014, _REV_016), (_REV_014, _REV_018), (_REV_015, _REV_017),
    (_REV_018, _REV_017), (_REV_015, _REV_015), ("008_flex_card_img_dims", _REV_015),
    ("revisión_desconocida", _REV_015),
])
def test_salto_repeticion_origen_obsoleto_o_retroceso_no_ejecutan(
    monkeypatch: pytest.MonkeyPatch, bloquear_motores: Mock, upgrade_simulado: Mock,
    origen: str, destino: str,
) -> None:
    doble = TransaccionDoble([origen])
    _instalar_transaccion(monkeypatch, bloquear_motores, doble)
    upgrade_simulado.side_effect = _ejecutar_env
    with pytest.raises(MigracionOriginalRechazada, match="La revisión aplicada debe ser"):
        migracion_original.ejecutar_upgrade_original(destino)
    assert "ddl_simulado" not in doble.eventos and doble.eventos[-1] == "rollback"
    assert doble.revisiones == [origen]
    config, _ = upgrade_simulado.call_args.args
    assert migracion_original.obtener_plan_original(config) is None


@pytest.mark.parametrize("destino", [
    _REV_014, "019_futura", "inexistente", "015", "head", "heads", "+1", "014:018", "",
])
def test_rechaza_destinos_fuera_del_tramo_o_no_exactos(
    upgrade_simulado: Mock, bloquear_motores: Mock, destino: str,
) -> None:
    with pytest.raises(MigracionOriginalRechazada, match="ID completo"):
        migracion_original.ejecutar_upgrade_original(destino)
    upgrade_simulado.assert_not_called()
    bloquear_motores.assert_not_called()


@pytest.mark.parametrize("variacion", ["rama", "varios_padres", "dependencia", "ciclo", "futura"])
def test_valida_el_dag_sin_ampliar_el_tramo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, upgrade_simulado: Mock, variacion: str,
) -> None:
    versiones = tmp_path / "versions"
    versiones.mkdir()
    padres: dict[str, str | tuple[str, str] | None] = {
        "historica": None,
        **dict(zip(
            REVISIONES_CORTE_ORIGINAL, ("historica", *REVISIONES_CORTE_ORIGINAL[:-1]), strict=True,
        )),
    }
    dependencias = {}
    if variacion == "rama":
        padres["otra"] = _REV_014
    elif variacion == "varios_padres":
        padres["otra"] = _REV_014
        padres[_REV_016] = (_REV_015, "otra")
    elif variacion == "dependencia":
        padres["otra"] = "historica"
        dependencias[_REV_016] = "otra"
    elif variacion == "ciclo":
        padres[_REV_015] = _REV_016
    else:
        padres["019_futura"] = _REV_018
    for revision, padre in padres.items():
        (versiones / f"{revision}.py").write_text(
            f"revision = {revision!r}\ndown_revision = {padre!r}\n"
            f"depends_on = {dependencias.get(revision)!r}\nbranch_labels = None\n",
            encoding="utf-8",
        )
    monkeypatch.setattr(ScriptDirectory, "from_config", lambda _: ScriptDirectory(str(tmp_path)))
    destino, mensaje = ("019_futura", "ID completo") if variacion == "futura" else (_REV_015, "DAG")
    with pytest.raises(MigracionOriginalRechazada, match=mensaje):
        migracion_original.ejecutar_upgrade_original(destino)
    upgrade_simulado.assert_not_called()


@pytest.mark.parametrize(("url", "entorno"), [
    (_URL_ORIGINAL.replace("/pokearena_db", "/otro"), "development"),
    (_URL_ORIGINAL.replace(":5432/", ":5433/"), "development"),
    (_URL_ORIGINAL.replace("127.0.0.1", "localhost"), "development"),
    (_URL_ORIGINAL.replace(ROL_MIGRADOR_ORIGINAL, "otro"), "development"),
    (_URL_ORIGINAL.replace(ROL_MIGRADOR_ORIGINAL, ROL_SQL_ORIGINAL), "development"),
    (_URL_ORIGINAL.replace("+asyncpg", "+psycopg"), "development"),
    (_URL_ORIGINAL + "?host=otro", "development"),
    (_URL_ORIGINAL, "test"),
])
def test_configuracion_no_autorizada_no_conecta(
    monkeypatch: pytest.MonkeyPatch, bloquear_motores: Mock, upgrade_simulado: Mock,
    url: str, entorno: str,
) -> None:
    monkeypatch.setenv("MIGRATION_DATABASE_URL", url)
    monkeypatch.setenv("ENVIRONMENT", entorno)
    with pytest.raises(ValidationError) as error:
        migracion_original.ejecutar_upgrade_original(_REV_015)
    assert "env2-fixture" not in str(error.value)
    upgrade_simulado.assert_not_called()
    bloquear_motores.assert_not_called()


@pytest.mark.parametrize("modo", [None, "false"])
def test_original_exige_opt_in_explicito(
    monkeypatch: pytest.MonkeyPatch, upgrade_simulado: Mock, modo: str | None,
) -> None:
    monkeypatch.setenv("MIGRATION_DATABASE_URL", _URL_AISLADA)
    if modo is None:
        monkeypatch.delenv("ORIGINAL_MIGRATION_ENABLED")
    else:
        monkeypatch.setenv("ORIGINAL_MIGRATION_ENABLED", modo)
    with pytest.raises(MigracionOriginalRechazada, match="ORIGINAL_MIGRATION_ENABLED=true"):
        migracion_original.ejecutar_upgrade_original(_REV_015)
    upgrade_simulado.assert_not_called()


@pytest.mark.parametrize(("campo", "valor", "mensaje"), [
    ("lock_libre", False, "lock del corte"),
    ("sesion_y_rol_api", False, "rol separado de API"),
    ("tabla_version", False, "no existe"),
    ("revisiones", [], "exactamente una fila"),
    ("revisiones", [_REV_014, _REV_015], "exactamente una fila"),
    ("fallo_ddl", True, "fallo simulado"),
])
def test_bloqueos_revierten_y_retirar_plan(
    monkeypatch: pytest.MonkeyPatch, bloquear_motores: Mock, upgrade_simulado: Mock,
    campo: str, valor: object, mensaje: str,
) -> None:
    doble = TransaccionDoble([_REV_014])
    setattr(doble, campo, valor)
    _instalar_transaccion(monkeypatch, bloquear_motores, doble)
    upgrade_simulado.side_effect = _ejecutar_env
    with pytest.raises(RuntimeError, match=mensaje):
        migracion_original.ejecutar_upgrade_original(_REV_015)
    assert doble.eventos[-1] == "rollback"
    assert ("ddl_simulado" in doble.eventos) == doble.fallo_ddl
    if not doble.lock_libre:
        assert doble.eventos[-2:] == ["lock", "rollback"]
    config, _ = upgrade_simulado.call_args.args
    assert migracion_original.obtener_plan_original(config) is None


@pytest.mark.parametrize(("posicion", "valor"), [
    (0, "otra_base"), (1, ROL_SQL_ORIGINAL), (1, "otro_migrador"), (2, 5433),
    (3, True), (4, True), (5, True), (6, True), (7, True),
])
def test_identidad_real_y_privilegios_se_verifican_antes_del_lock(
    monkeypatch: pytest.MonkeyPatch, bloquear_motores: Mock, upgrade_simulado: Mock,
    posicion: int, valor: object,
) -> None:
    identidad = list(_IDENTIDAD_ORIGINAL)
    identidad[posicion] = valor
    doble = TransaccionDoble([_REV_014], identidad=tuple(identidad))
    _instalar_transaccion(monkeypatch, bloquear_motores, doble)
    upgrade_simulado.side_effect = _ejecutar_env
    with pytest.raises(MigracionOriginalRechazada, match="migrador dedicado"):
        migracion_original.ejecutar_upgrade_original(_REV_015)
    assert doble.eventos[-2:] == ["identidad", "rollback"]


@pytest.mark.parametrize("alteracion", [
    "sin_plan", "otra_config", "otro_destino", "head", "replica",
])
def test_contexto_debe_coincidir_y_no_se_reutiliza(
    bloquear_motores: Mock, upgrade_simulado: Mock, alteracion: str,
) -> None:
    config_externa = Config(_INI)
    if alteracion == "sin_plan":
        with pytest.raises(MigracionOriginalRechazada, match="Use migrate_original.py"):
            _ejecutar_env(config_externa, _REV_015)
    else:
        def upgrade(config: Config, destino: str) -> None:
            if alteracion == "replica":
                migracion_original.ejecutar_upgrade_original(destino)
            else:
                _ejecutar_env(
                    config_externa if alteracion == "otra_config" else config,
                    {"otro_destino": _REV_016, "head": "head"}.get(alteracion, destino),
                )

        upgrade_simulado.side_effect = upgrade
        with pytest.raises(MigracionOriginalRechazada):
            migracion_original.ejecutar_upgrade_original(_REV_015)
        config, _ = upgrade_simulado.call_args.args
        assert migracion_original.obtener_plan_original(config) is None
    bloquear_motores.assert_not_called()


def test_original_rechazado_desde_pytest(bloquear_motores: Mock) -> None:
    with pytest.raises(ValueError, match="destinos_originales_bloqueados_en_pruebas"):
        migracion_original.ejecutar_upgrade_original(_REV_015)
    bloquear_motores.assert_not_called()


def test_env_original_con_plan_tambien_rechazado_desde_pytest(
    monkeypatch: pytest.MonkeyPatch, bloquear_motores: Mock,
) -> None:
    # Se omite solo la primera guarda para observar la defensa independiente de env.py.
    monkeypatch.setattr(migracion_original, "impedir_originales_en_pruebas", lambda: None)
    monkeypatch.setattr(command, "upgrade", _ejecutar_env)
    with pytest.raises(ValueError, match="destinos_originales_bloqueados_en_pruebas"):
        migracion_original.ejecutar_upgrade_original(_REV_015)
    bloquear_motores.assert_not_called()


def test_el_plan_retirado_no_revive_en_una_copia_del_contexto(
    bloquear_motores: Mock, upgrade_simulado: Mock,
) -> None:
    copias: list[Context] = []

    def guardar_copia(config: Config, _destino: str) -> None:
        assert migracion_original.obtener_plan_original(config) is not None
        copias.append(copy_context())

    upgrade_simulado.side_effect = guardar_copia
    migracion_original.ejecutar_upgrade_original(_REV_015)
    config, destino = upgrade_simulado.call_args.args
    with pytest.raises(MigracionOriginalRechazada, match="Use migrate_original.py"):
        copias[0].run(_ejecutar_env, config, destino)
    bloquear_motores.assert_not_called()


def test_fallo_al_abrir_conexion_retirar_plan_y_libera_motor(
    bloquear_motores: Mock, upgrade_simulado: Mock,
) -> None:
    apertura = Mock(side_effect=OSError("conexión simulada no disponible"))
    descartado = Mock()

    @asynccontextmanager
    async def conectar() -> AsyncIterator[None]:
        apertura()
        yield

    async def dispose() -> None:
        descartado()

    bloquear_motores.side_effect = None
    bloquear_motores.return_value = SimpleNamespace(connect=conectar, dispose=dispose)
    upgrade_simulado.side_effect = _ejecutar_env
    with pytest.raises(OSError, match="conexión simulada"):
        migracion_original.ejecutar_upgrade_original(_REV_015)
    config, _ = upgrade_simulado.call_args.args
    assert migracion_original.obtener_plan_original(config) is None
    descartado.assert_called_once_with()


@pytest.mark.parametrize("offline", [False, True])
def test_rechaza_modo_no_oficial_u_offline(bloquear_motores: Mock, offline: bool) -> None:
    # El mismo env.py rechaza las operaciones directas antes de elegir un engine.
    esperado = "no admite --sql" if offline else "Use migrate_original.py"
    with pytest.raises(RuntimeError, match=esperado):
        _ejecutar_env(Config(_INI), _REV_018, offline=offline)
    bloquear_motores.assert_not_called()


@pytest.mark.parametrize(("autogenerar", "mensaje"), [
    (True, "Autogenerate no autorizado"), (False, "Use migrate_original.py"),
])
def test_rechaza_revision_manual_original_o_autogenerada(
    bloquear_motores: Mock, autogenerar: bool, mensaje: str,
) -> None:
    config = Config(_INI)
    with EnvironmentContext(
        config, ScriptDirectory.from_config(config),
        revision_context=SimpleNamespace(command_args={"autogenerate": autogenerar}),
    ), pytest.raises(RuntimeError, match=mensaje):
        runpy.run_path(_ENV)
    bloquear_motores.assert_not_called()


def test_rechaza_original_inyectado(bloquear_motores: Mock) -> None:
    conexion = SimpleNamespace(engine=SimpleNamespace(url=make_url(_URL_ORIGINAL)))
    config = Config(_INI, attributes={"connection": conexion})
    with pytest.raises(RuntimeError, match="conexión inyectada"):
        _ejecutar_env(config, _REV_015)
    bloquear_motores.assert_not_called()


@pytest.mark.parametrize("inyectada", [False, True])
def test_conserva_migracion_no_original(
    monkeypatch: pytest.MonkeyPatch, bloquear_motores: Mock, inyectada: bool,
) -> None:
    monkeypatch.setenv("ORIGINAL_MIGRATION_ENABLED", "false")
    monkeypatch.setenv("MIGRATION_DATABASE_URL", _URL_AISLADA)
    doble = TransaccionDoble([], identidad=("pokearena_alembic_test", "migration", 25484, False))
    _instalar_transaccion(monkeypatch, bloquear_motores, doble)
    config = Config(_INI, attributes={"connection": doble.conexion()} if inyectada else {})
    _ejecutar_env(config, _REV_018)
    assert doble.eventos == ["begin", "identidad", "ddl_simulado", "commit"]
    assert bloquear_motores.call_count == (0 if inyectada else 1)


@pytest.mark.parametrize("args", [[], ["--rev", _REV_015], ["--revision"], [
    "--revision", _REV_015, "--revision", _REV_016,
], ["--revision", _REV_015, "argumento-privado"]])
def test_cli_rechaza_ausencia_abreviatura_o_ambiguedad(
    args: list[str], capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as salida:
        main(args)
    assert salida.value.code == 2
    assert "argumento-privado" not in capsys.readouterr().err


def test_cli_envia_el_id_y_sanitiza_fallo_inesperado(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    ejecutar = Mock(side_effect=KeyError("env2-fixture-privada"))
    monkeypatch.setattr("migrate_original.ejecutar_upgrade_original", ejecutar)
    assert main(["--revision", _REV_015]) == 1
    ejecutar.assert_called_once_with(_REV_015)
    assert "env2-fixture-privada" not in capsys.readouterr().err
