"""Firztnet Central — Punto de venta · extra «Pedidos a domicilio» (20/12/2026).

Los vecinos piden en la web de la tienda (central.firztnet.es/pedir/<tienda>), la tienda lo ve al momento en su
punto de venta, lo prepara e imprime una etiqueta con QR para la bolsa; el repartidor la escanea con su app
(central.firztnet.es/reparto), va con el GPS del móvil y, en la puerta, marca «Entregado y cobrado». Su punto de
venta registra la venta solo.

Todo cuelga de /api/central/pos/entrada/pedidos/ (público: cada parte entra con su propia llave):
· la tienda, con la credencial de su ordenador (X-Pos-Token);
· el repartidor, con la llave de su móvil (X-Reparto), que consigue una vez con el QR de alta;
· el vecino, sin cuenta: la web de la tienda y el enlace de seguimiento de su pedido.

Pago siempre al recibir (efectivo, tarjeta con el datáfono o Bizum). Del vecino se guarda solo lo necesario para
su pedido y se borra a los 30 días de cerrarlo.
"""
import base64
import io
import json
import os
import re
import secrets
import threading
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from flask import Blueprint, current_app, jsonify, request, send_from_directory

from app import db, limiter
from app.models import LocalCliente, PosLiquidacion, PosPedido, PosPedidosTienda, PosRepartidor, PosSalida, PosTienda

pedidos_bp = Blueprint("pos_pedidos", __name__)

MADRID = ZoneInfo("Europe/Madrid")
ESTADOS_ABIERTOS = ("nuevo", "aceptado", "en_camino", "listo")
ESTADOS_CERRADOS = ("entregado", "incidencia", "rechazado", "cancelado", "perdido")
DIAS_GUARDAR = 30
MAX_CATALOGO = 2_500_000
MAX_LINEAS = 80
PAGOS = ("efectivo", "tarjeta", "bizum")
ALFABETO = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"

AJUSTES_BASE = {
    "abierto": True,            # interruptor «hoy no repartimos»
    "mensaje": "",              # aviso en la portada (p. ej. «Esta semana, naranjas de oferta»)
    "calles": [],               # zona de reparto: solo estas calles
    "localidad": "",            # para el GPS del repartidor (p. ej. «28011 Madrid»)
    "direccion": "",            # dirección de la tienda (recoger en tienda y salida del reparto)
    "telefono": "",             # WhatsApp de la tienda
    "minimo": 10.0,             # pedido mínimo (€)
    "envio": 1.5,               # coste del envío (€)
    "gratis_desde": 25.0,       # envío gratis desde (€); 0 = nunca
    "franjas": ["11:00-12:00", "12:00-13:00", "18:00-19:00", "19:00-20:00"],
    "capacidad": 4,             # pedidos como mucho en cada franja
    "dias": [0, 1, 2, 3, 4, 5], # días de reparto (0 = lunes)
    "dias_vista": 2,            # cuántos días por delante se puede pedir (hoy + …)
    "margen_min": 30,           # minutos mínimos antes de que empiece una franja para poder elegirla
    "pagos": ["efectivo", "tarjeta"],
    "recoger": True,            # permitir «recoger en tienda»
    "pago_repartidor": 0.0,     # € que cobra el repartidor por cada entrega (0 = no se calcula)
}


# ---------------------------------------------------------------- utilidades

def _huella(texto):
    from app.routes.pos import _huella as h
    return h(texto)


def _ahora():
    return datetime.now(MADRID).replace(tzinfo=None)


def _iso(dt):
    return dt.isoformat(timespec="seconds") + "Z" if dt else None


def _texto(valor, maximo):
    return re.sub(r"\s+", " ", str(valor or "")).strip()[:maximo]


def _cents(euros):
    try:
        return int(round(float(euros) * 100))
    except (TypeError, ValueError):
        return 0


def _modulo_activo(t):
    from app.routes.central import modulos_activos
    if not t or t.estado in ("baja", "suspendida"):
        return False
    ficha = LocalCliente.query.filter_by(sistema="pos", slug=t.slug).first()
    return bool(ficha and modulos_activos(ficha).get("pedidos"))


def _registro(t):
    rec = PosPedidosTienda.query.filter_by(tienda_id=t.id).first()
    if not rec:
        rec = PosPedidosTienda(tienda_id=t.id, ajustes_json="{}", catalogo_json="[]", seq=0, cambios=0)
        db.session.add(rec)
        db.session.flush()
    return rec


def _ajustes(rec):
    try:
        guardados = json.loads(rec.ajustes_json or "{}")
    except ValueError:
        guardados = {}
    return {**AJUSTES_BASE, **{k: v for k, v in guardados.items() if k in AJUSTES_BASE}}


def _catalogo(rec):
    try:
        lista = json.loads(rec.catalogo_json or "[]")
    except ValueError:
        lista = []
    return lista if isinstance(lista, list) else []


def _tocar(rec, p):
    rec.cambios = (rec.cambios or 0) + 1
    p.cambio = rec.cambios


def _lineas(p):
    try:
        return json.loads(p.lineas_json or "[]")
    except ValueError:
        return []


def _enlace_web(t):
    from app.notificaciones import FRONTEND_URL
    return f"{FRONTEND_URL}/pedir/{t.slug}"


def _enlace_reparto(token_qr):
    from app.notificaciones import FRONTEND_URL
    return f"{FRONTEND_URL}/reparto?p={token_qr}"


def _direccion_texto(p):
    if p.entrega == "recoger":
        return "Recoge en la tienda"
    if p.vivienda == "calle":
        return f"{p.calle} {p.portal} · puerta a la calle"
    if p.vivienda == "bajo":
        return f"{p.calle} {p.portal} · bajo · puerta {p.puerta}"
    esc = f" · esc. {p.escalera}" if p.escalera else ""
    return f"{p.calle} {p.portal}{esc} · planta {p.planta} · puerta {p.puerta}"


def _codigo_corto():
    return "".join(secrets.choice(ALFABETO) for _ in range(4))


# ---------------------------------------------------------------- franjas de reparto

def _minutos(hhmm):
    h, m = hhmm.split(":")
    return int(h) * 60 + int(m)


def _franjas_validas(lista):
    buenas = []
    for f in lista or []:
        f = str(f).strip().replace("–", "-")
        if re.fullmatch(r"\d{2}:\d{2}-\d{2}:\d{2}", f) and _minutos(f[:5]) < _minutos(f[6:]) <= 24 * 60:
            buenas.append(f)
    return sorted(set(buenas), key=lambda x: _minutos(x[:5]))[:12]


def franjas_disponibles(t, rec, aj):
    """Las franjas que puede elegir el vecino (hoy y los próximos días de reparto), con los huecos que quedan."""
    ahora = _ahora()
    hoy = ahora.date()
    ocupadas = {}
    for dia, franja, n in db.session.query(PosPedido.dia, PosPedido.franja, db.func.count(PosPedido.id)).filter(
            PosPedido.tienda_id == t.id, PosPedido.dia >= hoy, PosPedido.entrega == "domicilio",
            PosPedido.estado.notin_(("rechazado", "cancelado"))).group_by(PosPedido.dia, PosPedido.franja):
        ocupadas[(dia, franja)] = n
    capacidad = max(1, int(aj.get("capacidad") or 1))
    franjas = _franjas_validas(aj.get("franjas"))
    dias = [int(d) for d in (aj.get("dias") or []) if str(d).isdigit()]
    salida, dia, mirados = [], hoy, 0
    while len({x["dia"] for x in salida}) < max(1, int(aj.get("dias_vista") or 2)) and mirados < 10:
        if dia.weekday() in dias:
            for f in franjas:
                inicio = datetime.combine(dia, datetime.min.time()) + timedelta(minutes=_minutos(f[:5]))
                if inicio - timedelta(minutes=int(aj.get("margen_min") or 0)) <= ahora:
                    continue
                libres = capacidad - ocupadas.get((dia, f), 0)
                salida.append({"dia": dia.isoformat(), "franja": f, "libres": max(0, libres),
                               "texto": f"{_nombre_dia(dia, hoy)} {f.replace('-', '–')}"})
        dia += timedelta(days=1)
        mirados += 1
    return salida


DIAS_SEMANA = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]


def _nombre_dia(d, hoy):
    if d == hoy:
        return "Hoy"
    if d == hoy + timedelta(days=1):
        return "Mañana"
    return f"{DIAS_SEMANA[d.weekday()].capitalize()} {d.day}"


# ---------------------------------------------------------------- cómo se ve cada pedido

