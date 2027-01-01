"""Presupuestos de proyectos (webs, sistemas de gestión, mantenimientos…), con pagos únicos y cuotas mensuales.

· En el panel: crear, editar, duplicar y borrar; «Enviar por WhatsApp» deja el presupuesto como enviado y da el
  enlace público y el mensaje ya escrito.
· El cliente abre el enlace (/propuesta/<token>) sin entrar en ningún sitio: lo ve con tu marca, lo acepta con su
  nombre y su firma o lo rechaza. Te llega un Telegram al abrirlo por primera vez y al responder.
Los presupuestos de una reparación siguen en su sitio (routes/presupuestos.py); esto es para proyectos.
"""
import re
from datetime import datetime

from flask import Blueprint, jsonify, request

from app.imagenes import leer_firma
from app.ip import ip_cliente
from app import db, limiter
from app.models import Cliente, ConfiguracionNegocio, LineaPropuesta, Propuesta

propuestas_bp = Blueprint("propuestas", __name__)

NEGOCIOS = {"firztweb", "firztnet"}
TIPOS_LINEA = {"unico", "mensual"}
MAX_LINEAS = 40
MAX_FIRMA = 300_000  # una firma dibujada en PNG ocupa bastante menos


def _texto(valor, maximo):
    return (str(valor or "")).strip()[:maximo]


def _numero(valor, nombre, minimo=0.0, maximo=1_000_000.0):
    try:
        n = round(float(str(valor).replace(",", ".")), 2)
    except (TypeError, ValueError):
        raise ValueError(f"{nombre}: escribe un número")
    if not (minimo <= n <= maximo):
        raise ValueError(f"{nombre}: fuera de rango")
    return n


def _siguiente_numero():
    """P-2026-001, P-2026-002… (se reinicia cada año)."""
    anio = datetime.utcnow().year
    ultimos = [p.numero for p in Propuesta.query.filter(Propuesta.numero.like(f"P-{anio}-%")).all()]
    n = max([int(x.rsplit("-", 1)[1]) for x in ultimos if re.fullmatch(rf"P-{anio}-\d+", x)] or [0]) + 1
    return f"P-{anio}-{n:03d}"


def _leer(data, p):
    """Rellena el presupuesto con lo que llega del panel. Devuelve un error en texto o None."""
    try:
        p.titulo = _texto(data.get("titulo"), 160) or "Presupuesto"
        p.negocio = data.get("negocio") if data.get("negocio") in NEGOCIOS else "firztweb"
        p.cliente_nombre = _texto(data.get("cliente_nombre"), 150)
        p.cliente_telefono = _texto(data.get("cliente_telefono"), 30)
        p.cliente_email = _texto(data.get("cliente_email"), 120) or None
        p.cliente_negocio = _texto(data.get("cliente_negocio"), 150) or None
        p.introduccion = _texto(data.get("introduccion"), 3000) or None
        p.condiciones = _texto(data.get("condiciones"), 3000) or None
        p.forma_pago = _texto(data.get("forma_pago"), 1000) or None
        p.validez_dias = int(_numero(data.get("validez_dias", 30), "La validez", 1, 365))
        p.iva_incluido = bool(data.get("iva_incluido", True))
        p.iva_pct = _numero(data.get("iva_pct", 21), "El IVA", 0, 30)
        lineas = data.get("lineas") or []
        if not isinstance(lineas, list) or not lineas:
            return "Añade al menos una línea"
        if len(lineas) > MAX_LINEAS:
            return f"Como mucho {MAX_LINEAS} líneas"
        nuevas = []
        for i, l in enumerate(lineas):
            concepto = _texto(l.get("concepto"), 200)
            if not concepto:
                return f"La línea {i + 1} no tiene concepto"
            nuevas.append(LineaPropuesta(
                orden=i, concepto=concepto, detalle=_texto(l.get("detalle"), 600) or None,
                tipo=l.get("tipo") if l.get("tipo") in TIPOS_LINEA else "unico",
                cantidad=_numero(l.get("cantidad", 1), f"Cantidad de la línea {i + 1}", 0.01, 9999),
                precio=_numero(l.get("precio", 0), f"Precio de la línea {i + 1}", -1_000_000, 1_000_000),
            ))
    except ValueError as e:
        return str(e)
    if not p.cliente_nombre:
        return "Falta el nombre del cliente"
    p.lineas = nuevas
    return None


