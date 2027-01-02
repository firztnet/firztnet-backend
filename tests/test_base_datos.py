import os
import shutil
import sqlite3
import subprocess
import sys

import pytest
from sqlalchemy import Column, Integer, MetaData, String, Table, create_engine, text

from app import base_datos as bd
from app import db
from herramientas.entorno import RAIZ

NUEVA = '''"""prueba"""
import sqlalchemy as sa
from alembic import op
from app.base_datos import exigir_sin_datos
revision = "{rev}"
down_revision = "{antes}"
branch_labels = depends_on = None
def upgrade():
{subir}
def downgrade():
{bajar}
'''
ULTIMA = max(p.name[:4] for p in (bd.CARPETA / "versiones").glob("0*.py"))
NUEVA_REV = "9001"   # inventada, para que no choque con las de verdad
AÑADE = '    op.add_column("clientes", sa.Column("apodo", sa.String(20)))\n'
QUITA = '    exigir_sin_datos(op.get_bind(), "clientes", "apodo")\n    op.drop_column("clientes", "apodo")\n'


@pytest.fixture
def base(tmp_path, monkeypatch, telegram):
    """Base de verdad, al día y un cliente, y una carpeta de migraciones que se puede ampliar."""
    import app.notificaciones as n
    monkeypatch.setattr(n, "enviar_telegram", lambda t, *a, **k: (telegram.append(t), (True, ""))[1])
    telegram.clear()
    carpeta = tmp_path / "migraciones"
    shutil.copytree(bd.CARPETA, carpeta, ignore=shutil.ignore_patterns("__pycache__"))

    class Base:
        ruta = tmp_path / "central.db"
        url = f"sqlite:///{ruta.as_posix()}"

        def subir(self, modelos=db.metadata):
            with bd.cerrojo(self.url, 5):
                return bd.poner_al_dia(self.url, modelos, carpeta)

        def bajar(self, rev):
            bd.bajar(self.url, db.metadata, rev, carpeta)

        def estado(self):
            return bd.estado(self.url, carpeta)

        def nueva(self, rev, antes, subir=AÑADE, bajar=QUITA):
            (carpeta / "versiones" / f"{rev}_prueba.py").write_text(NUEVA.format(rev=rev, antes=antes, subir=subir, bajar=bajar), encoding="utf-8")

        def sql(self, orden):
            con = sqlite3.connect(self.ruta)
            try:
                r = con.execute(orden).fetchall()
                con.commit()
                return r
            finally:
                con.close()

        def columnas(self, tabla="clientes"):
            return [c[1] for c in self.sql(f"PRAGMA table_info({tabla})")]
    b = Base()
    assert b.subir()
    b.sql("INSERT INTO clientes (id, nombre) VALUES (1, 'Cliente Inventado')")
    b.versiones = carpeta / "versiones"
    return b


def test_la_base_nueva_tiene_todo_lo_que_usa_el_codigo(base):
    """Si cambias models.py sin crear su migración, esta prueba lo dice."""
    from alembic.autogenerate import compare_metadata
    from alembic.migration import MigrationContext
    motor = create_engine(base.url)
    with motor.connect() as con:
        # Lo que sobra no molesta: cada cambio de la base se publica antes que el código que lo usa
        dif = [d for d in compare_metadata(MigrationContext.configure(con), db.metadata) if not str(d[0]).startswith("remove_")]
    motor.dispose()
    assert dif == [], "Falta la migración: python gestionar_base.py crear \"qué cambia\""


def test_aplicar_dos_veces_no_hace_nada_la_segunda(base):
    antes = base.estado()
    assert base.subir() and base.estado() == antes and len(antes["historial"]) == int(ULTIMA)


