"""Pruebas de matchmaking con repositorio doble y Redis opcional explícito."""

import asyncio
import json
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from fastapi import FastAPI, Header, HTTPException
from httpx import ASGITransport, AsyncClient
from redis.asyncio import Redis
from redis.exceptions import ConnectionError as RedisConnectionError

import src.shared.cache as cache_module
import src.shared.cache.in_memory_cache as memory_module
from src.modules.identidad.gestion_sesiones.domain.sesion_model import Principal
from src.modules.partidas_emparejamiento.emparejamiento.controllers import (
    emparejamiento_controller,
)
from src.modules.partidas_emparejamiento.emparejamiento.domain.emparejamiento_model import (
    BusquedaNoEncontradaError,
    BusquedaPartida,
    PerfilBusqueda,
)
from src.modules.partidas_emparejamiento.emparejamiento.ports.emparejamiento_ports import (
    RepositorioEmparejamientoPort,
)
from src.modules.partidas_emparejamiento.emparejamiento.services.bot_service import ControladorBot
from src.modules.partidas_emparejamiento.emparejamiento.services.cache_busqueda import (
    clave_cache_busqueda,
    generar_etag_busqueda,
    serializar_busqueda_terminal,
    validar_etag_terminal,
)
from src.modules.partidas_emparejamiento.emparejamiento.services.emparejamiento_service import (
    EmparejamientoService,
)
from src.modules.partidas_emparejamiento.partidas.domain.partida_model import (
    PartidaCreada,
    ParticipantePartidaInput,
)
from src.modules.partidas_emparejamiento.partidas.services.partidas_service import PartidasService
from src.shared.cache import CachePort, InMemoryCacheAdapter
from src.shared.cache.redis_cache import RedisCacheAdapter
from src.shared.http_etag import coincide_if_none_match


def busqueda_prueba(*, status: str = "SEARCHING", elapsed: float = 12) -> BusquedaPartida:
    ahora = datetime.now(UTC)
    return BusquedaPartida(
        id=str(uuid4()), user_id=str(uuid4()), deck_id="deck-fixture", context="RANKED",
        elo_snapshot=1000, status=status,
        match_id="match-fixture" if status == "MATCHED" else None,
        state_version=1 if status == "SEARCHING" else 2, created_at=ahora,
        last_seen_at=ahora, elapsed_seconds=elapsed, inactive_seconds=0,
    )


@dataclass
class Arnes:
    fila: BusquedaPartida | None
    cache: CachePort
    umbral_bot: int = 60
    repo: MagicMock = field(init=False)
    partidas: MagicMock = field(init=False)
    bot: MagicMock = field(init=False)
    servicio: EmparejamientoService = field(init=False)
    eventos: list[str] = field(default_factory=list)
    falla_commit: bool = False

    def __post_init__(self) -> None:
        self.repo = MagicMock(spec=RepositorioEmparejamientoPort)
        self.partidas = MagicMock(spec=PartidasService)
        self.bot = MagicMock(spec=ControladorBot)
        self.repo.abrir_transaccion.side_effect = self.transaccion
        self.repo.abrir_savepoint.side_effect = self.savepoint
        self.repo.obtener_busqueda_por_id_for_update.side_effect = self.leer_propia
        self.repo.obtener_busqueda_activa_usuario_for_update.return_value = None
        self.repo.expirar_busquedas_vencidas_contexto.return_value = []
        self.repo.expirar_busquedas_vencidas_usuario.return_value = []
        self.repo.listar_candidatos_skip_locked.return_value = []
        self.repo.refrescar_heartbeat.side_effect = self.heartbeat
        self.repo.actualizar_estado_busqueda.side_effect = self.transicionar
        self.repo.obtener_partida_activa_en_sesion.return_value = None
        self.repo.leer_perfil_jugador.return_value = PerfilBusqueda(elo=1000, cubes=100)
        self.repo.validar_y_leer_deck_para_busqueda.return_value = tuple(
            f"carta-{i}" for i in range(12)
        )
        self.servicio = EmparejamientoService(
            self.repo, self.partidas, self.bot, self.cache, bot_offer_seconds=self.umbral_bot
        )

    @asynccontextmanager
    async def transaccion(self) -> AsyncIterator[object]:
        self.eventos.append("begin")
        try:
            yield object()
            if self.falla_commit:
                raise RuntimeError("rollback de prueba")
        except BaseException:
            self.eventos.append("rollback")
            raise
        else:
            self.eventos.append("commit")

    @asynccontextmanager
    async def savepoint(self, _sesion: object) -> AsyncIterator[None]:
        yield

    def leer_propia(self, _sesion: object, user_id: str, search_id: str) -> BusquedaPartida | None:
        if self.fila and (self.fila.user_id, self.fila.id) == (user_id, search_id):
            return self.fila
        return None

    def heartbeat(self, _sesion: object, _search_id: str) -> BusquedaPartida:
        assert self.fila is not None
        self.eventos.append("heartbeat")
        self.fila = replace(self.fila, last_seen_at=datetime.now(UTC))
        return self.fila

    def transicionar(
        self, _sesion: object, *, search_id: str, nuevo_estado: str, match_id: str | None = None
    ) -> BusquedaPartida:
        assert self.fila is not None and self.fila.id == search_id
        self.fila = replace(
            self.fila, status=nuevo_estado, match_id=match_id,
            state_version=self.fila.state_version + 1,
        )
        return self.fila


