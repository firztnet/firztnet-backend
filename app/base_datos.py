"""Versiones de la base de datos (Alembic), con las protecciones que necesita Central:

· Un solo arranque a la vez: un cerrojo que se suelta solo aunque el proceso se caiga.
· Copia comprobada antes de cada cambio.
· Todo o nada: si una migración falla, la base queda como estaba.
· Registro en «esquema_historial»: qué se aplicó, cuándo, con qué copia y la huella del archivo.
· Si falla pero la base anterior le sirve a este código, Central arranca igual y avisa. Por eso cada cambio de la
  base se publica antes que el código que lo usa.

La base es SQLite (requirements.txt no lleva el conector de PostgreSQL). Uso a mano: python gestionar_base.py
"""
import hashlib
import os
import shutil
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.engine import make_url
from sqlalchemy.pool import NullPool

CARPETA = Path(__file__).resolve().parent.parent / "migraciones"
COPIAS_A_GUARDAR = 5
ESPERA_CERROJO = 120  # segundos


class ErrorBase(RuntimeError):
    """La base no se ha podido poner al día y este código no puede trabajar con ella."""


def _ahora():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def ruta_sqlite(url):
    u = make_url(url)
    if u.get_backend_name() != "sqlite" or not u.database or u.database == ":memory:":
        raise ErrorBase("Las versiones de la base solo están preparadas para un archivo SQLite")
    return Path(u.database)


@contextmanager
def cerrojo(url, espera=ESPERA_CERROJO):
    """Un solo proceso a la vez. Es un archivo SQLite aparte: si el proceso muere, el sistema lo suelta solo."""
    ruta = ruta_sqlite(url)
    ruta.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(f"{ruta}.cerrojo", timeout=espera, isolation_level=None)
    try:
        try:
            con.execute("BEGIN EXCLUSIVE")
        except sqlite3.OperationalError as e:
            raise ErrorBase(f"Otro proceso lleva más de {espera} segundos preparando la base") from e
        yield
    finally:
        con.close()


def _motor(url):
    """Conexión solo para migrar. El controlador de SQLite confirma por su cuenta: aquí se le quita esa costumbre,
    para que crear tablas, añadir columnas y mover datos sea una única operación."""
    motor = create_engine(url, poolclass=NullPool, connect_args={"timeout": 60})

    @event.listens_for(motor, "connect")
    def _sin_confirmar_solo(con, _):
        con.isolation_level = None

    @event.listens_for(motor, "begin")
    def _reservar(con):
        con.exec_driver_sql("BEGIN IMMEDIATE")
    return motor


def _config(carpeta, con=None, modelos=None):
    c = Config()
    c.set_main_option("script_location", str(carpeta).replace("%", "%%"))
    c.set_main_option("version_locations", str(Path(carpeta) / "versiones").replace("%", "%%"))
    c.set_main_option("path_separator", "newline")
    c.attributes.update(conexion=con, modelos=modelos)
    return c


