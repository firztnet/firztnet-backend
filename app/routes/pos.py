"""Firztnet Central — Punto de venta (Firztnet POS).

El POS funciona en el ordenador de cada tienda, sin internet. Cuando hay conexión
llama él a Central (nunca al revés: en la tienda no se abre ninguna puerta):

· /api/central/pos/entrada/...  → lo usa el POS (sin login):
    activar (con el código que das tú), prueba (7 días gratis), migrar (claves
    antiguas), parte (cada 10 minutos: ventas del día, versión, copias) y copia
    (copia de seguridad cifrada).
· /api/central/pos/...          → lo usas tú desde el panel (con tu login).

Licencias: Central las firma con su clave privada (POS_CLAVE_PRIVADA, Ed25519).
El POS solo tiene la clave pública: puede comprobarlas, pero nunca fabricarlas.
"""
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import time
from datetime import date, datetime, timedelta

from flask import Blueprint, jsonify, request, send_file

from app import cuotas, db, limiter
from app.horario import hoy_madrid
from app.models import LocalCliente, PosEquipo, PosPrueba, PosTienda, PosVersion, Venta

pos_bp = Blueprint("pos", __name__)

DIAS_PRUEBA = 7
COPIAS_A_GUARDAR = 14
MAX_COPIA = 25 * 1024 * 1024
ESTADO_CENTRAL = {"prueba": "prueba", "activa": "activo", "suspendida": "suspendido", "baja": "baja"}
ALFABETO = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # sin 0/O ni 1/I, para dictarlo por teléfono


# ---------- Utilidades ----------

def _b64(datos):
    return base64.urlsafe_b64encode(datos).decode().rstrip("=")


def _clave_privada():
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    texto = (os.environ.get("POS_CLAVE_PRIVADA") or "").strip()
    if not texto:
        return None
    try:
        return Ed25519PrivateKey.from_private_bytes(base64.b64decode(texto))
    except Exception:  # noqa: BLE001
        return None


def _firmar(contenido):
    clave = _clave_privada()
    if not clave:
        raise RuntimeError("Falta POS_CLAVE_PRIVADA")
    datos = json.dumps(contenido, separators=(",", ":"), sort_keys=True, ensure_ascii=False).encode("utf-8")
    return f"{_b64(datos)}.{_b64(clave.sign(datos))}"


def _huella(texto):
    return hashlib.sha256((texto or "").encode("utf-8")).hexdigest()


def _gracia(t):
    """Días que sigue funcionando tras tocarle pagar. Como mínimo hasta el día 10: nadie se bloquea estando en margen."""
    return max(cuotas.DIAS_VENCIDO - 1, t.dias_gracia or 0)


def adelantar_tienda(t, l, num_cuotas, hoy, desde=None, dia=None):
    """La fecha que le queda tras pagar (app/cuotas.py). En el primer pago se queda con su día de pago."""
    if not t.pagado_hasta and desde == "dia_pago":
        l.dia_pago = dia or l.dia_pago or 1
    return cuotas.avanzar(t.pagado_hasta, num_cuotas, hoy, desde, l.dia_pago)


def _slug(nombre):
    base = re.sub(r"[^a-z0-9]+", "-", (nombre or "").lower().translate(str.maketrans("áéíóúüñ", "aeiouun"))).strip("-")[:40] or "tienda"
    slug, n = base, 2
    while PosTienda.query.filter_by(slug=slug).first():
        slug, n = f"{base}-{n}", n + 1
    return slug


def _cifra_codigos():
    """Cifrado del código de activación para poder volver a verlo en el panel.
    La clave sale de la SECRET_KEY del servidor: la base de datos sola no basta para leerlo."""
    from cryptography.fernet import Fernet
    from flask import current_app
    secreto = (current_app.config.get("SECRET_KEY") or "").encode("utf-8")
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(b"firztnet-pos-codigos:" + secreto).digest()))


def _codigo_nuevo(t):
    codigo = "".join(secrets.choice(ALFABETO) for _ in range(8))
    codigo = f"{codigo[:4]}-{codigo[4:]}"
    t.codigo_hash = _huella(codigo.replace("-", ""))
    t.codigo_pista = codigo[-4:]
    try:
        t.codigo_cifrado = _cifra_codigos().encrypt(codigo.encode("utf-8")).decode()
    except Exception:  # noqa: BLE001  (sin cifrar no se guarda: el código sigue valiendo igual)
        t.codigo_cifrado = None
    return codigo


def _codigo_guardado(t):
    """El código vigente de la tienda, o None si no se puede recuperar (tiendas creadas antes, o SECRET_KEY cambiada)."""
    if not t.codigo_cifrado:
        return None
    try:
        codigo = _cifra_codigos().decrypt(t.codigo_cifrado.encode()).decode("utf-8")
    except Exception:  # noqa: BLE001
        return None
    return codigo if _huella(codigo.replace("-", "")) == t.codigo_hash else None


def _texto(data, campo, maximo):
    valor = data.get(campo)
    return str(valor).strip()[:maximo] if valor not in (None, "") else None


def _machine(data):
    m = re.sub(r"\D", "", str(data.get("machine_id") or ""))
    return m if 6 <= len(m) <= 20 else None


def _fecha(texto):
    try:
        return date.fromisoformat(str(texto)[:10]) if texto else None
    except ValueError:
        return None


# ---------- Licencia ----------

def licencia_de(t, machine_id, manual=False):
    """La licencia firmada de un equipo, según cómo esté la tienda hoy."""
    hoy = hoy_madrid()
    ahora = datetime.utcnow()
    if t.estado in ("suspendida", "baja"):
        tipo, hasta = "bloqueada", hoy - timedelta(days=1)
    elif t.estado == "prueba":
        tipo, hasta = "prueba", t.prueba_hasta or hoy
    elif t.modo == "unico":
        tipo, hasta = "unico", None
    else:
        tipo, hasta = "cuota", (t.pagado_hasta or hoy) + timedelta(days=_gracia(t))
        from app.cobros import DIAS_PROTECCION, proteger
        if t.slug in proteger("pos", hoy):  # tiene un pago cobrado sin aplicar: no se bloquea mientras lo resuelves
            hasta = max(hasta, hoy + timedelta(days=DIAS_PROTECCION))
    # Cuota y prueba: tiene que hablar con Central de vez en cuando (no si se activó a mano, sin internet)
    conexion = None if (tipo == "unico" or manual) else (ahora + timedelta(days=t.dias_sin_conexion or 15)).isoformat(timespec="seconds") + "Z"
    # Extras contratados (Veri*Factu…): van firmados, así la tienda no puede activárselos por su cuenta
    from app.routes.central import modulos_activos
    ficha = LocalCliente.query.filter_by(sistema="pos", slug=t.slug).first()
    modulos = modulos_activos(ficha) if ficha else {}
    return _firmar({
        "v": 1, "tienda": t.slug, "negocio": t.nombre, "machine": machine_id, "tipo": tipo,
        "hasta": hasta.isoformat() if hasta else None,
        "pagado_hasta": t.pagado_hasta.isoformat() if (tipo == "cuota" and t.pagado_hasta) else None,
        "conexion_hasta": conexion, "equipos": t.max_equipos or 1, "modulos": modulos,
        "emitida": ahora.isoformat(timespec="seconds") + "Z",
    })


