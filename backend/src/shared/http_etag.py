"""Utilidades HTTP condicionales ETag / If-None-Match / 304 Not Modified (RFC 9110, ADR-003)."""

import re

from fastapi import Response

# Gramática RFC 9110 para parsear ETags en If-None-Match (fuertes "..." o débiles W/"...").
_MIEMBRO_ETAG = re.compile(r'[ \t]*(?:((?:W/)?"[\x21\x23-\x7e\x80-\xff]*")[ \t]*)?(,|\Z)')


def generar_etag(
    prefijo: str,
    recurso_id: str,
    version: int | str,
    sufijo: str | None = None,
    *,
    debil: bool = False,
) -> str:
    """Construye un validador fuerte o débil para la representación versionada."""
    base = f"{prefijo}-{recurso_id}-v{version}"
    if sufijo:
        base = f"{base}-{sufijo}"
    return f'W/"{base}"' if debil else f'"{base}"'


def coincide_if_none_match(header: str | None, etag: str) -> bool:
    """Evalúa si la cabecera If-None-Match coincide con el ETag vigente según RFC 9110."""
    if not header:
        return False
    if header.strip(" \t") == "*":
        return True

    # Según RFC 9110, If-None-Match usa comparación débil (ignora el prefijo "W/").
    # Parsear toda la cabecera con regex evita fallos si una etiqueta contiene comas internas
    # y rechaza encabezados malformados devolviendo False (nunca da un 304 indebido).
    objetivo = etag.removeprefix("W/")
    coincide = False
    posicion = 0
    while posicion < len(header):
        miembro = _MIEMBRO_ETAG.match(header, posicion)
        if miembro is None:
            return False
        etiqueta, separador = miembro.groups()
        if etiqueta and etiqueta.removeprefix("W/") == objetivo:
            coincide = True
        if not separador:
            break
        posicion = miembro.end()
    return coincide


def respuesta_no_modificada(
    etag: str,
    cache_control: str = "private, no-cache",
) -> Response:
    """Devuelve HTTP 304 Not Modified sin cuerpo JSON con ETag y Cache-Control."""
    return Response(
        status_code=304,
        headers={
            "ETag": etag,
            "Cache-Control": cache_control,
        },
    )


construir_etag = generar_etag
coincide_etag = coincide_if_none_match

__all__ = [
    "coincide_etag",
    "coincide_if_none_match",
    "construir_etag",
    "generar_etag",
    "respuesta_no_modificada",
]
