"""Firztnet Central — fase 1: «Pedir ayuda».

Tus otros sistemas (hostelería, peluquerías...) mandan aquí, de servidor a
servidor, las peticiones de ayuda de los locales. Cada sistema tiene su propia
clave (variable de entorno CLAVES_SISTEMAS, por ejemplo
«hosteleria=clave1;peluquerias=clave2»): el sistema que llama se sabe por la
clave, nunca por lo que diga el mensaje.

· /api/central/entrada/...  → la usan los sistemas, con su clave (sin login).
· /api/central/ayuda...     → la usas tú desde el panel (con tu login).
"""
import hmac
import os
from datetime import datetime

from flask import Blueprint, jsonify, request

from app import cuotas, db, limiter
from app.horario import hoy_madrid
from app.models import PeticionAyuda

central_bp = Blueprint("central", __name__)

TIPOS = {"impresora", "datafono", "aparato", "acceso", "internet", "otro"}
ESTADOS = {"nueva", "en_curso", "resuelta"}
NOMBRE_SISTEMA = {"hosteleria": "Hostelería", "peluquerias": "Peluquerías", "reformas": "Reformas", "logistica": "Logística", "reciclaje": "Reciclaje", "reparaciones": "Reparaciones", "pos": "Punto de venta", "finanzas": "Finanzas", "talleres": "Talleres", "parking": "Parking", "viajes": "Viajes"}
NOMBRE_TIPO = {"impresora": "No imprime", "datafono": "Datáfono", "aparato": "Aparato o pantalla", "acceso": "No puede entrar", "internet": "Internet", "otro": "Otra cosa"}


def _claves():
    """«hosteleria=xxx;peluquerias=yyy» → {"hosteleria": "xxx", ...}. Claves cortas no valen."""
    claves = {}
    for parte in os.environ.get("CLAVES_SISTEMAS", "").replace(",", ";").split(";"):
        if "=" in parte:
            sistema, clave = parte.split("=", 1)
            sistema, clave = sistema.strip().lower(), clave.strip()
            if sistema and len(clave) >= 24:
                claves[sistema] = clave
    return claves


def _sistema_de_la_peticion():
    """Qué sistema llama, según su clave. None si la clave no es de ninguno."""
    recibida = (request.headers.get("X-Firztnet-Clave") or "").encode("utf-8")
    if not recibida:
        return None
    encontrado = None
    for sistema, clave in _claves().items():
        # Se comparan todas (sin salir antes) para no dar pistas por el tiempo de respuesta
        if hmac.compare_digest(recibida, clave.encode("utf-8")):
            encontrado = sistema
    return encontrado


def _texto(data, campo, maximo, obligatorio=False):
    valor = (data.get(campo) or "")
    valor = valor.strip() if isinstance(valor, str) else ""
    if obligatorio and not valor:
        raise ValueError(f"Falta «{campo}»")
    return valor[:maximo]


def _avisar_por_telegram(p):
    from app.notificaciones import enviar_telegram
    texto = f"{'🚨 URGENTE · ' if p.urgente else ''}🛟 Petición de ayuda {p.referencia}"
    texto += f"\n🏪 {p.negocio} ({NOMBRE_SISTEMA.get(p.sistema, p.sistema)})"
    texto += f"\n🔧 {NOMBRE_TIPO.get(p.tipo, p.tipo)}"
    texto += f"\n👤 {p.persona or '—'}" + (f" · {p.puesto}" if p.puesto else "")
    texto += f"\n📞 {p.telefono or '—'}"
    texto += f"\n💬 {p.mensaje[:300]}{'…' if len(p.mensaje) > 300 else ''}"
    try:
        enviar_telegram(texto)
    except Exception:
        pass  # si Telegram falla, la petición se guarda igual


# ---------- Lo que usan los sistemas (con su clave) ----------

@central_bp.post("/entrada/ayuda")
@limiter.limit("30 per minute")
def recibir_peticion():
    sistema = _sistema_de_la_peticion()
    if not sistema:
        return jsonify({"error": "Clave del sistema no válida"}), 401
    data = request.get_json(silent=True) or {}
    try:
        tipo = _texto(data, "tipo", 20) or "otro"
        p = PeticionAyuda(
            sistema=sistema,
            cliente_ref=_texto(data, "cliente_ref", 200, obligatorio=True),
            negocio=_texto(data, "negocio", 120, obligatorio=True),
            empresa=_texto(data, "empresa", 160),
            direccion_web=_texto(data, "direccion_web", 200),
            persona=_texto(data, "persona", 80),
            rol=_texto(data, "rol", 30),
            puesto=_texto(data, "puesto", 120),
            telefono=_texto(data, "telefono", 30),
            tipo=tipo if tipo in TIPOS else "otro",
            mensaje=_texto(data, "mensaje", 1000, obligatorio=True),
            urgente=data.get("urgente") is True,
            pagina=_texto(data, "pagina", 60),
            navegador=_texto(data, "navegador", 200),
        )
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    db.session.add(p)
    db.session.commit()
    _avisar_por_telegram(p)
    return jsonify({"id": p.id, "referencia": p.referencia}), 201


@central_bp.get("/entrada/mias")
@limiter.limit("60 per minute")
def peticiones_del_local():
    """Las últimas peticiones de un local, para que las vea en su panel con tu respuesta.
    Solo las de ese sistema: un sistema no puede leer las de otro."""
    sistema = _sistema_de_la_peticion()
    if not sistema:
        return jsonify({"error": "Clave del sistema no válida"}), 401
    ref = (request.args.get("ref") or "").strip()[:200]
    if not ref:
        return jsonify({"peticiones": []})
    lista = (PeticionAyuda.query.filter_by(sistema=sistema, cliente_ref=ref)
             .order_by(PeticionAyuda.fecha.desc()).limit(10).all())
    return jsonify({"peticiones": [p.para_local() for p in lista]})


# ---------- Lo que usas tú (con tu login) ----------

@central_bp.get("/ayuda")
def listar_peticiones():
    query = PeticionAyuda.query
    if request.args.get("todas") != "true":
        query = query.filter(PeticionAyuda.estado != "resuelta")
    lista = query.order_by(PeticionAyuda.urgente.desc(), PeticionAyuda.fecha.desc()).limit(300).all()
    return jsonify([p.to_dict() for p in lista])


@central_bp.patch("/ayuda/<int:peticion_id>")
def actualizar_peticion(peticion_id):
    p = PeticionAyuda.query.get_or_404(peticion_id)
    data = request.get_json(silent=True) or {}
    if "estado" in data:
        if data["estado"] not in ESTADOS:
            return jsonify({"error": "Estado no válido"}), 400
        p.estado = data["estado"]
        p.fecha_resuelta = datetime.utcnow() if p.estado == "resuelta" else None
    if "respuesta" in data:
        respuesta = (data.get("respuesta") or "").strip()[:2000]
        if respuesta != (p.respuesta or ""):
            p.respuesta = respuesta or None
            p.respuesta_fecha = datetime.utcnow() if respuesta else None
            if respuesta and p.estado == "nueva":
                p.estado = "en_curso"  # si ya le has contestado, deja de ser «nueva»
    if "notas" in data:
        p.notas = (data.get("notas") or "").strip()[:2000] or None
    db.session.commit()
    return jsonify(p.to_dict())