def _huella(revision):
    return hashlib.sha256(Path(revision.path).read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def _version(con):
    return MigrationContext.configure(con).get_current_revision()


def _pendientes(guion, actual):
    """De la más antigua a la más nueva. None si la base es de una versión más nueva que este código."""
    todas = list(reversed(list(guion.walk_revisions())))
    if actual is None:
        return todas
    ids = [r.revision for r in todas]
    return todas[ids.index(actual) + 1:] if actual in ids else None


def falta_para_el_codigo(con, modelos):
    """Tablas y columnas que este código usa y la base no tiene. Lo que sobre no molesta."""
    ins, falta = inspect(con), []
    tablas = set(ins.get_table_names())
    for t in modelos.sorted_tables:
        if t.name not in tablas:
            falta.append(t.name)
            continue
        hay = {c["name"] for c in ins.get_columns(t.name)}
        falta += [f"{t.name}.{c.name}" for c in t.columns if c.name not in hay]
    return falta


def _historial(con):
    con.execute(text("CREATE TABLE IF NOT EXISTS esquema_historial (id INTEGER PRIMARY KEY, revision VARCHAR(32) NOT NULL, accion VARCHAR(10) NOT NULL, "
                     "resultado VARCHAR(10) NOT NULL, huella VARCHAR(64), fecha VARCHAR(20) NOT NULL, codigo VARCHAR(40), copia VARCHAR(200), detalle TEXT)"))


def _anotar(con, revision, accion, resultado, huella=None, copia=None, detalle=None):
    _historial(con)
    con.execute(text("INSERT INTO esquema_historial (revision, accion, resultado, huella, fecha, codigo, copia, detalle) VALUES (:r, :a, :s, :h, :f, :c, :k, :d)"),
                {"r": revision, "a": accion, "s": resultado, "h": huella, "f": _ahora(),
                 "c": (os.environ.get("RAILWAY_GIT_COMMIT_SHA") or "local")[:40], "k": copia, "d": detalle})


def copia_previa(url, etiqueta):
    """Copia de la base entera junto a la original, comprobada. Devuelve su nombre, o None si aún no hay base."""
    ruta = ruta_sqlite(url)
    if not ruta.exists() or ruta.stat().st_size == 0:
        return None
    carpeta = ruta.parent / "copias-antes-de-migrar"
    carpeta.mkdir(exist_ok=True)
    if shutil.disk_usage(carpeta).free < ruta.stat().st_size * 2:
        raise ErrorBase("No hay espacio en el disco para la copia previa: no se toca la base")
    destino = carpeta / f"{ruta.stem}-antes-de-{etiqueta}-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S-%f')}.db"
    origen, copia = sqlite3.connect(ruta, timeout=60), sqlite3.connect(destino)
    try:
        origen.backup(copia)
        if copia.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise ErrorBase("La copia previa no ha salido bien: no se toca la base")
    finally:
        origen.close()
        copia.close()
    for vieja in sorted(carpeta.glob(f"{ruta.stem}-antes-de-*.db"), key=lambda p: p.stat().st_mtime)[:-COPIAS_A_GUARDAR]:
        vieja.unlink()
    return destino.name


def _avisar(mensaje):
    print("Base de datos:", mensaje, flush=True)
    from app.notificaciones import enviar_telegram
    try:
        enviar_telegram(f"⚠️ Base de datos de Central: {mensaje}")
    except Exception:  # noqa: BLE001  (no poder avisar no cambia nada)
        pass


def poner_al_dia(url, modelos, carpeta=CARPETA):
    """Aplica lo que falte, de una en una. Hay que llamarla con el cerrojo cogido."""
    guion = ScriptDirectory.from_config(_config(carpeta))
    motor = _motor(url)
    error = None
    try:
        with motor.connect() as con:
            pendientes = _pendientes(guion, _version(con))
        if pendientes is None:
            _avisar("es de una versión más nueva que este código. No se cambia nada.")
        for r in pendientes or []:
            copia = None
            try:
                copia = copia_previa(url, r.revision)
                with motor.begin() as con:
                    command.upgrade(_config(carpeta, con, modelos), r.revision)
                    _anotar(con, r.revision, "subir", "aplicada", _huella(r), copia)
            except Exception as e:  # noqa: BLE001
                error = f"la migración {r.revision} ha fallado y se ha deshecho entera: {type(e).__name__}: {e}"[:600]
                try:
                    with motor.begin() as con:
                        _anotar(con, r.revision, "subir", "fallida", _huella(r), copia, error)
                except Exception:  # noqa: BLE001  (p. ej. disco lleno: el aviso sale igual)
                    pass
                break
        with motor.connect() as con:
            falta = falta_para_el_codigo(con, modelos)
            cambiados = _archivos_cambiados(con, guion)
        if cambiados:
            _avisar("se ha editado una migración que ya estaba aplicada (" + ", ".join(cambiados) + "). Eso no cambia la base: haz una nueva.")
        if falta:
            raise ErrorBase((error or "la base no está completa") + ". Le falta: " + ", ".join(falta[:10]))
        if error:
            _avisar(error + ". Central sigue funcionando con la base anterior.")
        return error is None
    finally:
        motor.dispose()


def _archivos_cambiados(con, guion):
    if "esquema_historial" not in inspect(con).get_table_names():
        return []
    aplicadas = dict(con.execute(text("SELECT revision, huella FROM esquema_historial WHERE accion = 'subir' AND resultado = 'aplicada' ORDER BY id")).all())
    return [r.revision for r in guion.walk_revisions() if r.revision in aplicadas and aplicadas[r.revision] != _huella(r)]


def bajar(url, modelos, revision, carpeta=CARPETA):
    """Deshace hasta «revision», con copia previa y en una sola operación. Cada migración se niega si perdería datos."""
    motor = _motor(url)
    try:
        copia = copia_previa(url, f"volver-a-{revision}")
        with motor.begin() as con:
            command.downgrade(_config(carpeta, con, modelos), revision)
            _anotar(con, revision, "bajar", "aplicada", None, copia)
    finally:
        motor.dispose()


def exigir_sin_datos(con, tabla, columna=None):
    """Para usar en downgrade(): si lo que se va a quitar ya tiene datos, no se quita."""
    filtro = f' WHERE "{columna}" IS NOT NULL' if columna else ""
    if con.execute(text(f'SELECT COUNT(*) FROM "{tabla}"{filtro}')).scalar():
        raise RuntimeError(f"«{tabla}{'.' + columna if columna else ''}» ya tiene datos: no se quita. Vuelve al código anterior, que la ignora")


def estado(url, carpeta=CARPETA):
    guion = ScriptDirectory.from_config(_config(carpeta))
    motor = _motor(url)
    try:
        with motor.connect() as con:
            actual = _version(con)
            filas = []
            if "esquema_historial" in inspect(con).get_table_names():
                filas = [tuple(f) for f in con.execute(text("SELECT fecha, revision, accion, resultado, copia, detalle FROM esquema_historial ORDER BY id"))]
        p = _pendientes(guion, actual)
        return {"version": actual, "pendientes": None if p is None else [r.revision for r in p], "historial": filas}
    finally:
        motor.dispose()