def _respuesta_equipo(t, e, token=None):
    r = {"licencia": licencia_de(t, e.machine_id), "tienda": {"slug": t.slug, "nombre": t.nombre}}
    if token:
        r["token"] = token
        r["clave_copias"] = e.clave_copias
    return r


def _equipo_nuevo(t, machine_id, nombre):
    from cryptography.fernet import Fernet
    token = secrets.token_urlsafe(32)
    e = PosEquipo.query.filter_by(tienda_id=t.id, machine_id=machine_id).first()
    if not e:
        e = PosEquipo(tienda_id=t.id, machine_id=machine_id, clave_copias=Fernet.generate_key().decode())
        db.session.add(e)
    e.nombre = nombre or e.nombre or "Caja"
    e.token_hash = _huella(token)
    e.activo = True
    return e, token


def _del_token():
    token = (request.headers.get("X-Pos-Token") or "").strip()
    if len(token) < 20:
        return None
    return PosEquipo.query.filter_by(token_hash=_huella(token)).first()


# ---------- Ficha en Central (clientes de sistemas, cuadro de mando, cobros) ----------

def sincronizar_ficha(t):
    """La tienda aparece en «Clientes de sistemas» y cuenta en el cuadro de mando como cualquier otro cliente."""
    from app.routes.central import _anotar_evento, _avisar_fin_de_prueba
    hoy = hoy_madrid()
    l = LocalCliente.query.filter_by(sistema="pos", slug=t.slug).first()
    nuevo = l is None
    if nuevo:
        l = LocalCliente(sistema="pos", slug=t.slug, nombre=t.nombre[:120], alta=(t.creado or datetime.utcnow()).isoformat() + "Z")
        db.session.add(l)
    antes = None if nuevo else l.estado
    l.nombre = t.nombre[:120]
    l.tipo = "tienda"
    l.estado = ESTADO_CENTRAL.get(t.estado, t.estado)
    vence = t.prueba_hasta if t.estado == "prueba" else (t.pagado_hasta if t.modo == "cuota" else None)
    l.dias = (vence - hoy).days if vence else None
    l.prueba_hasta = t.prueba_hasta.isoformat() if t.prueba_hasta else None
    l.renueva = t.pagado_hasta.isoformat() if (t.modo == "cuota" and t.pagado_hasta and t.estado == "activa") else None
    l.renovacion_vencida = bool(t.modo == "cuota" and t.estado == "activa" and t.pagado_hasta and t.pagado_hasta < hoy)
    l.contacto_nombre, l.contacto_email, l.contacto_telefono = t.contacto_nombre, t.contacto_email, t.contacto_telefono
    equipos = t.equipos.filter_by(activo=True).all()
    ultimo = max((e.ultimo_parte for e in equipos if e.ultimo_parte), default=None)
    ventas = {"ventas_hoy_cents": 0, "tickets_hoy": 0}
    for e in equipos:
        try:
            d = json.loads(e.datos_json or "{}")
        except ValueError:
            d = {}
        ventas["ventas_hoy_cents"] += int(d.get("ventas_hoy_cents") or 0)
        ventas["tickets_hoy"] += int(d.get("tickets_hoy") or 0)
    l.uso_json = json.dumps({
        "cuota_cents": (t.cuota_cents or 0) if t.modo == "cuota" else 0, "periodo": "mensual", "modo": t.modo,
        "equipos": len(equipos), "max_equipos": t.max_equipos, **ventas,
        "versiones": sorted({e.version for e in equipos if e.version}),
    })
    l.aparatos_json = json.dumps([{"nombre": e.nombre, "version": e.version, "ultimo_parte": e.ultimo_parte.isoformat() + "Z" if e.ultimo_parte else None} for e in equipos])
    l.ultimo_uso = ultimo.isoformat() + "Z" if ultimo else None
    copias = [e.ultima_copia for e in equipos if e.ultima_copia]
    l.ultima_copia = min(copias) if copias else None
    l.sincronizado = datetime.utcnow()
    _avisar_fin_de_prueba(l, "pos")
    db.session.flush()
    _anotar_evento(l, nuevo, antes)


def _copia_del_sistema():
    """Para el panel de copias de Central: la copia más antigua entre las tiendas vivas."""
    from app.routes.central_extra import guardar_copia_sistema
    ultimas = [e.ultima_copia for t in PosTienda.query.filter(PosTienda.estado.in_(("prueba", "activa"))).all()
               for e in t.equipos.filter_by(activo=True).all()]
    if ultimas:
        guardar_copia_sistema("pos", {"ultima": min(u or "1970-01-01T00:00:00Z" for u in ultimas), "detalle": "Copia diaria de cada tienda, cifrada"})


# ---------- Lo que usa el POS (sin login) ----------

@pos_bp.post("/entrada/activar")
@limiter.limit("10 per minute")
def activar():
    data = request.get_json(silent=True) or {}
    machine = _machine(data)
    codigo = re.sub(r"[^A-Z0-9]", "", str(data.get("codigo") or "").upper())
    if not machine or len(codigo) != 8:
        return jsonify({"error": "Escribe el código de activación que te ha dado Firztnet"}), 400
    if not _clave_privada():
        return jsonify({"error": "Firztnet todavía no tiene configuradas las licencias. Avísale."}), 503
    t = PosTienda.query.filter_by(codigo_hash=_huella(codigo)).first()
    if not t or t.estado == "baja":
        return jsonify({"error": "Ese código no es válido. Revísalo o pide uno nuevo a Firztnet."}), 400
    ya = t.equipos.filter_by(machine_id=machine).first()
    if not ya and t.equipos.filter_by(activo=True).count() >= (t.max_equipos or 1):
        return jsonify({"error": f"Esta tienda ya tiene activados sus {t.max_equipos} ordenador(es). Pide a Firztnet que amplíe la licencia."}), 409
    e, token = _equipo_nuevo(t, machine, _texto(data, "equipo", 80))
    e.version = _texto(data, "version", 20)
    if t.estado == "prueba":
        t.estado = "activa"  # tenía la prueba y ahora entra con su código: ya es cliente
    sincronizar_ficha(t)
    db.session.commit()
    return jsonify(_respuesta_equipo(t, e, token))


@pos_bp.post("/entrada/prueba")
@limiter.limit("10 per minute")
def prueba():
    data = request.get_json(silent=True) or {}
    machine, negocio = _machine(data), _texto(data, "negocio", 120)
    if not machine or not negocio:
        return jsonify({"error": "Escribe el nombre del negocio para empezar la prueba"}), 400
    if not _clave_privada():
        return jsonify({"error": "Firztnet todavía no tiene configuradas las licencias. Avísale."}), 503
    p = PosPrueba.query.filter_by(machine_id=machine).first()
    if p:
        t = PosTienda.query.get(p.tienda_id) if p.tienda_id else None
        if not t or t.estado != "prueba" or (t.prueba_hasta and t.prueba_hasta < hoy_madrid()):
            return jsonify({"error": "Este ordenador ya usó su prueba gratuita. Pide tu código a Firztnet."}), 400
    else:
        t = PosTienda(slug=_slug(negocio), nombre=negocio, estado="prueba", modo="cuota",
                      prueba_hasta=hoy_madrid() + timedelta(days=DIAS_PRUEBA), notas="Empezó con la prueba gratis desde el POS")
        db.session.add(t)
        db.session.flush()
        db.session.add(PosPrueba(machine_id=machine, negocio=negocio, tienda_id=t.id))
    e, token = _equipo_nuevo(t, machine, _texto(data, "equipo", 80))
    e.version = _texto(data, "version", 20)
    sincronizar_ficha(t)
    db.session.commit()
    try:
        from app.notificaciones import enviar_telegram
        enviar_telegram(f"🧾 Punto de venta: «{t.nombre}» ha empezado la prueba gratis de {DIAS_PRUEBA} días.")
    except Exception:  # noqa: BLE001
        pass
    return jsonify(_respuesta_equipo(t, e, token))