def test_una_base_antigua_se_completa_sin_perder_datos(base):
    """Como la publicada antes de haber versiones: con datos y sin las columnas que se fueron añadiendo."""
    from app.migraciones import COLUMNAS_NUEVAS
    base.bajar("0001")   # lo que llegó con las versiones no estaba en una base antigua
    base.sql("INSERT INTO configuracion_negocio (id, nombre_negocio, nif) VALUES (1, 'Firztnet de Pruebas', 'X1')")
    base.sql("INSERT INTO reparaciones (id, numero_orden, cliente_id, equipo) VALUES (1, 'T-1', 1, 'PC')")
    base.sql("INSERT INTO facturas (id, numero, reparacion_id, cliente_id, base_imponible, iva_pct, iva_importe, total) VALUES (1, '2026-F0001', 1, 1, 10, 21, 2.1, 12.1)")
    base.sql("DROP TABLE alembic_version")
    base.sql("DROP TABLE esquema_historial")
    base.sql("DROP TABLE pos_liquidaciones")
    for nombre, in base.sql("SELECT name FROM sqlite_master WHERE type='index' AND name LIKE 'ix_%'"):
        base.sql(f'DROP INDEX "{nombre}"')
    quitadas = 0
    for tabla, columnas in COLUMNAS_NUEVAS.items():
        for c, _ in columnas:
            if (tabla, c) == ("configuracion_negocio", "nif"):
                continue   # de aquí se copia el NIF a las facturas
            try:
                base.sql(f'ALTER TABLE "{tabla}" DROP COLUMN "{c}"')
                quitadas += 1
            except sqlite3.OperationalError:
                pass   # las que forman parte de una relación no se pueden quitar: se quedan
    assert quitadas > 60
    assert base.subir()
    assert base.sql("SELECT nombre, negocios FROM clientes") == [("Cliente Inventado", "firztnet")]
    assert base.sql("SELECT numero, total, emisor_nombre, emisor_nif, cliente_nombre_congelado FROM facturas") == [("2026-F0001", 12.1, "Firztnet de Pruebas", "X1", "Cliente Inventado")]
    motor = create_engine(base.url)
    with motor.connect() as con:
        assert bd.falta_para_el_codigo(con, db.metadata) == []
    motor.dispose()
    assert base.sql("PRAGMA integrity_check") == [("ok",)]


def test_cambio_nuevo_con_copia_previa_y_registro(base):
    base.nueva(NUEVA_REV, ULTIMA)
    assert base.subir() and "apodo" in base.columnas()
    fecha, rev, accion, resultado, copia, _ = base.estado()["historial"][-1]
    assert (rev, accion, resultado) == (NUEVA_REV, "subir", "aplicada")
    con = sqlite3.connect(base.ruta.parent / "copias-antes-de-migrar" / copia)
    assert con.execute("SELECT nombre FROM clientes").fetchall() == [("Cliente Inventado",)]
    assert "apodo" not in [c[1] for c in con.execute("PRAGMA table_info(clientes)")]
    con.close()


def test_si_falla_a_mitad_se_deshace_entera_y_central_sigue(base, telegram):
    base.nueva(NUEVA_REV, ULTIMA, AÑADE + '    op.execute("UPDATE clientes SET nombre = \'ESTROPEADO\'")\n    op.create_table("a_medias", sa.Column("id", sa.Integer()))\n    raise ValueError("fallo a propósito")\n')
    antes = base.sql("SELECT name FROM sqlite_master ORDER BY name")
    assert base.subir() is False
    assert base.sql("SELECT nombre FROM clientes") == [("Cliente Inventado",)]
    assert "apodo" not in base.columnas() and base.sql("SELECT name FROM sqlite_master ORDER BY name") == antes
    e = base.estado()
    assert e["version"] == ULTIMA and e["pendientes"] == [NUEVA_REV] and e["historial"][-1][3] == "fallida"
    assert len(telegram) == 1 and "fallo a propósito" in telegram[0]