def cliente_prueba(arnes: Arnes, user_id: str) -> AsyncClient:
    async def jugador(authorization: str | None = Header(default=None)) -> Principal:
        if authorization != "Bearer sesion-de-prueba":
            raise HTTPException(status_code=401)
        return Principal(id=user_id, rol="PLAYER")

    app = FastAPI()
    router = emparejamiento_controller.crear_router_emparejamiento(lambda: arnes.servicio, jugador)
    app.include_router(router, prefix="/api/v1")
    return AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test",
        headers={"Authorization": "Bearer sesion-de-prueba"},
    )


def test_clave_y_payload_minimo() -> None:
    fila = busqueda_prueba(status="MATCHED")
    clave = clave_cache_busqueda(fila.user_id, fila.id)
    assert clave == f"mm:v2:terminal:u:{fila.user_id}:s:{fila.id}"
    assert clave != clave_cache_busqueda("otro", fila.id)
    etag = generar_etag_busqueda(fila.id, fila.state_version, fila.status)
    valor = serializar_busqueda_terminal(fila, etag)
    assert valor is not None
    assert json.loads(valor) == {
        "user_id": fila.user_id, "search_id": fila.id, "status": "MATCHED",
        "version": 2, "etag": etag,
    }
    assert validar_etag_terminal(valor, fila.user_id, fila.id) == etag
    assert validar_etag_terminal(valor, "otro", fila.id) is None


@pytest.mark.parametrize("raw", ["{", "[]", "null", '"texto"', "23", "true", "{}"])
def test_rechaza_json_invalido_o_estructura_incompleta(raw: str) -> None:
    assert validar_etag_terminal(raw, "usuario", "busqueda") is None


@pytest.mark.parametrize(("campo", "valor"), [
    ("user_id", "otro"), ("user_id", 12), ("search_id", "otra"), ("search_id", None),
    ("status", "SEARCHING"), ("status", "DESCONOCIDO"), ("status", []),
    ("version", True), ("version", 0), ("version", -1), ("version", 2.0),
    ("version", "2"), ("version", 3), ("etag", "*"), ("etag", 2),
    ("etag", 'W/"mm2-otra-v2-MATCHED-b0"'), ("etag", '"mm2-busqueda-v2-MATCHED-b0"'),
])
def test_rechaza_entrada_incompatible(campo: str, valor: object) -> None:
    payload = {
        "user_id": "usuario", "search_id": "busqueda", "status": "MATCHED", "version": 2,
        "etag": generar_etag_busqueda("busqueda", 2, "MATCHED"),
    }
    payload[campo] = valor
    assert validar_etag_terminal(json.dumps(payload), "usuario", "busqueda") is None


def test_rechaza_campos_adicionales_o_formato_anterior() -> None:
    etag = generar_etag_busqueda("busqueda", 2, "MATCHED")
    assert validar_etag_terminal(
        json.dumps({
            "user_id": "usuario", "search_id": "busqueda", "status": "MATCHED",
            "version": 2, "etag": etag, "dto": {},
        }), "usuario", "busqueda",
    ) is None
    assert validar_etag_terminal(
        json.dumps({"u": "usuario", "s": "MATCHED", "etag": etag}), "usuario", "busqueda",
    ) is None