@pos_bp.post("/entrada/migrar")
@limiter.limit("10 per minute")
def migrar():
    """Tiendas activadas con la clave antigua: se comprueba aquí y pasan a licencia firmada sin perder nada."""
    data = request.get_json(silent=True) or {}
    machine, negocio = _machine(data), _texto(data, "negocio", 120)
    clave = re.sub(r"[^A-Z0-9]", "", str(data.get("clave") or "").upper())
    secreto = os.environ.get("POS_SECRETO_ANTIGUO") or ""
    if not machine or not negocio or not clave:
        return jsonify({"error": "Faltan datos de la licencia antigua"}), 400
    if not secreto or not _clave_privada():
        return jsonify({"error": "Firztnet todavía no tiene configuradas las licencias. Avísale."}), 503
    base = f"{negocio.strip().lower()}|{machine}"
    esperada = hmac.new(secreto.encode(), base.encode(), hashlib.sha256).hexdigest()[:20].upper()
    if not hmac.compare_digest(esperada, clave):
        return jsonify({"error": "La licencia antigua no es válida para este ordenador"}), 400
    e = PosEquipo.query.filter_by(machine_id=machine).first()
    t = e.tienda if e else None
    if not t:
        t = PosTienda(slug=_slug(negocio), nombre=negocio, estado="activa", modo="unico",
                      notas="Activada con la clave antigua; pasada sola a licencia firmada")
        db.session.add(t)
        db.session.flush()
    e, token = _equipo_nuevo(t, machine, _texto(data, "equipo", 80))
    e.version = _texto(data, "version", 20)
    sincronizar_ficha(t)
    db.session.commit()
    try:
        from app.notificaciones import enviar_telegram
        enviar_telegram(f"🧾 Punto de venta: «{t.nombre}» ha pasado a la licencia nueva y ya informa a Central. "
                        "Revisa en «Punto de venta» si es pago único o cuota.")
    except Exception:  # noqa: BLE001
        pass
    return jsonify(_respuesta_equipo(t, e, token))


@pos_bp.post("/entrada/parte")
@limiter.limit("60 per minute")
def parte():
    e = _del_token()
    if not e:
        return jsonify({"error": "Equipo no reconocido"}), 401
    if not e.activo:
        return jsonify({"error": "Este ordenador está desactivado. Pide un código nuevo a Firztnet.", "revocado": True}), 403
    data = request.get_json(silent=True) or {}
    t = e.tienda
    e.ultimo_parte = datetime.utcnow()
    e.version = _texto(data, "version", 20) or e.version
    if data.get("ultima_copia"):
        e.ultima_copia = _texto(data, "ultima_copia", 40)
    reloj = data.get("reloj")
    try:
        desfase = abs((datetime.fromisoformat(str(reloj).replace("Z", "")) - datetime.utcnow()).total_seconds())
        e.reloj_atrasado = desfase > 3600
    except (TypeError, ValueError):
        pass
    guardar = {k: data.get(k) for k in ("ventas_hoy_cents", "tickets_hoy", "ventas_7d_cents", "ultima_venta", "errores", "productos", "bloqueado")}
    if isinstance(guardar.get("errores"), list):
        guardar["errores"] = [str(x)[:300] for x in guardar["errores"][:20]]
    e.datos_json = json.dumps(guardar, default=str)[:20000]
    movil = _movil_del_parte(t, data)
    sincronizar_ficha(t)
    _copia_del_sistema()
    db.session.commit()
    respuesta = _respuesta_equipo(t, e)
    respuesta["movil"] = movil
    oferta = _actualizacion_para(e)
    if oferta:
        respuesta["actualizacion"] = oferta
    if t.estado == "activa" and t.modo == "cuota" and t.pagado_hasta and t.pagado_hasta < hoy_madrid():
        limite, plazo = t.pagado_hasta + timedelta(days=_gracia(t)), t.pagado_hasta + timedelta(days=cuotas.DIAS_PLAZO - 1)
        respuesta["aviso"] = (f"Ya puedes pagar la cuota de este mes, hasta el {plazo.strftime('%d/%m/%Y')}." if hoy_madrid() <= plazo else
                              f"Tu cuota está pendiente. El programa seguirá funcionando hasta el {limite.strftime('%d/%m/%Y')}.")
    return jsonify(respuesta)


# ---------------------------------------------------------------------------
# Extra «Ventas en el móvil»: la tienda manda un resumen (solo cifras y nombres de producto, nunca datos de sus
# clientes) y el titular lo ve en su enlace privado central.firztnet.es/mi-tienda?t=...
# ---------------------------------------------------------------------------
MAX_MOVIL = 300_000


def _movil_activo(t):
    from app.routes.central import modulos_activos
    ficha = LocalCliente.query.filter_by(sistema="pos", slug=t.slug).first()
    return bool(ficha and modulos_activos(ficha).get("ventas_movil")) and t.estado != "baja"


def _movil_enlace(t, nuevo=False):
    from app.notificaciones import FRONTEND_URL
    token = None
    if t.movil_cifrado and not nuevo:
        try:
            token = _cifra_codigos().decrypt(t.movil_cifrado.encode()).decode("utf-8")
        except Exception:  # noqa: BLE001
            token = None
        if token and _huella(token) != t.movil_hash:
            token = None
    if not token:
        token = secrets.token_urlsafe(24)
        t.movil_hash = _huella(token)
        t.movil_cifrado = _cifra_codigos().encrypt(token.encode("utf-8")).decode()
    return f"{FRONTEND_URL}/mi-tienda?t={token}"


def _movil_del_parte(t, data):
    """Guarda el resumen si el extra está activo y le dice a la tienda su enlace (o que no lo tiene contratado)."""
    if not _movil_activo(t):
        return {"activo": False}
    resumen = data.get("movil")
    if isinstance(resumen, dict):
        texto = json.dumps(resumen, default=str)
        if len(texto) <= MAX_MOVIL:
            t.movil_json = texto
            t.movil_fecha = datetime.utcnow()
    return {"activo": True, "enlace": _movil_enlace(t)}


@pos_bp.post("/entrada/movil")
@limiter.limit("240 per hour")
def movil_recibir():
    """«Ventas en el móvil» casi en directo: la tienda manda solo el resumen tras sus ventas (sin esperar al parte)."""
    e = _del_token()
    if not e or not e.activo:
        return jsonify({"error": "Equipo no reconocido"}), 401
    data = request.get_json(silent=True) or {}
    respuesta = _movil_del_parte(e.tienda, data)
    db.session.commit()
    return jsonify(respuesta)