# ---------- Fase 2: la salud de tus sistemas (con tu login) ----------

@central_bp.get("/salud")
def estado_sistemas():
    from app.salud import resumen
    return jsonify(resumen())


@central_bp.post("/salud/comprobar")
@limiter.limit("10 per minute")
def comprobar_ahora():
    from app.salud import comprobar_todo, resumen
    comprobar_todo()
    return jsonify(resumen())


def _datos_sistema(data, actual=None):
    from urllib.parse import urlparse
    nombre = (data.get("nombre") if "nombre" in data else (actual.nombre if actual else "")) or ""
    url = (data.get("url") if "url" in data else (actual.url if actual else "")) or ""
    nombre, url = nombre.strip()[:80], url.strip()[:300]
    partes = urlparse(url)
    if not nombre:
        raise ValueError("Escribe un nombre")
    if partes.scheme not in {"http", "https"} or not partes.hostname:
        raise ValueError("La dirección debe empezar por https://")
    tipo = data.get("tipo", actual.tipo if actual else "sistema")
    return nombre, url, tipo if tipo in {"sistema", "web"} else "sistema"


@central_bp.post("/salud/sistemas")
def anadir_sistema():
    from app.models import SistemaVigilado
    from app.salud import asegurar_por_defecto
    asegurar_por_defecto()
    try:
        nombre, url, tipo = _datos_sistema(request.get_json(silent=True) or {})
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    ultimo = db.session.query(db.func.max(SistemaVigilado.orden)).scalar() or 0
    s = SistemaVigilado(nombre=nombre, url=url, tipo=tipo, orden=ultimo + 1)
    db.session.add(s)
    db.session.commit()
    return jsonify({"id": s.id}), 201


@central_bp.patch("/salud/sistemas/<int:sistema_id>")
def editar_sistema(sistema_id):
    from app.models import SistemaVigilado
    from app.salud import cerrar_incidencias_abiertas
    s = SistemaVigilado.query.get_or_404(sistema_id)
    data = request.get_json(silent=True) or {}
    try:
        s.nombre, nueva_url, s.tipo = _datos_sistema(data, s)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    if nueva_url != s.url:
        s.url = nueva_url
        s.ssl_comprobado = None  # dirección nueva: se mira su candado en la siguiente ronda
    if "activo" in data:
        s.activo = bool(data["activo"])
        if not s.activo:
            cerrar_incidencias_abiertas(s)
    db.session.commit()
    return jsonify({"ok": True})


@central_bp.delete("/salud/sistemas/<int:sistema_id>")
def borrar_sistema(sistema_id):
    from app.models import IncidenciaSistema, SistemaVigilado
    s = SistemaVigilado.query.get_or_404(sistema_id)
    IncidenciaSistema.query.filter_by(sistema_id=s.id).delete()
    db.session.delete(s)
    db.session.commit()
    return jsonify({"ok": True})


# ---------- Fase 3: ficha única de cliente ----------

def _json(texto, defecto):
    import json
    try:
        return json.loads(texto) if texto else defecto
    except ValueError:
        return defecto


# Módulos extra que activas o desactivas a cada cliente desde su ficha. Central solo guarda el sí/no:
# los datos del módulo (p. ej. las reseñas de sus clientes) se quedan en el sistema de ese negocio.
MODULOS_EXTRA = {
    "resenas": {"nombre": "Reseñas", "detalle": "Pedir opiniones por WhatsApp y panel de valoraciones",
                "sistemas": ("peluquerias", "hosteleria", "reformas", "logistica", "talleres", "parking", "reciclaje", "viajes")},
    "tarjeta": {"nombre": "Tarjeta digital", "detalle": "Tarjeta de visita en el móvil con su logo, botones de reservar o pedir presupuesto, WhatsApp y su QR",
                "sistemas": ("peluquerias", "hosteleria", "reformas", "logistica", "talleres", "parking", "reciclaje", "viajes")},
    "web": {"nombre": "Web del taller", "detalle": "Página web propia en su dirección, con servicios, precios cerrados, opiniones y «Pide cita»",
            "sistemas": ("talleres",)},
    "lavados": {"nombre": "Lavados", "detalle": "Lavadero del parking: servicios de lavado con sus precios, cola de lavados, cobro con o sin parking y aviso por WhatsApp cuando el coche está listo",
                "sistemas": ("parking",)},
    "web_parking": {"nombre": "Web del parking", "detalle": "Página web propia del parking en su dirección, con plazas libres, precios, servicios, mapa, reservas online y su QR",
                    "sistemas": ("parking",)},
    "verifactu": {"nombre": "Veri*Factu · Hacienda", "detalle": "Tickets y facturas registrados con QR y enviados solos a la AEAT (obligatorio antes del 6 de octubre de 2028). "
                  "Si se quita después de activarlo, su programa sigue registrando (la ley lo exige) y le sale un aviso de pago pendiente",
                  "sistemas": ("pos",)},
    "ventas_movil": {"nombre": "Ventas en el móvil", "detalle": "El titular ve desde su móvil lo que vende la tienda: ventas, ganancia, caja, horas y productos, "
                     "de hoy y de cualquier día, actualizado cada 10 minutos y al cerrar caja",
                     "sistemas": ("pos",)},
    "pedidos": {"nombre": "Pedidos a domicilio", "detalle": "Web de pedidos para sus clientes: el negocio los recibe al momento (la tienda en su punto de venta, "
                "el bar en su panel y en cocina), imprime la etiqueta con QR y su repartidor los lleva con el GPS y los cobra en la puerta "
                "(efectivo, datáfono o Bizum). En hostelería también «para recoger en el local»",
                "sistemas": ("pos", "hosteleria")},
}


def precios_modulos():
    """Precio general al mes de cada módulo, en céntimos (lo pones tú en Central). Se lee una vez por petición."""
    from flask import g, has_app_context
    if has_app_context() and hasattr(g, "_precios_modulos"):
        return g._precios_modulos
    from app.models import ConfiguracionNegocio
    conf = ConfiguracionNegocio.query.first()
    datos = _json(getattr(conf, "precios_modulos_json", None), {}) if conf else {}
    precios = {k: int(datos.get(k) or 0) for k in MODULOS_EXTRA if isinstance(datos.get(k), (int, float))}
    if has_app_context():
        g._precios_modulos = precios
    return precios


def _precio_valido(valor):
    return isinstance(valor, int) and not isinstance(valor, bool) and 0 <= valor <= 100_000


def precio_modulo(l, clave, guardados=None, generales=None):
    """Lo que paga este cliente al mes por un módulo: su precio propio si se lo has puesto, si no el general."""
    g = (guardados if guardados is not None else _modulos_guardados(l)).get(clave) or {}
    if _precio_valido(g.get("precio_cents")):
        return g["precio_cents"]
    return (generales if generales is not None else precios_modulos()).get(clave, 0)


def extras_mensuales(l):
    """Suma al mes de los módulos extra que tiene activados."""
    guardados = _modulos_guardados(l)
    generales = precios_modulos()
    return sum(precio_modulo(l, k, guardados, generales) for k, m in MODULOS_EXTRA.items()
               if l.sistema in m["sistemas"] and (guardados.get(k) or {}).get("activo"))


def _modulos_guardados(l):
    datos = _json(getattr(l, "modulos_json", None), {})
    return datos if isinstance(datos, dict) else {}


