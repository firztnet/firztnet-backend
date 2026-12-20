"""Notificaciones en el móvil (Web Push) sin librerías de más: solo «cryptography» y «requests», que ya usa Central.

· Las claves VAPID se generan solas la primera vez y se guardan en la base de datos (tabla claves_internas).
· El mensaje va cifrado para ese navegador (RFC 8291, aes128gcm) y firmado con VAPID (RFC 8292).
· Nunca lanza: si el aviso no llega, no se rompe nada (devuelve False y el motivo).
"""
import base64
import json
import os
import struct
import time
from urllib.parse import urlparse

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF


def _b64u(datos):
    return base64.urlsafe_b64encode(datos).rstrip(b"=").decode("ascii")


def _de_b64u(texto):
    texto = (texto or "").strip()
    return base64.urlsafe_b64decode(texto + "=" * (-len(texto) % 4))


def _publica_cruda(clave_publica):
    return clave_publica.public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)


def _claves():
    """(clave privada, clave pública en base64url). Se crean la primera vez."""
    from app import db
    from app.models import ClaveInterna
    fila = ClaveInterna.query.filter_by(nombre="vapid").first()
    if not fila:
        privada = ec.generate_private_key(ec.SECP256R1())
        pem = privada.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()
        fila = ClaveInterna(nombre="vapid", valor=pem)
        db.session.add(fila)
        db.session.commit()
    privada = serialization.load_pem_private_key(fila.valor.encode(), password=None)
    return privada, _b64u(_publica_cruda(privada.public_key()))


def clave_publica():
    return _claves()[1]


def _hkdf(salt, ikm, info, largo):
    return HKDF(algorithm=hashes.SHA256(), length=largo, salt=salt, info=info).derive(ikm)


def _cifrar(suscripcion, contenido):
    ua_publica = _de_b64u(suscripcion["keys"]["p256dh"])
    auth = _de_b64u(suscripcion["keys"]["auth"])
    efimera = ec.generate_private_key(ec.SECP256R1())
    as_publica = _publica_cruda(efimera.public_key())
    compartido = efimera.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), ua_publica))
    ikm = _hkdf(auth, compartido, b"WebPush: info\x00" + ua_publica + as_publica, 32)
    sal = os.urandom(16)
    cek = _hkdf(sal, ikm, b"Content-Encoding: aes128gcm\x00", 16)
    nonce = _hkdf(sal, ikm, b"Content-Encoding: nonce\x00", 12)
    cifrado = AESGCM(cek).encrypt(nonce, contenido + b"\x02", None)
    return sal + struct.pack("!IB", 4096, len(as_publica)) + as_publica + cifrado


def _vapid(endpoint, privada, publica):
    u = urlparse(endpoint)
    cabecera = _b64u(json.dumps({"typ": "JWT", "alg": "ES256"}, separators=(",", ":")).encode())
    cuerpo = _b64u(json.dumps({"aud": f"{u.scheme}://{u.netloc}", "exp": int(time.time()) + 12 * 3600,
                               "sub": "https://firztnet.es"}, separators=(",", ":")).encode())
    firma_der = privada.sign(f"{cabecera}.{cuerpo}".encode(), ec.ECDSA(hashes.SHA256()))
    r, s = decode_dss_signature(firma_der)
    firma = _b64u(r.to_bytes(32, "big") + s.to_bytes(32, "big"))
    return f"vapid t={cabecera}.{cuerpo}.{firma}, k={publica}"


def enviar(suscripcion, datos, ttl=3600):
    """Manda una notificación a un navegador. Devuelve (ok, motivo); motivo «caducada» = hay que olvidar esa suscripción."""
    import requests
    try:
        if isinstance(suscripcion, str):
            suscripcion = json.loads(suscripcion)
        endpoint = suscripcion["endpoint"]
        if not str(endpoint).startswith("https://"):
            return False, "Suscripción no válida"
        privada, publica = _claves()
        cuerpo = _cifrar(suscripcion, json.dumps(datos, ensure_ascii=False).encode("utf-8"))
        r = requests.post(endpoint, data=cuerpo, timeout=8, headers={
            "Authorization": _vapid(endpoint, privada, publica), "Content-Encoding": "aes128gcm",
            "Content-Type": "application/octet-stream", "TTL": str(ttl), "Urgency": "high"})
        if r.status_code in (404, 410):
            return False, "caducada"
        if r.status_code >= 300:
            return False, f"El servicio de avisos respondió {r.status_code}"
        return True, ""
    except Exception as e:  # noqa: BLE001
        return False, str(e)[:200]