def pedido_tienda(p, repartidores=None):
    """Todo lo que necesita el punto de venta (incluye el QR de la etiqueta)."""
    rep = (repartidores or {}).get(p.repartidor_id)
    return {
        "id": p.id, "numero": p.numero, "estado": p.estado, "cambio": p.cambio, "entrega": p.entrega,
        "nombre": p.nombre, "telefono": p.telefono, "calle": p.calle, "vivienda": p.vivienda, "portal": p.portal,
        "planta": p.planta, "puerta": p.puerta, "escalera": p.escalera, "nota": p.nota, "espera_portal": bool(p.espera_portal),
        "direccion": _direccion_texto(p), "lat": p.lat, "lng": p.lng,
        "dia": p.dia.isoformat() if p.dia else None, "franja": p.franja,
        "pago": p.pago, "paga_con": (p.paga_con_cents or 0) / 100 if p.paga_con_cents else None,
        "paga_justo": bool(p.paga_justo), "verificado_en": _iso(p.verificado_en),
        "codigo_entrega": p.codigo_entrega, "sin_codigo": p.sin_codigo, "devuelto_en": _iso(p.devuelto_en),
        "liquidado_en": _iso(p.liquidado_en), "portal_en": _iso(p.portal_en),
        "lineas": _lineas(p), "subtotal": (p.subtotal_cents or 0) / 100, "envio": (p.envio_cents or 0) / 100,
        "total": (p.total_cents or 0) / 100,
        "total_final": (p.total_final_cents / 100) if p.total_final_cents is not None else None,
        "pago_final": p.pago_final, "motivo": p.motivo,
        "repartidor": {"id": rep.id, "nombre": rep.nombre} if rep else None,
        "qr": _enlace_reparto(p.qr_token) if p.qr_token else None, "qr_codigo": p.qr_codigo,
        "creado": _iso(p.creado), "aceptado_en": _iso(p.aceptado_en), "salida_en": _iso(p.salida_en), "cerrado_en": _iso(p.cerrado_en),
    }


def pedido_reparto(p):
    """Lo que ve el repartidor: dónde, cuánto y cómo paga (sin nada más del vecino)."""
    total = p.total_final_cents if p.total_final_cents is not None else p.total_cents
    return {
        "id": p.id, "numero": p.numero, "estado": p.estado, "nombre": p.nombre, "telefono": p.telefono,
        "calle": p.calle, "vivienda": p.vivienda, "portal": p.portal, "planta": p.planta, "puerta": p.puerta,
        "escalera": p.escalera, "nota": p.nota, "espera_portal": bool(p.espera_portal), "direccion": _direccion_texto(p),
        "lat": p.lat, "lng": p.lng, "dia": p.dia.isoformat() if p.dia else None, "franja": p.franja,
        "pago": p.pago, "paga_con": (p.paga_con_cents or 0) / 100 if p.paga_con_cents else None,
        "paga_justo": bool(p.paga_justo), "verificado": bool(p.verificado_en), "portal_en": _iso(p.portal_en),
        "pide_codigo": bool(p.codigo_entrega),
        "total": (total or 0) / 100, "bultos": len(_lineas(p)), "salida_en": _iso(p.salida_en),
    }


def pedido_vecino(p):
    total = p.total_final_cents if p.total_final_cents is not None else p.total_cents
    return {
        "numero": p.numero, "estado": p.estado, "entrega": p.entrega, "direccion": _direccion_texto(p),
        "dia": p.dia.isoformat() if p.dia else None, "franja": p.franja, "pago": p.pago,
        "paga_con": (p.paga_con_cents or 0) / 100 if p.paga_con_cents else None, "paga_justo": bool(p.paga_justo),
        "lineas": [{"n": l.get("n"), "q": l.get("q"), "u": l.get("u"), "kg": l.get("kg")} for l in _lineas(p)],
        "total": (total or 0) / 100, "envio": (p.envio_cents or 0) / 100, "pesado": p.total_final_cents is not None,
        "motivo": p.motivo if p.estado in ("rechazado", "incidencia") else None,
        "creado": _iso(p.creado), "aceptado_en": _iso(p.aceptado_en), "salida_en": _iso(p.salida_en), "cerrado_en": _iso(p.cerrado_en),
    }


# ---------------------------------------------------------------- avisos al móvil

def _avisar_moviles(tienda_id, datos):
    """Notificación a los móviles de la tienda que la tienen activada (en segundo plano: el vecino no espera)."""
    app = current_app._get_current_object()

    def _en_segundo_plano():
        from app import webpush
        with app.app_context():
            for r in PosRepartidor.query.filter_by(tienda_id=tienda_id, activo=True, avisos=True).all():
                if not r.push_json:
                    continue
                ok, motivo = webpush.enviar(r.push_json, datos)
                if not ok and motivo == "caducada":
                    r.push_json = None
            db.session.commit()
    threading.Thread(target=_en_segundo_plano, daemon=True).start()


def _avisar_uno(r, datos):
    """Notificación a un repartidor concreto (en segundo plano)."""
    app = current_app._get_current_object()
    rid, suscripcion = r.id, r.push_json

    def _en_segundo_plano():
        from app import webpush
        with app.app_context():
            ok, motivo = webpush.enviar(suscripcion, datos)
            if not ok and motivo == "caducada":
                rep = PosRepartidor.query.get(rid)
                if rep:
                    rep.avisos, rep.push_json = False, None
                    db.session.commit()

    threading.Thread(target=_en_segundo_plano, daemon=True).start()


def _metros(lat1, lng1, lat2, lng2):
    import math
    r = 6371000
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def _total(p):
    return (p.total_final_cents if p.total_final_cents is not None else p.total_cents) or 0


def _puntual(p):
    """¿Se entregó antes de que acabara la hora que eligió el vecino? (None si no se sabe)"""
    if p.estado != "entregado" or not p.dia or not p.franja or not p.cerrado_en:
        return None
    try:
        hh, mm = p.franja.split("-")[1].split(":")
        fin = datetime.combine(p.dia, time(int(hh), int(mm)), tzinfo=MADRID).astimezone(timezone.utc).replace(tzinfo=None)
    except (ValueError, IndexError):
        return None
    return p.cerrado_en <= fin + timedelta(minutes=5)


def _desde(periodo):
    """Inicio (UTC) de «hoy», «semana» (7 días) o «mes» (30 días) en hora de Madrid."""
    hoy = datetime.combine(_ahora().date(), time(0, 0), tzinfo=MADRID)
    dias = {"semana": 6, "mes": 29}.get(periodo, 0)
    return (hoy - timedelta(days=dias)).astimezone(timezone.utc).replace(tzinfo=None)


def _caja_repartidor(t, r):
    """Lo que el repartidor tiene que entregar en la tienda: fondo de cambio + efectivo cobrado, al detalle."""
    lineas, fondo, efectivo = [], 0, 0
    for s in PosSalida.query.filter_by(tienda_id=t.id, repartidor_id=r.id, liquidado_en=None).order_by(PosSalida.creado).all():
        if s.fondo_cents:
            fondo += s.fondo_cents
            lineas.append({"tipo": "fondo", "hora": _iso(s.creado), "cents": s.fondo_cents, "paquetes": s.paquetes})
    for p in PosPedido.query.filter(PosPedido.tienda_id == t.id, PosPedido.repartidor_id == r.id, PosPedido.estado == "entregado",
                                    PosPedido.liquidado_en.is_(None)).order_by(PosPedido.cerrado_en).all():
        efectivo_p = _total(p) if (p.pago_final or p.pago) == "efectivo" else 0
        efectivo += efectivo_p
        lineas.append({"tipo": "pedido", "numero": p.numero, "hora": _iso(p.cerrado_en), "pago": p.pago_final or p.pago,
                       "cents": efectivo_p, "direccion": f"{p.calle or ''} {p.portal or ''}".strip()})
    sin_devolver = [p.numero for p in PosPedido.query.filter(PosPedido.tienda_id == t.id, PosPedido.repartidor_id == r.id,
                                                              PosPedido.estado == "incidencia", PosPedido.devuelto_en.is_(None)).all()]
    return {"fondo": fondo, "efectivo": efectivo, "total": fondo + efectivo, "lineas": lineas, "sin_devolver": sin_devolver}


def _estadisticas(t, r, periodo, con_ventas):
    desde = _desde(periodo)
    lista = PosPedido.query.filter(PosPedido.tienda_id == t.id, PosPedido.repartidor_id == r.id,
                                   PosPedido.estado.in_(("entregado", "incidencia", "perdido")),
                                   PosPedido.cerrado_en >= desde).order_by(PosPedido.cerrado_en.desc()).all()
    ent = [p for p in lista if p.estado == "entregado"]
    inc = [p for p in lista if p.estado == "incidencia"]
    puntual = [_puntual(p) for p in ent]
    con_hora = [x for x in puntual if x is not None]
    tiempos = [(p.cerrado_en - p.salida_en).total_seconds() / 60 for p in ent if p.salida_en and p.cerrado_en and p.cerrado_en > p.salida_en]
    aj = _ajustes(_registro(t))
    datos = {
        "periodo": periodo, "entregados": len(ent), "incidencias": len(inc) + len([p for p in lista if p.estado == "perdido"]),
        "devueltos": len([p for p in inc if p.devuelto_en]), "sin_devolver": len([p for p in inc if not p.devuelto_en]),
        "perdidos": len([p for p in lista if p.estado == "perdido"]),
        "puntualidad": round(100 * sum(con_hora) / len(con_hora)) if con_hora else None,
        "minutos_medio": round(sum(tiempos) / len(tiempos)) if tiempos else None,
        "sin_codigo": len([p for p in ent if p.sin_codigo]),
        "tarifa": aj.get("pago_repartidor") or 0, "ganado": round(len(ent) * (aj.get("pago_repartidor") or 0), 2),
    }
    if con_ventas:   # solo para la titular
        datos["ventas"] = {k: sum(_total(p) for p in ent if (p.pago_final or p.pago) == k) / 100 for k in PAGOS}
        datos["entregas"] = [{"numero": p.numero, "estado": p.estado, "hora": _iso(p.cerrado_en), "pago": p.pago_final or p.pago,
                              "total": _total(p) / 100, "puntual": _puntual(p), "sin_codigo": p.sin_codigo, "motivo": p.motivo,
                              "devuelto": bool(p.devuelto_en), "direccion": f"{p.calle or ''} {p.portal or ''}".strip(),
                              "minutos": round((p.cerrado_en - p.salida_en).total_seconds() / 60) if p.salida_en and p.cerrado_en else None}
                             for p in lista]
    return datos


