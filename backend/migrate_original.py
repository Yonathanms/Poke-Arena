"""Ejecuta una revisión del corte autorizado de PostgreSQL original."""

import argparse
import sys

from sqlalchemy.exc import SQLAlchemyError

from alembic.util import CommandError
from src.database.postgresql.migracion_original import (
    MigracionOriginalRechazada,
    ejecutar_upgrade_original,
)


def main(argv: list[str] | None = None) -> int:
    """Coordina un avance explícito con diagnósticos sanitizados."""
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--revision", required=True, action="append", metavar="ID_COMPLETO")
    args, extras = parser.parse_known_args(argv)
    if extras or len(args.revision) != 1:
        parser.error("Indique exactamente un ID completo con --revision.")

    try:
        ejecutar_upgrade_original(args.revision[0])
    except MigracionOriginalRechazada as exc:
        print(f"Upgrade original detenido. {exc}", file=sys.stderr)
        return 1
    except (ValueError, SQLAlchemyError, CommandError, OSError, RuntimeError):
        print(
            "Upgrade original detenido. Verifique configuración, revisión y estado SQL.",
            file=sys.stderr,
        )
        return 1
    except Exception:
        # El límite del CLI evita propagar detalles de una conexión o de SQL.
        print("Upgrade original detenido por un fallo inesperado.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
