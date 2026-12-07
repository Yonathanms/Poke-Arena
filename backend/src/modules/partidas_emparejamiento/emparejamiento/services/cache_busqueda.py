"""Representación del estado de búsqueda para caché y revalidación HTTP."""

import json
from hashlib import sha256

from src.modules.motor_juego.domain.maquina_estados import EstadoBusqueda
from src.shared.http_etag import generar_etag

from ..domain.emparejamiento_model import BusquedaPartida

# Prefijo versionado ("v2") en Redis: si cambia el formato en el futuro no colisiona con claves
# viejas. Solo se cachean estados terminales porque SEARCHING siempre depende del heartbeat en SQL.
_NAMESPACE_BUSQUEDA_TERMINAL = "mm:v2:terminal"
_ESTADOS_TERMINALES = frozenset({
    EstadoBusqueda.MATCHED,
    EstadoBusqueda.CANCELLED,
    EstadoBusqueda.EXPIRED,
})
_CAMPOS_ENTRADA = {"user_id", "search_id", "status", "version", "etag"}


def clave_cache_busqueda(user_id: str, search_id: str) -> str:
    # Incluye user_id en la clave para aislar por propietario y evitar colisiones entre jugadores.
    return f"{_NAMESPACE_BUSQUEDA_TERMINAL}:u:{user_id}:s:{search_id}"


def generar_etag_busqueda(
    search_id: str,
    version: int,
    estado: str,
    *,
    bot_disponible: bool = False,
    aviso: tuple[str | None, str | None] = (None, None),
    segundos_bot: int | None = None,
) -> str:
    """Valida el estado visible. El reloj de espera se interpola en React."""
    sufijo = f"{estado}-b{int(bot_disponible)}"
    if aviso != (None, None):
        huella = sha256(json.dumps(aviso).encode()).hexdigest()
        sufijo = f"{sufijo}-w{huella}"
    if segundos_bot is not None:
        sufijo = f"{sufijo}-t{segundos_bot}"
    # Usa ETag débil (W/"...") porque el tiempo transcurrido cambia cada segundo en el reloj
    # del frontend, pero el estado semántico de la búsqueda sigue siendo equivalente.
    return generar_etag("mm2", search_id, version, sufijo, debil=True)


def serializar_busqueda_terminal(busqueda: BusquedaPartida, etag: str) -> str | None:
    """Los estados terminales son definitivos en la máquina de estados actual."""
    # Si la búsqueda aún está en SEARCHING devuelve None para NO escribirla en Redis.
    if busqueda.status not in _ESTADOS_TERMINALES:
        return None
    return json.dumps({
        "user_id": busqueda.user_id,
        "search_id": busqueda.id,
        "status": busqueda.status,
        "version": busqueda.state_version,
        "etag": etag,
    })


def validar_etag_terminal(raw: str | None, user_id: str, search_id: str) -> str | None:
    """Una entrada incompatible se trata como miss y se revalida en SQL."""
    # Validación defensiva: si Redis tiene JSON corrupto, esquema distinto, otro dueño o un ETag
    # que no coincide al recomputarlo, descarta la entrada (miss) y cae con seguridad a PostgreSQL.
    if raw is None:
        return None
    try:
        entrada = json.loads(raw)
    except (ValueError, RecursionError):
        return None
    if not isinstance(entrada, dict) or entrada.keys() != _CAMPOS_ENTRADA:
        return None
    if entrada["user_id"] != user_id or entrada["search_id"] != search_id:
        return None

    estado, version = entrada["status"], entrada["version"]
    if not isinstance(estado, str) or estado not in _ESTADOS_TERMINALES:
        return None
    if not isinstance(version, int) or isinstance(version, bool) or version <= 0:
        return None
    esperado = generar_etag_busqueda(search_id, version, estado)
    return esperado if entrada["etag"] == esperado else None
