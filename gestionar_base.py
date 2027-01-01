"""Versiones de la base de datos de Central.

    python gestionar_base.py estado             qué versión tiene y qué falta por aplicar
    python gestionar_base.py subir              aplica lo que falte (también lo hace Central al arrancar)
    python gestionar_base.py bajar 0001         deshace hasta esa versión, si no se pierden datos
    python gestionar_base.py crear "qué cambia" prepara el archivo de un cambio nuevo

Trabaja con la base de DATABASE_URL y con el cerrojo puesto. Antes de subir o bajar hace una copia.
"""
import os
import sys


def main(args):
    if not args or args[0] not in ("estado", "subir", "bajar", "crear") or (args[0] in ("bajar", "crear") and len(args) != 2):
        print(__doc__)
        return 2
    from app import base_datos as bd
    if args[0] == "crear":
        from alembic import command
        from alembic.script import ScriptDirectory
        conf = bd._config(bd.CARPETA)
        n = max(int(r.revision) for r in ScriptDirectory.from_config(conf).walk_revisions()) + 1
        command.revision(conf, message=args[1], rev_id=f"{n:04d}", version_path=str(bd.CARPETA / "versiones"))
        return 0
    if not os.environ.get("DATABASE_URL"):
        print("Falta DATABASE_URL: dime con qué base hay que trabajar.")
        return 2
    from app import create_app, db
    app = create_app(tareas=False)
    url = app.config["SQLALCHEMY_DATABASE_URI"]
    with bd.cerrojo(url):
        if args[0] == "subir":
            bd.poner_al_dia(url, db.metadata)
        elif args[0] == "bajar":
            bd.bajar(url, db.metadata, args[1])
        e = bd.estado(url)
    print("Versión de la base:", e["version"] or "ninguna todavía")
    print("Por aplicar:", "base más nueva que este código" if e["pendientes"] is None else ", ".join(e["pendientes"]) or "nada")
    for f in e["historial"]:
        print("  ", " · ".join(str(x) for x in f if x))
    return 0


if __name__ == "__main__":
    for flujo in (sys.stdout, sys.stderr):
        flujo.reconfigure(encoding="utf-8")
    sys.exit(main(sys.argv[1:]))