@pytest.mark.parametrize(("header", "coincide"), [
    (None, False), ("", False), ("*", True), (" \t* ", True),
    ('"actual"', True), ('W/"actual"', True), ('"anterior", W/"actual"', True),
    ('W/"otra,etiqueta",, "actual",', True), ('"con,*,comas"', False),
    ('"*"', False), ('"anterior", *', False), ('"actual", inválido', False),
    ('W/ "actual"', False), ('"actual"\n', False),
])
def test_comparacion_http(header: str | None, coincide: bool) -> None:
    assert coincide_if_none_match(header, 'W/"actual"') is coincide


async def test_activa_reutilizacion_y_current_mantienen_sql_sin_publicar() -> None:
    fila = busqueda_prueba()
    cache = MagicMock(spec=CachePort)
    cache.get.return_value = None
    arnes = Arnes(fila, cache)
    arnes.repo.insertar_busqueda.return_value = fila
    ruta = "/api/v1/player/matchmaking"
    payload = {"deck_id": "deck-fixture", "context": "RANKED"}
    async with cliente_prueba(arnes, fila.user_id) as cliente:
        nueva = await cliente.post(ruta, json=payload)
        assert nueva.status_code == 201 and nueva.json()["search_id"] == fila.id
        arnes.repo.obtener_busqueda_activa_usuario_for_update.return_value = fila
        repetida = await cliente.post(ruta, json=payload)
        assert repetida.status_code == 200 and repetida.json()["search_id"] == fila.id
        actual = await cliente.get(
            f"{ruta}/current", headers={"If-None-Match": repetida.headers["etag"]}
        )
        por_id = await cliente.get(
            f"{ruta}/{fila.id}", headers={"If-None-Match": actual.headers["etag"]}
        )
    assert actual.status_code == por_id.status_code == 304
    assert arnes.repo.refrescar_heartbeat.await_count == 3
    assert arnes.repo.listar_candidatos_skip_locked.await_count == 4
    assert arnes.eventos.count("commit") == 4
    cache.set.assert_not_awaited()


@pytest.mark.parametrize("status", ["MATCHED", "CANCELLED", "EXPIRED"])
async def test_terminal_caliente_y_publicacion_tardia(status: str) -> None:
    fila = busqueda_prueba(status=status)
    cache = InMemoryCacheAdapter()
    arnes = Arnes(fila, cache)
    # El 200 sin condición pasa por el repositorio y reconstruye la entrada.
    frio = await arnes.servicio.consultar_busqueda(fila.user_id, fila.id)
    clave = clave_cache_busqueda(fila.user_id, fila.id)
    payload = await cache.get(clave)
    assert payload is not None and json.loads(payload)["status"] == status
    tardia = arnes.servicio._a_resultado(replace(fila, status="SEARCHING", state_version=1))
    await arnes.servicio._publicar_cache_busqueda(tardia)
    assert await cache.get(clave) == payload
    caliente = await arnes.servicio.consultar_busqueda(fila.user_id, fila.id, frio.etag)
    assert caliente.not_modified and caliente.busqueda is None
    assert arnes.repo.obtener_busqueda_por_id_for_update.await_count == 1


async def test_sin_validador_y_wildcard_comprueban_existencia_en_sql() -> None:
    fila = busqueda_prueba(status="MATCHED")
    cache = MagicMock(spec=CachePort)
    arnes = Arnes(fila, cache)
    assert not (await arnes.servicio.consultar_busqueda(fila.user_id, fila.id)).not_modified
    assert (await arnes.servicio.consultar_busqueda(fila.user_id, fila.id, "*")).not_modified
    arnes.fila = None
    with pytest.raises(BusquedaNoEncontradaError):
        await arnes.servicio.consultar_busqueda(fila.user_id, fila.id, "*")
    cache.get.assert_not_awaited()


