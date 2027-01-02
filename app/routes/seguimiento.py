from urllib.parse import quote
from datetime import datetime
from flask import Blueprint, jsonify, request
from app import db, ordenes
from app.models import Reparacion, ConfiguracionNegocio, SolicitudServicio
from app.presupuestos_firmados import ErrorPresupuesto, decidir, version
from app import limiter

seguimiento_bp = Blueprint("seguimiento", __name__)

ETIQUETAS_ESTADO = {
    "recibido": "Recibido",
    "diagnostico": "En diagnóstico",
    "reparacion": "En reparación",
    "listo": "Listo para recoger",
    "entregado": "Entregado",
    "no_reparable": "No reparable",
    "contratado": "Contratado",
    "en_proceso": "En proceso",
    "completado": "Completado",
}

MENSAJE_NO_ENCONTRADO = "No se encontró ninguna reparación con esos datos"

# Límites del formulario público (para que un robot no pueda llenar la base de datos)
MAX_NOMBRE = 100
MAX_EMAIL = 120
MAX_MENSAJE = 2000
CAMPO_TRAMPA = "sitio_web"  # campo oculto en las webs: una persona nunca lo rellena, un robot sí


def _avisar_solicitud(titulo, nombre, telefono, mensaje, negocio=None):
    """Te manda un Telegram cuando alguien escribe desde la web o desde su página de seguimiento."""
    from app.notificaciones import enviar_telegram
    texto = f"📩 {titulo}"
    if negocio:
        texto += f" ({'Firztweb' if negocio == 'firztweb' else 'Firztnet'})"
    texto += f"\n👤 {nombre or '—'}\n📞 {telefono or '—'}"
    if mensaje:
        texto += f"\n💬 {mensaje[:300]}{'…' if len(mensaje) > 300 else ''}"
    try:
        enviar_telegram(texto)
    except Exception:
        pass  # si Telegram falla, la solicitud se guarda igual


def _enlace_whatsapp_negocio(telefono, numero_orden):
    if not telefono:
        return None
    solo_digitos = "".join(ch for ch in telefono if ch.isdigit())
    if not solo_digitos.startswith("34") and len(solo_digitos) == 9:
        solo_digitos = "34" + solo_digitos  # prefijo España si no lo trae
    mensaje = quote(f"Hola, quería preguntar por mi reparación nº {numero_orden}")
    return f"https://wa.me/{solo_digitos}?text={mensaje}"


def _etiqueta(r):
    """Lo que lee el cliente."""
    como = ordenes.resultado(r)
    if r.estado_actual == "no_reparable" and como == "rechazado":
        return "Servicio no realizado" if ordenes.tipo(r) == "domicilio" else "Sin reparar · puedes pasar a recogerlo"
    if r.estado_actual == "entregado" and como in ("sin_arreglo", "rechazado"):
        return "Devuelto sin reparar"
    return ETIQUETAS_ESTADO.get(r.estado_actual, r.estado_actual)


def _respuesta_seguimiento(reparacion):
    """Solo información no sensible — nada de precios, datos de otros
    clientes, ni nada del negocio en general. Sí incluye el propio
    token: si el cliente llegó aquí por token o tras identificarse con
    nº de orden + DNI/teléfono, ya ha demostrado que es su reparación,
    y lo necesita para poder firmar el presupuesto después."""
    negocio = ConfiguracionNegocio.obtener()
    return {
        "token_seguimiento": reparacion.token_seguimiento,
        "numero_orden": reparacion.numero_orden,
        "wifi_ssid": reparacion.wifi_ssid,
        "tipo_trabajo": reparacion.tipo_trabajo or "taller",
        "equipo": reparacion.equipo,
        "estado_actual": reparacion.estado_actual,
        "estado_label": _etiqueta(reparacion),
        "resultado": ordenes.resultado(reparacion),
        "fecha_recepcion": (reparacion.fecha_recepcion.isoformat() + "Z") if reparacion.fecha_recepcion else None,
        "fecha_estimada": reparacion.fecha_estimada.isoformat() if reparacion.fecha_estimada else None,
        "fecha_entrega": (reparacion.fecha_entrega.isoformat() + "Z") if reparacion.fecha_entrega else None,
        "fecha_fin_garantia": (reparacion.fecha_fin_garantia.isoformat() + "Z") if reparacion.fecha_fin_garantia else None,
        "motivo_no_reparable": reparacion.motivo_no_reparable if ordenes.resultado(reparacion) == "sin_arreglo" else None,
        "enlace_whatsapp_negocio": _enlace_whatsapp_negocio(negocio.telefono, reparacion.numero_orden),
        "presupuesto": {
            "importe": float(reparacion.presupuesto_importe),
            "descripcion": reparacion.presupuesto_descripcion,
            "estado": reparacion.presupuesto_estado,
            "version": version(reparacion),
        } if reparacion.presupuesto_importe is not None else None,
    }


