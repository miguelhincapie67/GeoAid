"""Ordena los reportes guardados por prioridad y arma el Excel para la entidad.

Desde la carpeta backend/ (en Windows):

    .venv\\Scripts\\python -m app.priority
    .venv\\Scripts\\python -m app.priority --salida C:\\ruta\\prioridades.xlsx

El archivo tiene cédulas, teléfonos y datos sensibles: no se publica ni se sube a git.
"""

import argparse
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

from sqlalchemy.exc import OperationalError

from app.config import get_settings
from app.db.database import make_engine, make_session_factory
from app.priority import excel, rules, store


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.priority", description="Excel de prioridades para la entidad.")
    parser.add_argument("--salida", type=Path, help="dónde guardar el Excel (por defecto, en data/priorizacion/)")
    args = parser.parse_args(argv)

    settings = get_settings()
    now = datetime.now(excel.BOGOTA)
    target = args.salida or settings.MEDIA_DIR.parent / "priorizacion" / f"GeoAid_prioridades_{now:%Y-%m-%d_%H%M}.xlsx"
    if target.exists():  # la entidad escribe sus decisiones en el archivo: nunca se pisa
        print(f"Ya existe {target}. Usa otro nombre con --salida.", file=sys.stderr)
        return 1

    engine = make_engine(settings.DATABASE_URL)
    try:
        with make_session_factory(engine)() as db:
            results = [(report, store.save(report)) for report in store.reports_to_rank(db)]
            db.commit()
            target.parent.mkdir(parents=True, exist_ok=True)
            excel.build(results, now).save(target)
    except OperationalError as error:
        print(f"No se pudo leer la base de datos ({error.orig}). Primero corre: alembic upgrade head", file=sys.stderr)
        return 1
    finally:
        engine.dispose()

    for name, wanted in (("Viviendas", False), ("Negocios", True)):
        found = [a for report, a in results if store.is_business(report) is wanted]
        levels = Counter(a.level for a in found if not a.must_call)
        queue = ", ".join(f"{levels[n]} en {rules.LEVELS[n][0]}" for n in rules.LEVELS if levels[n]) or "sin casos en la fila"
        print(f"{name}: {len(found)} ({queue}). Por llamar: {sum(a.must_call for a in found)}")
    print(f"\nExcel: {target}")
    print("Tiene cédulas, teléfonos y datos sensibles: no lo publiques ni lo subas a GitHub.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