@pytest.mark.parametrize("rollback", [False, True])
async def test_cancelar_publica_solo_despues_del_commit(rollback: bool) -> None:
    fila = busqueda_prueba()
    cache = MagicMock(spec=CachePort)
    arnes = Arnes(fila, cache, falla_commit=rollback)

    async def publicar(_key: str, _value: str, ttl_seconds: int) -> None:
        assert arnes.eventos == ["begin", "commit"]
        assert ttl_seconds == 120

    cache.set.side_effect = publicar
    if rollback:
        with pytest.raises(RuntimeError, match="rollback de prueba"):
            await arnes.servicio.cancelar_busqueda(fila.user_id, fila.id)
        assert arnes.eventos == ["begin", "rollback"]
        cache.set.assert_not_awaited()
    else:
        resultado = await arnes.servicio.cancelar_busqueda(fila.user_id, fila.id)
        assert resultado.busqueda is not None and resultado.busqueda.status == "CANCELLED"
        cache.set.assert_awaited_once()


async def test_expiracion_desde_poll_con_validador_activo() -> None:
    activa = busqueda_prueba()
    arnes = Arnes(replace(activa, inactive_seconds=31), InMemoryCacheAdapter())
    vieja = arnes.servicio._a_resultado(activa)
    resultado = await arnes.servicio.consultar_busqueda(activa.user_id, activa.id, vieja.etag)
    assert not resultado.not_modified
    assert resultado.busqueda and resultado.busqueda.status == "EXPIRED"
    arnes.repo.refrescar_heartbeat.assert_not_awaited()
    assert await arnes.cache.get(clave_cache_busqueda(activa.user_id, activa.id)) is not None


def configurar_partida(arnes: Arnes, fila: BusquedaPartida, *, es_bot: bool) -> PartidaCreada:
    partida = PartidaCreada(
        match_id="partida-de-prueba", context=fila.context, status="IN_PROGRESS",
        is_bot_match=es_bot, bet_cubes=4, turn_number=1, turn_duration_seconds=30,
        turn_started_at=fila.created_at, turn_ends_at=fila.last_seen_at, state_version=1,
        participant_user_ids=(fila.user_id,),
    )
    arnes.partidas.iniciar_partida_en_transaccion.return_value = partida
    return partida


async def test_bot_y_recuperacion_de_match_id() -> None:
    fila = busqueda_prueba(elapsed=61)
    arnes = Arnes(fila, InMemoryCacheAdapter())
    partida = configurar_partida(arnes, fila, es_bot=True)
    arnes.bot.construir_participante_bot.return_value = ParticipantePartidaInput(
        seat=2, user_id=None, is_bot=True, deck_id=None,
        card_ids=("bot-fixture",), elo=fila.elo_snapshot,
    )
    ruta = f"/api/v1/player/matchmaking/{fila.id}"
    async with cliente_prueba(arnes, fila.user_id) as cliente:
        resultado = await cliente.post(f"{ruta}/accept-bot")
        recuperada = await cliente.get(ruta)
    assert resultado.status_code == recuperada.status_code == 200
    assert resultado.json()["status"] == "MATCHED"
    assert resultado.json()["match_id"] == recuperada.json()["match_id"] == partida.match_id
    arnes.partidas.registrar_version_cache_post_commit.assert_awaited_once_with(partida)


async def test_etag_ignora_heartbeat_y_detecta_cambios_logicos() -> None:
    fila = busqueda_prueba()
    arnes = Arnes(fila, InMemoryCacheAdapter())
    inicial = arnes.servicio._a_resultado(fila)
    assert inicial.etag.startswith('W/"mm2-')
    for modificada in (
        replace(fila, elapsed_seconds=25), replace(fila, last_seen_at=datetime.now(UTC)),
    ):
        assert arnes.servicio._a_resultado(modificada).etag == inicial.etag
    for modificada in (
        replace(fila, elapsed_seconds=60), replace(fila, state_version=2),
        replace(fila, status="CANCELLED"),
    ):
        assert arnes.servicio._a_resultado(modificada).etag != inicial.etag
    aviso = arnes.servicio._a_resultado(fila, warning_code="ubicaciones", warning_detail="Faltan 2")
    distinto = arnes.servicio._a_resultado(
        fila, warning_code="ubicaciones", warning_detail="Falta 1"
    )
    assert len({inicial.etag, aviso.etag, distinto.etag}) == 3
    configurable = Arnes(fila, InMemoryCacheAdapter(), umbral_bot=30).servicio
    assert configurable._a_resultado(fila).etag != configurable._a_resultado(
        replace(fila, elapsed_seconds=14)
    ).etag


