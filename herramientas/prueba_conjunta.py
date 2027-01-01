"""Central de verdad hablando por red con los nueve sistemas de verdad, todo en este ordenador y con datos inventados.

    python -X utf8 -m herramientas.prueba_conjunta <carpeta con los nueve sistemas> [--publicados] [--puerto 5100] [--pg 55439]

Cada sistema arranca en su puerto, con su carpeta de datos temporal. La carpeta tiene que ser una copia sin archivos .env. Reformas, Logística y Viajes necesitan un PostgreSQL
DESECHABLE en 127.0.0.1:<pg> (usuario «pruebas», sin contraseña): se crean y se borran sus tres bases «conjunta_*».
Entre Central y los sistemas hay un cable que se corta cuando se le dice: antes de que llegue el pago, o después.

Con --publicados, los sistemas son los que aún no saben contestar: los dudosos tienen que quedarse en revisión.
"""
import argparse
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from herramientas import entorno

p = argparse.ArgumentParser()
p.add_argument("carpeta", type=Path)
p.add_argument("--publicados", action="store_true")
p.add_argument("--puerto", type=int, default=5100)
p.add_argument("--pg", type=int, default=55439)
p.add_argument("--entornos", type=Path, default=Path("C:/Firztnet/1-Sistemas"), help="de dónde salen los Python de Logística y Viajes")
A = p.parse_args()

SISTEMAS = entorno.SISTEMAS
PUERTO = {s: A.puerto + 10 + i for i, s in enumerate(SISTEMAS)}
CABLE, CENTRAL = A.puerto + 1, A.puerto
CARPETA = {"hosteleria": "Hosteleria", "peluquerias": "Peluquerias", "talleres": "Talleres", "parking": "Parking", "viajes": "Agencia-viajes/backend",
           "reformas": "Reformas/reformas-backend", "logistica": "Logistica/backend", "reciclaje": "Reciclaje", "finanzas": "Finanzas"}
HOST = {"reciclaje": "admin.reciclaje.localhost", "finanzas": "finanzas.localhost", "viajes": "viajes.localhost", "logistica": "127.0.0.1", "reformas": "reformas.localhost"}
BASES = {"reformas": "reformas", "logistica": "logistica", "viajes": "viajes"}
datos = Path(tempfile.mkdtemp(prefix="conjunta-"))
modo = {}          # sistema → "llega_y_se_corta" | "no_llega"
llegados = []      # (sistema, ruta) de cada pago que pasó el cable