@pos_bp.post("/entrada/movil-enlace")
@limiter.limit("10 per hour")
def movil_enlace_nuevo():
    """Desde la tienda (solo su administrador): enlace nuevo; el anterior deja de funcionar al momento."""
    e = _del_token()
    if not e or not e.activo:
        return jsonify({"error": "Equipo no reconocido"}), 401
    t = e.tienda
    if not _movil_activo(t):
        return jsonify({"error": "«Ventas en el móvil» no está activo. Pídeselo a Firztnet."}), 403
    enlace = _movil_enlace(t, nuevo=True)
    db.session.commit()
    return jsonify({"activo": True, "enlace": enlace})


@pos_bp.get("/entrada/movil/<token>")
@limiter.limit("120 per hour")
def movil_ver(token):
    """La página del titular (pública, con el enlace privado como llave)."""
    if len(token or "") < 20:
        return jsonify({"error": "Enlace no válido"}), 404
    t = PosTienda.query.filter_by(movil_hash=_huella(token)).first()
    if not t:
        return jsonify({"error": "Este enlace ya no es válido. Pide el nuevo en la Configuración de tu punto de venta."}), 404
    if not _movil_activo(t):
        return jsonify({"error": "«Ventas en el móvil» no está activo para esta tienda.", "inactivo": True, "negocio": t.nombre}), 403
    recibido = t.movil_fecha.isoformat(timespec="seconds") + "Z" if t.movil_fecha else None
    # El móvil pregunta cada 30 s: si no ha llegado nada nuevo, respuesta de pocos bytes
    if recibido and request.args.get("desde") == recibido:
        return jsonify({"sin_cambios": True, "recibido": recibido, "ahora": datetime.utcnow().isoformat(timespec="seconds") + "Z"})
    datos = None
    try:
        datos = json.loads(t.movil_json) if t.movil_json else None
    except ValueError:
        datos = None
    return jsonify({"negocio": t.nombre, "estado": t.estado, "datos": datos,
                    "recibido": t.movil_fecha.isoformat(timespec="seconds") + "Z" if t.movil_fecha else None,
                    "ahora": datetime.utcnow().isoformat(timespec="seconds") + "Z"})


def _tienda_de_ficha(local_id):
    l = LocalCliente.query.get_or_404(local_id)
    if l.sistema != "pos":
        return l, None
    return l, PosTienda.query.filter_by(slug=l.slug).first()


@pos_bp.get("/clientes/<int:local_id>/movil")
def movil_de_ficha(local_id):
    """Desde la ficha de Central (con tu login): el enlace del titular, para mandárselo por WhatsApp."""
    l, t = _tienda_de_ficha(local_id)
    if not t:
        return jsonify({"error": "Esta ficha no es de una tienda del punto de venta"}), 404
    if not _movil_activo(t):
        return jsonify({"activo": False})
    enlace = _movil_enlace(t)
    db.session.commit()
    return jsonify({"activo": True, "enlace": enlace, "telefono": l.contacto_telefono or t.contacto_telefono or "",
                    "contacto": l.contacto_nombre or t.contacto_nombre or "",
                    "recibido": t.movil_fecha.isoformat(timespec="seconds") + "Z" if t.movil_fecha else None})


@pos_bp.post("/clientes/<int:local_id>/movil/nuevo")
def movil_nuevo_de_ficha(local_id):
    """Enlace nuevo: el anterior deja de funcionar al momento; la tienda recibe el nuevo en su próxima conexión."""
    l, t = _tienda_de_ficha(local_id)
    if not t or not _movil_activo(t):
        return jsonify({"error": "«Ventas en el móvil» no está activo para esta tienda"}), 400
    enlace = _movil_enlace(t, nuevo=True)
    db.session.commit()
    return jsonify({"activo": True, "enlace": enlace, "telefono": l.contacto_telefono or t.contacto_telefono or "",
                    "contacto": l.contacto_nombre or t.contacto_nombre or "",
                    "recibido": t.movil_fecha.isoformat(timespec="seconds") + "Z" if t.movil_fecha else None})


@pos_bp.post("/entrada/copia")
@limiter.limit("10 per minute")
def recibir_copia():
    """Copia de seguridad del POS, ya cifrada en la tienda con la clave de ese equipo."""
    e = _del_token()
    if not e or not e.activo:
        return jsonify({"error": "Equipo no reconocido"}), 401
    datos = request.get_data(cache=False)
    if not datos or len(datos) > MAX_COPIA:
        return jsonify({"error": "Copia vacía o demasiado grande"}), 400
    carpeta = _carpeta_copias(e)
    os.makedirs(carpeta, exist_ok=True)
    nombre = datetime.utcnow().strftime("%Y%m%d-%H%M%S") + ".enc"
    with open(os.path.join(carpeta, nombre), "wb") as f:
        f.write(datos)
    for viejo in sorted(os.listdir(carpeta))[:-COPIAS_A_GUARDAR]:
        try:
            os.remove(os.path.join(carpeta, viejo))
        except OSError:
            pass
    e.ultima_copia = datetime.utcnow().isoformat(timespec="seconds") + "Z"
    sincronizar_ficha(e.tienda)
    _copia_del_sistema()
    db.session.commit()
    return jsonify({"ok": True, "copia": nombre})


# ---------- Actualizaciones a distancia ----------
# Subes el paquete (el .zip de compilar.ps1) desde el panel; Central lo firma con la misma clave que las
# licencias y lo ofrece en la respuesta al parte. El POS lo descarga, comprueba la firma y avisa a la tienda.

MAX_PAQUETE = 60 * 1024 * 1024
VERSION_VALIDA = re.compile(r"\d{1,3}\.\d{1,3}\.\d{1,3}")


def _num_version(texto):
    try:
        return tuple(int(x) for x in str(texto or "0").split("."))
    except ValueError:
        return (0,)


VERSIONES_A_GUARDAR = 3          # zips que se guardan siempre (los más nuevos), además de los que aún se ofrecen
MARGEN_DISCO = 25 * 1024 * 1024  # espacio que se deja libre para la base de datos y las copias


def _raiz_pos():
    return os.environ.get("POS_COPIAS_DIR") or os.path.join(
        os.environ.get("RAILWAY_VOLUME_MOUNT_PATH") or os.path.dirname(os.path.dirname(os.path.dirname(__file__))), "pos-copias")


def _tamano_carpeta(ruta):
    total = 0
    for base, _, archivos in os.walk(ruta):
        for a in archivos:
            try:
                total += os.path.getsize(os.path.join(base, a))
            except OSError:
                pass
    return total


def _espacio():
    """Disco de Central (el volumen de Railway): total, usado y libre, y cuánto ocupan las actualizaciones y las copias."""
    import shutil
    raiz = _raiz_pos()
    os.makedirs(raiz, exist_ok=True)
    try:
        d = shutil.disk_usage(os.environ.get("RAILWAY_VOLUME_MOUNT_PATH") or raiz)
        total, usado, libre = d.total, d.used, d.free
    except OSError:
        total = usado = libre = None
    versiones = _tamano_carpeta(_carpeta_versiones())
    return {"total": total, "usado": usado, "libre": libre, "versiones": versiones,
            "copias": max(0, _tamano_carpeta(raiz) - versiones)}