async def test_http_revalidacion_y_aviso(monkeypatch: pytest.MonkeyPatch) -> None:
    fila = busqueda_prueba()
    arnes = Arnes(fila, InMemoryCacheAdapter())
    intento = AsyncMock(side_effect=[
        (fila, None, [], None, None),
        (fila, None, [], None, None),
        (fila, None, [], "ubicaciones_insuficientes", "Falta una ubicación"),
        (fila, None, [], "ubicaciones_insuficientes", "Falta una ubicación"),
        (fila, None, [], None, None),
        (replace(fila, elapsed_seconds=60), None, [], None, None),
    ])
    monkeypatch.setattr(arnes.servicio, "_intentar_emparejar", intento)
    ruta = f"/api/v1/player/matchmaking/{fila.id}"
    async with cliente_prueba(arnes, fila.user_id) as cliente:
        inicial = await cliente.get(ruta)
        poll = await cliente.get(ruta, headers={"If-None-Match": inicial.headers["etag"]})
        aviso = await cliente.get(ruta, headers={"If-None-Match": poll.headers["etag"]})
        persistente = await cliente.get(ruta, headers={"If-None-Match": aviso.headers["etag"]})
        limpio = await cliente.get(ruta, headers={"If-None-Match": persistente.headers["etag"]})
        bot = await cliente.get(ruta, headers={"If-None-Match": limpio.headers["etag"]})
    assert [r.status_code for r in (inicial, poll, aviso, persistente, limpio, bot)] == [
        200, 304, 200, 304, 200, 200,
    ]
    assert poll.content == persistente.content == b""
    assert poll.headers["cache-control"] == "private, no-cache"
    assert poll.headers["etag"] == inicial.headers["etag"]
    assert arnes.repo.refrescar_heartbeat.await_count == intento.await_count == 6
    assert aviso.json()["warning_code"] == "ubicaciones_insuficientes"
    assert limpio.json()["warning_code"] is None
    assert bot.json()["bot_offer_available"] is True


async def test_http_cache_caliente_preserva_autorizacion_y_fallback() -> None:
    fila = busqueda_prueba(status="MATCHED")
    arnes = Arnes(fila, InMemoryCacheAdapter())
    ruta = f"/api/v1/player/matchmaking/{fila.id}"
    clave = clave_cache_busqueda(fila.user_id, fila.id)
    async with cliente_prueba(arnes, fila.user_id) as cliente:
        inicial = await cliente.get(ruta)
        headers = {"If-None-Match": inicial.headers["etag"]}
        hit = await cliente.get(ruta, headers=headers)
        assert hit.status_code == 304 and hit.content == b""
        revocada = await cliente.get(ruta, headers={**headers, "Authorization": "Bearer revocada"})
        assert revocada.status_code == 401
        assert arnes.repo.obtener_busqueda_por_id_for_update.await_count == 1
        await arnes.cache.set(clave, "[]", 120)
        fallback = await cliente.get(ruta, headers={"If-None-Match": '"vieja"'})
        assert fallback.status_code == 200 and fallback.json()["match_id"] == fila.match_id
        assert arnes.repo.obtener_busqueda_por_id_for_update.await_count == 2
    async with cliente_prueba(arnes, "otro-jugador") as ajeno:
        assert (await ajeno.get(ruta, headers=headers)).status_code == 404
        assert (await ajeno.get(ruta, headers={"If-None-Match": "*"})).status_code == 404


@pytest.mark.parametrize("fallo", [
    RedisConnectionError("fallo inyectado"), TimeoutError(),
    UnicodeDecodeError("utf-8", b"\xff", 0, 1, "fixture"),
])
async def test_redis_falla_y_poll_continua_hasta_match(fallo: Exception) -> None:
    cliente_redis = MagicMock(spec=Redis)
    cliente_redis.get = AsyncMock(side_effect=fallo)
    cliente_redis.set = AsyncMock(side_effect=RedisConnectionError("escritura inyectada"))
    cache = RedisCacheAdapter("redis://unused", client=cliente_redis)
    fila = busqueda_prueba()
    rival = busqueda_prueba()
    arnes = Arnes(fila, cache)
    arnes.repo.listar_candidatos_skip_locked.return_value = [rival]
    arnes.repo.bloquear_par_ordenado_por_usuario.return_value = [fila, rival]
    propia_match = replace(fila, status="MATCHED", state_version=2, match_id="partida-de-prueba")
    rival_match = replace(rival, status="MATCHED", state_version=2, match_id="partida-de-prueba")
    arnes.repo.actualizar_estado_busqueda.side_effect = [propia_match, rival_match]
    partida = configurar_partida(arnes, fila, es_bot=False)
    etag = arnes.servicio._a_resultado(fila).etag
    resultado = await arnes.servicio.consultar_busqueda(fila.user_id, fila.id, etag)
    assert resultado.busqueda == propia_match and not resultado.not_modified
    assert arnes.eventos == ["begin", "heartbeat", "commit"]
    arnes.partidas.registrar_version_cache_post_commit.assert_awaited_once_with(partida)
    assert cache.metrics["errors"] == 3