class Cable(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def do_POST(self):
        import http.client
        sistema, ruta = self.path[1:].split("/", 1)
        cuerpo = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        es_pago = ruta.endswith("central/pago")
        if es_pago and modo.get(sistema) == "no_llega":
            return self._cortar()
        con = http.client.HTTPConnection("127.0.0.1", PUERTO[sistema], timeout=30)
        cab = {k: v for k, v in self.headers.items() if k.lower() in ("content-type", "x-firztnet-clave", "user-agent")}
        con.request("POST", "/" + ruta, cuerpo, {**cab, "Host": HOST.get(sistema, f"admin.{sistema}.localhost")})
        r = con.getresponse()
        texto = r.read()
        if es_pago:
            llegados.append(sistema)
            if modo.get(sistema) == "llega_y_se_corta":
                return self._cortar()
        self.send_response(r.status)
        self.send_header("Content-Type", r.getheader("Content-Type") or "application/json")
        self.send_header("Content-Length", str(len(texto)))
        self.end_headers()
        self.wfile.write(texto)

    def _cortar(self):
        import socket
        self.close_connection = True
        self.connection.shutdown(socket.SHUT_RDWR)


def sql(orden):
    from shutil import which
    psql = which("psql") or "C:/Program Files/PostgreSQL/18/bin/psql.exe"
    return subprocess.run([psql, "-h", "127.0.0.1", "-p", str(A.pg), "-U", "pruebas", "-d", "postgres", "-v", "ON_ERROR_STOP=1", "-qAtc", orden],
                          check=True, capture_output=True, text=True).stdout


def base(s, driver="postgresql"):
    return f"{driver}://pruebas@127.0.0.1:{A.pg}/conjunta_{A.puerto}_{BASES[s]}"


def orden_y_entorno(s):
    d = datos / s
    d.mkdir(exist_ok=True)
    # Ninguna variable del ordenador que pueda apuntar a algo real
    env = {k: v for k, v in os.environ.items() if k.upper() in ("PATH", "SYSTEMROOT", "TEMP", "TMP", "COMSPEC", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "PATHEXT", "HOMEDRIVE", "HOMEPATH")}
    env |= {"PORT": str(PUERTO[s]), "DATA_DIR": str(d), "TZ": "Europe/Madrid", "CENTRAL_URL": f"http://127.0.0.1:{CENTRAL}", "CENTRAL_CLAVE": entorno.CLAVES[s],
            "PLATFORM_DOMAIN": f"{s}.localhost", "PLATFORM_ADMIN_NAME": "Prueba", "PLATFORM_ADMIN_EMAIL": "jefe@example.test", "PLATFORM_ADMIN_PASSWORD": "Prueba-Local-2027-larga",
            "PUBLIC_HOST": "finanzas.localhost", "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1", "GEOCODER": "off", "SECRET_KEY": "x" * 40, "JWT_SECRET": "x" * 40}
    if s in ("hosteleria", "peluquerias", "talleres", "parking"):
        return ["node", "--disable-warning=ExperimentalWarning", "src/index.ts"], env
    if s in ("finanzas", "reciclaje"):
        return ["node", "--disable-warning=ExperimentalWarning", "src/index.mjs"], env
    if s == "reformas":
        return ["node", "src/index.js"], env | {"DATABASE_URL": base(s), "PUBLIC_DOMAIN": "reformas.localhost"}
    if s == "logistica":
        return [str(A.entornos / "Logistica/backend/venv/Scripts/python.exe"), "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(PUERTO[s])], env | {"DATABASE_URL": base(s)}
    return [str(A.entornos / "Agencia-viajes/backend/.venv/Scripts/python.exe"), "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(PUERTO[s])], \
        env | {"DATABASE_URL": base(s, "postgresql+psycopg"), "PLATFORM_URL": "http://viajes.localhost", "STORAGE_DIR": str(d / "s"), "BACKUP_DIR": str(d / "b"), "BACKUP_DAILY": "false", "ENVIRONMENT": "test"}


def borrar_bases():
    """Las tres, y las que Viajes crea para cada agencia: todas empiezan por conjunta_<puerto>_."""
    for b in sql(f"SELECT datname FROM pg_database WHERE starts_with(datname, 'conjunta_{A.puerto}_')").split():
        sql(f'DROP DATABASE "{b}" WITH (FORCE)')


def preparar_bases():
    borrar_bases()
    for s in BASES:
        sql(f'CREATE DATABASE "conjunta_{A.puerto}_{BASES[s]}" TEMPLATE template0')
    raiz = A.carpeta / CARPETA["reformas"]
    _, env = orden_y_entorno("reformas")
    subprocess.run(["node", "node_modules/prisma/build/index.js", "db", "push", "--skip-generate"], cwd=raiz, env=env, check=True, capture_output=True)
    o, env = orden_y_entorno("logistica")
    subprocess.run([o[0], "-m", "alembic", "upgrade", "head"], cwd=A.carpeta / CARPETA["logistica"], env=env, check=True, capture_output=True)
    o, env = orden_y_entorno("viajes")
    subprocess.run([o[0], "-m", "app.cli", "migrar"], cwd=A.carpeta / CARPETA["viajes"], env=env, check=True, capture_output=True)


procesos = {}


def arrancar(s):
    o, env = orden_y_entorno(s)
    f = open(datos / f"{s}.log", "ab")
    procesos[s] = subprocess.Popen(o, cwd=A.carpeta / CARPETA[s], env=env, stdout=f, stderr=f)


def parar():
    for x in procesos.values():
        x.terminate()
    for x in procesos.values():
        x.wait(10)


def esperar(que, condicion, segundos=75):
    fin = time.time() + segundos
    while time.time() < fin:
        if (falta := condicion()) is None or falta == []:
            return
        time.sleep(0.5)
    raise SystemExit(f"Se acabó el tiempo esperando {que}: {falta}\nRegistros en {datos}")


def main():
    import logging
    import socket
    from herramientas.datos_inventados import entrar
    logging.getLogger("werkzeug").setLevel(logging.ERROR)
    for s, c in CARPETA.items():
        for d in (A.carpeta / c, (A.carpeta / c).parent):
            if (d / ".env").exists():
                raise SystemExit(f"{d} tiene un archivo .env: usa una copia sin claves reales")
    preparar_bases()
    entorno.preparar(datos / "central", f"http://127.0.0.1:{CABLE}")
    import app.notificaciones as n
    n.enviar_telegram = lambda *a, **k: (True, "")
    from werkzeug.serving import make_server
    from app import cobros, db, limiter
    from app.models import ContactoSistema, LocalCliente, OperacionCobro
    from run import app
    limiter.enabled = False
    threading.Thread(target=make_server("127.0.0.1", CENTRAL, app, threaded=True).serve_forever, daemon=True).start()
    threading.Thread(target=ThreadingHTTPServer(("127.0.0.1", CABLE), Cable).serve_forever, daemon=True).start()

    def abierto(s):
        with socket.socket() as x:
            x.settimeout(0.3)
            return x.connect_ex(("127.0.0.1", PUERTO[s])) == 0
    def arrancar_todos():
        for s in SISTEMAS:
            arrancar(s)
        esperar("a que arranquen", lambda: [s for s in SISTEMAS if not abierto(s)])
    arrancar_todos()
    web = app.test_client()
    a = entrar(web)

    def alta(s):
        r = app.test_client().post("/api/central/alta", headers=a, json={"sistema": s, "nombre": f"Negocio {s}", "slug": "conjunta", "titular_nombre": "Ana",
                                   "titular_email": "ana@example.com", "telefono": "600000000", "cuota": "30", "dias_prueba": 30, "opciones": {"barrio": "Centro"} if s == "reciclaje" else {}})
        assert r.status_code in (200, 201), (s, r.status_code, r.get_json())
    with ThreadPoolExecutor(9) as h:
        list(h.map(alta, SISTEMAS))

    def leer(f):
        with app.app_context():
            db.session.remove()
            return f()

    def recibidos(desde):
        return lambda: leer(lambda: [s for s in SISTEMAS if not LocalCliente.query.filter_by(sistema=s, slug="conjunta").first()
                                     or not (c := db.session.get(ContactoSistema, s)) or c.ultima_vez < desde])
    esperar("la primera lista de cada sistema", recibidos(datetime.utcnow()))
    ids = leer(lambda: {x.sistema: x.id for x in LocalCliente.query.filter_by(slug="conjunta")})
    saben = leer(lambda: [s for s in SISTEMAS if cobros.sabe_contestar(s)])
    print("saben contestar:", ", ".join(saben) or "ninguno")

    def pagar(s):
        r = app.test_client().post(f"/api/central/cobros/{ids[s]}/registrar", headers=a, json={"importe": 30, "cuotas": 1, "metodo": "Bizum", "id_operacion": f"prueba-{s}-{time.time_ns()}"})
        assert r.status_code == 201, (s, r.get_json())
        return leer(lambda: (lambda o: (o.id, o.referencia, o.estado, o.renueva))(OperacionCobro.query.filter_by(local_id=ids[s]).order_by(OperacionCobro.id.desc()).first()))

    def revisar():
        def tarea():
            OperacionCobro.query.update({OperacionCobro.actualizada: datetime.utcnow() - timedelta(minutes=16)})
            db.session.commit()
            cobros.revisar_pagos()
        leer(tarea)
        return leer(lambda: {(o.sistema, o.id): (o.estado, o.renueva) for o in OperacionCobro.query})
    filas, mal = {s: [] for s in SISTEMAS}, []
    with ThreadPoolExecutor(9) as h:
        uno = dict(zip(SISTEMAS, h.map(pagar, SISTEMAS)))
        modo.update({s: "llega_y_se_corta" for s in SISTEMAS})
        dos = dict(zip(SISTEMAS, h.map(pagar, SISTEMAS)))
        modo.clear()
        r2 = revisar()
        modo.update({s: "no_llega" for s in SISTEMAS})
        tres = dict(zip(SISTEMAS, h.map(pagar, SISTEMAS))) if not A.publicados else {}
        modo.clear()
        antes = len(llegados)
        r3 = revisar()
    from app.routes.pos import _sumar_meses
    from datetime import date
    for s in SISTEMAS:
        f1 = date.fromisoformat(str(uno[s][3]))
        if uno[s][2] != "aplicado":
            mal.append((s, "el pago normal", uno[s]))
        if dos[s][2] != "revision":
            mal.append((s, "tras perder la respuesta tenía que quedar en revisión", dos[s]))
        e2 = r2[(s, dos[s][0])]
        bien2 = ("aplicado", _sumar_meses(f1, 1).isoformat()) if s in saben else ("revision", None)
        if (e2[0], str(e2[1]) if e2[1] else None) != bien2:
            mal.append((s, "después de revisar el segundo", e2, bien2))
        fila = [str(f1), f"2º: revisión → {e2[0]} {e2[1] or ''}"]
        if tres:
            e3 = r3[(s, tres[s][0])]
            if tres[s][2] != "revision" or (e3[0], str(e3[1])) != ("aplicado", _sumar_meses(f1, 2).isoformat()):
                mal.append((s, "el que no llegó", tres[s], e3))
            fila.append(f"3º: no llegó → {e3[0]} {e3[1]}")
        filas[s] = fila
    if A.publicados and len(llegados) != antes:
        mal.append(("los publicados", "se ha reenviado algo sin saber si estaba aplicado"))
    parar()
    arrancar_todos()
    esperar("la lista después de reiniciar", recibidos(datetime.utcnow()))
    meses = 2 if tres else 1
    renuevan = leer(lambda: {x.sistema: str(x.renueva)[:10] for x in LocalCliente.query.filter_by(slug="conjunta")})
    for s in SISTEMAS:
        bien = _sumar_meses(date.fromisoformat(filas[s][0]), meses).isoformat()
        filas[s].append(f"su sistema dice: {renuevan[s]}")
        if renuevan[s] != bien:
            mal.append((s, "la fecha de su sistema", renuevan[s], bien))

    def comparar():  # la comparación diaria deja pasar los cerrados hace menos de 5 minutos: se envejecen
        OperacionCobro.query.update({OperacionCobro.cerrada: datetime.utcnow() - timedelta(minutes=10)})
        db.session.commit()
        return cobros.diferencias()
    if d := leer(comparar):
        mal.append(("diferencias", d))
    for s in SISTEMAS:
        print(f"{s:12}", " · ".join(filas[s]))
    print("TODO CUADRA" if not mal else "NO CUADRA:\n" + "\n".join(map(str, mal)))
    return 1 if mal else 0


if __name__ == "__main__":
    codigo = 1
    try:
        codigo = main()
    finally:
        parar()
        borrar_bases()
        if codigo == 0:
            shutil.rmtree(datos, ignore_errors=True)
    sys.stdout.flush()
    os._exit(codigo)
