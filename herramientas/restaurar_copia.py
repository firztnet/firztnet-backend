"""Restaura una copia de Central (el ZIP de Ajustes → Copia de seguridad) en una carpeta NUEVA y la comprueba.

    python -m herramientas.restaurar_copia copia.zip carpeta-nueva

Nunca escribe encima de una carpeta con archivos ni toca la base en uso. Solo enseña cuántas filas hay, no su contenido.
"""
import sqlite3
import sys
import zipfile
from pathlib import Path


class CopiaNoValida(Exception):
    pass


def recuento(ruta_db):
    con = sqlite3.connect(ruta_db)
    try:
        tablas = [t for (t,) in con.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
        return {t: con.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0] for t in tablas}
    finally:
        con.close()


def restaurar(ruta_zip, destino):
    destino = Path(destino)
    if destino.exists() and any(destino.iterdir()):
        raise CopiaNoValida(f"La carpeta {destino} no está vacía: elige una nueva")
    try:
        z = zipfile.ZipFile(ruta_zip)
    except (zipfile.BadZipFile, FileNotFoundError) as e:
        raise CopiaNoValida(f"La copia no se puede abrir: {e}") from e
    with z:
        if z.testzip():
            raise CopiaNoValida("La copia está dañada")
        nombres = z.namelist()
        if "base_de_datos.json" in nombres:
            raise CopiaNoValida("Es una copia en JSON (PostgreSQL): este programa solo restaura las de SQLite")
        if "base_de_datos.sql" not in nombres:
            raise CopiaNoValida("La copia no lleva la base de datos")
        for n in nombres:   # un ZIP manipulado no puede escribir fuera de la carpeta
            if n != "base_de_datos.sql" and (n.count("/") != 1 or n.split("/")[0] not in ("fotos", "firmas") or "\\" in n or ".." in n or ":" in n):
                raise CopiaNoValida(f"Archivo inesperado en la copia: {n}")
        destino.mkdir(parents=True, exist_ok=True)
        for sub in ("fotos", "firmas"):
            (destino / sub).mkdir(exist_ok=True)
        base = destino / "central.db"
        con = sqlite3.connect(base)
        try:
            con.executescript(z.read("base_de_datos.sql").decode("utf-8"))
            if con.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise CopiaNoValida("La base restaurada no pasa la comprobación de integridad")
            sueltas = len(con.execute("PRAGMA foreign_key_check").fetchall())
        except sqlite3.Error as e:
            raise CopiaNoValida(f"La base no se puede reconstruir: {e}") from e
        finally:
            con.close()
        archivos = {"fotos": 0, "firmas": 0}
        for n in nombres:
            if "/" in n:
                (destino / n).write_bytes(z.read(n))
                archivos[n.split("/")[0]] += 1
    return {"filas": recuento(base), "archivos": archivos, "referencias_sueltas": sueltas, "base": str(base)}


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    try:
        r = restaurar(sys.argv[1], sys.argv[2])
    except CopiaNoValida as e:
        sys.exit(f"NO SE HA RESTAURADO: {e}")
    print(f"Restaurada en {sys.argv[2]}: {sum(r['filas'].values())} filas en {len(r['filas'])} tablas, {r['archivos']['fotos']} fotos y {r['archivos']['firmas']} firmas. Integridad correcta.")
    if r["referencias_sueltas"]:
        print(f"Aviso: {r['referencias_sueltas']} filas apuntan a otras que ya no existen (venían así en la copia).")
