#!/usr/bin/env python3
"""Herramienta para ensamblar arte 5:7 e inyectar N cartas en Poké-Arena.

Superpone de forma inteligente:
1. Fondo degradado elemental + halo atmosférico en la ventana central del marco.
2. Sprite del Pokémon correspondiente a la carpeta del tipo elemental.
3. Marco según la rareza sorteada (`rareza_comun`, `rareza_pococomun`, `rareza_rara`, `rareza_legendario`).
4. Escudo de tipo elemental (`tipo_fuego`, `tipo_agua`, etc.) en la franja superior de la ventana.

Garantiza resolución exacta 700x980 (proporción 5:7, >= 600x840, <= 5 MB),
crea cada carta mediante el caso de uso oficial `CrearCarta` (PostgreSQL + GridFS)
y sincroniza la proyección de lectura `cards_projection` en MongoDB.
"""

from __future__ import annotations

import argparse
import asyncio
import io
import logging
import os
import random
import re
import sys
from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from typing import Any
from uuid import uuid4

from PIL import Image, ImageDraw
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

# Asegurar salida UTF-8 en terminales Windows
if sys.platform == "win32":
    if hasattr(sys.stdout, "buffer"):
        sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "buffer"):
        sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace")

# ==============================================================================
# CONFIGURACIÓN PRINCIPAL (Puedes cambiar CANTIDAD_CARTAS_DEFAULT aquí o por CLI)
# ==============================================================================
CANTIDAD_CARTAS_DEFAULT: int = 25

# Dimensiones 5:7 válidas para US 2.1.1 (mínimo 600x840; 700*7 == 980*5 == 4900)
CARD_WIDTH: int = 700
CARD_HEIGHT: int = 980

ROOT_DIR = Path(__file__).resolve().parent.parent.parent
BACKEND_DIR = ROOT_DIR / "backend"
ASSETS_DIR = ROOT_DIR / "resources" / "image_ensambler"

if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from src.modules.catalogo.gestion_cartas.domain.carta_model import DatosCarta  # noqa: E402
from src.modules.catalogo.gestion_cartas.domain.proyeccion_carta import ProyeccionCarta  # noqa: E402
from src.modules.catalogo.gestion_cartas.ports.creacion_ports import ClaveCreacion  # noqa: E402
from src.modules.catalogo.gestion_cartas.services.cartas_service import (  # noqa: E402
    ActorCreacion,
    CrearCarta,
    ErrorCreacion,
    SolicitudCrearCarta,
    _huella,
)
from src.modules.catalogo.gestion_cartas.services.proyeccion_service import (  # noqa: E402
    _requiere_sincronizacion,
)
from src.shared.config import Settings, get_settings  # noqa: E402


@dataclass(frozen=True, slots=True)
class ConfigRareza:
    """Configuración de rareza, probabilidad matemática, marco y rangos de stats."""

    codigo: str
    etiqueta: str
    probabilidad: float
    archivo_marco: str
    costo_min: int
    costo_max: int
    poder_min: int
    poder_max: int


@dataclass(frozen=True, slots=True)
class ConfigTipo:
    """Configuración del tipo elemental, carpeta de sprites, escudo y paleta de fondo."""

    codigo: str
    etiqueta: str
    carpeta_sprites: str
    archivo_escudo: str
    color_superior: tuple[int, int, int]
    color_medio: tuple[int, int, int]
    color_inferior: tuple[int, int, int]


