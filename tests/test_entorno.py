"""El entorno de pruebas es seguro y Central funciona en él. (Los fallos de la auditoría llegan en la entrega 0.)"""
import os
import socket
import zipfile

import pytest

from herramientas import datos_inventados as datos
from herramientas.entorno import SISTEMAS, SalidaBloqueada
from herramientas.restaurar_copia import CopiaNoValida, recuento, restaurar


def test_no_se_puede_salir_a_internet():
    with pytest.raises(SalidaBloqueada):
        socket.create_connection(("api.telegram.org", 443), timeout=2)
    with pytest.raises(SalidaBloqueada):
        socket.create_connection(("93.184.215.14", 80), timeout=2)


def test_usa_su_propia_base_y_ninguna_clave_real(central, carpeta):
    assert carpeta.as_posix() in central.config["SQLALCHEMY_DATABASE_URI"]
    for v in ("TELEGRAM_BOT_TOKEN", "RESEND_API_KEY", "CAMPUS_CLAVE_CENTRAL", "RAILWAY_PROJECT_ID"):
        assert v not in os.environ


@pytest.mark.parametrize("vuelta", [1, 2])
def test_cada_prueba_empieza_con_la_base_vacia(http, vuelta):
    a = datos.entrar(http)
    assert http.get("/api/central/clientes", headers=a).get_json() == []
    datos.enviar(http, "parking", datos.lista("parking"))


def test_sin_entrar_no_se_ve_nada(http):
    assert http.get("/api/central/clientes").status_code == 401


def test_las_pantallas_principales_responden(http):
    a = datos.sembrar(http)
    for ruta in ("central/clientes", "central/cuadro", "central/cobros", "central/cobros/todos", "central/suspensiones", "central/impagos",
                 "central/ingresos", "central/riesgo", "central/copias", "central/mensajes", "central/salud", "central/informes", "central/modulos",
                 "central/paneles", "central/alta/sistemas", "central/pos/tiendas", "clientes", "reparaciones", "ventas", "finanzas",
                 "mantenimientos/contratos", "flota/vehiculos", "propuestas", "configuracion", "reportes/mensual"):
        r = http.get(f"/api/{ruta}", headers=a)
        assert r.status_code == 200, (ruta, r.status_code)
    clientes = http.get("/api/central/clientes", headers=a).get_json()
    assert {c["sistema"] for c in clientes} >= set(SISTEMAS)


@pytest.mark.parametrize("sistema", SISTEMAS)
def test_central_habla_con_cada_sistema_simulado(http, sistemas, sistema):
    datos.enviar(http, sistema, datos.lista(sistema))
    a = datos.entrar(http)
    i = {c["slug"]: c["id"] for c in http.get("/api/central/clientes", headers=a).get_json()}[f"{sistema}-1"]
    r = http.post(f"/api/central/cobros/{i}/registrar", json={"importe": 30}, headers=a)
    assert r.status_code == 201 and r.get_json()["sistema_actualizado"] is True
    assert len(sistemas.pagos) == 1
    assert http.post(f"/api/central/suspensiones/{i}", json={"accion": "suspender"}, headers=a).get_json()["estado"] == "suspendido"


def test_un_sistema_caido_no_rompe_central(http, sistemas):
    datos.enviar(http, "talleres", datos.lista("talleres"))
    a = datos.entrar(http)
    sistemas.modo["talleres"] = "caido"
    i = http.get("/api/central/clientes", headers=a).get_json()[0]["id"]
    r = http.post(f"/api/central/cobros/{i}/registrar", json={"importe": 30}, headers=a)
    assert r.status_code == 201 and r.get_json()["sistema_actualizado"] is False


def test_una_copia_se_restaura_entera(central, http, carpeta, tmp_path, monkeypatch):
    a = datos.sembrar(http)
    (carpeta / "fotos" / "1_inventada.jpg").write_bytes(b"foto inventada")
    (carpeta / "firmas" / "1_inventada.png").write_bytes(b"firma inventada")
    # En Windows la ruta sale como «/C:/…»; en Railway (Linux) no hace falta este ajuste
    import app.backup as backup
    monkeypatch.setattr(backup, "_ruta_sqlite", lambda: str(carpeta / "central.db"))
    r = http.get("/api/backup/descargar", headers=a)
    assert r.status_code == 200
    z = tmp_path / "copia.zip"
    z.write_bytes(r.data)
    salida = restaurar(z, tmp_path / "restaurada")
    # Al terminar la descarga se apunta su resultado: ese último apunte (y la cabeza del registro) no va en la copia
    def sin_registro(cuentas):
        return {k: v for k, v in cuentas.items() if k != "auditoria"}
    original = recuento(carpeta / "central.db")
    assert original["auditoria"] == salida["filas"]["auditoria"] + 1
    assert sin_registro(salida["filas"]) == sin_registro(original) and sum(original.values()) > 60
    assert salida["archivos"] == {"fotos": 1, "firmas": 1}
    assert (tmp_path / "restaurada" / "fotos" / "1_inventada.jpg").read_bytes() == b"foto inventada"

    import sqlite3
    def todo(ruta):
        con = sqlite3.connect(ruta)
        try:
            return [x for x in con.iterdump() if not x.startswith('INSERT INTO "auditoria') or "CREATE" in x]
        finally:
            con.close()
    assert todo(tmp_path / "restaurada" / "central.db") == todo(carpeta / "central.db")

    # Y lo que cuenta de verdad: otro Central, recién arrancado, funciona con la copia restaurada
    import subprocess
    import sys
    from herramientas.entorno import RAIZ
    guion = ("import sys; from herramientas import entorno; entorno.preparar(sys.argv[1]); from run import app; "
             "from herramientas.datos_inventados import entrar; h = app.test_client(); a = entrar(h); "
             "print(len(h.get('/api/central/clientes', headers=a).get_json()), len(h.get('/api/reparaciones', headers=a).get_json()), "
             "h.get('/api/facturas/1/pdf', headers=a).status_code)")
    p = subprocess.run([sys.executable, "-W", "ignore", "-c", guion, str(tmp_path / "restaurada")], cwd=RAIZ, capture_output=True, text=True, timeout=60)
    esperado = len(http.get("/api/central/clientes", headers=a).get_json()), len(http.get("/api/reparaciones", headers=a).get_json()), 200
    assert p.stdout.split() == [str(n) for n in esperado], p.stderr[-800:]


def test_restaurar_rechaza_copias_malas(tmp_path):
    mala = tmp_path / "mala.zip"
    mala.write_bytes(b"esto no es un zip")
    with pytest.raises(CopiaNoValida):
        restaurar(mala, tmp_path / "a")
    for nombre, contenido in (("otra.txt", "x"), ("../fuera.txt", "x")):
        with zipfile.ZipFile(mala, "w") as z:
            z.writestr("base_de_datos.sql", "CREATE TABLE t (a);")
            z.writestr(nombre, contenido)
        with pytest.raises(CopiaNoValida):
            restaurar(mala, tmp_path / "b")
    assert not (tmp_path / "fuera.txt").exists()
    llena = tmp_path / "llena"
    llena.mkdir()
    (llena / "algo.txt").write_text("no tocar")
    with zipfile.ZipFile(mala, "w") as z:
        z.writestr("base_de_datos.sql", "CREATE TABLE t (a);")
    with pytest.raises(CopiaNoValida):
        restaurar(mala, llena)
    assert (llena / "algo.txt").read_text() == "no tocar"
