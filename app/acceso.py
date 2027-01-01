"""Entrar en Central: contraseña, código de 6 cifras, sesiones y acciones que piden el código otra vez.

Contraseña: la que pongas en Ajustes se guarda con scrypt. Hasta entonces, y siempre que cambies ADMIN_PASSWORD en
Railway, vale la de Railway: así se recupera si la olvidas. Cambiarla cierra todas las sesiones.
Código: el de una aplicación (RFC 6238). Si pierdes el móvil hay 10 códigos de recuperación de un solo uso; si también los
pierdes, ACCESO_EMERGENCIA=sin-codigo en Railway deja entrar solo con la contraseña, y avisa cada vez. Ver docs/ACCESO.md.
"""
import base64
import hashlib
import hmac
import io
import os
import secrets
import struct
import time
from datetime import datetime, timedelta

from flask import current_app
from sqlalchemy import or_, update
from werkzeug.security import check_password_hash, generate_password_hash

from app import db
from app.models import Acceso, CodigoRecuperacion, SesionAcceso

DURACION = timedelta(hours=12)
DURACION_CONFIANZA = timedelta(days=14)
CODIGO_RECIENTE = timedelta(minutes=10)
LETRAS = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"
MINIMO_CLAVE = 12


def _secreto():
    return current_app.config["SECRET_KEY"].encode()


def _marca(texto):
    return hmac.new(_secreto(), texto.encode(), hashlib.sha256).hexdigest()


def _datos():
    return db.session.get(Acceso, 1)


# ---------- Contraseña ----------

def _clave_propia(a):
    """La de Ajustes, mientras la de Railway siga siendo la misma que había al ponerla."""
    return a.clave_hash if a and a.clave_hash and hmac.compare_digest(a.clave_entorno or "", _marca("entorno:" + current_app.config["ADMIN_PASSWORD"])) else None


def credencial():
    """Huella de la contraseña en vigor. Si cambia, las sesiones abiertas con la anterior dejan de valer."""
    return _marca("credencial:" + (_clave_propia(_datos()) or current_app.config["ADMIN_PASSWORD"]))


def clave_correcta(clave):
    clave = clave if isinstance(clave, str) else ""
    propia = _clave_propia(_datos())
    if propia:
        return check_password_hash(propia, clave)
    return hmac.compare_digest(clave.encode(), current_app.config["ADMIN_PASSWORD"].encode())


def usuario_correcto(usuario):
    return hmac.compare_digest(str(usuario or "").encode(), current_app.config["ADMIN_USERNAME"].encode())


def cambiar_clave(nueva):
    a = _datos()
    a.clave_hash = generate_password_hash(nueva, method="scrypt")
    a.clave_entorno = _marca("entorno:" + current_app.config["ADMIN_PASSWORD"])
    db.session.commit()


# ---------- Código de 6 cifras ----------

def _caja():
    from cryptography.fernet import Fernet
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(b"firztnet-codigo-acceso:" + _secreto()).digest()))


def codigo_activo():
    a = _datos()
    return bool(a and a.codigo_activo_en) and os.environ.get("ACCESO_EMERGENCIA") != "sin-codigo"


def _codigo(secreto, paso):
    d = hmac.new(secreto, struct.pack(">Q", paso), hashlib.sha1).digest()
    i = d[-1] & 15
    return f"{(struct.unpack('>I', d[i:i + 4])[0] & 0x7FFFFFFF) % 1_000_000:06d}"


def preparar_codigo():
    """Un secreto nuevo, todavía sin activar. Devuelve el texto y el QR para la aplicación."""
    import qrcode
    secreto = secrets.token_bytes(20)
    a = _datos()
    a.codigo_secreto, a.codigo_activo_en, a.codigo_ultimo = _caja().encrypt(secreto).decode(), None, None
    db.session.commit()
    texto = base64.b32encode(secreto).decode()
    dibujo = io.BytesIO()
    qrcode.make(f"otpauth://totp/Firztnet%20Central?secret={texto}&issuer=Firztnet").save(dibujo, format="PNG")
    return {"secreto": texto, "qr": "data:image/png;base64," + base64.b64encode(dibujo.getvalue()).decode()}


def _gastar_codigo(codigo):
    """True si es el de ahora (30 segundos de margen) y no se ha usado. «reloj» si sería bueno con otra hora."""
    a = _datos()
    try:
        secreto = _caja().decrypt((a.codigo_secreto or "").encode())
    except Exception:  # noqa: BLE001  (SECRET_KEY cambiada: quedan los códigos de recuperación)
        return False
    ahora = int(time.time()) // 30
    paso = next((p for p in (ahora, ahora - 1, ahora + 1) if hmac.compare_digest(_codigo(secreto, p), codigo)), None)
    if paso is None:
        return "reloj" if any(_codigo(secreto, ahora + d) == codigo for d in range(-20, 21)) else False
    hecho = db.session.execute(update(Acceso).where(Acceso.id == 1, or_(Acceso.codigo_ultimo.is_(None), Acceso.codigo_ultimo < paso))
                               .values(codigo_ultimo=paso).execution_options(synchronize_session=False)).rowcount
    db.session.commit()
    return bool(hecho)