def modulos_activos(l):
    """{clave: True/False} de los módulos que existen para su sistema (lo que se le manda a su sistema)."""
    guardados = _modulos_guardados(l)
    return {k: bool((guardados.get(k) or {}).get("activo")) for k, m in MODULOS_EXTRA.items() if l.sistema in m["sistemas"]}


def _modulos_ficha(l):
    guardados = _modulos_guardados(l)
    lista = []
    for k, m in MODULOS_EXTRA.items():
        if l.sistema not in m["sistemas"]:
            continue
        g = guardados.get(k) or {}
        cambio = g.get("cambio")
        # Su sistema recoge el cambio en la respuesta a su envío de cada 10 minutos
        recogido = bool(cambio and l.sincronizado and l.sincronizado.isoformat() > cambio)
        propio = g.get("precio_cents") if _precio_valido(g.get("precio_cents")) else None
        lista.append({"clave": k, "nombre": m["nombre"], "detalle": m["detalle"], "activo": bool(g.get("activo")),
                      "precio_cents": precio_modulo(l, k, guardados), "precio_propio_cents": propio,
                      "precio_general_cents": precios_modulos().get(k, 0),
                      "desde": g.get("desde"), "cambio": (cambio + "Z") if cambio else None, "recogido": recogido,
                      "historial": (g.get("historial") or [])[-20:]})
    return lista


# ---------- Aparatos de cobro: cuántos puestos puede usar cada cliente para vender ----------

SISTEMAS_COBRO = ("peluquerias",)
MODOS_COBRO = ("apagado", "vigilar", "limitar")
DIAS_OTRO_LOCAL = 5  # días (de los últimos 14) cobrando a la vez desde dos redes para avisarte


def _cobro_guardado(l):
    datos = _json(getattr(l, "cobro_json", None), {})
    return datos if isinstance(datos, dict) else {}


def cobro_para_su_sistema(l):
    """Lo que se le manda a su sistema, o None si nunca lo has tocado (entonces allí no cambia nada)."""
    g = _cobro_guardado(l)
    if g.get("modo") not in MODOS_COBRO:
        return None
    return {"modo": g["modo"], "puestos": g.get("puestos") or 1, "renovado": g.get("renovado") or ""}


def _cobro_ficha(l):
    if l.sistema not in SISTEMAS_COBRO:
        return None
    g = _cobro_guardado(l)
    dice = g.get("sistema") if isinstance(g.get("sistema"), dict) else None
    modo, puestos = g.get("modo") or "apagado", g.get("puestos") or 1
    return {
        "modo": modo, "puestos": puestos, "sistema": dice, "historial": (g.get("historial") or [])[-10:],
        "recogido": bool(dice and dice.get("modo") == modo and dice.get("puestos") == puestos
                         and l.sincronizado and l.sincronizado.isoformat() > (g.get("cambio") or "")),
        "posible_otro_local": _posible_otro_local(dice),
    }


def _posible_otro_local(dice):
    dias = (dice or {}).get("dias_dos_redes")
    return isinstance(dias, int) and dias >= DIAS_OTRO_LOCAL


def _anotar_cobro(l, dice):
    """Guarda lo que cuenta su sistema y, si parece que hay otro local, te avisa (como mucho una vez al mes)."""
    import json
    from datetime import timedelta
    if l.sistema not in SISTEMAS_COBRO or not isinstance(dice, dict):
        return
    g = _cobro_guardado(l)
    g["sistema"] = {k: dice[k] for k in ("modo", "puestos", "ocupados", "cobran_desde", "dias_dos_redes", "cambios_30d")
                    if isinstance(dice.get(k), int) or (k == "modo" and dice.get(k) in MODOS_COBRO)}
    ahora = datetime.utcnow()
    if _posible_otro_local(g["sistema"]) and (g.get("avisado") or "") < (ahora - timedelta(days=30)).isoformat():
        from app.notificaciones import enviar_telegram
        try:
            enviado, _ = enviar_telegram(f"🏪 {l.nombre} ({NOMBRE_SISTEMA.get(l.sistema, l.sistema)}): posible segundo local.\n"
                            f"{g['sistema']['dias_dos_redes']} de los últimos 14 días ha cobrado a la vez desde dos redes distintas.\n"
                            f"👤 {l.contacto_nombre or '—'} · 📞 {l.contacto_telefono or '—'}\n"
                            "Es una pista, no una prueba: pregúntale antes de nada.")
            if enviado:
                g["avisado"] = ahora.isoformat()
        except Exception:  # noqa: BLE001
            pass  # se vuelve a intentar en el siguiente envío
    l.cobro_json = json.dumps(g, ensure_ascii=False)


def _ficha(l, peticiones=None, completa=False):
    from datetime import datetime, timedelta
    aparatos = _json(l.aparatos_json, [])
    hace7 = (datetime.utcnow() - timedelta(days=7)).isoformat()
    sin_conexion = [a for a in aparatos if not a.get("ultima_conexion") or a["ultima_conexion"] < hace7]
    abiertas = [p for p in (peticiones or []) if p.estado != "resuelta"]
    ficha = {
        "id": l.id, "sistema": l.sistema, "slug": l.slug, "nombre": l.nombre, "tipo": l.tipo,
        "estado": l.estado, "dias": l.dias, "prueba_hasta": l.prueba_hasta, "renueva": l.renueva,
        "renovacion_vencida": bool(l.renovacion_vencida), "motivo_suspension": l.motivo_suspension,
        "contacto_nombre": l.contacto_nombre, "contacto_email": l.contacto_email, "contacto_telefono": l.contacto_telefono,
        "direccion_web": l.direccion_web, "alta": l.alta, "ultimo_uso": l.ultimo_uso,
        "uso": _json(l.uso_json, None), "negocios": _json(l.negocios_json, []),
        "num_aparatos": len(aparatos), "aparatos_sin_conexion": len(sin_conexion),
        "ayudas_abiertas": len(abiertas), "ayudas_total": len(peticiones or []),
        "notas": l.notas, "sincronizado": (l.sincronizado.isoformat() + "Z") if l.sincronizado else None,
        "cuota_manual_cents": l.cuota_manual_cents, "ingreso_mes_cents": ingreso_mensual(l),
        "cuota_base_cents": cuota_base(l), "extras_mes_cents": extras_mensuales(l),
        "modulos": _modulos_ficha(l),
        "cobro": _cobro_ficha(l),
        **cuotas.resumen_cuota(l),
    }
    visitas = _json(getattr(l, "visitas_json", None), [])
    if visitas:
        from datetime import date
        este = hoy_madrid().strftime("%Y-%m")
        ficha["visitas_mes"] = sum(int(v.get("visits") or 0) for v in visitas if v.get("date", "").startswith(este))
        ficha["visitas_mes_anterior"] = sum(int(v.get("visits") or 0) for v in visitas if v.get("date", "").startswith(_mes_anterior(este)))
    if completa:
        ficha["aparatos"] = aparatos
        ficha["ayudas"] = [p.to_dict() for p in (peticiones or [])]
    return ficha


def _peticiones_de(local):
    """Las peticiones de ayuda de ese local: las que llegaron desde su dirección."""
    if not local.direccion_web:
        return []
    return (PeticionAyuda.query.filter(PeticionAyuda.sistema == local.sistema,
                                       PeticionAyuda.cliente_ref.like(f"{local.direccion_web}#%"))
            .order_by(PeticionAyuda.fecha.desc()).all())


