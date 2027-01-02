"""Envío del comprobante por email (vía la API de Resend, por HTTPS —
no por SMTP, porque Railway bloquea las conexiones salientes directas
a los puertos de correo) y generación del enlace de WhatsApp (wa.me)
con el mensaje ya redactado."""
import os
import base64
import urllib.parse
import urllib.request
import urllib.error
import json

# Configura estas dos variables de entorno antes de arrancar el servidor:
# RESEND_API_KEY  -> la API key que te da resend.com (gratis, sin tarjeta)
# EMAIL_REMITENTE -> el email que aparece como remitente. Mientras no
#   verifiques tu propio dominio en Resend, usa "onboarding@resend.dev"
#   (funciona igual, solo cambia lo que ve el cliente en el "De:").
RESEND_API_KEY = os.environ.get("RESEND_API_KEY")
EMAIL_REMITENTE = os.environ.get("EMAIL_REMITENTE", "onboarding@resend.dev")

MENSAJES = {
    "recepcion": (
        "Hola {nombre}, hemos recibido tu equipo ({equipo}) en Firztnet. "
        "Nº de orden: {numero_orden}. Te avisaremos en cuanto tengamos novedades."
    ),
    "entrega": (
        "Hola {nombre}, tu equipo ({equipo}) ya está reparado y listo. "
        "Garantía válida hasta el {garantia}. ¡Gracias por confiar en Firztnet!"
    ),
    "devuelto": "Hola {nombre}, te hemos devuelto tu equipo ({equipo}) sin reparar. Orden: {numero_orden}. ¡Gracias por confiar en Firztnet!",
    "sin_reparar": "Hola {nombre}, como no seguimos con la reparación, puedes pasar a recoger tu equipo ({equipo}) cuando quieras. Orden: {numero_orden}.",
    "no_reparable": (
        "Hola {nombre}, hemos revisado tu equipo ({equipo}) y lamentablemente no es reparable. "
        "Motivo: {motivo}. Puedes pasar a recogerlo cuando quieras."
    ),
}


def _texto_mensaje(reparacion, tipo):
    from app.ordenes import resultado
    como = resultado(reparacion)
    if tipo == "entrega" and como in ("sin_arreglo", "rechazado"):
        tipo = "devuelto"
    elif tipo == "no_reparable" and como == "rechazado":
        tipo = "sin_reparar"
    return MENSAJES.get(tipo, "Hola {nombre}, tenemos novedades sobre tu equipo.").format(
        nombre=reparacion.cliente.nombre.split(" ")[0] if reparacion.cliente else "",
        equipo=reparacion.equipo,
        numero_orden=reparacion.numero_orden,
        garantia=reparacion.fecha_fin_garantia.strftime("%d/%m/%Y") if reparacion.fecha_fin_garantia else "",
        motivo=reparacion.motivo_no_reparable or "",
    )


def enviar_email_comprobante(reparacion, tipo, pdf_buffer, nombre_archivo):
    """Envía el PDF adjunto al email del cliente vía la API de Resend.
    Requiere que el cliente tenga email guardado y que RESEND_API_KEY
    esté configurada como variable de entorno."""
    if not reparacion.cliente or not reparacion.cliente.email:
        return {"enviado": False, "motivo": "El cliente no tiene email registrado"}
    if not RESEND_API_KEY:
        return {"enviado": False, "motivo": "Falta configurar RESEND_API_KEY"}

    pdf_base64 = base64.b64encode(pdf_buffer.getvalue()).decode("ascii")

    payload = json.dumps({
        "from": f"Firztnet <{EMAIL_REMITENTE}>",
        "to": [reparacion.cliente.email],
        "subject": f"Firztnet — {tipo.replace('_', ' ')} · orden {reparacion.numero_orden}",
        "text": _texto_mensaje(reparacion, tipo),
        "attachments": [{"filename": nombre_archivo, "content": pdf_base64}],
    }).encode("utf-8")

    req = urllib.request.Request(
        "https://api.resend.com/emails",
        data=payload,
        headers={
            "Authorization": f"Bearer {RESEND_API_KEY}",
            "Content-Type": "application/json",
            # Sin esto, algunas peticiones automáticas (como las de
            # Python) quedan bloqueadas por la protección anti-bots de
            # Cloudflare delante de la API de Resend (error 1010).
            "User-Agent": "Firztnet/1.0 (+https://firztnet.es)",
        },
        method="POST",
    )

    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            resp.read()
        return {"enviado": True}
    except urllib.error.HTTPError as e:
        detalle = e.read().decode("utf-8", errors="ignore")
        return {"enviado": False, "motivo": f"Resend respondió {e.code}: {detalle[:200]}"}
    except Exception as e:
        return {"enviado": False, "motivo": str(e)}