# Relación de probabilidad matemática decreciente (suma = 1.00):
# Común (55%) > Poco Común (27%) > Rara (13%) > Legendaria (5%)
RAREZAS_CONFIG: tuple[ConfigRareza, ...] = (
    ConfigRareza(
        codigo="COMUN",
        etiqueta="Común",
        probabilidad=0.55,
        archivo_marco="rareza_comun.png",
        costo_min=1,
        costo_max=3,
        poder_min=1,
        poder_max=6,
    ),
    ConfigRareza(
        codigo="POCO_COMUN",
        etiqueta="Poco Común",
        probabilidad=0.27,
        archivo_marco="rareza_pococomun.png",
        costo_min=2,
        costo_max=5,
        poder_min=4,
        poder_max=10,
    ),
    ConfigRareza(
        codigo="RARA",
        etiqueta="Rara",
        probabilidad=0.13,
        archivo_marco="rareza_rara.png",
        costo_min=4,
        costo_max=7,
        poder_min=8,
        poder_max=15,
    ),
    ConfigRareza(
        codigo="LEGENDARIA",
        etiqueta="Legendaria",
        probabilidad=0.05,
        archivo_marco="rareza_legendario.png",
        costo_min=6,
        costo_max=10,
        poder_min=14,
        poder_max=20,
    ),
)

TIPOS_CONFIG: dict[str, ConfigTipo] = {
    "FUE": ConfigTipo(
        codigo="FUE",
        etiqueta="Fuego",
        carpeta_sprites="fuego",
        archivo_escudo="tipo_fuego.png",
        color_superior=(135, 20, 24),
        color_medio=(228, 87, 25),
        color_inferior=(255, 206, 52),
    ),
    "AGU": ConfigTipo(
        codigo="AGU",
        etiqueta="Agua",
        carpeta_sprites="agua",
        archivo_escudo="tipo_agua.png",
        color_superior=(15, 52, 110),
        color_medio=(18, 137, 195),
        color_inferior=(138, 228, 245),
    ),
    "PLA": ConfigTipo(
        codigo="PLA",
        etiqueta="Planta",
        carpeta_sprites="planta",
        archivo_escudo="tipo_planta.png",
        color_superior=(20, 82, 48),
        color_medio=(58, 162, 95),
        color_inferior=(215, 247, 116),
    ),
    "ELE": ConfigTipo(
        codigo="ELE",
        etiqueta="Eléctrico",
        carpeta_sprites="electrico",
        archivo_escudo="tipo_electrico.png",
        color_superior=(48, 42, 128),
        color_medio=(176, 112, 38),
        color_inferior=(255, 232, 36),
    ),
    "PSI": ConfigTipo(
        codigo="PSI",
        etiqueta="Psíquico",
        carpeta_sprites="psiquico",
        archivo_escudo="tipo_psiquico.png",
        color_superior=(123, 31, 162),
        color_medio=(194, 100, 140),
        color_inferior=(255, 213, 46),
    ),
    "LUC": ConfigTipo(
        codigo="LUC",
        etiqueta="Lucha",
        carpeta_sprites="lucha",
        archivo_escudo="tipo_lucha.png",
        color_superior=(96, 40, 20),
        color_medio=(192, 88, 38),
        color_inferior=(248, 198, 78),
    ),
}


def formatear_nombre_pokemon(ruta_sprite: Path) -> str:
    """Extrae un nombre limpio y legible a partir del archivo de sprite."""
    base = ruta_sprite.stem
    # Remover sufijos técnicos como _HOME, _hembra, _macho
    base = re.sub(r"_HOME(?:_hembra|_macho)?$", "", base, flags=re.IGNORECASE)
    base = re.sub(r"_(?:hembra|macho)$", "", base, flags=re.IGNORECASE)
    nombre = base.replace("_", " ").strip()
    return nombre[:100] if nombre else "Pokémon Misterioso"


def sortear_rareza(rng: random.Random) -> ConfigRareza:
    """Selecciona una rareza respetando la distribución de probabilidad matemática."""
    pesos = [r.probabilidad for r in RAREZAS_CONFIG]
    return rng.choices(RAREZAS_CONFIG, weights=pesos, k=1)[0]


def _detectar_ventana_transparente(marco: Image.Image) -> tuple[int, int, int, int]:
    """Detecta los bordes internos de la ventana transparente del marco."""
    w, h = marco.size
    cx, cy = w // 2, int(h * 0.40)
    izquierda, derecha, arriba, abajo = cx, cx, cy, cy
    while izquierda > 0 and marco.getpixel((izquierda, cy))[3] < 200:
        izquierda -= 1
    while derecha < w - 1 and marco.getpixel((derecha, cy))[3] < 200:
        derecha += 1
    while arriba > 0 and marco.getpixel((cx, arriba))[3] < 200:
        arriba -= 1
    while abajo < h - 1 and marco.getpixel((cx, abajo))[3] < 200:
        abajo += 1
    return izquierda, arriba, derecha, abajo


