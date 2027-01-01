from datetime import datetime

from flask import Blueprint, g, jsonify, request, current_app
from app import acceso, limiter
from app.auditoria import apuntar
from app.auth import generar_token
from app.ip import ip_cliente, ip_para_avisos

auth_bp = Blueprint("auth", __name__)


def _falla(codigo):
    return lambda respuesta: respuesta.status_code == codigo


def _limite_de_codigos(f):
    """Dentro de la sesión, los fallos contestan 400 (un 401 cerraría el panel) y cuentan para no poder probar a ciegas."""
    return limiter.limit("5 per minute; 30 per hour", deduct_when=_falla(400))(f)


def _datos():
    d = request.get_json(silent=True)
    return d if isinstance(d, dict) else {}


@auth_bp.get("/mi-ip")
def mi_ip():
    """Solo con la sesión iniciada: qué cabeceras de IP llegan de verdad. Sirve para comprobar en Railway,
    mandando unas falsas, que no se cuelan (ver docs/IP.md)."""
    return jsonify({"ip_comprobada": ip_cliente() or None, "para_los_limites": request.remote_addr,
                    "x_real_ip": request.headers.get("X-Real-IP"),
                    "x_forwarded_for": request.environ.get("werkzeug.proxy_fix.orig", {}).get("HTTP_X_FORWARDED_FOR") or request.headers.get("X-Forwarded-For")})


@auth_bp.post("/login")
# Solo cuentan los fallos: un acceso correcto nunca te bloquea
@limiter.limit("5 per minute; 15 per hour; 30 per day", deduct_when=_falla(401))
# Y los códigos mal puestos con la contraseña buena, vengan de donde vengan
@limiter.limit("10 per hour", key_func=lambda: "codigo-de-acceso", deduct_when=lambda r: r.status_code == 401 and bool(g.get("codigo_mal")))
def login():
    data = _datos()
    usuario = str(data.get("username") or "")
    clave_ok = acceso.clave_correcta(data.get("password"))
    if not (acceso.usuario_correcto(usuario) and clave_ok):
        apuntar("entrar", "rechazado", quien="sin sesión")
        acceso.avisar(f"⚠️ Intento de acceso fallido a Firztnet.\nUsuario probado: {usuario[:60] or '(vacío)'}\nIP: {ip_para_avisos()}")
        return jsonify({"error": "Usuario o contraseña incorrectos"}), 401

    con_codigo = acceso.codigo_activo()
    if con_codigo:
        if not data.get("codigo"):
            return jsonify({"error": "Escribe el código de 6 cifras de tu aplicación", "pide_codigo": True}), 403
        vale, mensaje, _ = acceso.comprobar_codigo(data["codigo"])
        if not vale:
            g.codigo_mal = True
            apuntar("entrar", "código mal", quien=usuario)
            acceso.avisar(f"⚠️ Alguien ha puesto bien tu contraseña de Central, pero mal el código.\nIP: {ip_para_avisos()}\nSi no has sido tú, cambia la contraseña.")
            return jsonify({"error": mensaje, "pide_codigo": True}), 401
    elif acceso._datos().codigo_activo_en:
        acceso.avisar(f"🚨 Entrada en Central SIN código, por ACCESO_EMERGENCIA.\nIP: {ip_para_avisos()}\nQuita esa variable de Railway en cuanto puedas.")

    ficha, s = acceso.abrir_sesion(usuario, data.get("confianza") is True, con_codigo, ip_cliente(), request.headers.get("User-Agent"))
    token = generar_token(usuario, ficha, int((s.caduca - datetime(1970, 1, 1)).total_seconds()), current_app.config["SECRET_KEY"])
    apuntar("entrar", "aceptado", f"sesión {s.id}", quien=usuario)
    return jsonify({"token": token})


_VISTOS = set()


@auth_bp.post("/aviso-navegador")
@limiter.limit("20 per minute; 200 per day")
def aviso_navegador():
    """El navegador cuenta aquí lo que la política de contenido habría bloqueado (ver vercel.json del panel): sirve para
    saber si se puede pasar de «avisar» a «bloquear». Cada cosa se escribe una vez en los registros de Railway."""
    import json
    from urllib.parse import urlsplit
    try:
        d = json.loads(request.get_data(cache=False)[:20000])["csp-report"]
        regla = str(d.get("effective-directive") or d.get("violated-directive") or "").split(" ")[0][:40]
        bloqueado = urlsplit(str(d.get("blocked-uri") or ""))
        que = (regla, (bloqueado.netloc or bloqueado.path or "")[:80], urlsplit(str(d.get("document-uri") or "")).path.split("/")[1][:20])
    except (ValueError, TypeError, KeyError, AttributeError, IndexError):
        return "", 204
    if que not in _VISTOS and len(_VISTOS) < 200:
        _VISTOS.add(que)
        print("Política de contenido (solo aviso):", repr(que), flush=True)
    return "", 204


