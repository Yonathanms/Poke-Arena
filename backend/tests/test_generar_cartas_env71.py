"""Pruebas del generador sin importar conexiones ni ejecutar infraestructura."""

import importlib
import random
import sys
from contextlib import asynccontextmanager
from dataclasses import replace
from io import BytesIO
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from PIL import Image

from src.modules.catalogo.gestion_cartas.domain.imagen_model import MAX_IMAGE_BYTES
from src.modules.catalogo.gestion_cartas.services.cartas_service import (
    ActorCreacion,
    ErrorCreacion,
    TipoErrorCreacion,
    _huella,
)
from src.shared.config import REPOSITORY_ROOT, Settings


@pytest.fixture
def generador(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    monkeypatch.syspath_prepend(str(REPOSITORY_ROOT))
    return importlib.import_module("resources.scripts.generar_cartas")


@pytest.fixture
def arte() -> SimpleNamespace:
    def ensamblar(tipo, rareza, sprite, sal):
        return f"{tipo.codigo}:{rareza.codigo}:{sprite.name}:{sal}".encode()

    return SimpleNamespace(ensamblar_png=ensamblar)


@pytest.mark.parametrize("rara", ["COMUN", "POCO_COMUN", "RARA", "LEGENDARIA"])
async def test_seleccion_explicita(generador, arte, rara, monkeypatch):
    sortear = Mock(side_effect=AssertionError("La rareza fija evita el sorteo"))
    monkeypatch.setattr(generador, "sortear_rareza", sortear)
    opts = generador.argumentos(["--batch", "CACHE-2026", "--count", "4", "--rarity", rara])
    plan = await generador.preparar_lote(opts, ["HAB-000"], arte)
    assert len(plan) == 4 and {c.datos.rareza for c in plan} == {rara}
    sortear.assert_not_called()


async def test_por_defecto_conserva_el_sorteo_y_sus_pesos(generador, arte, monkeypatch):
    rng = Mock(spec=random.Random)
    rng.choices.return_value = [generador.RAREZAS_CONFIG[0]]
    assert generador.sortear_rareza(rng) == generador.RAREZAS_CONFIG[0]
    rng.choices.assert_called_once_with(generador.RAREZAS_CONFIG, weights=[.55, .27, .13, .05], k=1)

    sortear = Mock(wraps=generador.sortear_rareza)
    monkeypatch.setattr(generador, "sortear_rareza", sortear)
    opciones = generador.argumentos(["--count", "25", "--seed", "2026", "--batch", "sorteado"])
    plan = await generador.preparar_lote(opciones, ["HAB-000"], arte)
    assert sortear.call_count == 25
    assert len({c.datos.rareza for c in plan}) > 1


@pytest.mark.parametrize("argv", [
    ["--rarity", "desconocida"], ["--batch", "X:Y"], ["--count", "0"],
    ["2", "--count", "3"], ["--confirm-original"], ["--verify-only"],
])
def test_argumentos_invalidos(generador, argv):
    with pytest.raises(SystemExit) as error:
        generador.argumentos(argv)
    assert error.value.code == 2


def test_guardas_originales_y_confirmacion(generador):
    ajustes = Settings(
        _env_file=None, ENVIRONMENT="development", ORIGINAL_RUNTIME="api",
        IDENTITY_LOCAL_ENABLED=False,
        DATABASE_URL="postgresql+asyncpg://poke_api_user:fake@127.0.0.1:5432/pokearena_db",
        MONGO_DB="pokearena_catalog",
        MONGO_URL=(
            "mongodb://poke_api_mongo:fake@127.0.0.1:27017/pokearena_catalog"
            "?authSource=pokearena_catalog&directConnection=true"
        ),
    )
    generador.validar_destino(ajustes, confirmar_original=True)
    with pytest.raises(generador.ErrorGenerador, match="--confirm-original"):
        generador.validar_destino(ajustes, confirmar_original=False)
    with pytest.raises(ValueError):
        generador.validar_destino(
            ajustes.model_copy(update={"ORIGINAL_RUNTIME": "disabled"}),
            confirmar_original=True,
        )
    with pytest.raises(ValueError):
        generador.validar_destino(
            ajustes.model_copy(update={
                "DATABASE_URL": ajustes.DATABASE_URL.replace("127.0.0.1", "localhost"),
            }),
            confirmar_original=True,
        )


async def test_reintento_y_conflictos_del_lote(generador, arte):
    opciones = generador.argumentos(["--count", "2", "--batch", "Cache", "--rarity", "COMUN"])
    plan = await generador.preparar_lote(opciones, ["HAB-000"], arte)
    mismo = await generador.preparar_lote(opciones, ["HAB-000"], arte)
    assert plan == mismo and all(c.clave_idempotencia.startswith("seed-card:Cache:") for c in plan)
    carta = plan[0]
    inicio = {"actor_id": "admin", "idempotency_key": carta.clave_idempotencia,
              "request_hash": _huella(carta.datos, carta.original)}
    actor = ActorCreacion("admin")
    generador.comprobar_compatibilidad([inicio], mismo, actor)
    for cambios in ({"cantidad": 3}, {"semilla": 2026}, {"rareza": "RARA"}):
        otro = await generador.preparar_lote(replace(opciones, **cambios), ["HAB-000"], arte)
        with pytest.raises(generador.ErrorGenerador, match="Lote incompatible"):
            generador.comprobar_compatibilidad([inicio], otro, actor)
    with pytest.raises(generador.ErrorGenerador, match="Lote incompatible"):
        generador.comprobar_compatibilidad([inicio], mismo, ActorCreacion("otro-admin"))


async def test_aplicar_reproduce_el_mismo_lote_y_se_detiene_al_fallar(generador, arte):
    opciones = generador.argumentos(["--seed", "2026", "--batch", "CACHE", "--count", "3"])
    plan = await generador.preparar_lote(opciones, ["HAB-000"], arte)
    servicio = SimpleNamespace(ejecutar=AsyncMock(side_effect=[
        SimpleNamespace(repetida=True),
        ErrorCreacion(TipoErrorCreacion.CONFLICTO_IDEMPOTENCIA),
    ]))
    actor = ActorCreacion("actor-autenticado")
    with pytest.raises(generador.ErrorGenerador, match="Carta 2: conflicto_idempotencia"):
        await generador.aplicar_lote(plan, servicio, actor, None)
    assert [c.args for c in servicio.ejecutar.await_args_list] == [
        (actor, plan[0]), (actor, plan[1]),
    ]


async def test_verifica_solo_el_snapshot_del_lote(generador, arte):
    opciones = generador.argumentos(["--batch", "CACHE", "--count", "1"])
    plan = await generador.preparar_lote(opciones, ["HAB-000"], arte)
    datos = plan[0].datos
    campos = {
        "id": "c1", "code": "C-1", "name": datos.nombre, "card_type": datos.tipo,
        "rarity": datos.rareza, "cost": datos.costo, "power": datos.poder,
        "ability_id": "a1", "ability_code": datos.habilidad, "ability_name": "Habilidad",
        "image_id": "i1", "image_status": "READY",
    }
    fila = campos | {
        "version": 3, "actor_id": "admin", "response_status": 201, "request_hash": "fixture",
        "idempotency_key": plan[0].clave_idempotencia,
    }
    mongo = {"c1": campos | {"_id": "c1", "aggregate_version": 3}, "otra": {"_id": "otra"}}
    assert generador.verificar_lote([fila], plan, mongo) == ["C-1"]
    with pytest.raises(generador.ErrorGenerador, match="estado de imagen"):
        generador.verificar_lote([fila | {"image_status": "PENDING"}], plan, mongo)
    with pytest.raises(generador.ErrorGenerador, match="proyección"):
        generador.verificar_lote([fila | {"version": 4}], plan, mongo)
    with pytest.raises(generador.ErrorGenerador, match="proyección"):
        generador.verificar_lote([fila], plan, {"otra": mongo["otra"]})


def test_cli_sanitiza_fallos_de_infraestructura(generador, monkeypatch, capsys):
    monkeypatch.setenv("POKEARENA_ADMIN_BEARER", "token-ficticio")
    monkeypatch.setattr(
        generador, "generar_e_inyectar_cartas", AsyncMock(side_effect=OSError("secreto-no-visible")),
    )
    assert generador.main(["--batch", "CACHE"]) == 1
    salida = capsys.readouterr().out
    assert "secreto-no-visible" not in salida and "token-ficticio" not in salida


async def test_plan_de_20_comunes_ensambla_el_arte_local(generador):
    opciones = generador.argumentos([
        "--count", "20", "--rarity", "COMUN", "--seed", "2026", "--batch", "CACHE-2026",
    ])
    ensamblador = generador.EnsambladorCartas(generador.ASSETS_DIR)
    plan = await generador.preparar_lote(opciones, ["HAB-000"], ensamblador)
    assert len({c.clave_idempotencia for c in plan}) == 20
    for carta in plan:
        assert carta.datos.rareza == "COMUN"
        assert 0 < len(carta.original) <= MAX_IMAGE_BYTES
        with Image.open(BytesIO(carta.original)) as imagen:
            assert imagen.size == (700, 980) and imagen.format == "PNG"


async def test_verify_only_exige_admin_y_no_crea_ni_reconcilia(generador, monkeypatch):
    from src.database.postgresql import destino_original
    from src.database.postgresql.revisiones import REVISION_TIPO_CUENTA

    opciones = generador.argumentos([
        "--count", "1", "--batch", "CACHE", "--confirm-original", "--verify-only",
    ])
    identidad = ("pokearena_db", "poke_api_user", 5432, *(False,) * 5)
    extremo = SimpleNamespace(
        execute=AsyncMock(return_value=Mock(one=Mock(return_value=identidad))),
        scalar=AsyncMock(side_effect=[REVISION_TIPO_CUENTA, True]),
    )

    @asynccontextmanager
    async def conexion():
        yield extremo

    async def documentos():
        yield {"_id": "c1"}

    motor = SimpleNamespace(begin=conexion, dispose=AsyncMock())
    mongo = SimpleNamespace(
        close_mongo_connection=AsyncMock(),
        verificar_mongo_original=AsyncMock(),
        get_mongo_db=Mock(return_value={"cards_projection": Mock(find=Mock(
            return_value=documentos(),
        ))}),
    )
    admin = AsyncMock(return_value="id-admin-real")
    catalogo = SimpleNamespace(
        crear_servicio_crear_carta=Mock(), componer_reconciliador_cartas=Mock(),
        listar_habilidades=AsyncMock(return_value=[("HAB-000", "Sin efecto")]),
    )
    monkeypatch.setitem(sys.modules, "src.database.postgresql.connection",
                        SimpleNamespace(engine=motor))
    monkeypatch.setitem(sys.modules, "src.database.mongodb.connection", mongo)
    monkeypatch.setitem(sys.modules, "src.modules.catalogo.catalogo_module", catalogo)
    monkeypatch.setitem(sys.modules, "src.modules.identidad.identidad_module",
                        SimpleNamespace(requerir_administrador=admin))
    monkeypatch.setattr(destino_original, "destino_original_activo", Mock(return_value=True))
    ajustes = SimpleNamespace(ORIGINAL_RUNTIME="api", verificar_destinos=Mock())
    monkeypatch.setattr(generador, "get_settings", Mock(return_value=ajustes))
    monkeypatch.setattr(generador, "preparar_lote", AsyncMock(return_value=["plan"]))
    leer = AsyncMock(return_value=[{"id": "c1"}])
    monkeypatch.setattr(generador, "leer_lote", leer)
    monkeypatch.setattr(generador, "comprobar_compatibilidad", Mock())
    verificar = Mock(return_value=["C-1"])
    monkeypatch.setattr(generador, "verificar_lote", verificar)

    assert await generador.generar_e_inyectar_cartas(opciones, "token-ficticio") == 0
    mongo.verificar_mongo_original.assert_awaited_once_with("api")
    admin.assert_awaited_once_with(token="token-ficticio")
    leer.assert_awaited_once_with(extremo, "seed-card:CACHE:", ActorCreacion("id-admin-real"))
    catalogo.crear_servicio_crear_carta.assert_not_called()
    catalogo.componer_reconciliador_cartas.assert_not_called()
    mongo.get_mongo_db.return_value["cards_projection"].find.assert_called_once_with(
        {"_id": {"$in": ["c1"]}},
    )
    verificar.assert_called_once_with([{"id": "c1"}], ["plan"], {"c1": {"_id": "c1"}})
    motor.dispose.assert_awaited_once()
    mongo.close_mongo_connection.assert_awaited_once()