def _limpiar_viejos(t):
    """Datos del vecino: fuera a los 30 días de cerrar el pedido."""
    limite = datetime.utcnow() - timedelta(days=DIAS_GUARDAR)
    PosPedido.query.filter(PosPedido.tienda_id == t.id, PosPedido.estado.in_(ESTADOS_CERRADOS),
                           PosPedido.cerrado_en < limite).delete(synchronize_session=False)


# ================================================================ 1 · LA TIENDA (su punto de venta)

def _tienda_del_equipo():
    from app.routes.pos import _del_token
    e = _del_token()
    if not e or not e.activo:
        return None, (jsonify({"error": "Equipo no reconocido"}), 401)
    t = e.tienda
    request.pos_equipo_id = e.id
    if not _modulo_activo(t):
        return None, (jsonify({"error": "«Pedidos a domicilio» no está activo. Pídeselo a Firztnet.", "activo": False}), 403)
    return t, None


def _repartidores_dict(t):
    return {r.id: r for r in PosRepartidor.query.filter_by(tienda_id=t.id).all()}


@pedidos_bp.post("/catalogo")
@limiter.limit("60 per hour")
def recibir_catalogo():
    """La tienda manda sus ajustes y los productos que se pueden pedir (cuando cambian)."""
    t, error = _tienda_del_equipo()
    if error:
        return error
    data = request.get_json(silent=True) or {}
    rec = _registro(t)
    if isinstance(data.get("ajustes"), dict):
        aj = {**_ajustes(rec)}
        a = data["ajustes"]
        for k in ("abierto", "recoger"):
            if k in a:
                aj[k] = bool(a[k])
        for k, largo in (("mensaje", 200), ("localidad", 80), ("direccion", 120), ("telefono", 20)):
            if k in a:
                aj[k] = _texto(a[k], largo)
        for k, tope in (("minimo", 500), ("envio", 50), ("gratis_desde", 1000), ("pago_repartidor", 20)):
            if k in a:
                try:
                    aj[k] = max(0.0, min(float(a[k]), tope))
                except (TypeError, ValueError):
                    pass
        for k, lo, hi in (("capacidad", 1, 50), ("dias_vista", 1, 7), ("margen_min", 0, 240)):
            if k in a:
                try:
                    aj[k] = max(lo, min(int(a[k]), hi))
                except (TypeError, ValueError):
                    pass
        if isinstance(a.get("calles"), list):
            aj["calles"] = sorted({_texto(c, 80) for c in a["calles"] if _texto(c, 80)})[:80]
        if isinstance(a.get("franjas"), list):
            aj["franjas"] = _franjas_validas(a["franjas"])
        if isinstance(a.get("dias"), list):
            aj["dias"] = sorted({int(d) for d in a["dias"] if str(d).isdigit() and 0 <= int(d) <= 6})
        if isinstance(a.get("pagos"), list):
            aj["pagos"] = [p for p in PAGOS if p in a["pagos"]] or ["efectivo"]
        rec.ajustes_json = json.dumps(aj, ensure_ascii=False)
    if isinstance(data.get("productos"), list):
        lista = []
        for x in data["productos"][:6000]:
            try:
                pid, precio = int(x["id"]), round(float(x["p"]), 2)
            except (KeyError, TypeError, ValueError):
                continue
            nombre = _texto(x.get("n"), 80)
            if not nombre or precio <= 0:
                continue
            item = {"id": pid, "n": nombre, "p": precio, "u": _texto(x.get("u"), 6) or "pza", "c": _texto(x.get("c"), 40),
                    "v": round(float(x.get("v") or 0), 2)}
            if x.get("s") is not None:
                try:
                    item["s"] = round(float(x["s"]), 3)
                except (TypeError, ValueError):
                    pass
            if x.get("e"):
                item["e"] = _texto(x.get("e"), 4)
            if x.get("t"):
                item["t"] = 1        # de los más vendidos (el orden de la lista ya es el de ventas)
            if FOTO_NOMBRE.match(str(x.get("f") or "")):
                item["f"] = str(x["f"])
                if x.get("o"):
                    item["o"] = 1
            lista.append(item)
        texto = json.dumps(lista, ensure_ascii=False, separators=(",", ":"))
        if len(texto) > MAX_CATALOGO:
            return jsonify({"error": "El catálogo es demasiado grande para la web"}), 413
        rec.catalogo_json = texto
        rec.catalogo_fecha = datetime.utcnow()
    db.session.commit()
    productos = _catalogo(rec)
    return jsonify({"ok": True, "enlace": _enlace_web(t), "productos": len(productos), "ajustes": _ajustes(rec),
                    "faltan_fotos": _cuadrar_fotos(t, productos)})


# ---------------------------------------------------------------- fotos de los productos

FOTO_NOMBRE = re.compile(r"^\d{1,9}-[0-9a-f]{12}$")
FOTO_LADO = 600
FOTO_MAX = 4 * 1024 * 1024
MOVIL_MINUTOS = 15


def _carpeta_fotos(tienda_id):
    from app.routes.pos import _raiz_pos
    return os.path.abspath(os.path.join(_raiz_pos(), "fotos-web", str(int(tienda_id))))


def _fotos_guardadas(tienda_id):
    try:
        return {a[:-5] for a in os.listdir(_carpeta_fotos(tienda_id)) if a.endswith(".webp")}
    except OSError:
        return set()


def _con_fotos(t, productos):
    """Solo se anuncia la foto que ya está aquí: mientras llega, la web enseña el dibujo de su categoría."""
    hay = _fotos_guardadas(t.id)
    return [p if p.get("f") in hay else {k: v for k, v in p.items() if k not in ("f", "o")} for p in productos]


def _cuadrar_fotos(t, productos):
    """Borra las fotos que ya no usa ningún producto y devuelve las que faltan. Las de productos agotados (que ese
    día no están en el catálogo) se guardan un mes, para no tener que subirlas otra vez."""
    usadas, hay = {p["f"] for p in productos if p.get("f")}, _fotos_guardadas(t.id)
    limite = datetime.now().timestamp() - 30 * 86400
    for sobra in hay - usadas:
        ruta = os.path.join(_carpeta_fotos(t.id), sobra + ".webp")
        try:
            if os.path.getmtime(ruta) < limite:
                os.remove(ruta)
        except OSError:
            pass
    for f in hay & usadas:
        try:
            os.utime(os.path.join(_carpeta_fotos(t.id), f + ".webp"))
        except OSError:
            pass
    return sorted(usadas - hay)