def _versiones_necesarias():
    """Ids de las versiones cuyo zip hay que guardar: las 3 más nuevas, las que aún se le pueden ofrecer a alguna
    tienda (la más nueva publicada para ella) y las sin publicar más nuevas que lo publicado."""
    todas = sorted(PosVersion.query.all(), key=lambda v: _num_version(v.version), reverse=True)
    guardar = {v.id for v in todas[:VERSIONES_A_GUARDAR]}
    publicadas = [v for v in todas if v.estado == "publicada"]
    for t in PosTienda.query.all():
        for v in publicadas:   # ya van de la más nueva a la más vieja
            if v.destino == "todas" or t.id in _tiendas_de(v):
                guardar.add(v.id)
                break
    tope = max((_num_version(v.version) for v in publicadas if v.destino == "todas"), default=(0,))
    guardar |= {v.id for v in todas if v.estado == "borrador" and _num_version(v.version) > tope}
    return guardar


def _limpiar_versiones():
    """Borra los zips de las versiones viejas que ya no se ofrecen a nadie (su ficha se queda, como historial).
    Devuelve los bytes liberados."""
    necesarias = _versiones_necesarias()
    liberado = 0
    for v in PosVersion.query.all():
        if v.id in necesarias:
            continue
        ruta = os.path.join(_carpeta_versiones(), v.archivo)
        try:
            tam = os.path.getsize(ruta)
            os.remove(ruta)
            liberado += tam
        except OSError:
            pass
    return liberado


def _carpeta_versiones():
    return os.path.join(_raiz_pos(), "_versiones")


def _tiendas_de(v):
    try:
        return [int(x) for x in json.loads(v.tiendas_json or "[]")]
    except (ValueError, TypeError):
        return []


def _actualizacion_para(e):
    """La versión más nueva publicada para la tienda de este ordenador, si es más nueva que la suya."""
    mejor = None
    for v in PosVersion.query.filter_by(estado="publicada").all():
        if v.destino != "todas" and e.tienda_id not in _tiendas_de(v):
            continue
        if _num_version(v.version) <= _num_version(e.version):
            continue
        if not mejor or _num_version(v.version) > _num_version(mejor.version):
            mejor = v
    if not mejor:
        return None
    return {"version": mejor.version, "notas": mejor.notas or "", "tamano": mejor.tamano, "sha256": mejor.sha256,
            "firma": mejor.firma, "id": mejor.id}


@pos_bp.post("/entrada/descargar/<int:vid>")
@limiter.limit("6 per hour")
def descargar_actualizacion(vid):
    """El POS descarga el paquete (solo un equipo activo y solo una versión publicada para él)."""
    e = _del_token()
    if not e or not e.activo:
        return jsonify({"error": "Equipo no reconocido"}), 401
    oferta = _actualizacion_para(e)
    if not oferta or oferta["id"] != vid:
        return jsonify({"error": "Esa actualización no está disponible para este ordenador"}), 404
    v = db.session.get(PosVersion, vid)
    ruta = os.path.join(_carpeta_versiones(), v.archivo)
    if not os.path.isfile(ruta):
        return jsonify({"error": "El paquete ya no está en Central"}), 404
    return send_file(ruta, as_attachment=True, download_name=v.archivo, mimetype="application/zip")


@pos_bp.post("/entrada/actualizacion")
@limiter.limit("30 per hour")
def informe_actualizacion():
    """El POS cuenta cómo fue: descargada, instalada o fallida (y volvió a la versión anterior)."""
    e = _del_token()
    if not e:
        return jsonify({"error": "Equipo no reconocido"}), 401
    data = request.get_json(silent=True) or {}
    estado = str(data.get("estado") or "")
    if estado not in ("descargada", "instalada", "fallida"):
        return jsonify({"error": "Estado no válido"}), 400
    e.actualizacion_estado = estado
    e.actualizacion_version = _texto(data, "version", 20)
    e.actualizacion_detalle = _texto(data, "detalle", 300)
    e.actualizacion_fecha = datetime.utcnow()
    if estado == "instalada" and e.actualizacion_version:
        e.version = e.actualizacion_version
    db.session.commit()
    return jsonify({"ok": True})


def _version_dict(v):
    equipos = PosEquipo.query.filter_by(activo=True).all()
    destinatarios = [e for e in equipos if v.destino == "todas" or e.tienda_id in _tiendas_de(v)]
    ya = [e for e in destinatarios if _num_version(e.version) >= _num_version(v.version)]
    return {"id": v.id, "version": v.version, "notas": v.notas or "", "tamano": v.tamano, "estado": v.estado,
            "archivo_guardado": os.path.isfile(os.path.join(_carpeta_versiones(), v.archivo)),
            "destino": v.destino, "tiendas": _tiendas_de(v), "subida": v.subida.isoformat() + "Z" if v.subida else None,
            "equipos_destino": len(destinatarios), "equipos_al_dia": len(ya),
            "fallidas": sum(1 for e in destinatarios if e.actualizacion_estado == "fallida" and e.actualizacion_version == v.version),
            "ordenadores": [_estado_actualizacion(e, v) for e in destinatarios]}