def _avisar_fin_de_prueba(l, sistema):
    """Te avisa por Telegram una sola vez cuando a una prueba le quedan 3 días o menos."""
    if cuotas.de_prueba(l) or l.estado != "prueba" or l.dias is None or l.dias > 3 or not l.prueba_hasta or l.aviso_prueba == l.prueba_hasta:
        return
    from app.notificaciones import enviar_telegram
    cuando = "hoy" if l.dias == 0 else "mañana" if l.dias == 1 else f"en {l.dias} días"
    texto = (f"⏳ La prueba de {l.nombre} ({NOMBRE_SISTEMA.get(sistema, sistema)}) termina {cuando} ({l.prueba_hasta}).\n"
             f"👤 {l.contacto_nombre or '—'}\n📞 {l.contacto_telefono or '—'}\n✉️ {l.contacto_email or '—'}\n"
             "Buen momento para llamarle y pasarle a activo.")
    try:
        enviar_telegram(texto)
    except Exception:  # noqa: BLE001
        pass
    l.aviso_prueba = l.prueba_hasta


@central_bp.post("/entrada/locales")
@limiter.limit("20 per minute")
def recibir_locales():
    """La plataforma manda la lista completa de sus clientes. Cómo se valora y se aplica: app/listas.py."""
    from app.listas import recibir
    from app.models import LocalCliente
    sistema = _sistema_de_la_peticion()
    if not sistema:
        return jsonify({"error": "Clave del sistema no válida"}), 401
    data = request.get_json(silent=True)
    data = data if isinstance(data, dict) else {}
    locales = data.get("locales")
    if not isinstance(locales, list) or len(locales) > 2000:
        return jsonify({"error": "Lista de clientes no válida"}), 400
    vistos = recibir(sistema, locales)
    from app.salud import anotar_contacto
    anotar_contacto(sistema)
    from app import cobros
    cobros.anotar_capacidades(sistema, data)
    if "copia_sistema" in data:  # copias de seguridad vigiladas
        from app.routes.central_extra import guardar_copia_sistema
        guardar_copia_sistema(sistema, data["copia_sistema"])
    db.session.commit()
    # En la respuesta va qué módulos extra tiene activados cada cliente (su sistema muestra u oculta esas partes)
    modulos = {l.slug: modulos_activos(l) for l in LocalCliente.query.filter_by(sistema=sistema).all() if l.slug in vistos}
    respuesta = {"ok": True, "recibidos": len(vistos), "modulos": modulos}
    if sistema in SISTEMAS_COBRO:  # y cuántos aparatos pueden cobrar, solo en los clientes en que lo hayas puesto
        cobro = {l.slug: cobro_para_su_sistema(l) for l in LocalCliente.query.filter_by(sistema=sistema).all() if l.slug in vistos}
        respuesta["cobro"] = {k: v for k, v in cobro.items() if v}
    protegidos = cobros.proteger(sistema, hoy_madrid())  # tienen un pago cobrado sin confirmar: que no los corte
    if protegidos:
        respuesta["proteger"] = protegidos
    return jsonify(respuesta)


@central_bp.get("/cuarentena")
def ver_cuarentena():
    from app.listas import cuarentenas
    return jsonify(cuarentenas())


@central_bp.post("/cuarentena/<int:cuarentena_id>")
@limiter.limit("20 per minute")
def decidir_cuarentena(cuarentena_id):
    """«aceptar» aplica la lista que has visto, con sus bajas; «rechazar» la deja parada hasta que llegue una buena."""
    from app.listas import ABIERTAS, cuarentenas, decidir
    from app.models import CuarentenaLista
    data = request.get_json(silent=True) or {}
    if data.get("decision") not in ("aceptar", "rechazar"):
        return jsonify({"error": "La decisión tiene que ser «aceptar» o «rechazar»"}), 400
    c = CuarentenaLista.query.get_or_404(cuarentena_id)
    if c.estado not in ABIERTAS:
        return jsonify({"error": "Esta lista ya está resuelta"}), 409
    if data.get("huella") != c.huella:
        return jsonify({"error": "La lista ha cambiado mientras la mirabas: revísala otra vez"}), 409
    decidir(c, data["decision"] == "aceptar")
    db.session.commit()
    return jsonify(cuarentenas())


@central_bp.get("/clientes")
def listar_clientes_sistemas():
    from app.models import LocalCliente
    locales = LocalCliente.query.order_by(LocalCliente.nombre).all()
    return jsonify([_ficha(l, _peticiones_de(l)) for l in locales])


@central_bp.get("/clientes/<int:local_id>")
def ficha_cliente_sistema(local_id):
    from app.models import LocalCliente
    l = LocalCliente.query.get_or_404(local_id)
    return jsonify(_ficha(l, _peticiones_de(l), completa=True))


@central_bp.put("/clientes/<int:local_id>/modulos/<clave>")
def cambiar_modulo_cliente(local_id, clave):
    """Activa o desactiva un módulo extra a un cliente. Desactivar no borra nada en su sistema."""
    import json
    from app.models import LocalCliente
    l = LocalCliente.query.get_or_404(local_id)
    m = MODULOS_EXTRA.get(clave)
    if not m or l.sistema not in m["sistemas"]:
        return jsonify({"error": "Ese módulo no existe para este sistema"}), 400
    data = request.get_json(silent=True) or {}
    if not isinstance(data.get("activo"), bool):
        return jsonify({"error": "Indica si se activa o se desactiva"}), 400
    guardados = _modulos_guardados(l)
    g = guardados.get(clave) or {}
    if bool(g.get("activo")) != data["activo"]:
        ahora = datetime.utcnow()
        motivo = (str(data.get("motivo") or "").strip())[:120]
        g["activo"] = data["activo"]
        g["cambio"] = ahora.isoformat()
        if data["activo"]:
            g["desde"] = ahora.isoformat() + "Z"
        historial = g.get("historial") or []
        historial.append({"fecha": ahora.isoformat() + "Z", "activo": data["activo"], **({"motivo": motivo} if motivo else {})})
        g["historial"] = historial[-50:]
        guardados[clave] = g
        l.modulos_json = json.dumps(guardados, ensure_ascii=False)
        _foto_del_dia()  # lo que te deja al mes cambia con el precio del módulo
        db.session.commit()
    return jsonify(_ficha(l, _peticiones_de(l), completa=True))


@central_bp.patch("/clientes/<int:local_id>/modulos/<clave>")
def precio_modulo_cliente(local_id, clave):
    """Precio propio de un módulo para este cliente (p. ej. un descuento). null = el precio general."""
    import json
    from app.models import LocalCliente
    l = LocalCliente.query.get_or_404(local_id)
    m = MODULOS_EXTRA.get(clave)
    if not m or l.sistema not in m["sistemas"]:
        return jsonify({"error": "Ese módulo no existe para este sistema"}), 400
    data = request.get_json(silent=True) or {}
    valor = data.get("precio_cents")
    if valor is not None and not _precio_valido(valor):
        return jsonify({"error": "Precio no válido"}), 400
    guardados = _modulos_guardados(l)
    g = guardados.get(clave) or {}
    if valor is None:
        g.pop("precio_cents", None)
    else:
        g["precio_cents"] = valor
    guardados[clave] = g
    l.modulos_json = json.dumps(guardados, ensure_ascii=False)
    _foto_del_dia()
    db.session.commit()
    return jsonify(_ficha(l, _peticiones_de(l), completa=True))