async def test_timeout_de_operacion_y_recuperacion() -> None:
    cliente = MagicMock(spec=Redis)

    async def lenta(_key: str) -> str:
        await asyncio.sleep(60)
        return "tarde"

    cliente.get = AsyncMock(side_effect=lenta)
    cache = RedisCacheAdapter("redis://unused", timeout_seconds=0.01, client=cliente)
    assert await cache.get("fixture") is None
    assert cache.metrics["errors"] == 1
    cliente.get.side_effect = None
    cliente.get.return_value = "recuperado"
    assert await cache.get("fixture") == "recuperado"
    assert cache.metrics["hits"] == 1


async def test_ttl_memoria_y_fabrica(monkeypatch: pytest.MonkeyPatch) -> None:
    ahora = 0.0
    monkeypatch.setattr(memory_module, "time", SimpleNamespace(monotonic=lambda: ahora))
    monkeypatch.setattr(
        cache_module, "get_settings",
        lambda: SimpleNamespace(REDIS_URL=None, CACHE_TIMEOUT_SECONDS=0.15),
    )
    memoria = cache_module.get_cache()
    assert isinstance(memoria, InMemoryCacheAdapter) and cache_module.get_cache() is memoria
    await memoria.set("fixture", "valor", 120)
    ahora = 119.99
    assert await memoria.get("fixture") == "valor"
    ahora = 120
    assert await memoria.get("fixture") is None
    await cache_module.close_cache()
    monkeypatch.setattr(
        cache_module, "get_settings",
        lambda: SimpleNamespace(REDIS_URL="redis://127.0.0.1:6379", CACHE_TIMEOUT_SECONDS=0.15),
    )
    assert isinstance(cache_module.get_cache(), RedisCacheAdapter)
    await cache_module.close_cache()


@pytest.mark.skipif(
    os.environ.get("POKEARENA_MATCHMAKING_REDIS_SMOKE") != "1",
    reason="Requiere opt-in y el Redis declarado en loopback, sin PostgreSQL",
)
async def test_redis_real_compartido_y_ttl() -> None:
    url = "redis://127.0.0.1:6379"
    escritor = RedisCacheAdapter(url)
    lector = RedisCacheAdapter(url)
    fila = busqueda_prueba(status="CANCELLED")
    clave = clave_cache_busqueda(fila.user_id, fila.id)
    async with Redis.from_url(url) as observador:
        try:
            arnes = Arnes(fila, escritor)
            segundo_servicio = Arnes(None, lector)
            inicial = await arnes.servicio.consultar_busqueda(fila.user_id, fila.id)
            assert 115 <= await observador.ttl(clave) <= 120
            caliente = await segundo_servicio.servicio.consultar_busqueda(
                fila.user_id, fila.id, inicial.etag
            )
            assert caliente.not_modified and lector.metrics["hits"] == 1
            segundo_servicio.repo.obtener_busqueda_por_id_for_update.assert_not_awaited()
            await observador.set(clave, b"\xff", ex=120)
            reconstruida = await arnes.servicio.consultar_busqueda(
                fila.user_id, fila.id, inicial.etag
            )
            assert reconstruida.not_modified and reconstruida.busqueda == fila
            assert escritor.metrics["errors"] == 1
            clave_corta = f"{clave}:ttl-fixture"
            await escritor.set(clave_corta, "efimera", 1)
            assert await lector.get(clave_corta) == "efimera"
            async with asyncio.timeout(3):
                while await lector.get(clave_corta) is not None:
                    await asyncio.sleep(0.05)
        finally:
            await lector.close()
            await escritor.close()