def _estado_actualizacion(e, v):
    """En qué punto está un ordenador respecto a una versión publicada (para ver cuáles la tienen y cuáles faltan)."""
    ahora = datetime.utcnow()
    sin_noticias_min = int((ahora - e.ultimo_parte).total_seconds() // 60) if e.ultimo_parte else None
    de_esta = e.actualizacion_version == v.version
    if _num_version(e.version) >= _num_version(v.version):
        clave, texto = "al_dia", f"Ya la tiene (versión {e.version})"
    elif de_esta and e.actualizacion_estado == "fallida":
        clave, texto = "fallida", "Falló al instalarla y volvió a la versión anterior" + (f": {e.actualizacion_detalle}" if e.actualizacion_detalle else "")
    elif _num_version(e.version) < _num_version("2.1.0"):
        clave, texto = "manual", f"Tiene la {e.version or 'versión antigua'}, que no se actualiza sola: hay que instalarla a mano una vez"
    elif sin_noticias_min is None or sin_noticias_min > 30:
        clave, texto = "sin_noticias", "No se conecta a Central " + (f"desde hace {sin_noticias_min // 60} h {sin_noticias_min % 60} min" if sin_noticias_min is not None else "todavía") + ": revisa que tenga internet y el programa abierto"
    elif de_esta and e.actualizacion_estado == "descargada":
        clave, texto = "aceptar", "Descargada: falta que en la tienda pulsen «Actualizar ahora» (o la instala sola al volver a abrir el programa)"
    elif v.subida and e.ultimo_parte and e.ultimo_parte > v.subida:
        clave, texto = "descargando", "Avisada: la está descargando"
    else:
        clave, texto = "pendiente", "La recogerá en su próxima conexión (como mucho 10 minutos)"
    return {"id": e.id, "tienda": e.tienda.nombre if e.tienda else "", "equipo": e.nombre or e.machine_id, "version": e.version,
            "estado": clave, "texto": texto, "ultimo_parte": e.ultimo_parte.isoformat() + "Z" if e.ultimo_parte else None}


@pos_bp.get("/versiones")
def listar_versiones():
    versiones = sorted(PosVersion.query.all(), key=lambda v: _num_version(v.version), reverse=True)
    return jsonify({"versiones": [_version_dict(v) for v in versiones], "firma_lista": _clave_privada() is not None,
                    "espacio": _espacio()})


@pos_bp.post("/versiones/limpiar")
def limpiar_versiones():
    """Botón «Liberar espacio»: borra los zips viejos que ya no se ofrecen a ninguna tienda."""
    liberado = _limpiar_versiones()
    return jsonify({"liberado": liberado, "espacio": _espacio()})


def _mb(n):
    return f"{(n or 0) / 1048576:.0f} MB"


@pos_bp.post("/versiones")
def subir_version():
    """Sube el paquete de compilar.ps1. Se comprueba que es un POS compilado sin datos dentro y se firma."""
    import zipfile
    if not _clave_privada():
        return jsonify({"error": "Falta POS_CLAVE_PRIVADA en Railway: sin ella no se pueden firmar las actualizaciones"}), 503
    f = request.files.get("paquete")
    version = (request.form.get("version") or "").strip()
    notas = (request.form.get("notas") or "").strip()[:3000]
    if not f:
        return jsonify({"error": "Elige el archivo .zip que hace compilar.ps1"}), 400
    if not VERSION_VALIDA.fullmatch(version):
        return jsonify({"error": "Escribe la versión con tres números, por ejemplo 2.1.0"}), 400
    if PosVersion.query.filter_by(version=version).first():
        return jsonify({"error": f"Ya hay una actualización con la versión {version}"}), 409
    os.makedirs(_carpeta_versiones(), exist_ok=True)
    nombre = f"FirztnetPOS-{version}.zip"
    ruta = os.path.join(_carpeta_versiones(), nombre)
    # Antes de guardar: que quepa. Si no, primero se borran los zips viejos que ya no se ofrecen a nadie.
    necesita = (request.content_length or 0) + MARGEN_DISCO
    if (_espacio()["libre"] or 0) < necesita:
        _limpiar_versiones()
    esp = _espacio()
    if esp["libre"] is not None and esp["libre"] < necesita:
        return jsonify({"error": f"No queda espacio en el disco de Central: hay {_mb(esp['libre'])} libres y hacen falta unos {_mb(necesita)}. "
                                 f"Las actualizaciones ocupan {_mb(esp['versiones'])} y las copias de las tiendas {_mb(esp['copias'])}. "
                                 "Borra versiones viejas o amplía el volumen en Railway."}), 507
    try:
        f.save(ruta)
    except OSError as err:
        try:
            os.remove(ruta)
        except OSError:
            pass
        return jsonify({"error": f"No se pudo guardar el paquete en el disco de Central ({err.strerror or err}). "
                                 f"Quedan {_mb(_espacio()['libre'])} libres."}), 507
    try:
        tamano = os.path.getsize(ruta)
        if tamano > MAX_PAQUETE:
            raise ValueError("El paquete es demasiado grande")
        with zipfile.ZipFile(ruta) as z:
            nombres = z.namelist()
            if z.testzip() is not None:
                raise ValueError("El .zip está dañado")
        if not any(n.replace("\\", "/").endswith("FirztnetPOS/FirztnetPOS.exe") for n in nombres):
            raise ValueError("Ese .zip no es un paquete de Firztnet POS (no lleva FirztnetPOS/FirztnetPOS.exe)")
        prohibidos = [n for n in nombres if re.search(r"\.db$|generar_clave|\.clave_sesion", n)]
        if prohibidos:
            raise ValueError(f"El paquete lleva archivos que no debe: {', '.join(prohibidos[:3])}")
    except (zipfile.BadZipFile, ValueError) as err:
        os.remove(ruta)
        return jsonify({"error": str(err) if isinstance(err, ValueError) else "Ese archivo no es un .zip válido"}), 400
    h = hashlib.sha256()
    with open(ruta, "rb") as fh:
        for trozo in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(trozo)
    sha = h.hexdigest()
    firma = _firmar({"tipo": "actualizacion", "version": version, "sha256": sha, "tamano": tamano})
    v = PosVersion(version=version, notas=notas, archivo=nombre, sha256=sha, tamano=tamano, firma=firma)
    db.session.add(v)
    db.session.commit()
    _limpiar_versiones()   # se quedan solo los zips que hacen falta: el disco no se vuelve a llenar
    return jsonify(_version_dict(v)), 201


@pos_bp.route("/versiones/<int:vid>", methods=["PUT", "PATCH"])
def editar_version(vid):
    v = db.session.get(PosVersion, vid)
    if not v:
        return jsonify({"error": "No existe"}), 404
    data = request.get_json(silent=True) or {}
    if "notas" in data:
        v.notas = str(data.get("notas") or "").strip()[:3000]
    if data.get("destino") in ("prueba", "todas"):
        v.destino = data["destino"]
    if isinstance(data.get("tiendas"), list):
        validas = {t.id for t in PosTienda.query.all()}
        v.tiendas_json = json.dumps([int(x) for x in data["tiendas"] if str(x).isdigit() and int(x) in validas])
    if data.get("estado") in ("borrador", "publicada", "retirada"):
        if data["estado"] == "publicada" and v.destino == "prueba" and not _tiendas_de(v):
            return jsonify({"error": "Elige al menos una tienda de prueba, o publícala para todas"}), 400
        v.estado = data["estado"]
    db.session.commit()
    return jsonify(_version_dict(v))


@pos_bp.delete("/versiones/<int:vid>")
def borrar_version(vid):
    v = db.session.get(PosVersion, vid)
    if not v:
        return jsonify({"error": "No existe"}), 404
    try:
        os.remove(os.path.join(_carpeta_versiones(), v.archivo))
    except OSError:
        pass
    db.session.delete(v)
    db.session.commit()
    return jsonify({"ok": True})


def _carpeta_copias(e):
    raiz = os.environ.get("POS_COPIAS_DIR") or os.path.join(
        os.environ.get("RAILWAY_VOLUME_MOUNT_PATH") or os.path.dirname(os.path.dirname(os.path.dirname(__file__))), "pos-copias")
    return os.path.join(raiz, e.tienda.slug, str(e.id))


# ---------- Lo que usas tú (con tu login) ----------

def _tienda_dict(t, completa=False):
    equipos = t.equipos.order_by(PosEquipo.id).all()
    hoy = hoy_madrid()
    ficha = LocalCliente.query.filter_by(sistema="pos", slug=t.slug).first()
    d = {
        "clase": ficha.clase if ficha else None,
        "id": t.id, "slug": t.slug, "nombre": t.nombre, "nif": t.nif, "estado": t.estado, "modo": t.modo,
        "cuota": (t.cuota_cents or 0) / 100, "pagado_hasta": t.pagado_hasta.isoformat() if t.pagado_hasta else None,
        "prueba_hasta": t.prueba_hasta.isoformat() if t.prueba_hasta else None,
        "dias_gracia": _gracia(t), "dias_sin_conexion": t.dias_sin_conexion, "max_equipos": t.max_equipos,
        "contacto_nombre": t.contacto_nombre, "contacto_telefono": t.contacto_telefono, "contacto_email": t.contacto_email,
        "notas": t.notas, "codigo_pista": t.codigo_pista, "codigo_guardado": bool(t.codigo_cifrado), "creado": t.creado.isoformat() + "Z" if t.creado else None,
        "impago": bool(t.modo == "cuota" and t.estado == "activa" and t.pagado_hasta and cuotas.tramo_de(t.pagado_hasta, hoy) == "vencido"),
        "tramo": cuotas.tramo_de(t.pagado_hasta, hoy) if t.modo == "cuota" and t.estado == "activa" and t.pagado_hasta else None,
        "primer_pago": cuotas.primer_pago(t.cuota_cents, (ficha.dia_pago if ficha else None) or 1, hoy) if t.modo == "cuota" and not t.pagado_hasta and t.cuota_cents else None,
        "equipos": [],
    }
    for e in equipos:
        try:
            datos = json.loads(e.datos_json or "{}")
        except ValueError:
            datos = {}
        horas = (datetime.utcnow() - e.ultimo_parte).total_seconds() / 3600 if e.ultimo_parte else None
        d["equipos"].append({
            "id": e.id, "nombre": e.nombre, "machine_id": e.machine_id, "activo": e.activo, "version": e.version,
            "ultimo_parte": e.ultimo_parte.isoformat() + "Z" if e.ultimo_parte else None,
            "sin_noticias_horas": round(horas, 1) if horas is not None else None,
            "ultima_copia": e.ultima_copia, "reloj_atrasado": e.reloj_atrasado, "datos": datos,
            "actualizacion": {"estado": e.actualizacion_estado, "version": e.actualizacion_version, "detalle": e.actualizacion_detalle,
                              "fecha": e.actualizacion_fecha.isoformat() + "Z" if e.actualizacion_fecha else None} if e.actualizacion_estado else None,
            "copias": sorted(os.listdir(_carpeta_copias(e)), reverse=True)[:COPIAS_A_GUARDAR] if completa and os.path.isdir(_carpeta_copias(e)) else [],
        })
    return d


def _leer_tienda(t, data):
    if "nombre" in data:
        nombre = _texto(data, "nombre", 120)
        if not nombre:
            raise ValueError("El nombre de la tienda es obligatorio")
        t.nombre = nombre
    for campo, maximo in (("nif", 20), ("contacto_nombre", 120), ("contacto_telefono", 40), ("contacto_email", 160), ("notas", 2000)):
        if campo in data:
            setattr(t, campo, _texto(data, campo, maximo))
    if "modo" in data:
        if data["modo"] not in ("cuota", "unico"):
            raise ValueError("Elige cuota mensual o pago único")
        t.modo = data["modo"]
    if "estado" in data:
        if data["estado"] not in ("prueba", "activa", "suspendida", "baja"):
            raise ValueError("Estado no válido")
        t.estado = data["estado"]
    if "cuota" in data:
        try:
            t.cuota_cents = int(round(float(str(data["cuota"] or 0).replace(",", ".")) * 100))
        except ValueError:
            raise ValueError("Importe no válido")
    for campo, minimo, maximo in (("dias_gracia", cuotas.DIAS_VENCIDO - 1, 60), ("dias_sin_conexion", 3, 90), ("max_equipos", 1, 20)):
        if campo in data:
            try:
                valor = int(data[campo])
            except (TypeError, ValueError):
                raise ValueError(f"Número no válido en {campo}")
            setattr(t, campo, max(minimo, min(maximo, valor)))
    for campo in ("pagado_hasta", "prueba_hasta"):
        if campo in data:
            setattr(t, campo, _fecha(data[campo]))
    if t.modo == "cuota" and t.estado == "activa" and not t.pagado_hasta:
        dia = data.get("dia_pago")
        hoy = hoy_madrid()
        t.pagado_hasta = cuotas.sumar_meses(cuotas.ancla(dia, hoy) if isinstance(dia, int) and 1 <= dia <= 28 else hoy, 1)


@pos_bp.get("/estado")
def estado_configuracion():
    clave = _clave_privada()
    publica = None
    if clave:
        from cryptography.hazmat.primitives import serialization
        publica = base64.b64encode(clave.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)).decode()
    return jsonify({"licencias": bool(clave), "migracion": bool(os.environ.get("POS_SECRETO_ANTIGUO")), "clave_publica": publica})