@central_bp.put("/clientes/<int:local_id>/cobro")
def cambiar_cobro_cliente(local_id):
    """Aparatos de cobro de un cliente: apagado, vigilar o limitar, y cuántos puestos incluye su cuota."""
    import json
    from app.models import LocalCliente
    l = LocalCliente.query.get_or_404(local_id)
    if l.sistema not in SISTEMAS_COBRO:
        return jsonify({"error": "Este sistema todavía no tiene límite de aparatos de cobro"}), 400
    data = request.get_json(silent=True) or {}
    modo, puestos = data.get("modo"), data.get("puestos")
    if modo not in MODOS_COBRO:
        return jsonify({"error": "Elige apagado, vigilar o limitar"}), 400
    if not isinstance(puestos, int) or isinstance(puestos, bool) or not 1 <= puestos <= 50:
        return jsonify({"error": "Los puestos de cobro van de 1 a 50"}), 400
    g = _cobro_guardado(l)
    renovar = data.get("renovar") is True  # «permitirle más cambios de aparato» este mes
    if renovar or g.get("modo", "apagado") != modo or g.get("puestos", 1) != puestos:
        ahora = datetime.utcnow().isoformat()
        g.update(modo=modo, puestos=puestos, cambio=ahora)
        if renovar:
            g["renovado"] = ahora
        g["historial"] = ((g.get("historial") or []) + [{"fecha": ahora + "Z", "modo": modo, "puestos": puestos, "renovar": renovar}])[-50:]
        l.cobro_json = json.dumps(g, ensure_ascii=False)
        db.session.commit()
    return jsonify(_ficha(l, _peticiones_de(l), completa=True))


@central_bp.get("/modulos")
def lista_modulos():
    """Los módulos extra con su precio general y cuántos clientes los tienen activados."""
    from app.models import LocalCliente
    precios = precios_modulos()
    clientes = LocalCliente.query.all()
    salida = []
    for k, m in MODULOS_EXTRA.items():
        con = [l for l in clientes if l.sistema in m["sistemas"] and (_modulos_guardados(l).get(k) or {}).get("activo")]
        salida.append({"clave": k, "nombre": m["nombre"], "detalle": m["detalle"], "sistemas": list(m["sistemas"]),
                       "precio_cents": precios.get(k, 0), "activos": len(con),
                       "ingreso_mes_cents": sum(precio_modulo(l, k) for l in con)})
    return jsonify(salida)


@central_bp.patch("/modulos/<clave>")
def cambiar_precio_modulo(clave):
    """Precio general al mes de un módulo: se suma solo a lo que te paga cada cliente que lo tenga activado."""
    import json
    from flask import g
    from app.models import ConfiguracionNegocio
    if clave not in MODULOS_EXTRA:
        return jsonify({"error": "Ese módulo no existe"}), 404
    valor = (request.get_json(silent=True) or {}).get("precio_cents")
    if not _precio_valido(valor):
        return jsonify({"error": "Escribe un precio, por ejemplo 5 o 4,90"}), 400
    conf = ConfiguracionNegocio.query.first()
    if not conf:
        conf = ConfiguracionNegocio()
        db.session.add(conf)
    precios = _json(conf.precios_modulos_json, {})
    precios = precios if isinstance(precios, dict) else {}
    precios[clave] = valor
    conf.precios_modulos_json = json.dumps(precios)
    g.pop("_precios_modulos", None)
    _foto_del_dia()
    db.session.commit()
    return lista_modulos()


@central_bp.patch("/clientes/<int:local_id>")
def notas_cliente_sistema(local_id):
    from app.models import LocalCliente
    l = LocalCliente.query.get_or_404(local_id)
    data = request.get_json(silent=True) or {}
    if "notas" in data:
        l.notas = (data.get("notas") or "").strip()[:4000] or None
    if "cuota_manual_cents" in data:
        valor = data.get("cuota_manual_cents")
        if valor in (None, ""):
            l.cuota_manual_cents = None
        elif isinstance(valor, int) and 0 <= valor <= 10_000_000:
            l.cuota_manual_cents = valor
        else:
            return jsonify({"error": "Cuota no válida"}), 400
        _foto_del_dia()
    db.session.commit()
    return jsonify(_ficha(l, _peticiones_de(l), completa=True))


# ---------- Clientes reales o de prueba, y su día de pago (las reglas: app/cuotas.py) ----------

def _cobros_de(l):
    """Lo que consta que ha pagado (para avisarte si vas a marcarlo como de prueba)."""
    from app.models import Venta
    return Venta.query.filter(Venta.local_id == l.id, Venta.cobrado.is_(True), Venta.anulada_en.is_(None)).all()


@central_bp.post("/clientes/clase")
@limiter.limit("60 per minute")
def clasificar_clientes():
    """{"clases": {"12": "real", "15": "prueba"}, "confirmados": [15]}. Uno o muchos. Quien ya te ha pagado no pasa a
    «de prueba» sin que lo confirmes: se devuelve en «por_confirmar» y los demás se guardan."""
    from app.models import LocalCliente
    data = request.get_json(silent=True) or {}
    clases, confirmados = data.get("clases"), data.get("confirmados") or []
    if not isinstance(clases, dict) or not clases or len(clases) > 2000 or not isinstance(confirmados, list):
        return jsonify({"error": "Elige al menos un cliente"}), 400
    if any(c not in cuotas.CLASES or not str(i).isdigit() for i, c in clases.items()):
        return jsonify({"error": "Cada cliente tiene que ser «real» o «prueba»"}), 400
    guardados, por_confirmar, mueve = [], [], False
    for i, clase in clases.items():
        l = db.session.get(LocalCliente, int(i))
        if not l or l.clase == clase:
            continue
        if clase == "prueba" and l.id not in confirmados:
            pagos = _cobros_de(l)
            if pagos:
                por_confirmar.append({"id": l.id, "nombre": l.nombre, "sistema": l.sistema, "pagos": len(pagos),
                                      "total_cents": sum(int(round(float(v.importe or 0) * 100)) for v in pagos)})
                continue
        if "prueba" in (clase, l.clase) and l.estado in ("activo", "prueba"):
            mueve = True  # entra o sale de las cifras: desde hoy no se comparan con las de antes
        l.clase = clase
        guardados.append(l.id)
    db.session.flush()
    foto = _foto_del_dia()
    if mueve:
        foto.corte = True
    db.session.commit()
    return jsonify({"ok": True, "guardados": guardados, "por_confirmar": por_confirmar})