@seguimiento_bp.get("/<token>")
@limiter.limit("30 per minute")
def consultar_seguimiento(token):
    """Ruta pública (sin login) para el enlace que le mandamos al
    cliente por email/WhatsApp — el token ya identifica su reparación,
    sin más comprobación."""
    reparacion = Reparacion.query.filter_by(token_seguimiento=token).first()
    if not reparacion:
        return jsonify({"error": "No se encontró ninguna reparación con ese enlace"}), 404
    return jsonify(_respuesta_seguimiento(reparacion))


@seguimiento_bp.post("/buscar")
@limiter.limit("10 per minute")  # aquí es donde más importa: nº de orden es adivinable, esto frena probar muchos de golpe
def buscar_por_numero_y_dato():
    """Segunda vía de acceso: si el cliente perdió el enlace pero
    recuerda su nº de orden, puede consultarlo con su DNI o teléfono
    como comprobación (para que no sea tan simple mirar reparaciones
    ajenas solo probando números de orden, que son correlativos)."""
    data = request.get_json() or {}
    numero_orden = (data.get("numero_orden") or "").strip()
    identificador = (data.get("identificador") or "").strip()

    if not numero_orden or not identificador:
        return jsonify({"error": "Indica el nº de orden y tu DNI o teléfono"}), 400

    reparacion = Reparacion.query.filter_by(numero_orden=numero_orden).first()
    if not reparacion or not reparacion.cliente:
        return jsonify({"error": MENSAJE_NO_ENCONTRADO}), 404

    cliente = reparacion.cliente
    id_normalizado = identificador.upper().replace(" ", "").replace("-", "")
    coincide_nif = bool(cliente.nif) and cliente.nif.upper().replace(" ", "").replace("-", "") == id_normalizado

    # El teléfono tiene que coincidir ENTERO (se comparan los 9 últimos dígitos,
    # para que dé igual si el cliente pone el +34 o no). Antes bastaba con que lo
    # escrito "estuviera dentro" del teléfono, y con un solo dígito ya entraba.
    solo_digitos_input = "".join(ch for ch in identificador if ch.isdigit())
    solo_digitos_telefono = "".join(ch for ch in (cliente.telefono or "") if ch.isdigit())
    coincide_telefono = (
        len(solo_digitos_input) >= 9
        and len(solo_digitos_telefono) >= 9
        and solo_digitos_input[-9:] == solo_digitos_telefono[-9:]
    )

    if not (coincide_nif or coincide_telefono):
        return jsonify({"error": MENSAJE_NO_ENCONTRADO}), 404

    return jsonify(_respuesta_seguimiento(reparacion))


@seguimiento_bp.post("/<token>/solicitar-servicio")
@limiter.limit("10 per minute")
def solicitar_servicio(token):
    """El cliente pide un nuevo servicio desde su propia página, sin
    tener que llamar. Solo queda registrado para que tú lo veas y le
    des de alta la reparación cuando quieras."""
    reparacion = Reparacion.query.filter_by(token_seguimiento=token).first()
    if not reparacion or not reparacion.cliente:
        return jsonify({"error": "No se encontró ninguna reparación con ese enlace"}), 404

    data = request.get_json() or {}
    mensaje = (data.get("mensaje") or "").strip()
    if len(mensaje) > MAX_MENSAJE:
        return jsonify({"error": f"El mensaje es demasiado largo (máximo {MAX_MENSAJE} caracteres)"}), 400
    solicitud = SolicitudServicio(cliente_id=reparacion.cliente_id, mensaje=mensaje or None, origen="existente", negocio="firztnet")
    db.session.add(solicitud)
    db.session.commit()
    _avisar_solicitud(f"Un cliente pide un nuevo servicio (orden {reparacion.numero_orden})", reparacion.cliente.nombre, reparacion.cliente.telefono, mensaje)
    return jsonify(solicitud.to_dict()), 201