def _generar_fondo_ventana(
    ancho: int,
    alto: int,
    tipo_cfg: ConfigTipo,
    variacion: int,
) -> Image.Image:
    """Crea el fondo degradado vertical con matiz atmosférico para la ventana."""
    fondo = Image.new("RGBA", (ancho, alto))
    draw = ImageDraw.Draw(fondo)

    # Pequeño desplazamiento cromático determinista por carta para que cada binario sea único
    delta = (variacion % 11) - 5

    def ajustar(c: tuple[int, int, int]) -> tuple[int, int, int]:
        return (
            max(0, min(255, c[0] + delta)),
            max(0, min(255, c[1] - delta)),
            max(0, min(255, c[2] + (delta // 2))),
        )

    sup = ajustar(tipo_cfg.color_superior)
    med = ajustar(tipo_cfg.color_medio)
    inf = ajustar(tipo_cfg.color_inferior)

    punto_medio = 0.55
    for y in range(alto):
        ratio = y / max(1, alto - 1)
        if ratio < punto_medio:
            u = ratio / punto_medio
            r = int(sup[0] * (1 - u) + med[0] * u)
            g = int(sup[1] * (1 - u) + med[1] * u)
            b = int(sup[2] * (1 - u) + med[2] * u)
        else:
            u = (ratio - punto_medio) / (1.0 - punto_medio)
            r = int(med[0] * (1 - u) + inf[0] * u)
            g = int(med[1] * (1 - u) + inf[1] * u)
            b = int(med[2] * (1 - u) + inf[2] * u)
        draw.line([(0, y), (ancho, y)], fill=(r, g, b, 255))

    return fondo


class EnsambladorCartas:
    """Ensambla en memoria las capas gráficas de una carta en proporción 5:7."""

    def __init__(self, assets_dir: Path = ASSETS_DIR) -> None:
        self._assets_dir = assets_dir
        self._marcos_cache: dict[str, tuple[Image.Image, tuple[int, int, int, int]]] = {}
        self._escudos_cache: dict[str, Image.Image] = {}

    def _obtener_marco(self, nombre_archivo: str) -> tuple[Image.Image, tuple[int, int, int, int]]:
        if nombre_archivo not in self._marcos_cache:
            ruta = self._assets_dir / "marco" / nombre_archivo
            with Image.open(ruta) as img:
                marco = img.convert("RGBA").resize(
                    (CARD_WIDTH, CARD_HEIGHT),
                    Image.Resampling.LANCZOS,
                )
            ventana = _detectar_ventana_transparente(marco)
            self._marcos_cache[nombre_archivo] = (marco, ventana)
        return self._marcos_cache[nombre_archivo]

    def _obtener_escudo(self, nombre_archivo: str) -> Image.Image:
        if nombre_archivo not in self._escudos_cache:
            ruta = self._assets_dir / "tipo" / nombre_archivo
            with Image.open(ruta) as img:
                escudo = img.convert("RGBA")
            bbox = escudo.getbbox()
            if bbox:
                escudo = escudo.crop(bbox)
            ancho_objetivo = int(CARD_WIDTH * 0.165)
            alto_objetivo = max(1, int(escudo.height * (ancho_objetivo / escudo.width)))
            self._escudos_cache[nombre_archivo] = escudo.resize(
                (ancho_objetivo, alto_objetivo),
                Image.Resampling.LANCZOS,
            )
        return self._escudos_cache[nombre_archivo]

    def ensamblar_png(
        self,
        tipo_cfg: ConfigTipo,
        rareza_cfg: ConfigRareza,
        ruta_sprite: Path,
        semilla_unica: int,
    ) -> bytes:
        """Superpone fondo + Pokémon + marco de rareza + escudo de tipo y devuelve bytes PNG."""
        marco, (izq, arr, der, aba) = self._obtener_marco(rareza_cfg.archivo_marco)
        escudo = self._obtener_escudo(tipo_cfg.archivo_escudo)

        # Expandimos ligeramente la ventana para que quede cubierta bajo el bisel del marco
        margen = 12
        wl = max(0, izq - margen)
        wt = max(0, arr - margen)
        wr = min(CARD_WIDTH, der + margen)
        wb = min(CARD_HEIGHT, aba + margen)
        ww, wh = wr - wl, wb - wt

        # 1. Capa de fondo degradado dentro de la ventana
        ventana_canvas = _generar_fondo_ventana(ww, wh, tipo_cfg, semilla_unica)

        # 2. Capa del Pokémon centrada y ajustada a la ventana
        with Image.open(ruta_sprite) as sprite_raw:
            sprite_raw.seek(0)
            sprite = sprite_raw.convert("RGBA")
        sbbox = sprite.getbbox()
        if sbbox:
            sprite = sprite.crop(sbbox)

        escala = min((ww * 0.95) / max(1, sprite.width), (wh * 0.98) / max(1, sprite.height))
        sw = max(1, int(sprite.width * escala))
        sh = max(1, int(sprite.height * escala))
        sprite_redimensionado = sprite.resize((sw, sh), Image.Resampling.LANCZOS)

        sx = (ww - sw) // 2
        sy = max(0, wh - sh + int(margen * 0.4))
        ventana_canvas.alpha_composite(sprite_redimensionado, (sx, sy))

        # 3. Lienzo 5:7 principal: ventana + marco superpuesto
        lienzo = Image.new("RGBA", (CARD_WIDTH, CARD_HEIGHT), (0, 0, 0, 0))
        lienzo.alpha_composite(ventana_canvas, (wl, wt))
        lienzo.alpha_composite(marco, (0, 0))

        # 4. Escudo de tipo elemental centrado en la barra superior de la ventana
        bx = (CARD_WIDTH - escudo.width) // 2
        by = arr - int(escudo.height * 0.55)
        lienzo.alpha_composite(escudo, (bx, max(0, by)))

        salida = BytesIO()
        lienzo.save(salida, format="PNG", compress_level=6)
        return salida.getvalue()


class ErrorGenerador(RuntimeError):
    """Diagnóstico controlado que puede mostrarse al operador."""


@dataclass(frozen=True, slots=True)
class Opciones:
    cantidad: int
    rareza: str | None
    semilla: int | None
    lote: str
    confirmacion_original: bool
    verificar: bool
    preview_dir: Path | None

    @property
    def prefijo(self) -> str:
        return f"seed-card:{self.lote}:"


def validar_destino(ajustes: Settings, *, confirmar_original: bool) -> None:
    ajustes.verificar_destinos("api")
    if (ajustes.ORIGINAL_RUNTIME == "api") != confirmar_original:
        raise ErrorGenerador("El destino original exige ORIGINAL_RUNTIME=api y --confirm-original.")


async def preparar_lote(
    opciones: Opciones, habilidades: list[str], ensamblador: EnsambladorCartas,
) -> list[SolicitudCrearCarta]:
    """Firma el plan completo antes de operar, incluso si el lote quedó incompleto."""
    if not habilidades:
        raise ErrorGenerador("El catálogo no tiene habilidades disponibles.")
    rng = random.Random(opciones.semilla if opciones.semilla is not None else opciones.lote)
    fija = next((r for r in RAREZAS_CONFIG if r.codigo == opciones.rareza), None)
    sprites_por_tipo: dict[str, list[Path]] = {}
    for tipo, config in TIPOS_CONFIG.items():
        carpeta = ASSETS_DIR / config.carpeta_sprites
        sprites = sorted(
            p for p in carpeta.iterdir()
            if p.is_file() and p.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp", ".gif"}
        )
        if not sprites:
            raise ErrorGenerador("Faltan sprites de uno o más tipos elementales.")
        rng.shuffle(sprites)
        sprites_por_tipo[tipo] = sprites

    cursores = dict.fromkeys(sprites_por_tipo, 0)
    tipos = tuple(TIPOS_CONFIG)
    materiales: list[tuple[DatosCarta, bytes]] = []
    firma = sha256(f"v1:{opciones.cantidad}:{opciones.rareza}:{opciones.semilla}".encode())
    for indice in range(1, opciones.cantidad + 1):
        tipo = rng.choice(tipos)
        rareza = fija if fija is not None else sortear_rareza(rng)
        sprites = sprites_por_tipo[tipo]
        sprite = sprites[cursores[tipo] % len(sprites)]
        cursores[tipo] += 1
        datos = DatosCarta(
            nombre=f"SEED-{opciones.lote}--{indice:03d} {formatear_nombre_pokemon(sprite)}"[:100],
            costo=rng.randint(rareza.costo_min, rareza.costo_max),
            poder=rng.randint(rareza.poder_min, rareza.poder_max),
            tipo=tipo,
            rareza=rareza.codigo,
            habilidad=rng.choice(habilidades),
        ).normalizados()
        png = await asyncio.to_thread(
            ensamblador.ensamblar_png, TIPOS_CONFIG[tipo], rareza,
            sprite, indice * 1000 + rng.randint(1, 999),
        )
        firma.update(_huella(datos, png).encode())
        materiales.append((datos, png))

    prefijo = f"{opciones.prefijo}v1:{firma.hexdigest()}:"
    return [
        SolicitudCrearCarta(f"{prefijo}{indice}", datos, png)
        for indice, (datos, png) in enumerate(materiales, start=1)
    ]


async def leer_lote(
    conexion: AsyncConnection, prefijo: str, actor: ActorCreacion,
) -> list[dict[str, Any]]:
    filas = await conexion.execute(
        text("""
            SELECT r.actor_id, r.idempotency_key, r.request_hash, r.response_status,
                   c.id, c.code, c.name, c.version, c.card_type, c.rarity, c.cost,
                   c.power, c.ability_id, a.code AS ability_code, a.name AS ability_name,
                   c.image_id, i.state AS image_status
            FROM public.shared_idempotency_records r
            LEFT JOIN public.catalog_cards c ON c.id = r.resource_id
            LEFT JOIN public.catalog_abilities a ON a.id = c.ability_id
            LEFT JOIN public.catalog_card_images i ON i.id = c.image_id
            WHERE r.operation = :operacion AND starts_with(r.idempotency_key, :prefijo)
        """),
        {"operacion": ClaveCreacion(actor.id, prefijo).operacion, "prefijo": prefijo},
    )
    return [dict(fila) for fila in filas.mappings()]


def comprobar_compatibilidad(
    registros: list[dict[str, Any]], plan: list[SolicitudCrearCarta], actor: ActorCreacion,
) -> None:
    huellas = {c.clave_idempotencia: _huella(c.datos, c.original) for c in plan}
    if any(
        r["actor_id"] != actor.id
        or huellas.get(r["idempotency_key"]) != r["request_hash"]
        for r in registros
    ):
        raise ErrorGenerador("Lote incompatible: use la cuenta y el plan originales u otro --batch.")


def verificar_lote(
    registros: list[dict[str, Any]], plan: list[SolicitudCrearCarta],
    proyecciones: dict[str, dict[str, Any]],
) -> list[str]:
    """Cruza cada reserva confirmada con su carta, imagen SQL READY y snapshot MongoDB."""
    por_clave = {r["idempotency_key"]: r for r in registros}
    verificados = []
    for indice, carta in enumerate(plan, start=1):
        fila = por_clave.get(carta.clave_idempotencia)
        if not fila or fila["response_status"] != 201 or not fila["id"] or not fila["image_id"]:
            raise ErrorGenerador(f"Carta {indice}: falta confirmación SQL o imagen READY.")
        datos = carta.datos
        if (
            fila["name"], fila["card_type"], fila["rarity"], fila["cost"], fila["power"],
            fila["ability_code"], fila["image_status"],
        ) != (
            datos.nombre, datos.tipo, datos.rareza, datos.costo, datos.poder, datos.habilidad, "READY",
        ):
            raise ErrorGenerador(f"Carta {indice}: los datos SQL o el estado de imagen difieren.")
        campos = {
            k: v for k, v in fila.items()
            if k not in {"actor_id", "idempotency_key", "response_status", "request_hash", "version"}
        }
        esperado = ProyeccionCarta(fila["id"], fila["version"], campos)
        if _requiere_sincronizacion(esperado, proyecciones.get(esperado.id)):
            raise ErrorGenerador(f"Carta {indice}: la proyección MongoDB falta o difiere de SQL.")
        verificados.append(fila["code"])
    if len(set(verificados)) != len(plan):
        raise ErrorGenerador("El lote no tiene una carta distinta por posición.")
    return verificados


async def aplicar_lote(
    plan: list[SolicitudCrearCarta], servicio: CrearCarta, actor: ActorCreacion,
    preview_dir: Path | None,
) -> tuple[int, int]:
    nuevas = repetidas = 0
    for indice, carta in enumerate(plan, start=1):
        try:
            resultado = await servicio.ejecutar(actor, carta)
        except ErrorCreacion as exc:
            raise ErrorGenerador(
                f"Carta {indice}: {exc.tipo.value}. Progreso confirmado en esta ejecución: "
                f"{nuevas} nuevas, {repetidas} recuperadas. Reintente con el mismo lote."
            ) from None
        repetidas += int(resultado.repetida)
        nuevas += int(not resultado.repetida)
        if preview_dir is not None:
            (preview_dir / f"{resultado.codigo}.png").write_bytes(carta.original)
    return nuevas, repetidas


async def generar_e_inyectar_cartas(opciones: Opciones, token: str) -> int:
    ajustes = get_settings()
    validar_destino(ajustes, confirmar_original=opciones.confirmacion_original)
    from src.database.mongodb.connection import (
        close_mongo_connection,
        get_mongo_db,
        verificar_mongo_original,
    )
    from src.database.postgresql.connection import engine
    from src.database.postgresql.destino_original import IDENTIDAD_SQL, destino_original_activo
    from src.database.postgresql.revisiones import REVISION_TIPO_CUENTA, REVISIONES_CARTAS
    from src.modules.catalogo.catalogo_module import (
        componer_reconciliador_cartas,
        crear_servicio_crear_carta,
        listar_habilidades,
    )
    from src.modules.identidad.identidad_module import requerir_administrador

    try:
        async with engine.begin() as conexion:
            await conexion.execute(text("SET TRANSACTION ISOLATION LEVEL READ COMMITTED, READ ONLY"))
            identidad = tuple((await conexion.execute(IDENTIDAD_SQL)).one())
            original = opciones.confirmacion_original
            permitido = (
                destino_original_activo(identidad, "api") if original
                else identidad[0].startswith("pokearena_alembic_") and not any(identidad[3:])
            )
            if not permitido:
                raise ErrorGenerador("La identidad SQL del destino no está autorizada.")
            revisiones = {REVISION_TIPO_CUENTA} if original else REVISIONES_CARTAS
            revision = await conexion.scalar(text("SELECT version_num FROM public.alembic_version"))
            if revision not in revisiones:
                raise ErrorGenerador("La revisión aplicada del destino no está autorizada.")
            if original:
                await verificar_mongo_original("api")

            # Usa la misma dependencia que POST /content/cards. El ID es parte de la idempotencia.
            actor = ActorCreacion(await requerir_administrador(token=token))
            # Coordina el nombre de lote entre operadores, además del lock por carta del servicio.
            if not await conexion.scalar(
                text("SELECT pg_try_advisory_xact_lock(hashtextextended(:lote, 0))"),
                {"lote": f"pokearena:{opciones.prefijo}"},
            ):
                raise ErrorGenerador("Otra ejecución usa el mismo lote. Reintente más tarde.")
            habilidades = [codigo for codigo, _ in await listar_habilidades()]
            plan = await preparar_lote(opciones, habilidades, EnsambladorCartas(ASSETS_DIR))
            registros = await leer_lote(conexion, opciones.prefijo, actor)
            comprobar_compatibilidad(registros, plan, actor)

            if not opciones.verificar:
                if opciones.preview_dir is not None:
                    opciones.preview_dir.mkdir(parents=True, exist_ok=True)
                nuevas, repetidas = await aplicar_lote(
                    plan, crear_servicio_crear_carta(), actor, opciones.preview_dir,
                )
                print(f"Creación confirmada: {nuevas} nuevas, {repetidas} recuperadas.")
                await componer_reconciliador_cartas().conciliar()
                registros = await leer_lote(conexion, opciones.prefijo, actor)
                comprobar_compatibilidad(registros, plan, actor)
            ids = [r["id"] for r in registros if r["id"]]
            proyecciones = {
                doc["_id"]: doc
                async for doc in get_mongo_db()["cards_projection"].find({"_id": {"$in": ids}})
            }
            codigos = verificar_lote(registros, plan, proyecciones)
            print(f"Lote {opciones.lote}: {len(codigos)} SQL READY y proyectadas en MongoDB.")
            print(f"Códigos: {', '.join(codigos)}")
            return 0
    finally:
        try:
            await close_mongo_connection()
        finally:
            await engine.dispose()


def argumentos(argv: list[str] | None = None) -> Opciones:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("cantidad", nargs="?", type=int)
    parser.add_argument("-n", "--count", type=int)
    parser.add_argument("--seed", type=int)
    parser.add_argument("--rarity", choices=[r.codigo for r in RAREZAS_CONFIG])
    parser.add_argument("--batch", help="Identificador estable de hasta 32 caracteres ASCII.")
    parser.add_argument("--confirm-original", action="store_true")
    parser.add_argument("--verify-only", action="store_true", help="Comprueba el lote sin crearlo.")
    parser.add_argument("--preview-dir", type=Path)
    args = parser.parse_args(argv)
    if args.cantidad is not None and args.count is not None:
        parser.error("Use la cantidad posicional o --count.")
    cantidad = args.count if args.count is not None else args.cantidad
    if cantidad is not None and cantidad < 1:
        parser.error("La cantidad debe ser mayor o igual a 1.")
    if (args.confirm_original or args.verify_only) and not args.batch:
        parser.error("El modo original y --verify-only requieren --batch.")
    if args.batch is not None and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,31}", args.batch):
        parser.error("--batch debe contener entre 1 y 32 letras ASCII, dígitos, guiones o guiones bajos.")
    if args.verify_only and args.preview_dir is not None:
        parser.error("--verify-only no admite --preview-dir.")
    return Opciones(
        cantidad or CANTIDAD_CARTAS_DEFAULT, args.rarity, args.seed,
        args.batch or uuid4().hex, args.confirm_original, args.verify_only, args.preview_dir,
    )


def main(argv: list[str] | None = None) -> int:
    opciones = argumentos(argv)
    token = os.environ.get("POKEARENA_ADMIN_BEARER", "")
    if not token:
        print("[ERROR] Configure POKEARENA_ADMIN_BEARER con una sesión administrativa vigente.")
        return 1

    print(f"Lote {opciones.lote}. Plan: {opciones.cantidad} cartas, rareza {opciones.rareza or 'sorteada'}.")
    nivel_anterior = logging.root.manager.disable
    logging.disable(logging.CRITICAL)
    try:
        return asyncio.run(generar_e_inyectar_cartas(opciones, token))
    except KeyboardInterrupt:
        print("[INFO] Operación cancelada. Consulte o reintente con los mismos argumentos.")
        return 130
    except ErrorGenerador as exc:
        print(f"[ERROR] {exc}")
    except Exception:
        print("[ERROR] Operación detenida. Revise sesión, destino, permisos y estado del lote.")
    finally:
        logging.disable(nivel_anterior)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