@central_bp.route("/clientes/<int:local_id>/dia-pago", methods=["PUT", "PATCH"])
@limiter.limit("60 per minute")
def cambiar_dia_pago(local_id):
    """Su día de pago. En el Punto de venta mueve la fecha (nunca hacia atrás: no pierde días pagados), y antes te dice
    cuántos días son y cuánto valen. En los demás sistemas se apunta: la fecha la pone su panel."""
    from app.models import LocalCliente, PosTienda
    l = LocalCliente.query.get_or_404(local_id)
    data = request.get_json(silent=True) or {}
    dia = data.get("dia")
    if isinstance(dia, bool) or not isinstance(dia, int) or not 1 <= dia <= 28:
        return jsonify({"error": "El día de pago va del 1 al 28, para que exista todos los meses"}), 400
    t = PosTienda.query.filter_by(slug=l.slug).first() if l.sistema == "pos" else None
    if t and t.modo == "cuota" and t.pagado_hasta and t.pagado_hasta.day != dia:
        hoy, antes = hoy_madrid(), t.pagado_hasta
        if antes <= hoy:
            return jsonify({"error": "Tiene una cuota sin pagar: cóbrala antes de cambiarle el día"}), 409
        nueva = cuotas.ancla(dia, antes)
        nueva = nueva if nueva >= antes else cuotas.sumar_meses(nueva, 1)
        dias = (nueva - antes).days
        del_mes = (nueva - cuotas.sumar_meses(nueva, -1)).days
        valen = round((t.cuota_cents or 0) * dias / del_mes)
        if data.get("confirmar") is not True:
            return jsonify({"requiere_confirmacion": True, "antes": antes.isoformat(), "nueva": nueva.isoformat(), "dias": dias, "importe_cents": valen,
                            "error": f"Su próxima cuota pasa del {antes.strftime('%d/%m/%Y')} al {nueva.strftime('%d/%m/%Y')}"}), 409
        from app.routes.pos import sincronizar_ficha
        t.pagado_hasta = nueva
        sincronizar_ficha(t)
    l.dia_pago = dia
    db.session.commit()
    return jsonify(_ficha(l, _peticiones_de(l), completa=True))


# ---------- Fase 4: informe mensual de visitas de la web de cada cliente ----------

NOMBRE_ORIGEN = {
    "directo": "Escriben la dirección o la tienen guardada", "google": "Google (búsqueda y mapas)",
    "instagram": "Instagram", "facebook": "Facebook", "tiktok": "TikTok", "qr": "Código QR del local",
    "whatsapp": "WhatsApp", "buscadores": "Otros buscadores", "otros": "Otras webs",
}
DIAS_SEMANA = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]


def _mes_anterior(mes):
    anio, m = int(mes[:4]), int(mes[5:7])
    return f"{anio - 1}-12" if m == 1 else f"{anio}-{m - 1:02d}"


def _informe(l, mes):
    import calendar
    from datetime import date
    visitas = _json(getattr(l, "visitas_json", None), [])
    reservas = _json(getattr(l, "reservas_json", None), [])
    meses = sorted({v["date"][:7] for v in visitas if isinstance(v, dict) and v.get("date")}, reverse=True)
    if not mes:
        mes = meses[0] if meses else hoy_madrid().strftime("%Y-%m")
    anterior = _mes_anterior(mes)
    del_mes = [v for v in visitas if v.get("date", "").startswith(mes)]
    total = sum(int(v.get("visits") or 0) for v in del_mes)
    total_anterior = sum(int(v.get("visits") or 0) for v in visitas if v.get("date", "").startswith(anterior))

    anio, m = int(mes[:4]), int(mes[5:7])
    dias_mes = calendar.monthrange(anio, m)[1]
    por_dia = {f"{mes}-{d:02d}": 0 for d in range(1, dias_mes + 1)}
    por_semana = [0] * 7
    dispositivos = {"movil": 0, "ordenador": 0}
    origenes = {}
    for v in del_mes:
        n = int(v.get("visits") or 0)
        por_dia[v["date"]] = por_dia.get(v["date"], 0) + n
        por_semana[date.fromisoformat(v["date"]).weekday()] += n
        dispositivos[v.get("device", "movil")] = dispositivos.get(v.get("device", "movil"), 0) + n
        origenes[v.get("source", "otros")] = origenes.get(v.get("source", "otros"), 0) + n
    mejor_dia = max(por_dia.items(), key=lambda kv: kv[1]) if total else None
    mejor_semana = max(range(7), key=lambda i: por_semana[i]) if total else None
    res_mes = [r for r in reservas if r.get("mes") == mes]
    res_ant = [r for r in reservas if r.get("mes") == anterior]
    return {
        "local": {"id": l.id, "nombre": l.nombre, "sistema": l.sistema, "direccion_web": l.direccion_web,
                  "contacto_nombre": l.contacto_nombre, "contacto_email": l.contacto_email, "contacto_telefono": l.contacto_telefono},
        "mes": mes,
        "meses": meses,
        "visitas": total,
        "visitas_mes_anterior": total_anterior,
        "cambio_pct": round((total - total_anterior) * 100 / total_anterior) if total_anterior else None,
        "media_diaria": round(total / dias_mes, 1),
        "por_dia": [{"fecha": k, "visitas": n} for k, n in sorted(por_dia.items())],
        "por_dia_semana": [{"dia": DIAS_SEMANA[i], "visitas": por_semana[i]} for i in range(7)],
        "mejor_dia": {"fecha": mejor_dia[0], "visitas": mejor_dia[1]} if mejor_dia else None,
        "mejor_dia_semana": DIAS_SEMANA[mejor_semana] if mejor_semana is not None else None,
        "movil_pct": round(dispositivos.get("movil", 0) * 100 / total) if total else None,
        "origenes": [{"origen": k, "nombre": NOMBRE_ORIGEN.get(k, k), "visitas": n, "pct": round(n * 100 / total)}
                     for k, n in sorted(origenes.items(), key=lambda kv: -kv[1])],
        "reservas_web": sum(int(r.get("n") or 0) for r in res_mes),
        "reservas_web_mes_anterior": sum(int(r.get("n") or 0) for r in res_ant),
        "reservas_tipo": {"peluquerias": "citas", "hosteleria": "reservas de mesa", "reformas": "solicitudes de presupuesto", "logistica": "solicitudes por la web", "parking": "reservas de plaza y lavado", "viajes": "solicitudes de viaje"}.get(l.sistema),
    }


@central_bp.get("/clientes/<int:local_id>/informe")
def informe_visitas(local_id):
    import re
    from app.models import LocalCliente
    l = LocalCliente.query.get_or_404(local_id)
    mes = request.args.get("mes") or ""
    if mes and not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", mes):
        return jsonify({"error": "Mes no válido (AAAA-MM)"}), 400
    return jsonify(_informe(l, mes))


# ---------- Cuadro de mando: cómo va tu negocio ----------

PERIODO_MESES = {"mensual": 1, "trimestral": 3, "semestral": 6, "anual": 12}
# Sistemas con clientes que informan a Central (Reparaciones es tu taller y el Campus no manda datos de alumnos)
SISTEMAS_CON_CLIENTES = ("hosteleria", "peluquerias", "talleres", "parking", "viajes", "reformas", "logistica", "reciclaje", "pos", "finanzas")


def cuota_base(l):
    """La cuota de su sistema al mes: la que pongas tú o, si no, la que manda su sistema (pasada a mensual)."""
    if l.cuota_manual_cents is not None:
        return l.cuota_manual_cents
    uso = _json(l.uso_json, None) or {}
    cuota = uso.get("cuota_cents") or 0
    meses = PERIODO_MESES.get(uso.get("periodo") or "mensual", 1)
    return int(round(cuota / meses)) if isinstance(cuota, (int, float)) else 0


def ingreso_mensual(l):
    """Lo que te deja ese cliente al mes: su cuota más los módulos extra que tenga activados."""
    return cuota_base(l) + extras_mensuales(l)