def _vincular_cliente(p):
    """Si el teléfono ya es de un cliente o contacto, se enlaza; si no, se crea como contacto."""
    if not p.cliente_telefono:
        return
    cliente = Cliente.query.filter_by(telefono=p.cliente_telefono).first()
    if not cliente:
        cliente = Cliente(nombre=p.cliente_nombre, telefono=p.cliente_telefono, email=p.cliente_email, es_contacto=True, negocios=p.negocio)
        db.session.add(cliente)
        db.session.flush()
    elif cliente.es_contacto:
        cliente.anadir_negocio(p.negocio)
    p.cliente_id = cliente.id


def _avisar(texto):
    from app.notificaciones import enviar_telegram
    try:
        enviar_telegram(texto)
    except Exception:
        pass  # si Telegram falla, todo lo demás sigue igual


# -------------------- Panel (con sesión) --------------------

@propuestas_bp.get("")
def listar():
    estado = request.args.get("estado")
    q = Propuesta.query
    if estado:
        q = q.filter_by(estado=estado)
    return jsonify([p.to_dict(con_lineas=False) for p in q.order_by(Propuesta.creado.desc()).limit(300).all()])


@propuestas_bp.post("")
def crear():
    p = Propuesta(numero=_siguiente_numero())
    error = _leer(request.get_json() or {}, p)
    if error:
        return jsonify({"error": error}), 400
    _vincular_cliente(p)
    db.session.add(p)
    db.session.commit()
    return jsonify(p.to_dict()), 201


@propuestas_bp.get("/<int:pid>")
def ver(pid):
    return jsonify(Propuesta.query.get_or_404(pid).to_dict())


@propuestas_bp.route("/<int:pid>", methods=["PUT", "PATCH"])
def editar(pid):
    p = Propuesta.query.get_or_404(pid)
    if p.estado == "aceptado":
        return jsonify({"error": "Ya está aceptado: duplícalo para hacer uno nuevo"}), 409
    error = _leer(request.get_json() or {}, p)
    if error:
        return jsonify({"error": error}), 400
    _vincular_cliente(p)
    # Si ya lo había visto o rechazado y lo cambias, vuelve a quedar pendiente de respuesta
    if p.estado in ("visto", "rechazado"):
        p.estado = "enviado"
        p.respondido = None
        p.motivo_rechazo = None
    db.session.commit()
    return jsonify(p.to_dict())


@propuestas_bp.post("/<int:pid>/duplicar")
def duplicar(pid):
    o = Propuesta.query.get_or_404(pid)
    p = Propuesta(numero=_siguiente_numero(), titulo=o.titulo, negocio=o.negocio, cliente_id=o.cliente_id,
                  cliente_nombre=o.cliente_nombre, cliente_telefono=o.cliente_telefono, cliente_email=o.cliente_email,
                  cliente_negocio=o.cliente_negocio, introduccion=o.introduccion, condiciones=o.condiciones, forma_pago=o.forma_pago,
                  validez_dias=o.validez_dias, iva_incluido=o.iva_incluido, iva_pct=o.iva_pct)
    p.lineas = [LineaPropuesta(orden=l.orden, concepto=l.concepto, detalle=l.detalle, tipo=l.tipo, cantidad=l.cantidad, precio=l.precio)
                for l in o.lineas]
    db.session.add(p)
    db.session.commit()
    return jsonify(p.to_dict()), 201


