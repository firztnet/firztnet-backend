"""Entorno de pruebas de Firztnet Central: todo inventado y nada sale de este ordenador.

Hay que llamar a preparar() ANTES de importar la aplicación, porque Central lee sus variables al arrancar.
"""
import base64
import os
import socket
import sys
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
SISTEMAS = ("hosteleria", "peluquerias", "talleres", "parking", "viajes", "reformas", "logistica", "reciclaje", "finanzas")
USUARIO, CONTRASENA = "prueba", "Prueba-Local-2027"   # solo existen en este entorno
CLAVES = {s: f"clave-inventada-para-pruebas-{s}" for s in SISTEMAS}
_LOCALES = {"127.0.0.1", "localhost", "::1"}
# Ninguna variable real puede colarse, aunque esté puesta en el ordenador
_PROHIBIDAS = ("ACCESO_EMERGENCIA", "CLAVE_DATOS", "BORRAR_WIFI_TERMINADOS", "TELEGRAM_BOT_TOKEN", "RESEND_API_KEY", "CAMPUS_CLAVE_CENTRAL", "CAMPUS_SUPABASE_KEY", "CAMPUS_SUPABASE_URL",
               "POS_SECRETO_ANTIGUO", "ORIGENES_EXTRA", "EMAIL_REMITENTE", "RAILWAY_ENVIRONMENT", "RAILWAY_ENVIRONMENT_NAME",
               "RAILWAY_PROJECT_ID", "RAILWAY_VOLUME_MOUNT_PATH", "RAILWAY_GIT_COMMIT_SHA")


class SalidaBloqueada(OSError):
    """Algo ha intentado conectarse fuera de este ordenador."""


def bloquear_internet():
    if getattr(socket, "_firztnet_bloqueado", False):
        return
    conectar, conectar_ex, resolver = socket.socket.connect, socket.socket.connect_ex, socket.getaddrinfo

    def comprobar(destino):
        if isinstance(destino, tuple) and str(destino[0]) not in _LOCALES:
            raise SalidaBloqueada(f"Entorno de pruebas: conexión bloqueada a {destino[0]}")

    def connect(self, destino):
        comprobar(destino)
        return conectar(self, destino)

    def connect_ex(self, destino):
        comprobar(destino)
        return conectar_ex(self, destino)

    def getaddrinfo(host, *a, **k):
        if host is not None and str(host) not in _LOCALES:
            raise SalidaBloqueada(f"Entorno de pruebas: conexión bloqueada a {host}")
        return resolver(host, *a, **k)

    socket.socket.connect, socket.socket.connect_ex, socket.getaddrinfo = connect, connect_ex, getaddrinfo
    socket._firztnet_bloqueado = True


def preparar(carpeta, url_sistemas=None):
    """Deja las variables apuntando a «carpeta» y corta la salida a internet."""
    if "app" in sys.modules:
        raise RuntimeError("preparar() tiene que llamarse antes de importar la aplicación")
    carpeta = Path(carpeta).resolve()
    for sub in ("fotos", "firmas", "pos-copias"):
        (carpeta / sub).mkdir(parents=True, exist_ok=True)
    for nombre in _PROHIBIDAS:
        os.environ.pop(nombre, None)
    url = url_sistemas or "http://127.0.0.1:9"   # puerto 9: no contesta nadie
    os.environ.update({
        "DATABASE_URL": f"sqlite:///{(carpeta / 'central.db').as_posix()}",
        "FOTOS_DIR": str(carpeta / "fotos"), "FIRMAS_DIR": str(carpeta / "firmas"), "POS_COPIAS_DIR": str(carpeta / "pos-copias"),
        "SECRET_KEY": "clave-inventada-solo-para-pruebas-0123456789",
        "ADMIN_USERNAME": USUARIO, "ADMIN_PASSWORD": CONTRASENA,
        "CLAVES_SISTEMAS": ";".join(f"{s}={c}" for s, c in CLAVES.items()),
        "SISTEMAS_URLS": ";".join(f"{s}={url}/{s}" for s in SISTEMAS),
        "FRONTEND_URL": "http://localhost:5173",
        "POS_CLAVE_PRIVADA": base64.b64encode(bytes(range(32))).decode(),   # licencias de mentira
        "DESACTIVAR_BACKUP_AUTOMATICO": "true", "DESACTIVAR_VIGILANCIA": "true",
    })
    bloquear_internet()
    if str(RAIZ) not in sys.path:
        sys.path.insert(0, str(RAIZ))
    return carpeta