@pos_bp.get("/tiendas")
def listar_tiendas():
    return jsonify([_tienda_dict(t) for t in PosTienda.query.order_by(PosTienda.nombre).all()])


@pos_bp.get("/tiendas/<int:tid>")
def ver_tienda(tid):
    return jsonify(_tienda_dict(PosTienda.query.get_or_404(tid), completa=True))


@pos_bp.post("/tiendas")
def crear_tienda():
    data = request.get_json(silent=True) or {}
    t = PosTienda(slug=_slug(data.get("nombre")), nombre="", estado="activa", modo="cuota")
    try:
        _leer_tienda(t, {"estado": "activa", **data})
    except ValueError as err:
        return jsonify({"error": str(err)}), 400
    t.slug = _slug(t.nombre)
    codigo = _codigo_nuevo(t)
    db.session.add(t)
    db.session.flush()
    sincronizar_ficha(t)
    ficha = LocalCliente.query.filter_by(sistema="pos", slug=t.slug).first()
    ficha.clase = data.get("clase") if data.get("clase") in cuotas.CLASES else None
    ficha.dia_pago = data["dia_pago"] if isinstance(data.get("dia_pago"), int) and 1 <= data["dia_pago"] <= 28 else None
    db.session.commit()
    return jsonify({**_tienda_dict(t), "codigo": codigo}), 201


@pos_bp.route("/tiendas/<int:tid>", methods=["PUT", "PATCH"])
def editar_tienda(tid):
    t = PosTienda.query.get_or_404(tid)
    try:
        _leer_tienda(t, request.get_json(silent=True) or {})
    except ValueError as err:
        return jsonify({"error": str(err)}), 400
    sincronizar_ficha(t)
    db.session.commit()
    return jsonify(_tienda_dict(t))


@pos_bp.delete("/tiendas/<int:tid>")
def borrar_tienda(tid):
    """Borra la tienda de Central: sus ordenadores, sus copias guardadas aquí y su ficha en «Clientes de sistemas».
    Los cobros ya apuntados en «Ventas» se quedan (son tu contabilidad). La prueba gratis de cada ordenador
    sigue apuntada, para que no pueda empezar otra."""
    import shutil
    from app.models import EventoCliente, InformeMensual, SistemaVigilado
    t = PosTienda.query.get_or_404(tid)
    nombre = t.nombre
    for carpeta in {os.path.dirname(_carpeta_copias(e)) for e in t.equipos.all()}:  # la carpeta de la tienda entera
        shutil.rmtree(carpeta, ignore_errors=True)
    shutil.rmtree(os.path.join(_raiz_pos(), "fotos-web", str(t.id)), ignore_errors=True)   # las fotos de su web de pedidos
    PosPrueba.query.filter_by(tienda_id=t.id).update({"tienda_id": None})
    l = LocalCliente.query.filter_by(sistema="pos", slug=t.slug).first()
    if l:
        EventoCliente.query.filter_by(local_id=l.id).delete()
        InformeMensual.query.filter_by(local_id=l.id).delete()
        SistemaVigilado.query.filter_by(local_id=l.id).delete()
        from app import cobros
        cobros.cerrar_de(l)
        db.session.delete(l)
    db.session.delete(t)
    _foto_del_dia_segura()
    db.session.commit()
    return jsonify({"ok": True, "borrada": nombre})


def _foto_del_dia_segura():
    """Recalcula la foto de hoy del cuadro de mando (sin la tienda borrada)."""
    try:
        from app.routes.central import _foto_del_dia
        db.session.flush()
        _foto_del_dia()
    except Exception:  # noqa: BLE001  (el cuadro se rehace solo con el siguiente parte)
        pass


@pos_bp.post("/tiendas/<int:tid>/codigo")
def nuevo_codigo(tid):
    t = PosTienda.query.get_or_404(tid)
    codigo = _codigo_nuevo(t)
    db.session.commit()
    return jsonify({"codigo": codigo})