@propuestas_bp.delete("/<int:pid>")
def borrar(pid):
    p = Propuesta.query.get_or_404(pid)
    if p.estado == "aceptado":
        return jsonify({"error": "Un presupuesto aceptado no se borra"}), 409
    db.session.delete(p)
    db.session.commit()
    return jsonify({"ok": True})


@propuestas_bp.post("/<int:pid>/enviado")
def marcar_enviado(pid):
    """Al pulsar «Enviar por WhatsApp»: queda como enviado (si era borrador) y se cuenta la validez desde hoy."""
    p = Propuesta.query.get_or_404(pid)
    if p.estado == "borrador":
        p.estado = "enviado"
    if not p.enviado:
        p.enviado = datetime.utcnow()
    db.session.commit()
    return jsonify(p.to_dict())


# -------------------- Página del cliente (sin sesión: entra con el enlace) --------------------

@propuestas_bp.get("/publico/<token>")
@limiter.limit("60 per minute")
def publico_ver(token):
    p = Propuesta.query.filter_by(token=token).first_or_404()
    if p.estado == "borrador":
        return jsonify({"error": "Este presupuesto todavía no está disponible"}), 404
    if not p.visto:
        p.visto = datetime.utcnow()
        if p.estado == "enviado":
            p.estado = "visto"
        db.session.commit()
        _avisar(f"👀 {p.cliente_nombre} ha abierto el presupuesto {p.numero} · {p.titulo}")
    negocio = ConfiguracionNegocio.obtener()
    datos = p.to_dict(publico=True)
    datos["emisor"] = {
        "marca": "Firztweb" if p.negocio == "firztweb" else (negocio.nombre_negocio or "Firztnet"),
        "titular": negocio.nombre_negocio, "telefono": negocio.telefono, "email": negocio.email,
        "nif": negocio.nif, "direccion": negocio.direccion,
    }
    return jsonify(datos)


@propuestas_bp.post("/publico/<token>/responder")
@limiter.limit("10 per minute")
def publico_responder(token):
    p = Propuesta.query.filter_by(token=token).first_or_404()
    if p.estado == "borrador":
        return jsonify({"error": "Este presupuesto todavía no está disponible"}), 404
    if p.estado == "aceptado":
        return jsonify({"error": "Este presupuesto ya está aceptado"}), 409
    if p.caducado():
        return jsonify({"error": "Este presupuesto ha caducado: pide uno actualizado"}), 409
    data = request.get_json() or {}
    if data.get("aceptado"):
        nombre = _texto(data.get("nombre"), 120)
        firma = str(data.get("firma") or "")
        if not nombre:
            return jsonify({"error": "Escribe tu nombre para aceptarlo"}), 400
        if not firma.startswith("data:image/png;base64,") or len(firma) > MAX_FIRMA:
            return jsonify({"error": "Firma en el recuadro para aceptarlo"}), 400
        try:
            leer_firma(firma)
        except ValueError:
            return jsonify({"error": "La firma no ha llegado bien. Vuelve a dibujarla."}), 400
        p.estado = "aceptado"
        p.firma_nombre = nombre
        p.firma_png = firma
        p.firma_ip = ip_cliente() or None  # solo si está comprobada (ver app/ip.py)
        p.motivo_rechazo = None
        aviso = f"✅ {p.cliente_nombre} ha ACEPTADO el presupuesto {p.numero} · {p.titulo}"
    else:
        p.estado = "rechazado"
        p.motivo_rechazo = _texto(data.get("motivo"), 600) or None
        aviso = f"❌ {p.cliente_nombre} ha rechazado el presupuesto {p.numero}" + (f": {p.motivo_rechazo}" if p.motivo_rechazo else "")
    p.respondido = datetime.utcnow()
    db.session.commit()
    _avisar(aviso)
    return jsonify(p.to_dict(publico=True))
