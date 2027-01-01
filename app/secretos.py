"""Contraseñas WiFi de los clientes: cifradas en la base, fuera de listados y webs, y a la vista solo al pulsar.

CLAVE_DATOS (Railway) es la llave: 32 caracteres o más, distinta de las demás. Sin ella Central funciona, pero las guarda
sin cifrar, como antes. Si se pierde o se cambia, las cifradas no se pueden leer: habría que pedírselas al cliente.
BORRAR_WIFI_TERMINADOS=true las borra a los 7 días de terminar el trabajo o de dar de baja el contrato. Sin ella solo se cuentan.
"""
import base64
import hashlib
import os
from datetime import datetime, timedelta

from app import db
from app.models import ContratoMantenimiento, Reparacion

MARCA = "cif1:"
DIAS_TRAS_TERMINAR = 7


class NoSePuedeLeer(Exception):
    pass


def _llave():
    clave = (os.environ.get("CLAVE_DATOS") or "").strip()
    if len(clave) < 32:
        return None
    from cryptography.fernet import Fernet
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(b"firztnet-datos:" + clave.encode()).digest()))


def cifrar(texto):
    llave = _llave()
    if not texto or not llave:
        return texto or None
    return MARCA + llave.encrypt(texto.encode()).decode()


def leer(valor):
    if not valor or not valor.startswith(MARCA):
        return valor or None
    from cryptography.fernet import InvalidToken
    llave = _llave()
    try:
        if llave:
            return llave.decrypt(valor[len(MARCA):].encode()).decode()
    except InvalidToken:
        pass
    raise NoSePuedeLeer("No se puede leer: la clave CLAVE_DATOS de Railway falta o no es la misma con la que se guardó")


def guardar_wifi(objeto, data):
    """Vacía no borra: el panel anterior manda el campo vacío porque ya no recibe la contraseña. Para borrarla hay que pedirlo."""
    nueva = data.get("wifi_password")
    nueva = str(nueva).strip() if nueva else ""
    if len(nueva) > 120:
        raise ValueError("La contraseña de la WiFi es demasiado larga (máximo 120 caracteres)")
    if nueva:
        objeto.wifi_password = cifrar(nueva)
    elif data.get("borrar_wifi_password") is True:
        objeto.wifi_password = None


def borrado_activo():
    return os.environ.get("BORRAR_WIFI_TERMINADOS") == "true"


def _terminadas():
    limite = datetime.utcnow() - timedelta(days=DIAS_TRAS_TERMINAR)
    return (Reparacion.query.filter(Reparacion.wifi_password.isnot(None), Reparacion.estado_actual.in_(("entregado", "completado")),
                                    Reparacion.fecha_entrega < limite).all()
            + ContratoMantenimiento.query.filter(ContratoMantenimiento.wifi_password.isnot(None), ContratoMantenimiento.estado == "baja",
                                                 ContratoMantenimiento.baja_en < limite).all())


def _con_wifi():
    return [o for m in (Reparacion, ContratoMantenimiento) for o in m.query.filter(m.wifi_password.isnot(None), m.wifi_password != "").all()]


def estado():
    todas = _con_wifi()
    cifradas = [o for o in todas if o.wifi_password.startswith(MARCA)]
    ilegibles = 0
    for o in cifradas:
        try:
            leer(o.wifi_password)
        except NoSePuedeLeer:
            ilegibles += 1
    return {"llave": _llave() is not None, "cifradas": len(cifradas), "sin_cifrar": len(todas) - len(cifradas),
            "ilegibles": ilegibles, "por_borrar": len(_terminadas()), "borrado_activo": borrado_activo()}


def mantenimiento():
    """Una vez al día, antes de la copia: cifra las antiguas y borra las de trabajos terminados, si está activado."""
    for c in ContratoMantenimiento.query.filter_by(estado="baja", baja_en=None).all():
        c.baja_en = datetime.utcnow()  # dados de baja antes de apuntar la fecha: los 7 días cuentan desde hoy
    if borrado_activo():
        for o in _terminadas():
            o.wifi_password = None
    db.session.flush()
    if _llave():
        for o in _con_wifi():
            if not o.wifi_password.startswith(MARCA):
                o.wifi_password = cifrar(o.wifi_password)
    db.session.commit()