@pos_bp.get("/tiendas/<int:tid>/codigo")
def ver_codigo(tid):
    """Vuelve a mostrar el código vigente (solo con tu login del panel)."""
    t = PosTienda.query.get_or_404(tid)
    codigo = _codigo_guardado(t)
    if not codigo:
        return jsonify({"error": "Este código se creó antes de poder guardarse. Genera uno nuevo: desde entonces podrás verlo siempre."}), 404
    return jsonify({"codigo": codigo})


@pos_bp.post("/tiendas/<int:tid>/pago")
def registrar_pago(tid):
    """Te ha pagado: la cuota avanza los meses pagados y queda apuntado como venta cobrada, todo a la vez.
    Mandar dos veces el mismo «id_operacion» es un solo pago."""
    from app import cobros
    from app.routes.central_extra import falta_elegir, leer_desde
    t = PosTienda.query.get_or_404(tid)
    data = request.get_json(silent=True) or {}
    desde, dia = leer_desde(data)
    try:
        meses = max(1, min(24, int(data.get("meses") or 1)))
        importe = round(float(str(data.get("importe") or (t.cuota_cents or 0) / 100 * meses).replace(",", ".")), 2)
    except (ValueError, TypeError, OverflowError):
        return jsonify({"error": "Importe no válido"}), 400
    if not 0 <= importe <= 100000:
        return jsonify({"error": "Importe no válido"}), 400
    metodo = str(data.get("metodo") or "").strip()[:40]
    hoy = hoy_madrid()
    try:
        clave = cobros.leer_clave(data.get("id_operacion"))
        ficha = LocalCliente.query.filter_by(sistema="pos", slug=t.slug).first()
        if not ficha:
            sincronizar_ficha(t)
            db.session.commit()
            ficha = LocalCliente.query.filter_by(sistema="pos", slug=t.slug).first()
        venta = Venta(negocio="firztweb", tipo="sistema", cliente_nombre=t.nombre[:150], importe=importe, cobrado=True,
                      sistema="pos", local_id=ficha.id, fecha=hoy) if importe > 0 else None

        def aplicar(_):
            t = PosTienda.query.get(tid)
            if t.modo == "cuota":
                t.pagado_hasta = adelantar_tienda(t, LocalCliente.query.filter_by(sistema="pos", slug=t.slug).first(), meses, hoy, desde, dia)
            if t.estado in ("prueba", "suspendida"):
                t.estado = "activa"
            if venta is not None:
                concepto = f"{'Cuota' if t.modo == 'cuota' else 'Licencia'} Punto de venta · {t.nombre}"
                if t.modo == "cuota":
                    concepto += f" · {meses} mes(es) hasta {t.pagado_hasta.strftime('%d/%m/%Y')}"
                venta.descripcion = concepto + (f" · {metodo}" if metodo else "")
            sincronizar_ficha(t)
            return True, t.pagado_hasta.isoformat() if t.modo == "cuota" else ""
        cobros.registrar(ficha.id, venta, clave, meses, round(importe * 100), metodo, hoy, aplicar)
    except cuotas.FaltaElegir as e:
        return falta_elegir(e)
    except cobros.ErrorCobro as e:
        return jsonify({"error": str(e)}), e.codigo
    return jsonify(_tienda_dict(PosTienda.query.get(tid)))


@pos_bp.post("/equipos/<int:eid>/desactivar")
def desactivar_equipo(eid):
    e = PosEquipo.query.get_or_404(eid)
    e.activo = False
    e.token_hash = None
    sincronizar_ficha(e.tienda)
    db.session.commit()
    return jsonify({"ok": True})


# ---------- Contraseña olvidada en la tienda: código de rescate ----------
VENTANA_RESCATE = 900  # 15 min; el POS acepta el tramo actual y los dos anteriores (unos 30-45 min)


def _codigo_rescate(clave_copias, machine_id, usuario, tramo):
    """El mismo cálculo que hace el POS (licencia.py · codigo_rescate). Usa la clave que solo tienen el equipo y Central."""
    k = hmac.new(clave_copias.encode(), b"firztnet-pos-rescate", hashlib.sha256).digest()
    d = hmac.new(k, f"{machine_id}|{usuario.strip().lower()}|{tramo}".encode(), hashlib.sha256).digest()
    return base64.b32encode(d).decode()[:8]


@pos_bp.post("/equipos/<int:eid>/rescate")
def codigo_rescate(eid):
    """Código de 8 letras para que la tienda restablezca la contraseña de un usuario en ESE ordenador (POS 2.5.0 o posterior).
    Se comprueba en el propio POS, sin internet; vale unos 30 minutos y una sola vez."""
    e = PosEquipo.query.get_or_404(eid)
    usuario = _texto(request.get_json(silent=True) or {}, "usuario", 60) or "admin"
    if not e.activo:
        return jsonify({"error": "Ese ordenador está desactivado"}), 400
    if not e.clave_copias:
        return jsonify({"error": "Ese ordenador aún no se ha enlazado con Central: hay que restablecerla en la tienda con la herramienta de Firztnet"}), 400
    tramo = int(time.time() // VENTANA_RESCATE)
    codigo = _codigo_rescate(e.clave_copias, e.machine_id, usuario, tramo)
    return jsonify({
        "codigo": f"{codigo[:4]}-{codigo[4:]}", "usuario": usuario, "equipo": e.nombre or e.machine_id,
        "minutos": 30, "version": e.version,
        "aviso": None if (e.version and _num_version(e.version) >= _num_version("2.5.0")) else
                 "Ese ordenador tiene una versión anterior a la 2.5.0: actualízalo antes para poder usar el código",
    })


@pos_bp.post("/tiendas/<int:tid>/licencia-manual")
def licencia_manual(tid):
    """Para un ordenador sin internet: licencia firmada para pegar a mano (no informa a Central hasta tener código)."""
    t = PosTienda.query.get_or_404(tid)
    machine = _machine(request.get_json(silent=True) or {})
    if not machine:
        return jsonify({"error": "Escribe el ID del equipo (12 cifras) que sale en su pantalla de activación"}), 400
    if not _clave_privada():
        return jsonify({"error": "Falta configurar POS_CLAVE_PRIVADA en Railway"}), 503
    return jsonify({"licencia": licencia_de(t, machine, manual=True)})


@pos_bp.get("/equipos/<int:eid>/copias/<nombre>")
def descargar_copia(eid, nombre):
    """Descarga una copia ya descifrada: el archivo pos.db tal cual, para devolvérselo a la tienda."""
    from io import BytesIO
    from cryptography.fernet import Fernet, InvalidToken
    e = PosEquipo.query.get_or_404(eid)
    if not re.fullmatch(r"\d{8}-\d{6}\.enc", nombre):
        return jsonify({"error": "Copia no válida"}), 400
    ruta = os.path.join(_carpeta_copias(e), nombre)
    if not os.path.isfile(ruta):
        return jsonify({"error": "Esa copia ya no existe"}), 404
    try:
        with open(ruta, "rb") as f:
            datos = Fernet(e.clave_copias.encode()).decrypt(f.read())
    except (InvalidToken, ValueError):
        return jsonify({"error": "No se pudo descifrar la copia"}), 500
    return send_file(BytesIO(datos), as_attachment=True, download_name=f"pos-{e.tienda.slug}-{nombre[:15]}.db", mimetype="application/octet-stream")