# ---------- Sesiones ----------

@auth_bp.post("/salir")
def salir():
    acceso.cerrar([g.sesion["id"]], motivo="Salir")
    return jsonify({"ok": True})


@auth_bp.get("/sesiones")
def sesiones():
    return jsonify([{"id": s.id, "actual": s.id == g.sesion["id"], "creada": s.creada.isoformat() + "Z", "ultima": s.ultima.isoformat() + "Z",
                     "caduca": s.caduca.isoformat() + "Z", "confianza": s.confianza, "ip": s.ip, "aparato": s.aparato} for s in acceso.abiertas()])


@auth_bp.post("/sesiones/<int:sesion_id>/cerrar")
def cerrar_sesion(sesion_id):
    return jsonify({"cerradas": acceso.cerrar([sesion_id])})


@auth_bp.post("/sesiones/cerrar-las-demas")
def cerrar_las_demas():
    return jsonify({"cerradas": acceso.cerrar(menos=g.sesion["id"])})


# ---------- Contraseña y código ----------

@auth_bp.get("/seguridad")
def seguridad():
    from app.models import CodigoRecuperacion
    a = acceso._datos()
    return jsonify({"codigo_activo": bool(a.codigo_activo_en), "emergencia": bool(a.codigo_activo_en) and not acceso.codigo_activo(),
                    "recuperacion": CodigoRecuperacion.query.filter_by(usado_en=None).count(), "clave_propia": bool(acceso._clave_propia(a))})


@auth_bp.post("/clave")
@_limite_de_codigos
def cambiar_clave():
    data = _datos()
    nueva = data.get("nueva") if isinstance(data.get("nueva"), str) else ""
    if not acceso.clave_correcta(data.get("actual")):
        return jsonify({"error": "La contraseña actual no es correcta"}), 400
    if not acceso.MINIMO_CLAVE <= len(nueva) <= 200:
        return jsonify({"error": f"La contraseña nueva tiene que tener {acceso.MINIMO_CLAVE} caracteres o más"}), 400
    if nueva == data.get("actual"):
        return jsonify({"error": "Es la misma que ya tenías"}), 400
    acceso.cambiar_clave(nueva)
    acceso.cerrar(motivo="Cambio de contraseña")
    acceso.avisar(f"🔐 Se ha cambiado la contraseña de Central.\nIP: {ip_para_avisos()}\nSi no has sido tú, cambia ADMIN_PASSWORD en Railway: vuelve a mandar la de allí.")
    return jsonify({"ok": True})


@auth_bp.post("/codigo/preparar")
@_limite_de_codigos
def preparar_codigo():
    if acceso._datos().codigo_activo_en:
        return jsonify({"error": "Ya está activado. Quítalo antes de ponerlo en otro móvil."}), 409
    if not acceso.clave_correcta(_datos().get("clave")):  # una sesión robada no basta para dejarte fuera
        return jsonify({"error": "La contraseña no es correcta"}), 400
    r = jsonify(acceso.preparar_codigo())
    r.headers["Cache-Control"] = "no-store"
    return r


@auth_bp.post("/codigo/activar")
@_limite_de_codigos
def activar_codigo():
    a = acceso._datos()
    if a.codigo_activo_en or not a.codigo_secreto:
        return jsonify({"error": "Empieza otra vez: pide un QR nuevo"}), 409
    vale, mensaje, _ = acceso.comprobar_codigo(_datos().get("codigo"), recuperacion=False)
    if not vale:
        return jsonify({"error": mensaje}), 400
    codigos = acceso.activar_codigo()
    acceso.marcar_codigo(g.sesion["id"])
    acceso.cerrar(menos=g.sesion["id"], motivo="Código activado")
    acceso.avisar("🔐 Central ya pide un código de 6 cifras para entrar.")
    r = jsonify({"recuperacion": codigos})
    r.headers["Cache-Control"] = "no-store"
    return r


@auth_bp.post("/codigo/confirmar")
@_limite_de_codigos
def confirmar_codigo():
    """Para las acciones peligrosas: vale 10 minutos."""
    vale, mensaje, _ = acceso.comprobar_codigo(_datos().get("codigo"))
    if not vale:
        return jsonify({"error": mensaje}), 400
    acceso.marcar_codigo(g.sesion["id"])
    return jsonify({"ok": True})


@auth_bp.post("/codigo/quitar")
def quitar_codigo():
    acceso.quitar_codigo()
    acceso.avisar(f"⚠️ Central ya NO pide código para entrar.\nIP: {ip_para_avisos()}\nSi no has sido tú, cambia ADMIN_PASSWORD en Railway.")
    return jsonify({"ok": True})


@auth_bp.post("/codigo/recuperacion")
def nuevos_de_recuperacion():
    r = jsonify({"recuperacion": acceso.nuevos_de_recuperacion()})
    r.headers["Cache-Control"] = "no-store"
    return r