@seguimiento_bp.post("/solicitar-presupuesto")
@limiter.limit("10 per minute")  # formulario público sin token — mismo límite que /buscar, para evitar abuso
@limiter.limit("20 per day")  # y un máximo diario por persona: nadie de verdad pide 20 presupuestos en un día
def solicitar_presupuesto_publico():
    """Formulario público para gente que TODAVÍA NO es cliente — sin
    necesitar ningún nº de orden ni historial previo. Si el teléfono ya
    coincide con un cliente existente, se reutiliza su ficha en vez de
    duplicarla; si no, se crea un CONTACTO (no es cliente hasta que se
    pulsa "Convertir en cliente" en el panel). La usan tanto la web de
    Firztnet como la de Firztweb, así que hay que distinguir de cuál
    de las dos viene cada solicitud."""
    from app.models import Cliente

    data = request.get_json() or {}

    # Trampa para robots: si viene relleno el campo oculto, se responde "ok" pero no se guarda nada
    # (así el robot cree que ha funcionado y no insiste).
    if (data.get(CAMPO_TRAMPA) or "").strip():
        return jsonify({"ok": True}), 201

    nombre = (data.get("nombre") or "").strip()
    telefono = (data.get("telefono") or "").strip()
    email = (data.get("email") or "").strip() or None
    mensaje = (data.get("mensaje") or "").strip()
    if not nombre or not telefono:
        return jsonify({"error": "El nombre y el teléfono son obligatorios"}), 400
    if len(nombre) > MAX_NOMBRE:
        return jsonify({"error": "El nombre es demasiado largo"}), 400
    digitos = "".join(ch for ch in telefono if ch.isdigit())
    if not (9 <= len(digitos) <= 15) or any(ch not in "0123456789+ -()." for ch in telefono):
        return jsonify({"error": "Escribe un teléfono válido (al menos 9 cifras)"}), 400
    if email and (len(email) > MAX_EMAIL or "@" not in email or " " in email):
        return jsonify({"error": "El email no es válido"}), 400
    if len(mensaje) > MAX_MENSAJE:
        return jsonify({"error": f"El mensaje es demasiado largo (máximo {MAX_MENSAJE} caracteres)"}), 400

    negocio = (data.get("negocio") or "firztnet").strip().lower()
    if negocio not in {"firztnet", "firztweb"}:
        negocio = "firztnet"  # valor seguro por defecto — así una web vieja en caché que no mande este campo no se pierde

    # Desde la tarjeta digital: queda escrito en la solicitud y en el aviso, para saber de dónde llegó
    desde_tarjeta = (data.get("desde") or "").strip().lower() == "tarjeta"
    if desde_tarjeta:
        mensaje = f"📇 Desde la tarjeta digital. {mensaje}".strip()[:MAX_MENSAJE]

    cliente = Cliente.query.filter_by(telefono=telefono).first()
    if not cliente:
        cliente = Cliente(nombre=nombre, telefono=telefono, email=email, es_contacto=True, negocios=negocio)
        db.session.add(cliente)
        db.session.flush()  # para tener ya su id antes de crear la solicitud
    elif cliente.es_contacto:
        cliente.anadir_negocio(negocio)  # sigue siendo un contacto: anotamos también por dónde más ha escrito

    solicitud = SolicitudServicio(cliente_id=cliente.id, mensaje=mensaje or None, origen="nuevo_contacto", negocio=negocio)
    db.session.add(solicitud)
    db.session.commit()
    _avisar_solicitud("Nueva solicitud desde tu tarjeta digital" if desde_tarjeta else "Nueva solicitud de presupuesto desde la web",
                      nombre, telefono, mensaje, negocio)
    return jsonify(solicitud.to_dict()), 201


@seguimiento_bp.post("/<token>/presupuesto/firmar")
@limiter.limit("10 per minute")
def firmar_presupuesto(token):
    """El cliente acepta o rechaza el presupuesto, con firma dibujada
    en pantalla (o solo un clic de rechazo, que no necesita firma)."""
    reparacion = Reparacion.query.filter_by(token_seguimiento=token).first()
    if not reparacion:
        return jsonify({"error": "No se encontró ninguna reparación con ese enlace"}), 404
    if reparacion.presupuesto_importe is None:
        return jsonify({"error": "Esta reparación no tiene ningún presupuesto pendiente"}), 400

    data = request.get_json() or {}
    aceptado = data.get("aceptado")
    if aceptado is None:
        return jsonify({"error": "Falta indicar si se acepta o rechaza"}), 400

    vista = data.get("version")
    try:
        nuevo = decidir(reparacion, bool(aceptado), data.get("firma_png"), data.get("nombre_firmante"), vista if isinstance(vista, int) else None)
    except ErrorPresupuesto as e:
        return jsonify({"error": str(e)}), e.codigo
    reparacion = Reparacion.query.filter_by(token_seguimiento=token).first()
    if not nuevo:
        return jsonify(_respuesta_seguimiento(reparacion))

    from app.notificaciones import enviar_telegram
    cliente_nombre = reparacion.cliente.nombre if reparacion.cliente else "—"
    if aceptado:
        enviar_telegram(f"✅ {cliente_nombre} ACEPTÓ el presupuesto de {reparacion.equipo} (orden {reparacion.numero_orden}) — {float(reparacion.presupuesto_importe):.2f} €")
    else:
        enviar_telegram(f"❌ {cliente_nombre} RECHAZÓ el presupuesto de {reparacion.equipo} (orden {reparacion.numero_orden})")

    return jsonify(_respuesta_seguimiento(reparacion))