def test_si_lo_que_falta_es_imprescindible_no_arranca(base):
    base.nueva(NUEVA_REV, ULTIMA, '    raise ValueError("fallo a propósito")\n')
    modelos = MetaData()
    Table("clientes", modelos, Column("id", Integer, primary_key=True), Column("apodo", String(20)))
    with pytest.raises(bd.ErrorBase, match="clientes.apodo"):
        base.subir(modelos)
    assert base.estado()["version"] == ULTIMA


def test_sin_sitio_para_la_copia_no_se_toca_la_base(base, monkeypatch):
    base.nueva(NUEVA_REV, ULTIMA)
    monkeypatch.setattr(bd.shutil, "disk_usage", lambda _: type("D", (), {"free": 10})())
    assert base.subir() is False and "apodo" not in base.columnas()


def test_se_puede_bajar_si_no_hay_datos_y_se_niega_si_los_hay(base):
    base.nueva(NUEVA_REV, ULTIMA)
    base.subir()
    base.bajar(ULTIMA)
    assert "apodo" not in base.columnas() and base.estado()["version"] == ULTIMA
    base.subir()
    base.sql("UPDATE clientes SET apodo = 'dato'")
    with pytest.raises(RuntimeError, match="ya tiene datos"):
        base.bajar(ULTIMA)
    assert base.sql("SELECT apodo FROM clientes") == [("dato",)] and base.estado()["version"] == NUEVA_REV


def test_el_esquema_de_partida_no_se_puede_borrar(base):
    with pytest.raises(RuntimeError, match="borraría todos los datos"):
        base.bajar("base")
    assert base.sql("SELECT COUNT(*) FROM clientes") == [(1,)]


def test_el_codigo_anterior_arranca_con_una_base_mas_nueva(base, telegram):
    base.nueva(NUEVA_REV, ULTIMA)
    base.subir()
    base.sql("UPDATE clientes SET apodo = 'dato'")
    (base.versiones / f"{NUEVA_REV}_prueba.py").unlink()   # volver a la versión de antes
    assert base.subir() and base.estado()["pendientes"] is None
    assert base.sql("SELECT apodo FROM clientes") == [("dato",)] and "más nueva" in telegram[-1]


def test_avisa_si_se_edita_una_migracion_ya_aplicada(base, telegram):
    base.nueva(NUEVA_REV, ULTIMA)
    base.subir()
    base.nueva(NUEVA_REV, ULTIMA, AÑADE + "    pass\n")
    base.subir()
    assert NUEVA_REV in telegram[-1] and "ya estaba aplicada" in telegram[-1]


def test_solo_se_guardan_las_ultimas_copias(base):
    for _ in range(bd.COPIAS_A_GUARDAR + 3):
        bd.copia_previa(base.url, "x")
    assert len(list((base.ruta.parent / "copias-antes-de-migrar").glob("*.db"))) == bd.COPIAS_A_GUARDAR


def _arrancar(carpeta):
    guion = "import sys; from herramientas import entorno; entorno.preparar(sys.argv[1]); import run; print('ARRANCADO')"
    return subprocess.Popen([sys.executable, "-W", "ignore", "-c", guion, str(carpeta)], cwd=RAIZ, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                            env={**os.environ, "PYTHONUTF8": "1"})


def test_ocho_arranques_a_la_vez_dejan_una_sola_migracion(tmp_path):
    (tmp_path / "x").mkdir()
    procesos = [_arrancar(tmp_path / "x") for _ in range(8)]
    for p in procesos:
        salida, error = p.communicate(timeout=90)
        assert "ARRANCADO" in salida, error[-600:]
    con = sqlite3.connect(tmp_path / "x" / "central.db")
    assert con.execute("SELECT revision, resultado FROM esquema_historial").fetchall() == [(f"{n:04d}", "aplicada") for n in range(1, int(ULTIMA) + 1)]
    assert con.execute("SELECT COUNT(*), COUNT(DISTINCT codigo) FROM estados").fetchone() == (9, 9)
    assert con.execute("SELECT COUNT(*) FROM plantillas_mensaje").fetchone() == (4,)
    con.close()