def meses_cuota(l):
    """Cuántos meses cubre una cuota suya: lo que su sistema adelanta con cada pago."""
    return PERIODO_MESES.get((_json(l.uso_json, None) or {}).get("periodo") or "mensual", 1)


def cuota_de_cobro(l):
    """Lo que hay que cobrarle en cada renovación: si paga por años, el año entero (no la doceava parte)."""
    meses = meses_cuota(l)
    if meses == 1:
        return ingreso_mensual(l)
    cuota = (_json(l.uso_json, None) or {}).get("cuota_cents") or 0
    suya = l.cuota_manual_cents * meses if l.cuota_manual_cents is not None else (int(round(cuota)) if isinstance(cuota, (int, float)) else 0)
    return suya + extras_mensuales(l) * meses


def _anotar_evento(l, nuevo, antes, despues=None):
    from app.models import EventoCliente
    despues = despues or l.estado
    if nuevo:
        fecha = None
        try:
            fecha = datetime.fromisoformat((l.alta or "").replace("Z", "")[:19]) if l.alta else None
        except ValueError:
            fecha = None
        db.session.add(EventoCliente(local_id=l.id, tipo="alta", antes=None, fecha=fecha or datetime.utcnow()))
        return
    if antes != despues and despues:
        db.session.add(EventoCliente(local_id=l.id, tipo=despues, antes=antes))


def _foto_del_dia():
    """Guarda (o actualiza) la foto de hoy: ingresos fijos al mes, clientes que pagan y en prueba."""
    from datetime import date
    from app.models import LocalCliente, ResumenDiario
    locales = [l for l in LocalCliente.query.all() if not cuotas.de_prueba(l)]
    pagando = [l for l in locales if l.estado == "activo"]
    foto = ResumenDiario.query.filter_by(fecha=hoy_madrid()).first() or ResumenDiario(fecha=hoy_madrid())
    foto.ingresos_mes_cents = sum(ingreso_mensual(l) for l in pagando)
    foto.clientes_pagando = len(pagando)
    foto.clientes_prueba = sum(1 for l in locales if l.estado == "prueba")
    db.session.add(foto)
    return foto


@central_bp.get("/cuadro")
def cuadro_de_mando():
    from datetime import date, timedelta
    from app.models import EventoCliente, LocalCliente, ResumenDiario, SistemaVigilado, Venta
    hoy = hoy_madrid()
    inicio_mes = datetime(hoy.year, hoy.month, 1)
    todos = LocalCliente.query.all()
    inventados = [l for l in todos if cuotas.de_prueba(l)]
    fuera = [l.id for l in inventados]  # los clientes de prueba no cuentan en nada de lo que sigue
    locales = [l for l in todos if l.id not in fuera]
    vivos = [l for l in locales if l.estado != "baja"]
    pagando = [l for l in vivos if l.estado == "activo"]
    en_prueba = [l for l in vivos if l.estado == "prueba"]
    ingresos = sum(ingreso_mensual(l) for l in pagando)

    # Comparación con hace 30 días (la foto más cercana)
    foto_antes = (ResumenDiario.query.filter(ResumenDiario.fecha <= hoy - timedelta(days=30))
                  .order_by(ResumenDiario.fecha.desc()).first())
    if foto_antes and ResumenDiario.query.filter(ResumenDiario.fecha > foto_antes.fecha, ResumenDiario.corte.is_(True)).first():
        foto_antes = None  # entre medias se reclasificaron clientes: la diferencia no sería real
    historia = ResumenDiario.query.filter(ResumenDiario.fecha >= hoy - timedelta(days=365)).order_by(ResumenDiario.fecha).all()

    def eventos_desde(tipo, desde):
        return EventoCliente.query.filter(EventoCliente.tipo == tipo, EventoCliente.fecha >= desde, EventoCliente.local_id.notin_(fuera)).count()

    # Conversión de pruebas en los últimos 90 días: pasaron a activo / (pasaron a activo + terminaron sin pagar)
    hace90 = datetime.utcnow() - timedelta(days=90)
    convertidas = EventoCliente.query.filter(EventoCliente.tipo == "activo", EventoCliente.antes.in_(["prueba", "prueba_vencida"]), EventoCliente.fecha >= hace90, EventoCliente.local_id.notin_(fuera)).count()
    perdidas = eventos_desde("prueba_vencida", hace90)
    conversion = round(convertidas * 100 / (convertidas + perdidas)) if (convertidas + perdidas) else None

    # Todos los sistemas que venden a clientes salen siempre, aunque estén a cero (decisión de Carlos, 14/11/2026)
    por_sistema = {s: {"sistema": s, "clientes": 0, "pagando": 0, "prueba": 0, "ingresos_mes_cents": 0} for s in SISTEMAS_CON_CLIENTES}
    for l in vivos:
        s = por_sistema.setdefault(l.sistema, {"sistema": l.sistema, "clientes": 0, "pagando": 0, "prueba": 0, "ingresos_mes_cents": 0})
        s["clientes"] += 1
        if l.estado == "activo":
            s["pagando"] += 1
            s["ingresos_mes_cents"] += ingreso_mensual(l)
        if l.estado == "prueba":
            s["prueba"] += 1

    # Lo que viene: pruebas que terminan y renovaciones en los próximos 14 días
    proximos = []
    for l in vivos:
        if l.estado == "prueba" and l.dias is not None and 0 <= l.dias <= 14:
            proximos.append({"id": l.id, "nombre": l.nombre, "sistema": l.sistema, "tipo": "prueba", "dias": l.dias, "fecha": l.prueba_hasta, "telefono": l.contacto_telefono})
        elif l.estado == "activo" and l.renueva and l.dias is not None and l.dias <= 14:
            proximos.append({"id": l.id, "nombre": l.nombre, "sistema": l.sistema, "tipo": {"vencido": "vencida", "plazo": "plazo", "retraso": "retraso"}.get(cuotas.tramo(l, hoy), "renovacion"),
                             "dias": l.dias, "fecha": l.renueva, "telefono": l.contacto_telefono, "importe_cents": cuota_de_cobro(l)})
    proximos.sort(key=lambda p: p["dias"])

    # Ayuda: abiertas y tiempo medio de primera respuesta (últimos 90 días)
    abiertas = PeticionAyuda.query.filter(PeticionAyuda.estado != "resuelta").count()
    respondidas = PeticionAyuda.query.filter(PeticionAyuda.respuesta_fecha.isnot(None), PeticionAyuda.fecha >= hace90).all()
    minutos = [(p.respuesta_fecha - p.fecha).total_seconds() / 60 for p in respondidas if p.respuesta_fecha and p.fecha]
    vigilados = SistemaVigilado.query.filter_by(activo=True).all()

    nombres = {l.id: (l.nombre, l.sistema) for l in locales}
    recientes = [{"tipo": e.tipo, "antes": e.antes, "fecha": e.fecha.isoformat() + "Z", "nombre": nombres.get(e.local_id, ("?", ""))[0],
                  "sistema": nombres.get(e.local_id, ("", ""))[1]}
                 for e in EventoCliente.query.filter(EventoCliente.local_id.notin_(fuera)).order_by(EventoCliente.fecha.desc()).limit(12).all()]

    visitas_mes = 0
    for l in vivos:
        for v in _json(l.visitas_json, []):
            if str(v.get("date", "")).startswith(hoy.strftime("%Y-%m")):
                visitas_mes += int(v.get("visits") or 0)

    cobrado = Venta.query.filter(Venta.tipo == "sistema", Venta.cobrado.is_(True), Venta.anulada_en.is_(None), Venta.fecha >= hoy.replace(day=1)).all()
    return jsonify({
        **cuotas.cifras(locales, hoy),
        "cobrado_mes_cents": sum(int(round(float(v.importe or 0) * 100)) for v in cobrado),
        "de_prueba": sum(1 for l in inventados if l.estado != "baja"),
        "sin_clasificar": sum(1 for l in vivos if l.clase not in cuotas.CLASES),
        "ingresos_mes_cents": ingresos,
        "ingresos_hace_30_cents": foto_antes.ingresos_mes_cents if foto_antes else None,
        "ingresos_anual_cents": ingresos * 12,
        "clientes": len(vivos),
        "pagando": len(pagando),
        "en_prueba": len(en_prueba),
        # Lo que entraría al mes si los que están en prueba se quedan (con la cuota que les has puesto)
        "prueba_potencial_cents": sum(ingreso_mensual(l) for l in en_prueba),
        "prueba_con_cuota": sum(1 for l in en_prueba if ingreso_mensual(l) > 0),
        "pruebas_7_dias": sum(1 for l in en_prueba if l.dias is not None and l.dias <= 7),
        "sin_cuota": sum(1 for l in pagando if ingreso_mensual(l) == 0),
        "renovaciones_vencidas": sum(1 for l in pagando if cuotas.tramo(l, hoy) == "vencido"),
        "altas_mes": sum(1 for l in locales if (l.alta or "") >= inicio_mes.strftime("%Y-%m-%d")),
        "bajas_mes": eventos_desde("baja", inicio_mes),
        "conversion_pct": conversion,
        "ticket_medio_cents": round(ingresos / len(pagando)) if pagando else 0,
        "ayudas_abiertas": abiertas,
        "respuesta_media_min": round(sum(minutos) / len(minutos)) if minutos else None,
        "salud": {"total": len(vigilados), "caidos": sum(1 for s in vigilados if s.estado == "caido")},
        "visitas_webs_mes": visitas_mes,
        "en_riesgo": len(__import__("app.routes.central_extra", fromlist=["clientes_en_riesgo"]).clientes_en_riesgo()),
        "copias_mal": sum(1 for c in __import__("app.routes.central_extra", fromlist=["estado_copias"]).estado_copias() if c["estado"] in ("atrasada", "sin_copias")),
        "por_sistema": sorted(por_sistema.values(), key=lambda s: (-s["ingresos_mes_cents"], -s["clientes"])),
        "historia": [{"fecha": h.fecha.isoformat(), "ingresos_mes_cents": h.ingresos_mes_cents, "pagando": h.clientes_pagando, "prueba": h.clientes_prueba, "corte": bool(h.corte)} for h in historia],
        "proximos": proximos[:15],
        "recientes": recientes,
    })