def comprobar_codigo(valor, recuperacion=True):
    """(vale, mensaje, es_de_recuperacion). Cada código sirve una sola vez, aunque llegue dos veces a la vez."""
    limpio = "".join(ch for ch in str(valor or "").upper() if ch.isalnum())
    if len(limpio) == 6 and limpio.isdigit():
        r = _gastar_codigo(limpio)
        if r is True:
            return True, None, False
        return False, "Ese código no es de ahora: pon en automático la hora del móvil y del ordenador" if r == "reloj" else "El código no es correcto o ya se ha usado. Espera al siguiente.", False
    if recuperacion and len(limpio) == 16:
        hecho = db.session.execute(update(CodigoRecuperacion).where(CodigoRecuperacion.huella == hashlib.sha256(limpio.encode()).hexdigest(),
                                                                    CodigoRecuperacion.usado_en.is_(None))
                                   .values(usado_en=datetime.utcnow()).execution_options(synchronize_session=False)).rowcount
        db.session.commit()
        if hecho:
            quedan = CodigoRecuperacion.query.filter_by(usado_en=None).count()
            avisar(f"🔑 Se ha usado un código de recuperación de Central. Quedan {quedan}. Si no has sido tú, cambia la contraseña.")
            return True, None, True
    return False, "El código no es correcto", False


def nuevos_de_recuperacion():
    CodigoRecuperacion.query.delete()
    codigos = ["".join(secrets.choice(LETRAS) for _ in range(16)) for _ in range(10)]
    db.session.add_all([CodigoRecuperacion(huella=hashlib.sha256(c.encode()).hexdigest()) for c in codigos])
    db.session.commit()
    return ["-".join(c[i:i + 4] for i in range(0, 16, 4)) for c in codigos]


def activar_codigo():
    _datos().codigo_activo_en = datetime.utcnow()
    db.session.commit()
    return nuevos_de_recuperacion()


def quitar_codigo():
    a = _datos()
    a.codigo_secreto = a.codigo_activo_en = a.codigo_ultimo = None
    CodigoRecuperacion.query.delete()
    db.session.commit()


# ---------- Sesiones ----------

def _hash(ficha):
    return hashlib.sha256(ficha.encode()).hexdigest()


def abrir_sesion(usuario, confianza, con_codigo, ip, aparato):
    """Devuelve (ficha secreta, sesión). En la base solo queda la huella de la ficha."""
    ahora, ficha = datetime.utcnow(), secrets.token_urlsafe(32)
    s = SesionAcceso(token_hash=_hash(ficha), usuario=usuario[:80], credencial=credencial(), creada=ahora, ultima=ahora,
                     caduca=ahora + (DURACION_CONFIANZA if confianza else DURACION), confianza=confianza, ip=ip or None,
                     aparato=(aparato or "")[:200] or None, codigo_en=ahora if con_codigo else None)
    db.session.add(s)
    db.session.commit()
    return ficha, s


def buscar_sesion(ficha):
    """Los datos de la sesión si sigue abierta, o None."""
    s = SesionAcceso.query.filter_by(token_hash=_hash(ficha)).first() if isinstance(ficha, str) else None
    ahora = datetime.utcnow()
    if not s or s.cerrada or s.caduca <= ahora:
        return None
    if not hmac.compare_digest(s.credencial, credencial()):
        return cerrar([s.id], motivo="Cambio de contraseña") and None
    if ahora - s.ultima > timedelta(minutes=5):
        s.ultima = ahora
        db.session.commit()
    return {"id": s.id, "usuario": s.usuario, "codigo_en": s.codigo_en}


def cerrar(ids=None, menos=None, motivo="Cerrada desde Ajustes"):
    """Sin «ids», todas (menos la que se diga)."""
    q = SesionAcceso.query.filter(SesionAcceso.cerrada.is_(None))
    if ids is not None:
        q = q.filter(SesionAcceso.id.in_(ids))
    if menos is not None:
        q = q.filter(SesionAcceso.id != menos)
    n = q.update({"cerrada": datetime.utcnow(), "motivo": motivo}, synchronize_session=False)
    db.session.commit()
    return n


def abiertas():
    return SesionAcceso.query.filter(SesionAcceso.cerrada.is_(None), SesionAcceso.caduca > datetime.utcnow(),
                                     SesionAcceso.credencial == credencial()).order_by(SesionAcceso.ultima.desc()).all()


def marcar_codigo(sesion_id):
    db.session.get(SesionAcceso, sesion_id).codigo_en = datetime.utcnow()
    db.session.commit()


def limpiar():
    """Las cerradas o caducadas hace más de 90 días: ya están en el registro."""
    SesionAcceso.query.filter(SesionAcceso.caduca < datetime.utcnow() - timedelta(days=90)).delete()
    db.session.commit()


def avisar(texto):
    from app.notificaciones import enviar_telegram
    try:
        enviar_telegram(texto)
    except Exception:  # noqa: BLE001  (no poder avisar nunca impide entrar)
        pass