def generar_enlace_whatsapp(reparacion, tipo):
    """Genera un enlace wa.me con el mensaje pre-escrito. No requiere
    ninguna cuenta ni API — solo hace falta el teléfono del cliente."""
    if not reparacion.cliente or not reparacion.cliente.telefono:
        return None
    telefono = "".join(ch for ch in reparacion.cliente.telefono if ch.isdigit())
    if not telefono.startswith("34") and len(telefono) == 9:
        telefono = "34" + telefono  # prefijo España si no lo trae
    texto = urllib.parse.quote(_texto_mensaje(reparacion, tipo))
    return f"https://wa.me/{telefono}?text={texto}"


def _telefono_whatsapp(telefono):
    if not telefono:
        return None
    digitos = "".join(ch for ch in telefono if ch.isdigit())
    if not digitos.startswith("34") and len(digitos) == 9:
        digitos = "34" + digitos
    return digitos


# Dirección del panel (la de los enlaces de seguimiento, presupuestos y QR).
# Se puede cambiar con la variable FRONTEND_URL en Railway. Sin la "/" final.
FRONTEND_URL = os.environ.get("FRONTEND_URL", "https://central.firztnet.es").strip().rstrip("/")


def enlace_seguimiento_de(reparacion):
    """Enlace de seguimiento (y de firma del presupuesto) de una reparación, siempre con la dirección actual."""
    return f"{FRONTEND_URL}/seguimiento?token={reparacion.token_seguimiento}"


def renderizar_plantilla(texto_plantilla, reparacion):
    """Rellena los huecos {cliente}, {equipo}, {numero_orden}, {estado},
    {fecha_estimada}, {garantia}, {enlace_seguimiento}, {enlace_resena},
    {monto}, {direccion} de una plantilla con los datos reales de la
    reparación. {enlace_seguimiento} lleva al cliente a la página donde
    ve el presupuesto y puede firmarlo. {enlace_resena} lleva a tu
    ficha de Google para que deje una valoración. {monto} es el total
    cobrado hasta ahora. Si algún hueco no aplica, lo deja vacío en vez
    de romper."""
    from app.models import ConfiguracionNegocio  # import diferido: evita import circular

    ETIQUETAS_ESTADO = {
        "recibido": "Recibido", "diagnostico": "En diagnóstico", "reparacion": "En reparación",
        "listo": "Listo para recoger", "entregado": "Entregado", "no_reparable": "No reparable",
        "contratado": "Contratado", "en_proceso": "En proceso", "completado": "Completado",
    }
    negocio = ConfiguracionNegocio.obtener()
    total_cobrado = sum((m.monto for m in reparacion.movimientos if m.tipo == "ingreso"), 0)
    # Si hay un presupuesto acordado, es más útil como "cuánto debes pagar"
    # que el total ya cobrado (que normalmente es 0 en ese momento).
    monto_a_mostrar = reparacion.presupuesto_importe if reparacion.presupuesto_importe is not None else total_cobrado
    valores = {
        "cliente": reparacion.cliente.nombre.split(" ")[0] if reparacion.cliente else "",
        "equipo": reparacion.equipo or "",
        "numero_orden": reparacion.numero_orden or "",
        "estado": ETIQUETAS_ESTADO.get(reparacion.estado_actual, reparacion.estado_actual or ""),
        "fecha_estimada": reparacion.fecha_estimada.strftime("%d/%m/%Y") if reparacion.fecha_estimada else "",
        "garantia": reparacion.fecha_fin_garantia.strftime("%d/%m/%Y") if reparacion.fecha_fin_garantia else "",
        "enlace_seguimiento": enlace_seguimiento_de(reparacion),
        "enlace_resena": negocio.enlace_resenas_google or "",
        "monto": f"{float(monto_a_mostrar):.2f}",
        "direccion": reparacion.direccion_servicio or "",
    }
    try:
        return texto_plantilla.format(**valores)
    except (KeyError, IndexError):
        return texto_plantilla  # si la plantilla tiene un hueco mal escrito, mejor mandar el texto tal cual