# ---------- Informes mensuales de visitas: se preparan solos, salen solo cuando tú los aceptas ----------

def _informe_dict(i):
    from app.models import LocalCliente
    l = LocalCliente.query.get(i.local_id)
    return {
        "id": i.id, "mes": i.mes, "email": i.email, "asunto": i.asunto, "visitas": i.visitas, "cambio_pct": i.cambio_pct,
        "estado": i.estado, "error": i.error, "creado": (i.creado.isoformat() + "Z") if i.creado else None,
        "enviado": (i.enviado.isoformat() + "Z") if i.enviado else None,
        "cliente": l.nombre if l else "?", "sistema": l.sistema if l else None, "local_id": i.local_id,
    }


@central_bp.get("/informes")
def listar_informes():
    import re
    from app.informes_mensuales import mes_anterior
    from app.models import InformeMensual
    mes = request.args.get("mes") or mes_anterior()
    if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", mes):
        return jsonify({"error": "Mes no válido"}), 400
    lista = InformeMensual.query.filter_by(mes=mes).order_by(InformeMensual.visitas.desc()).all()
    meses = [m for (m,) in db.session.query(InformeMensual.mes).distinct().order_by(InformeMensual.mes.desc()).all()]
    import os
    return jsonify({"mes": mes, "meses": meses, "informes": [_informe_dict(i) for i in lista],
                    "correo_listo": bool(os.environ.get("RESEND_API_KEY")),
                    "remitente": os.environ.get("EMAIL_REMITENTE", "onboarding@resend.dev")})


@central_bp.post("/informes/preparar")
def preparar_informes():
    import re
    from app.informes_mensuales import mes_anterior, preparar
    mes = (request.get_json(silent=True) or {}).get("mes") or mes_anterior()
    if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", mes):
        return jsonify({"error": "Mes no válido"}), 400
    return jsonify({"preparados": preparar(mes), "mes": mes})


@central_bp.get("/informes/<int:informe_id>/vista")
def ver_informe(informe_id):
    from app.models import InformeMensual
    i = InformeMensual.query.get_or_404(informe_id)
    return jsonify({"html": i.html, "asunto": i.asunto, "email": i.email})


@central_bp.patch("/informes/<int:informe_id>")
def cambiar_informe(informe_id):
    from app.models import InformeMensual
    i = InformeMensual.query.get_or_404(informe_id)
    if i.estado == "enviado":
        return jsonify({"error": "Este informe ya se envió"}), 400
    data = request.get_json(silent=True) or {}
    if "email" in data:
        email = (data.get("email") or "").strip()[:160]
        if not email or "@" not in email or " " in email:
            return jsonify({"error": "Correo no válido"}), 400
        i.email = email
    if data.get("estado") in ("preparado", "descartado"):
        i.estado = data["estado"]
    db.session.commit()
    return jsonify(_informe_dict(i))


@central_bp.post("/informes/enviar")
@limiter.limit("10 per minute")
def enviar_informes():
    """Envía SOLO los informes que tú aceptas (los ids que mandas)."""
    from app.informes_mensuales import enviar
    from app.models import InformeMensual
    ids = (request.get_json(silent=True) or {}).get("ids") or []
    if not isinstance(ids, list) or not ids or len(ids) > 100:
        return jsonify({"error": "Elige qué informes enviar"}), 400
    enviados, fallos = 0, []
    for i in InformeMensual.query.filter(InformeMensual.id.in_(ids)).all():
        if i.estado not in ("preparado", "error"):
            continue
        ok, detalle = enviar(i)
        if ok:
            i.estado, i.enviado, i.error = "enviado", datetime.utcnow(), None
            enviados += 1
        else:
            i.estado, i.error = "error", detalle
            fallos.append({"id": i.id, "error": detalle})
        db.session.commit()
    return jsonify({"enviados": enviados, "fallos": fallos})


# ---------- Campus Derecho: solo totales, una vez al día (ver app/campus.py) ----------

@central_bp.get("/campus")
def campus_resumen():
    from app.campus import resumen
    return jsonify(resumen())


@central_bp.post("/campus/actualizar")
@limiter.limit("6 per hour")
def campus_actualizar():
    from app.campus import guardar_hoy, resumen
    try:
        guardar_hoy()
    except ValueError as e:
        db.session.rollback()
        return jsonify({"error": str(e)}), 400
    return jsonify(resumen())