def _foto_cuadrada(datos, formato="WEBP"):
    """Cuadrada de 600×600 sobre fondo blanco, sin los datos ocultos de la cámara (ubicación, modelo…)."""
    from PIL import Image, ImageOps
    im = Image.open(io.BytesIO(datos))
    if im.format not in ("JPEG", "PNG", "WEBP") or im.width * im.height > 40_000_000:
        raise ValueError("Formato no admitido")
    im.draft("RGB", (FOTO_LADO * 2, FOTO_LADO * 2))
    im = ImageOps.exif_transpose(im).convert("RGBA")
    im = ImageOps.contain(im, (FOTO_LADO, FOTO_LADO), Image.LANCZOS) if max(im.size) > FOTO_LADO else im
    lado = max(im.size)
    fondo = Image.new("RGB", (lado, lado), "white")
    fondo.paste(im, ((lado - im.width) // 2, (lado - im.height) // 2), im)
    salida = io.BytesIO()
    fondo.save(salida, formato, quality=80 if formato == "WEBP" else 88)
    return salida.getvalue()


@pedidos_bp.post("/fotos")
@limiter.limit("1200 per hour")
def recibir_fotos():
    t, error = _tienda_del_equipo()
    if error:
        return error
    import shutil

    from app.routes.pos import MARGEN_DISCO
    carpeta = _carpeta_fotos(t.id)
    os.makedirs(carpeta, exist_ok=True)
    if shutil.disk_usage(carpeta).free < MARGEN_DISCO:
        return jsonify({"error": "No queda sitio en Central para más fotos"}), 507
    usadas = {p.get("f") for p in _catalogo(_registro(t))}
    guardadas = 0
    for x in ((request.get_json(silent=True) or {}).get("fotos") or [])[:20]:
        nombre = str(x.get("f") or "")
        if not FOTO_NOMBRE.match(nombre) or nombre not in usadas:
            continue
        try:
            datos = base64.b64decode(x.get("d") or "", validate=True)
            if len(datos) > FOTO_MAX:
                continue
            lista = _foto_cuadrada(datos)
        except Exception:  # noqa: BLE001  (una foto estropeada no para las demás)
            continue
        temporal = os.path.join(carpeta, nombre + ".tmp")
        with open(temporal, "wb") as f:
            f.write(lista)
        os.replace(temporal, os.path.join(carpeta, nombre + ".webp"))
        guardadas += 1
    db.session.commit()
    return jsonify({"ok": True, "guardadas": guardadas})


@pedidos_bp.get("/foto/<int:tienda_id>/<nombre>.webp")
def ver_foto(tienda_id, nombre):
    """Pública (sale en la web de la tienda). El nombre cambia con cada foto: el móvil la guarda y no la vuelve a pedir."""
    if not FOTO_NOMBRE.match(nombre):
        return "", 404
    r = send_from_directory(_carpeta_fotos(tienda_id), nombre + ".webp", mimetype="image/webp", max_age=365 * 86400)
    r.headers["Cache-Control"] = "public, max-age=31536000, immutable"
    r.headers["Cross-Origin-Resource-Policy"] = "cross-origin"
    return r


# Hacer la foto con el móvil: la tienda enseña un QR que solo vale para la foto de ese producto y 15 minutos

def _firma_movil():
    from itsdangerous import URLSafeTimedSerializer
    return URLSafeTimedSerializer(current_app.config["SECRET_KEY"], salt="foto-movil")


def _leer_llave(llave):
    from itsdangerous import BadData
    try:
        d = _firma_movil().loads(str(llave or "")[:600], max_age=MOVIL_MINUTOS * 60)
        return d if isinstance(d, dict) else None
    except BadData:
        return None


def _ruta_movil(d):
    carpeta = os.path.join(os.path.dirname(_carpeta_fotos(0)), "movil")
    os.makedirs(carpeta, exist_ok=True)
    return os.path.join(carpeta, f"{int(d['t'])}-{re.sub('[^0-9a-f]', '', d['k'])}.jpg")


@pedidos_bp.post("/foto-movil")
@limiter.limit("300 per hour")
def foto_movil():
    t, error = _tienda_del_equipo()
    if error:
        return error
    data = request.get_json(silent=True) or {}
    try:
        pid = int(data.get("producto"))
    except (TypeError, ValueError):
        return jsonify({"error": "Falta el producto"}), 400
    d = {"t": t.id, "p": pid, "k": secrets.token_hex(8), "n": _texto(data.get("nombre"), 60)}
    carpeta, viejo = os.path.dirname(_ruta_movil(d)), datetime.now().timestamp() - 3600
    for a in os.listdir(carpeta):      # las que nadie recogió
        try:
            if os.path.getmtime(os.path.join(carpeta, a)) < viejo:
                os.remove(os.path.join(carpeta, a))
        except OSError:
            pass
    llave = _firma_movil().dumps(d)
    from app.notificaciones import FRONTEND_URL
    return jsonify({"ok": True, "llave": llave, "enlace": f"{FRONTEND_URL}/foto/{llave}"})


@pedidos_bp.post("/foto-movil/recoger")
@limiter.limit("3000 per hour")
def recoger_foto_movil():
    t, error = _tienda_del_equipo()
    if error:
        return error
    data = request.get_json(silent=True) or {}
    d = _leer_llave(data.get("llave"))
    if not d or d["t"] != t.id or d["p"] != data.get("producto"):
        return jsonify({"error": "El código ha caducado: vuelve a pulsar «Hacerla con el móvil»"}), 410
    ruta = _ruta_movil(d)
    if not os.path.isfile(ruta):
        return jsonify({"ok": True, "foto": None})
    with open(ruta, "rb") as f:
        foto = base64.b64encode(f.read()).decode("ascii")
    os.remove(ruta)
    return jsonify({"ok": True, "foto": foto})


@pedidos_bp.get("/foto-movil/<llave>")
@limiter.limit("120 per hour")
def ver_llave_movil(llave):
    d = _leer_llave(llave)
    if not d:
        return jsonify({"error": "Este código ha caducado. Pide otro en el punto de venta."}), 410
    return jsonify({"producto": d["n"]})


@pedidos_bp.post("/foto-movil/<llave>")
@limiter.limit("60 per hour")
def subir_foto_movil(llave):
    d = _leer_llave(llave)
    if not d:
        return jsonify({"error": "Este código ha caducado. Pide otro en el punto de venta."}), 410
    datos = request.stream.read(FOTO_MAX + 1)
    if len(datos) > FOTO_MAX:
        return jsonify({"error": "La foto pesa demasiado"}), 413
    try:
        lista = _foto_cuadrada(datos, "JPEG")
    except Exception:  # noqa: BLE001
        return jsonify({"error": "Eso no parece una foto. Vuelve a hacerla."}), 400
    with open(_ruta_movil(d), "wb") as f:
        f.write(lista)
    return jsonify({"ok": True})


@pedidos_bp.post("/sync")
@limiter.limit("1500 per hour")
def sincronizar():
    """El punto de venta pregunta cada pocos segundos: «¿qué ha cambiado desde la última vez?»."""
    t, error = _tienda_del_equipo()
    if error:
        return error
    data = request.get_json(silent=True) or {}
    rec = _registro(t)
    try:
        desde = int(data.get("desde") or 0)
    except (TypeError, ValueError):
        desde = 0
    if desde > (rec.cambios or 0):   # la tienda viene de otra base (copia restaurada…): que lo pida todo
        desde = 0
    cambiados = PosPedido.query.filter(PosPedido.tienda_id == t.id, PosPedido.cambio > desde).order_by(PosPedido.cambio).limit(200).all()
    reps = _repartidores_dict(t)
    if datetime.utcnow().minute % 15 == 0:
        _limpiar_viejos(t)
    db.session.commit()
    return jsonify({
        "activo": True, "enlace": _enlace_web(t), "cursor": max([p.cambio for p in cambiados] + [desde]),
        "hay_mas": len(cambiados) == 200,
        "pedidos": [pedido_tienda(p, reps) for p in cambiados],
        "repartidores": [{"id": r.id, "nombre": r.nombre, "activo": r.activo, "dado_de_alta": bool(r.token_hash),
                          "avisos": bool(r.avisos and r.push_json), "en_servicio": bool(r.en_servicio),
                          "posicion_en": _iso(r.posicion_en),
                          "lat": r.lat if r.en_servicio else None, "lng": r.lng if r.en_servicio else None,
                          "fin_turno_en": _iso(r.fin_turno_en), "a_devolver": _caja_repartidor(t, r)["total"] / 100}
                         for r in reps.values() if r.activo],
        "catalogo_fecha": _iso(rec.catalogo_fecha), "ajustes": _ajustes(rec),
    })


@pedidos_bp.post("/accion")
@limiter.limit("600 per hour")
def accion_tienda():
    """Lo que hace la tienda con un pedido: aceptar, rechazar, ajustar el peso, enviar, entregar…"""
    t, error = _tienda_del_equipo()
    if error:
        return error
    data = request.get_json(silent=True) or {}
    p = PosPedido.query.filter_by(id=int(data.get("id") or 0), tienda_id=t.id).first() if str(data.get("id") or "").isdigit() else None
    if not p:
        return jsonify({"error": "Ese pedido no existe"}), 404
    rec = _registro(t)
    accion = data.get("accion")
    ahora = datetime.utcnow()
    if accion == "aceptar":
        if p.estado != "nuevo":
            return jsonify({"error": "Este pedido ya no está pendiente"}), 409
        p.estado, p.aceptado_en = "aceptado", ahora
        if not p.qr_token:
            p.qr_token, p.qr_codigo = secrets.token_urlsafe(18), _codigo_corto()
    elif accion == "rechazar":
        if p.estado not in ("nuevo", "aceptado"):
            return jsonify({"error": "Este pedido ya salió o está cerrado"}), 409
        p.estado, p.motivo, p.cerrado_en = "rechazado", _texto(data.get("motivo"), 200) or "La tienda no puede atenderlo", ahora
    elif accion == "lineas":
        if p.estado in ESTADOS_CERRADOS:
            return jsonify({"error": "El pedido ya está cerrado"}), 409
        lineas = _lineas(p)
        for cambio in data.get("lineas") or []:
            try:
                i, q = int(cambio["i"]), round(float(cambio["q"]), 3)
            except (KeyError, TypeError, ValueError):
                continue
            if 0 <= i < len(lineas) and 0 <= q <= 999:
                lineas[i]["q_final"] = q
        p.lineas_json = json.dumps(lineas, ensure_ascii=False)
        sub = sum(round(l["pc"] * l.get("q_final", l["q"])) for l in lineas)
        p.total_final_cents = sub + (p.envio_cents or 0)
    elif accion == "asignar":   # la titular pone el paquete en la ficha de un repartidor (o lo quita)
        if p.estado not in ("aceptado", "listo"):
            return jsonify({"error": "Solo se asignan pedidos preparándose o listos"}), 409
        if p.entrega == "recoger":
            return jsonify({"error": "Este pedido es para recoger en la tienda"}), 409
        rid = data.get("repartidor_id")
        if rid in (None, "", 0):
            p.repartidor_id, p.verificado_en = None, None
        else:
            r = PosRepartidor.query.filter_by(id=int(rid) if str(rid).isdigit() else 0, tienda_id=t.id, activo=True).first()
            if not r:
                return jsonify({"error": "Ese repartidor no existe"}), 404
            if p.repartidor_id != r.id:
                p.verificado_en = None
            p.repartidor_id, p.estado = r.id, "listo"
            if r.avisos and r.push_json:
                _avisar_uno(r, {"titulo": f"📦 Te han asignado el #{p.numero:04d}",
                                "texto": f"{_direccion_texto(p)} · escanea la etiqueta de la bolsa", "url": "/reparto",
                                "tag": f"asignado-{p.id}"})
    elif accion == "en_camino":
        if p.estado not in ("aceptado", "nuevo", "listo"):
            return jsonify({"error": "Este pedido no se puede enviar ahora"}), 409
        p.estado, p.salida_en = "en_camino", ahora
    elif accion == "listo":
        if p.estado not in ("aceptado", "nuevo"):
            return jsonify({"error": "Este pedido no se puede marcar como listo"}), 409
        p.estado = "listo"
    elif accion == "entregado":
        if p.estado in ESTADOS_CERRADOS:
            return jsonify({"error": "El pedido ya está cerrado"}), 409
        pago = data.get("pago") if data.get("pago") in PAGOS else p.pago
        p.estado, p.pago_final, p.cerrado_en = "entregado", pago, ahora
    elif accion == "incidencia":
        if p.estado in ESTADOS_CERRADOS:
            return jsonify({"error": "El pedido ya está cerrado"}), 409
        p.estado, p.motivo, p.cerrado_en = "incidencia", _texto(data.get("motivo"), 200) or "Incidencia", ahora
    elif accion == "reclamar_venta":   # con varias cajas, solo una registra la venta del pedido entregado
        if p.estado != "entregado":
            return jsonify({"error": "El pedido aún no está entregado"}), 409
        if p.venta_equipo not in (None, request.pos_equipo_id):
            return jsonify({"error": "La venta la registra otra caja", "otra_caja": True}), 409
        p.venta_equipo = request.pos_equipo_id
        db.session.commit()
        return jsonify({"ok": True})
    elif accion == "volver":   # vuelve a la tienda (no estaba el vecino…): se puede volver a sacar
        if p.estado not in ("en_camino", "incidencia", "listo", "perdido"):
            return jsonify({"error": "Este pedido no se puede devolver a la tienda"}), 409
        p.estado, p.repartidor_id, p.salida_en, p.cerrado_en, p.verificado_en = "aceptado", None, None, None, None
        p.devuelto_en, p.portal_en, p.motivo = None, None, None
    elif accion == "devuelto":   # la bolsa de una incidencia ha vuelto a la tienda (no se vuelve a sacar)
        if p.estado not in ("incidencia", "perdido"):
            return jsonify({"error": "Solo se marcan como devueltos los pedidos no entregados"}), 409
        p.estado, p.devuelto_en = "incidencia", ahora
    elif accion == "perdido":   # la bolsa no ha vuelto
        if p.estado not in ("incidencia", "en_camino"):
            return jsonify({"error": "Solo puede perderse un pedido en reparto o no entregado"}), 409
        p.estado, p.cerrado_en = "perdido", p.cerrado_en or ahora
        p.motivo = p.motivo or _texto(data.get("motivo"), 200) or "La bolsa no ha vuelto a la tienda"
    else:
        return jsonify({"error": "Acción no válida"}), 400
    _tocar(rec, p)
    db.session.commit()
    return jsonify({"ok": True, "pedido": pedido_tienda(p, _repartidores_dict(t)), "cursor": rec.cambios})


@pedidos_bp.post("/salida")
@limiter.limit("300 per hour")
def dar_salida():
    """La tienda da la orden de salida: todos los paquetes confirmados de un repartidor pasan a «en camino»."""
    t, error = _tienda_del_equipo()
    if error:
        return error
    data = request.get_json(silent=True) or {}
    rid = data.get("repartidor_id")
    r = PosRepartidor.query.filter_by(id=int(rid) if str(rid or "").isdigit() else 0, tienda_id=t.id, activo=True).first()
    if not r:
        return jsonify({"error": "Ese repartidor no existe"}), 404
    suyos = PosPedido.query.filter_by(tienda_id=t.id, repartidor_id=r.id, estado="listo").order_by(PosPedido.franja, PosPedido.numero).all()
    if not suyos:
        return jsonify({"error": f"{r.nombre} no tiene paquetes para salir"}), 409
    sin = [p.numero for p in suyos if not p.verificado_en]
    if sin and not data.get("forzar"):
        return jsonify({"error": f"{r.nombre} aún no ha escaneado: " + ", ".join(f"#{n:04d}" for n in sin), "sin_escanear": sin}), 409
    rec = _registro(t)
    ahora = datetime.utcnow()
    try:
        fondo = max(0, min(_cents(data.get("fondo") or 0), 50000))
    except (TypeError, ValueError):
        fondo = 0
    salida = PosSalida(tienda_id=t.id, repartidor_id=r.id, fondo_cents=fondo, paquetes=len(suyos))
    db.session.add(salida)
    db.session.flush()
    for p in suyos:
        p.salida_id = salida.id
        p.estado, p.salida_en = "en_camino", ahora
        p.verificado_en = p.verificado_en or ahora
        _tocar(rec, p)
    r.en_servicio = True
    db.session.commit()
    if r.avisos and r.push_json:
        _avisar_uno(r, {"titulo": f"🚦 ¡Salida! {len(suyos)} paquete{'s' if len(suyos) != 1 else ''}",
                        "texto": "Abre la app para ver la ruta y lo que cobras en cada casa.",
                        "url": "/reparto", "tag": "salida"})
    reps = _repartidores_dict(t)
    return jsonify({"ok": True, "pedidos": [pedido_tienda(p, reps) for p in suyos], "cursor": rec.cambios})


@pedidos_bp.post("/informe")
@limiter.limit("600 per hour")
def informe_repartidor():
    """Ficha del repartidor para la titular: entregas, incidencias, perdidos, cobros, caja y cierres."""
    t, error = _tienda_del_equipo()
    if error:
        return error
    data = request.get_json(silent=True) or {}
    rid = data.get("repartidor_id")
    r = PosRepartidor.query.filter_by(id=int(rid) if str(rid or "").isdigit() else 0, tienda_id=t.id).first()
    if not r:
        return jsonify({"error": "Ese repartidor no existe"}), 404
    periodo = data.get("periodo") if data.get("periodo") in ("hoy", "semana", "mes") else "hoy"
    cierres = PosLiquidacion.query.filter_by(tienda_id=t.id, repartidor_id=r.id).order_by(PosLiquidacion.creado.desc()).limit(40).all()
    db.session.commit()
    return jsonify({
        "repartidor": {"id": r.id, "nombre": r.nombre, "en_servicio": bool(r.en_servicio), "fin_turno_en": _iso(r.fin_turno_en)},
        "estadisticas": _estadisticas(t, r, periodo, True), "caja": _caja_repartidor(t, r),
        "cierres": [{"id": c.id, "fecha": _iso(c.creado), "entregas": c.entregas, "incidencias": c.incidencias, "perdidos": c.perdidos,
                     "fondo": (c.fondo_cents or 0) / 100, "efectivo": (c.efectivo_cents or 0) / 100,
                     "esperado": (c.esperado_cents or 0) / 100, "recibido": (c.recibido_cents or 0) / 100,
                     "diferencia": ((c.recibido_cents or 0) - (c.esperado_cents or 0)) / 100} for c in cierres],
    })


@pedidos_bp.post("/liquidar")
@limiter.limit("120 per hour")
def liquidar_repartidor():
    """Cierre de turno: la tienda recibe el dinero del repartidor y queda a cero."""
    t, error = _tienda_del_equipo()
    if error:
        return error
    data = request.get_json(silent=True) or {}
    rid = data.get("repartidor_id")
    r = PosRepartidor.query.filter_by(id=int(rid) if str(rid or "").isdigit() else 0, tienda_id=t.id).first()
    if not r:
        return jsonify({"error": "Ese repartidor no existe"}), 404
    caja = _caja_repartidor(t, r)
    try:
        recibido = max(0, min(_cents(data.get("recibido")), 1000000)) if data.get("recibido") not in (None, "") else caja["total"]
    except (TypeError, ValueError):
        return jsonify({"error": "Importe recibido no válido"}), 400
    ahora = datetime.utcnow()
    rec = _registro(t)
    entregas = 0
    for p in PosPedido.query.filter(PosPedido.tienda_id == t.id, PosPedido.repartidor_id == r.id, PosPedido.estado == "entregado",
                                    PosPedido.liquidado_en.is_(None)).all():
        p.liquidado_en = ahora
        entregas += 1
        _tocar(rec, p)
    for s in PosSalida.query.filter_by(tienda_id=t.id, repartidor_id=r.id, liquidado_en=None).all():
        s.liquidado_en = ahora
    hoy = _estadisticas(t, r, "hoy", False)
    c = PosLiquidacion(tienda_id=t.id, repartidor_id=r.id, fondo_cents=caja["fondo"], efectivo_cents=caja["efectivo"],
                       esperado_cents=caja["total"], recibido_cents=recibido, entregas=entregas,
                       incidencias=hoy["incidencias"], perdidos=hoy["perdidos"],
                       detalle_json=json.dumps([{k: v for k, v in l.items() if k != "direccion"} for l in caja["lineas"]]))
    db.session.add(c)
    r.fin_turno_en = None
    db.session.commit()
    return jsonify({"ok": True, "cierre": {"id": c.id, "esperado": caja["total"] / 100, "recibido": recibido / 100,
                                          "diferencia": (recibido - caja["total"]) / 100, "entregas": entregas,
                                          "sin_devolver": caja["sin_devolver"], "lineas": caja["lineas"],
                                          "fondo": caja["fondo"] / 100, "efectivo": caja["efectivo"] / 100},
                    "cursor": rec.cambios})


@pedidos_bp.post("/repartidores")
@limiter.limit("60 per hour")
def repartidores_tienda():
    """Alta y baja de los móviles de reparto (desde la Configuración del punto de venta)."""
    from app.notificaciones import FRONTEND_URL
    t, error = _tienda_del_equipo()
    if error:
        return error
    data = request.get_json(silent=True) or {}
    accion = data.get("accion")
    if accion == "nuevo":
        nombre = _texto(data.get("nombre"), 60)
        if not nombre:
            return jsonify({"error": "Pon el nombre del repartidor"}), 400
        if PosRepartidor.query.filter_by(tienda_id=t.id, activo=True).count() >= 15:
            return jsonify({"error": "Como mucho 15 móviles de reparto por tienda"}), 400
        r = PosRepartidor(tienda_id=t.id, nombre=nombre, activo=True)
        db.session.add(r)
    else:
        r = PosRepartidor.query.filter_by(id=int(data.get("id") or 0), tienda_id=t.id).first() if str(data.get("id") or "").isdigit() else None
        if not r:
            return jsonify({"error": "Ese repartidor no existe"}), 404
        if accion == "baja":
            r.activo, r.token_hash, r.alta_hash, r.push_json, r.en_servicio = False, None, None, None, False
            db.session.commit()
            return jsonify({"ok": True})
        if accion != "codigo":
            return jsonify({"error": "Acción no válida"}), 400
    codigo = secrets.token_urlsafe(18)
    r.alta_hash, r.alta_caduca = _huella(codigo), datetime.utcnow() + timedelta(days=3)
    db.session.commit()
    return jsonify({"ok": True, "id": r.id, "nombre": r.nombre, "alta": f"{FRONTEND_URL}/reparto?alta={codigo}",
                    "caduca": _iso(r.alta_caduca)})


# ================================================================ 2 · EL VECINO (la web de la tienda)

def _tienda_publica(slug):
    t = PosTienda.query.filter_by(slug=(slug or "").strip().lower()[:60]).first()
    if not t or not _modulo_activo(t):
        return None
    return t


def _hay_reparto(aj):
    return bool(aj.get("calles")) and bool(_franjas_validas(aj.get("franjas")))


@pedidos_bp.get("/tienda/<slug>")
@limiter.limit("300 per hour")
def ver_tienda(slug):
    t = _tienda_publica(slug)
    if not t:
        return jsonify({"error": "Esta tienda no tiene pedidos por internet (o el enlace no es correcto)."}), 404
    rec = _registro(t)
    aj = _ajustes(rec)
    db.session.commit()
    return jsonify({
        "negocio": t.nombre, "abierto": bool(aj["abierto"]), "mensaje": aj["mensaje"], "direccion": aj["direccion"],
        "telefono": aj["telefono"], "calles": aj["calles"], "minimo": aj["minimo"], "envio": aj["envio"],
        "gratis_desde": aj["gratis_desde"], "pagos": aj["pagos"], "recoger": bool(aj["recoger"]),
        "reparto": _hay_reparto(aj), "franjas": franjas_disponibles(t, rec, aj),
        "productos": _con_fotos(t, _catalogo(rec)), "fotos": f"/central/pos/entrada/pedidos/foto/{t.id}/", "actualizado": _iso(rec.catalogo_fecha),
    })


def _telefono_valido(texto):
    t = re.sub(r"[^\d+]", "", texto or "")
    if t.startswith("+34"):
        t = t[3:]
    elif t.startswith("0034"):
        t = t[4:]
    return t if re.fullmatch(r"[6789]\d{8}", t) else None


PLANTAS = ("Bajo", "Entreplanta", "Principal", "Ático") + tuple(f"{n}.ª" for n in range(1, 31))


@pedidos_bp.post("/tienda/<slug>/pedir")
@limiter.limit("12 per hour")
def pedir(slug):
    t = _tienda_publica(slug)
    if not t:
        return jsonify({"error": "Esta tienda no tiene pedidos por internet."}), 404
    data = request.get_json(silent=True) or {}
    if data.get("web"):   # campo trampa: las personas no lo ven
        return jsonify({"error": "No se ha podido enviar el pedido"}), 400
    rec = _registro(t)
    aj = _ajustes(rec)
    if not aj["abierto"]:
        return jsonify({"error": "La tienda no está cogiendo pedidos ahora mismo. ¡Prueba más tarde!"}), 409
    nombre = _texto(data.get("nombre"), 80)
    telefono = _telefono_valido(data.get("telefono"))
    if len(nombre) < 2:
        return jsonify({"error": "Pon tu nombre"}), 400
    if not telefono:
        return jsonify({"error": "Pon un teléfono válido (9 cifras) para avisarte"}), 400
    abiertos = PosPedido.query.filter(PosPedido.tienda_id == t.id, PosPedido.telefono == telefono,
                                      PosPedido.estado.in_(ESTADOS_ABIERTOS)).count()
    if abiertos >= 3:
        return jsonify({"error": "Ya tienes 3 pedidos en marcha con este teléfono. Espera a recibirlos."}), 429

    entrega = "recoger" if data.get("entrega") == "recoger" else "domicilio"
    p = PosPedido(tienda_id=t.id, nombre=nombre, telefono=telefono, entrega=entrega, estado="nuevo")
    if entrega == "recoger":
        if not aj["recoger"]:
            return jsonify({"error": "Esta tienda no tiene «recoger en tienda»"}), 400
    else:
        if not _hay_reparto(aj):
            return jsonify({"error": "Esta tienda todavía no reparte a domicilio"}), 400
        calle = _texto(data.get("calle"), 120)
        if calle not in aj["calles"]:
            return jsonify({"error": "Todavía no llegamos a esa calle. Puedes elegir «Recoger en tienda»."}), 400
        vivienda = data.get("vivienda") if data.get("vivienda") in ("piso", "bajo", "calle") else None
        if not vivienda:
            return jsonify({"error": "Dinos si es un piso, un bajo o una casa o local a la calle"}), 400
        portal, planta = _texto(data.get("portal"), 12), _texto(data.get("planta"), 16)
        puerta, escalera, nota = _texto(data.get("puerta"), 12), _texto(data.get("escalera"), 12), _texto(data.get("nota"), 200)
        if not portal:
            return jsonify({"error": "Falta el número del portal"}), 400
        if vivienda == "piso":
            if planta not in PLANTAS or planta == "Bajo":
                return jsonify({"error": "Elige la planta"}), 400
            if not puerta:
                return jsonify({"error": "Falta la puerta (letra o número)"}), 400
        elif vivienda == "bajo":
            planta = "Bajo"
            if not puerta:
                return jsonify({"error": "Falta la puerta o letra del bajo (A, B, izquierda…)"}), 400
        else:
            planta, puerta, escalera = None, None, None
            if len(nota) < 4:
                return jsonify({"error": "Escribe una seña para reconocer la puerta (p. ej. «persiana verde»)"}), 400
        p.calle, p.vivienda, p.portal, p.planta, p.puerta, p.escalera, p.nota = calle, vivienda, portal, planta, puerta, escalera or None, nota or None
        p.espera_portal = bool(data.get("espera_portal"))
        try:
            lat, lng = float(data.get("lat")), float(data.get("lng"))
            if -90 <= lat <= 90 and -180 <= lng <= 180:
                p.lat, p.lng = round(lat, 6), round(lng, 6)
        except (TypeError, ValueError):
            pass
        franja = next((f for f in franjas_disponibles(t, rec, aj) if f["dia"] == data.get("dia") and f["franja"] == data.get("franja")), None)
        if not franja:
            return jsonify({"error": "Elige la hora de entrega"}), 400
        if franja["libres"] <= 0:
            return jsonify({"error": "Esa hora ya está completa. Elige otra, por favor."}), 409
        p.dia, p.franja = date.fromisoformat(franja["dia"]), franja["franja"]
    if entrega == "recoger" and not p.nota:
        p.nota = _texto(data.get("nota"), 200) or None

    # Líneas: el precio lo pone el catálogo de la tienda, nunca la web
    catalogo = {x["id"]: x for x in _catalogo(rec)}
    lineas, subtotal = [], 0
    for x in (data.get("lineas") or [])[:MAX_LINEAS]:
        try:
            prod, q = catalogo.get(int(x.get("id"))), float(x.get("q"))
        except (TypeError, ValueError, AttributeError):
            continue
        if not prod or q <= 0 or q > 99:
            continue
        kg = prod.get("u") in ("kg", "g", "lt", "l")
        q = round(q, 3) if kg else float(int(q))
        if q <= 0:
            continue
        pc = _cents(prod["p"])
        lineas.append({"id": prod["id"], "n": prod["n"], "pc": pc, "q": q, "u": prod.get("u"), "kg": kg})
        subtotal += round(pc * q)
    if not lineas:
        return jsonify({"error": "Tu cesta está vacía"}), 400
    if subtotal < _cents(aj["minimo"]):
        return jsonify({"error": f"El pedido mínimo es de {aj['minimo']:.2f} €".replace(".", ",")}), 400
    envio = 0
    if entrega == "domicilio":
        envio = 0 if (aj["gratis_desde"] and subtotal >= _cents(aj["gratis_desde"])) else _cents(aj["envio"])
    pago = data.get("pago") if data.get("pago") in aj["pagos"] else None
    if not pago:
        return jsonify({"error": "Elige cómo vas a pagar"}), 400
    p.pago = pago
    if pago == "efectivo":
        if data.get("paga_justo"):
            p.paga_justo = True
        else:
            con = _cents(data.get("paga_con")) if data.get("paga_con") else 0
            if not con:
                return jsonify({"error": "Dinos si pagas el importe justo o con cuánto, para que el repartidor lleve el cambio"}), 400
            if con < subtotal + envio:
                return jsonify({"error": "Con ese dinero no llega al total del pedido"}), 400
            if con > 50000:
                return jsonify({"error": "El repartidor no puede llevar tanto cambio. Paga con un billete más pequeño o con tarjeta"}), 400
            p.paga_con_cents = con
    p.lineas_json = json.dumps(lineas, ensure_ascii=False)
    p.subtotal_cents, p.envio_cents, p.total_cents = subtotal, envio, subtotal + envio
    if entrega == "domicilio":
        p.codigo_entrega = f"{secrets.randbelow(10000):04d}"
    seguimiento = secrets.token_urlsafe(18)
    p.seguimiento_hash = _huella(seguimiento)
    rec.seq = (rec.seq or 0) + 1
    p.numero = rec.seq
    db.session.add(p)
    _tocar(rec, p)
    db.session.commit()
    _avisar_moviles(t.id, {"titulo": f"🛵 Pedido nuevo #{p.numero:04d} · {p.total_cents / 100:.2f} €".replace(".", ","),
                           "texto": f"{p.nombre} · {_direccion_texto(p)}" + (f" · {p.franja}" if p.franja else ""),
                           "url": "/reparto", "tag": f"pedido-{p.id}"})
    return jsonify({"ok": True, "numero": p.numero, "seguimiento": seguimiento, "total": p.total_cents / 100}), 201


def _por_seguimiento(token):
    if len(token or "") < 20:
        return None
    return PosPedido.query.filter_by(seguimiento_hash=_huella(token)).first()


@pedidos_bp.get("/seguimiento/<token>")
@limiter.limit("600 per hour")
def seguimiento(token):
    p = _por_seguimiento(token)
    if not p:
        return jsonify({"error": "No encontramos este pedido (los pedidos se borran a los 30 días)."}), 404
    t = PosTienda.query.get(p.tienda_id)
    aj = _ajustes(_registro(t))
    db.session.commit()
    datos = pedido_vecino(p)
    if p.estado in ("nuevo", "aceptado", "listo", "en_camino"):
        datos["codigo_entrega"] = p.codigo_entrega
    if p.estado == "en_camino":
        r = PosRepartidor.query.get(p.repartidor_id) if p.repartidor_id else None
        if r:
            datos["repartidor"] = (r.nombre or "").split(" ")[0]
            datos["portal"] = bool(p.portal_en)
            if r.en_servicio and r.lat is not None and p.lat is not None and r.posicion_en and r.posicion_en > datetime.utcnow() - timedelta(minutes=10):
                metros = _metros(r.lat, r.lng, p.lat, p.lng)
                datos["minutos"] = max(1, round(metros / 75))
    return jsonify({"negocio": t.nombre, "slug": t.slug, "telefono": aj["telefono"], "direccion_tienda": aj["direccion"],
                    "pedido": datos})


@pedidos_bp.post("/seguimiento/<token>/cancelar")
@limiter.limit("30 per hour")
def cancelar(token):
    p = _por_seguimiento(token)
    if not p:
        return jsonify({"error": "No encontramos este pedido"}), 404
    if p.estado != "nuevo":
        return jsonify({"error": "La tienda ya lo está preparando: para cancelarlo, llámala o escríbele."}), 409
    p.estado, p.motivo, p.cerrado_en = "cancelado", "Cancelado por el cliente", datetime.utcnow()
    rec = _registro(PosTienda.query.get(p.tienda_id))
    _tocar(rec, p)
    db.session.commit()
    return jsonify({"ok": True, "pedido": pedido_vecino(p)})


# ================================================================ 3 · EL REPARTIDOR (su app en el móvil)

def _repartidor():
    token = (request.headers.get("X-Reparto") or "").strip()
    if len(token) < 20:
        return None
    r = PosRepartidor.query.filter_by(token_hash=_huella(token), activo=True).first()
    if not r:
        return None
    t = PosTienda.query.get(r.tienda_id)
    return r if _modulo_activo(t) else None


def _sin_repartidor():
    return jsonify({"error": "Este móvil ya no está dado de alta. Pide a la tienda un QR nuevo.", "baja": True}), 401


@pedidos_bp.post("/reparto/alta")
@limiter.limit("20 per hour")
def reparto_alta():
    codigo = (request.get_json(silent=True) or {}).get("codigo") or ""
    r = PosRepartidor.query.filter_by(alta_hash=_huella(codigo), activo=True).first() if len(codigo) >= 20 else None
    if not r or not r.alta_caduca or r.alta_caduca < datetime.utcnow():
        return jsonify({"error": "Este QR de alta ya no vale. Pide a la tienda uno nuevo."}), 404
    t = PosTienda.query.get(r.tienda_id)
    if not _modulo_activo(t):
        return jsonify({"error": "La tienda no tiene activos los pedidos a domicilio."}), 403
    token = secrets.token_urlsafe(32)
    # De una sola vez y sin carreras: si llegan dos peticiones con el mismo QR, solo una lo gasta
    gastado = PosRepartidor.query.filter_by(id=r.id, alta_hash=r.alta_hash).update(
        {"token_hash": _huella(token), "alta_hash": None, "alta_caduca": None}, synchronize_session=False)
    db.session.commit()
    if gastado != 1:
        return jsonify({"error": "Este QR de alta ya se ha usado. Si no eras tú, pide a la tienda uno nuevo."}), 409
    return jsonify({"ok": True, "token": token, "nombre": r.nombre, "negocio": t.nombre})


@pedidos_bp.post("/reparto/yo")
@limiter.limit("1500 per hour")
def reparto_yo():
    """La app pregunta cada pocos segundos (y manda dónde está si está «en servicio»)."""
    from app import webpush
    r = _repartidor()
    if not r:
        return _sin_repartidor()
    data = request.get_json(silent=True) or {}
    if "servicio" in data:
        r.en_servicio = bool(data.get("servicio"))
        if not r.en_servicio:
            r.lat = r.lng = None
    if r.en_servicio:
        try:
            lat, lng = float(data.get("lat")), float(data.get("lng"))
            if -90 <= lat <= 90 and -180 <= lng <= 180:
                r.lat, r.lng, r.posicion_en = round(lat, 6), round(lng, 6), datetime.utcnow()
        except (TypeError, ValueError):
            pass
    t = PosTienda.query.get(r.tienda_id)
    aj = _ajustes(_registro(t))
    hoy = _ahora().date()
    mios = PosPedido.query.filter(PosPedido.tienda_id == t.id, PosPedido.repartidor_id == r.id,
                                  PosPedido.estado == "en_camino").order_by(PosPedido.franja, PosPedido.numero).all()
    asignados = PosPedido.query.filter(PosPedido.tienda_id == t.id, PosPedido.repartidor_id == r.id,
                                       PosPedido.estado == "listo").order_by(PosPedido.dia, PosPedido.franja, PosPedido.numero).all()
    listos = PosPedido.query.filter(PosPedido.tienda_id == t.id, PosPedido.estado.in_(("aceptado", "listo")),
                                    PosPedido.repartidor_id.is_(None), PosPedido.entrega == "domicilio",
                                    PosPedido.dia <= hoy + timedelta(days=1)).order_by(PosPedido.dia, PosPedido.franja, PosPedido.numero).limit(40).all()
    nuevos = PosPedido.query.filter_by(tienda_id=t.id, estado="nuevo").count()
    hechos = PosPedido.query.filter(PosPedido.tienda_id == t.id, PosPedido.repartidor_id == r.id,
                                    PosPedido.estado.in_(("entregado", "incidencia")),
                                    PosPedido.cerrado_en >= datetime.utcnow() - timedelta(hours=18)).order_by(PosPedido.cerrado_en.desc()).all()
    db.session.commit()
    return jsonify({
        "id": r.id, "nombre": r.nombre, "negocio": t.nombre, "servicio": bool(r.en_servicio), "avisos": bool(r.avisos and r.push_json),
        "vapid": webpush.clave_publica(), "localidad": aj["localidad"], "direccion_tienda": aj["direccion"],
        "telefono_tienda": aj.get("telefono") or "",
        "mios": [pedido_reparto(p) for p in mios],
        "asignados": [pedido_reparto(p) for p in asignados],
        "listos": [{"id": p.id, "numero": p.numero, "direccion": _direccion_texto(p), "franja": p.franja,
                    "dia": p.dia.isoformat() if p.dia else None} for p in listos],
        "nuevos": nuevos,
        "hoy": [{"numero": p.numero, "pago": p.pago_final or p.pago, "hora": _iso(p.cerrado_en), "estado": p.estado} for p in hechos],
        "caja": _caja_repartidor(t, r), "resumen": _estadisticas(t, r, "hoy", False),
        "fin_turno_en": _iso(r.fin_turno_en),
    })


@pedidos_bp.post("/reparto/resumen")
@limiter.limit("300 per hour")
def reparto_resumen():
    """«Mi resumen»: solo cuentas de entregas (nada de ventas de la tienda)."""
    r = _repartidor()
    if not r:
        return _sin_repartidor()
    periodo = (request.get_json(silent=True) or {}).get("periodo")
    periodo = periodo if periodo in ("hoy", "semana", "mes") else "hoy"
    t = PosTienda.query.get(r.tienda_id)
    datos = _estadisticas(t, r, periodo, False)
    cierres = PosLiquidacion.query.filter_by(tienda_id=t.id, repartidor_id=r.id).order_by(PosLiquidacion.creado.desc()).limit(10).all()
    db.session.commit()
    datos["cierres"] = [{"fecha": _iso(c.creado), "entregas": c.entregas, "entregado": (c.recibido_cents or 0) / 100,
                         "diferencia": ((c.recibido_cents or 0) - (c.esperado_cents or 0)) / 100} for c in cierres]
    return jsonify(datos)


@pedidos_bp.post("/reparto/turno")
@limiter.limit("60 per hour")
def reparto_turno():
    """«Terminar turno»: avisa a la tienda de que va a entregar el dinero."""
    r = _repartidor()
    if not r:
        return _sin_repartidor()
    data = request.get_json(silent=True) or {}
    t = PosTienda.query.get(r.tienda_id)
    if data.get("accion") == "cancelar":
        r.fin_turno_en = None
    else:
        if PosPedido.query.filter_by(tienda_id=t.id, repartidor_id=r.id, estado="en_camino").count():
            return jsonify({"error": "Aún llevas pedidos en ruta: entrégalos o márcalos como no entregados."}), 409
        r.fin_turno_en, r.en_servicio, r.lat, r.lng = datetime.utcnow(), False, None, None
    rec = _registro(t)
    rec.cambios = (rec.cambios or 0) + 1   # que la tienda se entere al momento
    db.session.commit()
    return jsonify({"ok": True, "caja": _caja_repartidor(t, r)})


@pedidos_bp.post("/reparto/portal")
@limiter.limit("300 per hour")
def reparto_portal():
    """«Estoy en el portal»: el vecino lo ve en su pedido."""
    r = _repartidor()
    if not r:
        return _sin_repartidor()
    p = _pedido_mio(r, request.get_json(silent=True) or {})
    if not p or p.estado != "en_camino":
        return jsonify({"error": "Ese pedido no está en tu ruta"}), 404
    p.portal_en = datetime.utcnow()
    _tocar(_registro(PosTienda.query.get(r.tienda_id)), p)
    db.session.commit()
    return jsonify({"ok": True})


@pedidos_bp.post("/reparto/coger")
@limiter.limit("300 per hour")
def reparto_coger():
    """Escanea la etiqueta de la bolsa (o escribe su número y código): el pedido pasa a sus repartos."""
    r = _repartidor()
    if not r:
        return _sin_repartidor()
    data = request.get_json(silent=True) or {}
    texto = str(data.get("qr") or "").strip()
    m = re.search(r"[?&]p=([A-Za-z0-9_\-]{20,})", texto)
    token = m.group(1) if m else (texto if re.fullmatch(r"[A-Za-z0-9_\-]{20,}", texto) else None)
    p = None
    if token:
        p = PosPedido.query.filter_by(tienda_id=r.tienda_id, qr_token=token).first()
    elif str(data.get("numero") or "").strip().isdigit() and data.get("codigo"):
        p = PosPedido.query.filter_by(tienda_id=r.tienda_id, numero=int(str(data["numero"]).strip()),
                                      qr_codigo=str(data["codigo"]).strip().upper()[:8]).first()
    if not p:
        return jsonify({"error": "Esta etiqueta no es de un pedido de tu tienda"}), 404
    if p.estado == "nuevo":
        return jsonify({"error": f"El pedido #{p.numero:04d} aún no está aceptado en la tienda"}), 409
    if p.estado in ESTADOS_CERRADOS:
        return jsonify({"error": f"El pedido #{p.numero:04d} ya está cerrado ({p.estado})"}), 409
    if p.entrega == "recoger":
        return jsonify({"error": f"El pedido #{p.numero:04d} es para recoger en la tienda"}), 409
    if p.repartidor_id not in (None, r.id):
        otro = PosRepartidor.query.get(p.repartidor_id)
        return jsonify({"error": f"El pedido #{p.numero:04d} es de {otro.nombre if otro else 'otro repartidor'}. Déjalo en la tienda."}), 409
    if p.estado == "en_camino":
        return jsonify({"ok": True, "ya_lo_tenias": True, "pedido": pedido_reparto(p)})
    # Escanear = «este paquete lo tengo en la mano». La salida la da la tienda cuando todo cuadra.
    ya = bool(p.verificado_en) and p.repartidor_id == r.id
    p.repartidor_id, p.estado = r.id, "listo"
    p.verificado_en = p.verificado_en or datetime.utcnow()
    r.en_servicio = True
    rec = _registro(PosTienda.query.get(r.tienda_id))
    _tocar(rec, p)
    db.session.commit()
    pendientes = PosPedido.query.filter(PosPedido.tienda_id == r.tienda_id, PosPedido.repartidor_id == r.id,
                                        PosPedido.estado == "listo", PosPedido.verificado_en.is_(None)).count()
    return jsonify({"ok": True, "ya_lo_tenias": ya, "pedido": pedido_reparto(p), "faltan": pendientes})


def _pedido_mio(r, data):
    pid = data.get("id")
    if not str(pid or "").isdigit():
        return None
    return PosPedido.query.filter_by(id=int(pid), tienda_id=r.tienda_id, repartidor_id=r.id).first()


@pedidos_bp.post("/reparto/entregar")
@limiter.limit("300 per hour")
def reparto_entregar():
    r = _repartidor()
    if not r:
        return _sin_repartidor()
    data = request.get_json(silent=True) or {}
    p = _pedido_mio(r, data)
    if not p:
        return jsonify({"error": "Ese pedido no está en tus repartos"}), 404
    if p.estado == "listo":
        return jsonify({"error": f"El pedido #{p.numero:04d} aún no tiene la salida de la tienda. Espera a que te la den."}), 409
    if p.estado != "en_camino":
        return jsonify({"error": f"El pedido #{p.numero:04d} ya está {p.estado}"}), 409
    accion = data.get("accion") or "entregado"
    if accion == "entregado":
        if data.get("pago") not in PAGOS:
            return jsonify({"error": "Elige cómo ha pagado"}), 400
        if p.codigo_entrega:
            codigo = re.sub(r"\D", "", str(data.get("codigo") or ""))
            sin = _texto(data.get("sin_codigo"), 120)
            if codigo:
                if codigo != p.codigo_entrega:
                    return jsonify({"error": "Ese código no es el del pedido. Pídeselo otra vez al cliente.", "codigo_mal": True}), 400
            elif sin and len(sin) >= 3:
                p.sin_codigo = sin
            else:
                return jsonify({"error": "Pide al cliente su código de entrega (lo tiene en su pedido)"}), 400
        p.estado, p.pago_final = "entregado", data["pago"]
    elif accion == "incidencia":
        motivo = _texto(data.get("motivo"), 200)
        if not motivo:
            return jsonify({"error": "Cuenta qué ha pasado"}), 400
        p.estado, p.motivo = "incidencia", motivo
    else:
        return jsonify({"error": "Acción no válida"}), 400
    p.cerrado_en = datetime.utcnow()
    try:
        lat, lng = float(data.get("lat")), float(data.get("lng"))
        if -90 <= lat <= 90 and -180 <= lng <= 180:
            p.entrega_lat, p.entrega_lng = round(lat, 6), round(lng, 6)
    except (TypeError, ValueError):
        pass
    rec = _registro(PosTienda.query.get(r.tienda_id))
    _tocar(rec, p)
    db.session.commit()
    return jsonify({"ok": True, "pedido": pedido_reparto(p)})


@pedidos_bp.post("/reparto/soltar")
@limiter.limit("120 per hour")
def reparto_soltar():
    """Lo cogió por error o vuelve con él a la tienda sin intentar la entrega."""
    r = _repartidor()
    if not r:
        return _sin_repartidor()
    p = _pedido_mio(r, request.get_json(silent=True) or {})
    if not p or p.estado not in ("en_camino", "listo"):
        return jsonify({"error": "Ese pedido no está en tus repartos"}), 404
    p.estado, p.repartidor_id, p.salida_en, p.verificado_en = "listo", None, None, None
    rec = _registro(PosTienda.query.get(r.tienda_id))
    _tocar(rec, p)
    db.session.commit()
    return jsonify({"ok": True})


@pedidos_bp.post("/reparto/avisos")
@limiter.limit("60 per hour")
def reparto_avisos():
    """Activa o quita las notificaciones de pedidos nuevos en este móvil."""
    r = _repartidor()
    if not r:
        return _sin_repartidor()
    data = request.get_json(silent=True) or {}
    sus = data.get("suscripcion")
    if data.get("activar") and isinstance(sus, dict) and str(sus.get("endpoint", "")).startswith("https://") \
            and isinstance(sus.get("keys"), dict) and sus["keys"].get("p256dh") and sus["keys"].get("auth"):
        r.avisos, r.push_json = True, json.dumps({"endpoint": sus["endpoint"][:600], "keys": {"p256dh": sus["keys"]["p256dh"][:200], "auth": sus["keys"]["auth"][:60]}})
    else:
        r.avisos, r.push_json = False, None
    db.session.commit()
    if r.avisos and data.get("probar"):
        from app import webpush
        ok, motivo = webpush.enviar(r.push_json, {"titulo": "🔔 Avisos activados", "texto": "Así te avisaremos de cada pedido nuevo.", "url": "/reparto"})
        if not ok:
            return jsonify({"ok": True, "avisos": True, "aviso_prueba": motivo})
    return jsonify({"ok": True, "avisos": bool(r.avisos)})