def generar_enlace_whatsapp_texto(reparacion, texto):
    """Igual que generar_enlace_whatsapp, pero a partir de un texto ya
    redactado (de una plantilla), no de uno de los tipos fijos."""
    telefono = _telefono_whatsapp(reparacion.cliente.telefono if reparacion.cliente else None)
    if not telefono:
        return None
    return f"https://wa.me/{telefono}?text={urllib.parse.quote(texto)}"


def enviar_telegram(texto):
    """Manda un mensaje a tu Telegram (para avisos internos: un aviso
    urgente que entra, un presupuesto aprobado...). Necesita que hayas
    configurado TELEGRAM_BOT_TOKEN (variable de entorno) y guardado tu
    chat_id en Ajustes. Gratis, sin cuenta de pago ni verificación de
    empresa — se crea un bot en 2 minutos hablando con @BotFather en
    Telegram. Devuelve (ok: bool, detalle: str)."""
    from app.models import ConfiguracionNegocio

    bot_token = os.environ.get("TELEGRAM_BOT_TOKEN")
    if not bot_token:
        return False, "Falta configurar TELEGRAM_BOT_TOKEN en las variables de entorno del servidor"

    negocio = ConfiguracionNegocio.obtener()
    if not negocio.telegram_chat_id:
        return False, "Falta guardar tu chat_id de Telegram en Ajustes"

    payload = json.dumps({"chat_id": negocio.telegram_chat_id, "text": texto}).encode()
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{bot_token}/sendMessage",
        data=payload,
        headers={"Content-Type": "application/json", "User-Agent": "Firztnet/1.0"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            if resp.status == 200:
                return True, "Enviado"
            return False, f"Telegram respondió {resp.status}"
    except urllib.error.HTTPError as e:
        return False, f"Telegram respondió {e.code}: {e.read().decode(errors='ignore')[:200]}"
    except Exception as e:
        return False, str(e)


def enviar_documento_telegram(nombre_archivo, contenido_bytes, caption=""):
    """Manda un archivo (ej. el ZIP de backup) a tu Telegram. Requiere lo
    mismo que enviar_telegram: TELEGRAM_BOT_TOKEN y tu chat_id guardado.
    Usa requests (no urllib) porque subir un archivo es multipart/form-data,
    más simple así que a mano."""
    import requests
    from app.models import ConfiguracionNegocio

    bot_token = os.environ.get("TELEGRAM_BOT_TOKEN")
    if not bot_token:
        return False, "Falta configurar TELEGRAM_BOT_TOKEN en las variables de entorno del servidor"

    negocio = ConfiguracionNegocio.obtener()
    if not negocio.telegram_chat_id:
        return False, "Falta guardar tu chat_id de Telegram en Ajustes"

    try:
        resp = requests.post(
            f"https://api.telegram.org/bot{bot_token}/sendDocument",
            data={"chat_id": negocio.telegram_chat_id, "caption": caption},
            files={"document": (nombre_archivo, contenido_bytes, "application/zip")},
            timeout=30,
        )
        if resp.status_code == 200:
            return True, "Enviado"
        return False, f"Telegram respondió {resp.status_code}: {resp.text[:200]}"
    except Exception as e:
        return False, str(e)