def test_el_cerrojo_hace_esperar_y_avisa_si_no_se_suelta(tmp_path):
    url = f"sqlite:///{(tmp_path / 'a.db').as_posix()}"
    with bd.cerrojo(url):
        with pytest.raises(bd.ErrorBase, match="Otro proceso"):
            with bd.cerrojo(url, espera=0.3):
                pass
    with bd.cerrojo(url, espera=0.3):
        pass


def test_la_orden_a_mano_funciona_y_pide_la_base(tmp_path):
    env = {k: v for k, v in os.environ.items() if k != "DATABASE_URL"}
    r = subprocess.run([sys.executable, "-W", "ignore", "gestionar_base.py", "estado"], cwd=RAIZ, env=env, capture_output=True, timeout=60)
    assert r.returncode == 2 and not (tmp_path / "b.db").exists()
    env["DATABASE_URL"] = f"sqlite:///{(tmp_path / 'b.db').as_posix()}"
    for orden in ("subir", "estado"):
        r = subprocess.run([sys.executable, "-W", "ignore", "gestionar_base.py", orden], cwd=RAIZ, env=env, capture_output=True, timeout=60)
        assert r.returncode == 0 and ULTIMA in r.stdout.decode("utf-8"), r.stderr.decode("utf-8", "replace")[-500:]


def test_la_version_0002_se_puede_quitar_solo_si_no_perderia_avisos(base):
    base.sql("INSERT INTO locales_clientes (id, sistema, slug, nombre, deuda_desde) VALUES (1, 'parking', 'x', 'Inventado', '2027-01-01')")
    base.bajar("0001")
    assert "deuda_desde" not in base.columnas("locales_clientes") and base.sql("SELECT nombre FROM locales_clientes") == [("Inventado",)]
    base.subir()
    base.sql("UPDATE locales_clientes SET aviso_impago_en = '2027-01-01 09:00:00'")
    with pytest.raises(RuntimeError, match="ya tiene datos"):
        base.bajar("0001")


def test_la_version_0006_se_puede_quitar_solo_si_nadie_esta_clasificado(base):
    base.sql("INSERT INTO locales_clientes (id, sistema, slug, nombre) VALUES (1, 'parking', 'x', 'Inventado')")
    base.bajar("0005")
    assert not {"clase", "dia_pago"} & set(base.columnas("locales_clientes")) and base.sql("SELECT nombre FROM locales_clientes") == [("Inventado",)]
    base.subir()
    base.sql("UPDATE locales_clientes SET clase = 'prueba'")
    with pytest.raises(RuntimeError, match="ya tiene datos"):
        base.bajar("0005")


def test_la_version_0007_se_puede_quitar_solo_si_no_se_usa(base):
    base.sql("INSERT INTO contratos_mantenimiento (id, cliente_id, servicio, cuota, estado) VALUES (1, 1, 'Inventado', 40, 'activo')")
    base.bajar("0006")
    assert not {"dia_visita", "dia_pago", "pendientes"} & set(base.columnas("contratos_mantenimiento"))
    base.subir()
    base.sql("UPDATE contratos_mantenimiento SET dia_visita = 7")
    with pytest.raises(RuntimeError, match="ya tiene datos"):
        base.bajar("0006")


def test_la_version_0008_se_puede_quitar_solo_si_no_se_usa(base):
    base.sql("INSERT INTO reparaciones (id, numero_orden, cliente_id, equipo) VALUES (1, '2027-0001', 1, 'Inventado')")
    base.bajar("0007")
    assert not {"resultado", "sin_cargo", "importe_acordado", "garantia_de_id", "historial"} & set(base.columnas("reparaciones"))
    base.subir()
    assert base.sql("SELECT equipo, resultado FROM reparaciones") == [("Inventado", None)]
    base.sql("UPDATE reparaciones SET historial = '[]'")
    with pytest.raises(RuntimeError, match="ya tiene datos"):
        base.bajar("0007")
