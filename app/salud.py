"""Firztnet Central — fase 2: la salud de tus sistemas y webs.

Cada 2 minutos Reparaciones abre cada sistema y web vigilados, como haría un
navegador, y anota si responde y cuánto tarda. Si uno falla dos veces seguidas
se abre una incidencia y te avisa por Telegram (y en la campana); cuando vuelve
a responder, se cierra y te dice cuánto tiempo estuvo caído. Una vez por hora
mira también cuántos días le quedan al candado (certificado HTTPS).

Límite: Reparaciones no puede avisar de su propia caída (si él no funciona,
no hay quién avise). Eso queda para más adelante.
"""
import socket
import ssl
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

import requests

from app import db
from app.models import IncidenciaSistema, SistemaVigilado

INTERVALO_MIN = 2
INTERVALO_AUTO_MIN = 5          # las webs de clientes, cada 5 minutos (menos trabajo)
AGRUPAR_DESDE = 3               # 3 o más webs de la misma plataforma a la vez = un solo aviso
FALLOS_PARA_CAIDO = 2           # dos fallos seguidos (unos 4 min) = caído; así un parpadeo no te despierta
LENTO_MS = 5000                 # más de 5 s en responder = lento
TIEMPO_MAX = 12                 # segundos de espera antes de darlo por fallido
SSL_CADA = timedelta(hours=1)
SSL_AVISO_DIAS = 14
MADRID = ZoneInfo("Europe/Madrid")
# Una sola ronda a la vez (el reloj y el botón «Comprobar ahora» no se pisan ni avisan dos veces)
_CERROJO = threading.Lock()

SISTEMAS_POR_DEFECTO = [
    ("Hostelería", "https://hosteleria.firztnet.es/", "sistema"),
    ("Peluquerías", "https://peluquerias.firztnet.es/", "sistema"),
    ("Talleres", "https://talleres.firztnet.es/", "sistema"),
    ("Parking", "https://parking.firztnet.es/", "sistema"),
    ("Viajes", "https://viajes.firztnet.es/", "sistema"),
    ("Reformas", "https://reformas.firztnet.es/", "sistema"),
    ("Logística", "https://logistica.firztnet.es/", "sistema"),
    ("Reciclaje", "https://admin.reciclar.firztnet.es/plataforma/", "sistema"),
    ("Campus", "https://campus.firztnet.es/", "web"),
    ("Central (panel)", "https://central.firztnet.es/", "sistema"),
    ("Firztnet", "https://firztnet.es/", "web"),
    ("Firztweb", "https://webs.firztnet.es/", "web"),
    ("TechCompara", "https://techcompara.es/", "web"),
    ("Mis sistemas", "https://sistemas.firztnet.es/", "web"),
]


def hora_madrid(fecha_utc):
    return fecha_utc.replace(tzinfo=ZoneInfo("UTC")).astimezone(MADRID).strftime("%H:%M")


def duracion(minutos):
    if minutos < 60:
        return f"{minutos} min"
    horas, resto = divmod(minutos, 60)
    if horas < 24:
        return f"{horas} h {resto} min" if resto else f"{horas} h"
    dias, horas = divmod(horas, 24)
    return f"{dias} d {horas} h"


def asegurar_por_defecto():
    """La primera vez, apunta tus sistemas y webs para vigilarlos."""
    campus = SistemaVigilado.query.filter_by(nombre="Campus", tipo="sistema", origen="manual").first()
    if campus:  # Campus se vigila como una web, no como un sistema
        campus.tipo = "web"
        db.session.commit()
    # 11/12/2026: el panel pasa a central.firztnet.es (reparaciones.firztnet.es lleva allí)
    panel = SistemaVigilado.query.filter(SistemaVigilado.url.in_(("https://reparaciones.firztnet.es/", "https://reparaciones.firztnet.es"))).first()
    if panel:
        panel.url = "https://central.firztnet.es/"
        if panel.nombre == "Reparaciones (panel)":
            panel.nombre = "Central (panel)"
        db.session.commit()
    # 13/12/2026: Talleres entra en la vigilancia de las instalaciones que ya existían
    if SistemaVigilado.query.count() and not SistemaVigilado.query.filter(SistemaVigilado.url.in_(("https://talleres.firztnet.es/", "https://talleres.firztnet.es"))).first():
        ultimo = SistemaVigilado.query.order_by(SistemaVigilado.orden.desc()).first()
        db.session.add(SistemaVigilado(nombre="Talleres", url="https://talleres.firztnet.es/", tipo="sistema", orden=(ultimo.orden or 0) + 1 if ultimo else 0))
        db.session.commit()
    # 18/12/2026: Parking entra en la vigilancia de las instalaciones que ya existían
    if SistemaVigilado.query.count() and not SistemaVigilado.query.filter(SistemaVigilado.url.in_(("https://parking.firztnet.es/", "https://parking.firztnet.es"))).first():
        ultimo = SistemaVigilado.query.order_by(SistemaVigilado.orden.desc()).first()
        db.session.add(SistemaVigilado(nombre="Parking", url="https://parking.firztnet.es/", tipo="sistema", orden=(ultimo.orden or 0) + 1 if ultimo else 0))
        db.session.commit()
    # 27/12/2026: Viajes entra en la vigilancia de las instalaciones que ya existían
    if SistemaVigilado.query.count() and not SistemaVigilado.query.filter(SistemaVigilado.url.in_(("https://viajes.firztnet.es/", "https://viajes.firztnet.es"))).first():
        ultimo = SistemaVigilado.query.order_by(SistemaVigilado.orden.desc()).first()
        db.session.add(SistemaVigilado(nombre="Viajes", url="https://viajes.firztnet.es/", tipo="sistema", orden=(ultimo.orden or 0) + 1 if ultimo else 0))
        db.session.commit()
    if SistemaVigilado.query.count() == 0:
        for i, (nombre, url, tipo) in enumerate(SISTEMAS_POR_DEFECTO):
            db.session.add(SistemaVigilado(nombre=nombre, url=url, tipo=tipo, orden=i))
        db.session.commit()


def _probar(url):
    """Abre la dirección como un navegador. Funciona = responde sin error del servidor (menos de 500)."""
    inicio = time.monotonic()
    try:
        r = requests.get(url, timeout=TIEMPO_MAX, allow_redirects=True,
                         headers={"User-Agent": "FirztnetCentral/1.0 (vigilancia de sistemas)"})
        ms = int((time.monotonic() - inicio) * 1000)
        if r.status_code >= 500:
            return {"ok": False, "codigo": r.status_code, "ms": ms, "error": f"El servidor responde con error {r.status_code}"}
        return {"ok": True, "codigo": r.status_code, "ms": ms, "error": None}
    except requests.exceptions.Timeout:
        return {"ok": False, "codigo": None, "ms": TIEMPO_MAX * 1000, "error": f"No responde en {TIEMPO_MAX} segundos"}
    except requests.exceptions.SSLError:
        return {"ok": False, "codigo": None, "ms": None, "error": "Fallo del candado de seguridad (HTTPS)"}
    except requests.exceptions.ConnectionError:
        return {"ok": False, "codigo": None, "ms": None, "error": "No se puede conectar (dirección caída o DNS)"}
    except Exception as e:  # noqa: BLE001 — cualquier otro fallo cuenta como caída, sin tumbar la vigilancia
        return {"ok": False, "codigo": None, "ms": None, "error": str(e)[:200]}


def _caducidad_ssl(url):
    """Fecha en que caduca el certificado HTTPS, o None si no se puede saber."""
    partes = urlparse(url)
    if partes.scheme != "https" or not partes.hostname:
        return None
    try:
        contexto = ssl.create_default_context()
        with socket.create_connection((partes.hostname, partes.port or 443), timeout=8) as sock:
            with contexto.wrap_socket(sock, server_hostname=partes.hostname) as s:
                caduca = s.getpeercert().get("notAfter")
        return datetime.utcfromtimestamp(ssl.cert_time_to_seconds(caduca)) if caduca else None
    except Exception:  # noqa: BLE001
        return None


def _avisar(texto):
    from app.notificaciones import enviar_telegram
    try:
        enviar_telegram(texto)
    except Exception:  # noqa: BLE001
        pass


def comprobar_todo():
    """Una ronda de vigilancia. La llama el reloj cada 2 minutos y el botón «Comprobar ahora»."""
    with _CERROJO:
        _ronda()
        try:
            comprobar_silencios()
        except Exception as e:  # la alarma de silencio nunca tumba la ronda
            db.session.rollback()
            print("Alarma de silencio:", e)


# ---------- Alarma de silencio: sistemas que dejan de enviar datos a Central ----------
SILENCIO_MIN = 40  # envían cada 10 minutos: 40 sin nada = algo pasa (caído, sin clave, tarea parada…)


def anotar_contacto(sistema):
    """Lo llama la entrada de datos de cada sistema. Si estaba callado, avisa de que ha vuelto."""
    from app.models import ContactoSistema
    ahora = datetime.utcnow()
    c = db.session.get(ContactoSistema, sistema)
    if not c:
        db.session.add(ContactoSistema(sistema=sistema, ultima_vez=ahora))
        return
    if c.callado_desde:
        minutos = int((ahora - c.ultima_vez).total_seconds() // 60)
        _avisar_telegram(f"✅ Firztnet Central: {_nombre_sistema(sistema)} vuelve a enviar datos (estuvo {minutos} min callado).")
        c.callado_desde = None
    c.ultima_vez = ahora


def silencios():
    """Sistemas que llevan más de SILENCIO_MIN minutos sin enviar nada (solo los que alguna vez enviaron)."""
    from app.models import ContactoSistema
    ahora = datetime.utcnow()
    lista = []
    for c in ContactoSistema.query.order_by(ContactoSistema.sistema).all():
        if c.sistema == "pos":
            continue  # los puntos de venta son ordenadores de tienda: se apagan por la noche
        minutos = int((ahora - c.ultima_vez).total_seconds() // 60)
        if minutos >= SILENCIO_MIN:
            lista.append({"sistema": c.sistema, "nombre": _nombre_sistema(c.sistema), "minutos": minutos,
                          "ultima_vez": c.ultima_vez.isoformat() + "Z"})
    return lista


def comprobar_silencios():
    from app.models import ContactoSistema
    callados = {x["sistema"]: x for x in silencios()}
    for c in ContactoSistema.query.all():
        if c.sistema in callados and not c.callado_desde:
            c.callado_desde = datetime.utcnow()
            x = callados[c.sistema]
            _avisar_telegram(f"🔕 Firztnet Central: {x['nombre']} lleva {x['minutos']} min sin enviar datos. "
                             "Puede estar caído, sin la clave de Central o con su tarea parada.")
    db.session.commit()


def _nombre_sistema(sistema):
    from app.routes.central import NOMBRE_SISTEMA
    return NOMBRE_SISTEMA.get(sistema, sistema)


def _avisar_telegram(texto):
    try:
        from app.notificaciones import enviar_telegram
        enviar_telegram(texto)
    except Exception as e:  # sin Telegram configurado, el aviso queda en la campana igualmente
        print("Telegram:", e)


def _toca(s, ahora):
    """Las webs de clientes se comprueban cada 5 minutos; tus sistemas, en cada ronda (2 min)."""
    if s.origen != "auto" or not s.ultima_comprobacion:
        return True
    return ahora - s.ultima_comprobacion >= timedelta(minutes=INTERVALO_AUTO_MIN, seconds=-30)


def _ronda():
    asegurar_por_defecto()
    ahora = datetime.utcnow()
    sistemas = [s for s in SistemaVigilado.query.filter_by(activo=True).order_by(SistemaVigilado.orden).all() if _toca(s, ahora)]
    if not sistemas:
        return
    # Avisos de webs de clientes: se juntan por plataforma para mandar uno solo si caen varias a la vez
    caidas, vueltas = {}, {}
    urls = [s.url for s in sistemas]
    revisar_ssl = [s.url if (not s.ssl_comprobado or ahora - s.ssl_comprobado > SSL_CADA) else None for s in sistemas]
    # Todas a la vez (en paralelo): una web lenta no retrasa a las demás
    with ThreadPoolExecutor(max_workers=6) as pool:
        resultados = list(pool.map(_probar, urls))
        caducidades = list(pool.map(lambda u: _caducidad_ssl(u) if u else None, revisar_ssl))

    for s, r, caduca, mirado_ssl in zip(sistemas, resultados, caducidades, revisar_ssl):
        s.ultima_comprobacion = ahora
        s.ultimo_codigo = r["codigo"]
        s.ultimo_ms = r["ms"]
        if mirado_ssl:
            s.ssl_comprobado = ahora
            antes = s.ssl_caduca
            if caduca:
                s.ssl_caduca = caduca
                dias = (caduca - ahora).days
                # Aviso una sola vez al cruzar el umbral (no cada hora)
                if s.origen != "auto" and dias <= SSL_AVISO_DIAS and (not antes or (antes - ahora).days > SSL_AVISO_DIAS):
                    _avisar(f"🔒 El candado HTTPS de {s.nombre} caduca en {dias} día(s).\n{s.url}\nNormalmente se renueva solo; si no, revisa el dominio en su alojamiento.")
        if r["ok"]:
            s.ms_medio = r["ms"] if not s.ms_medio else int(s.ms_medio * 0.8 + r["ms"] * 0.2)
            s.ultimo_error = None
            if s.estado == "caido" or s.caido_desde:
                incidencia = IncidenciaSistema.query.filter_by(sistema_id=s.id, fin=None).order_by(IncidenciaSistema.id.desc()).first()
                minutos = 0
                if incidencia:
                    incidencia.fin = ahora
                    minutos = max(1, round((ahora - incidencia.inicio).total_seconds() / 60))
                if s.origen == "auto":
                    vueltas.setdefault(s.sistema_cliente or "otros", []).append((s, minutos))
                else:
                    _avisar(f"🟢 {s.nombre} vuelve a funcionar.\nEstuvo caído {duracion(minutos)}.\n{s.url}")
            s.fallos_seguidos = 0
            s.caido_desde = None
            s.estado = "lento" if r["ms"] >= LENTO_MS else "ok"
        else:
            s.ultimo_error = r["error"]
            s.fallos_seguidos = (s.fallos_seguidos or 0) + 1
            if s.fallos_seguidos >= FALLOS_PARA_CAIDO and s.estado != "caido":
                # El primer fallo fue hace ~2 minutos: la caída empezó entonces
                inicio = ahora - timedelta(minutes=(INTERVALO_AUTO_MIN if s.origen == "auto" else INTERVALO_MIN) * (s.fallos_seguidos - 1))
                s.estado = "caido"
                s.caido_desde = inicio
                db.session.add(IncidenciaSistema(sistema_id=s.id, inicio=inicio, motivo=r["error"]))
                if s.origen == "auto":
                    caidas.setdefault(s.sistema_cliente or "otros", []).append(s)
                else:
                    _avisar(f"🔴 {s.nombre} NO RESPONDE desde las {hora_madrid(inicio)}.\nMotivo: {r['error']}\n{s.url}")
            # Un solo fallo suelto no cambia el semáforo: se espera a la siguiente ronda
    db.session.commit()
    _avisar_webs_clientes(caidas, vueltas)


NOMBRE_PLATAFORMA = {"hosteleria": "Hostelería", "peluquerias": "Peluquerías", "reciclaje": "Reciclaje", "reformas": "Reformas", "logistica": "Logística", "finanzas": "Finanzas", "talleres": "Talleres", "parking": "Parking", "viajes": "Viajes"}


def _avisar_webs_clientes(caidas, vueltas):
    """Una web suelta: su propio aviso. Varias de la misma plataforma a la vez: un solo aviso con la lista
    (casi seguro es la plataforma entera, que comparte servidor)."""
    for sistema, lista in caidas.items():
        plataforma = NOMBRE_PLATAFORMA.get(sistema, sistema)
        if len(lista) >= AGRUPAR_DESDE:
            nombres = ", ".join(s.nombre for s in lista[:8]) + (f" y {len(lista) - 8} más" if len(lista) > 8 else "")
            _avisar(f"🔴 {len(lista)} webs de clientes de {plataforma} NO RESPONDEN a la vez.\nProbablemente es el servidor de {plataforma}.\nAfectadas: {nombres}")
        else:
            for s in lista:
                _avisar(f"🔴 La web de {s.nombre} ({plataforma}) NO RESPONDE desde las {hora_madrid(s.caido_desde)}.\nMotivo: {s.ultimo_error}\n{s.url}")
    for sistema, lista in vueltas.items():
        plataforma = NOMBRE_PLATAFORMA.get(sistema, sistema)
        if len(lista) >= AGRUPAR_DESDE:
            _avisar(f"🟢 Vuelven a funcionar {len(lista)} webs de clientes de {plataforma}.")
        else:
            for s, minutos in lista:
                _avisar(f"🟢 La web de {s.nombre} ({plataforma}) vuelve a funcionar.\nEstuvo caída {duracion(minutos)}.\n{s.url}")


def sincronizar_webs_clientes(sistema, locales):
    """Se llama con cada lista de clientes que manda una plataforma: vigila la web de los clientes
    en prueba o activos y deja de vigilar la de los que se dan de baja, se suspenden o terminan la prueba."""
    vigiladas = {s.local_id: s for s in SistemaVigilado.query.filter_by(origen="auto", sistema_cliente=sistema).all()}
    ultimo = db.session.query(db.func.max(SistemaVigilado.orden)).scalar() or 0
    for l in locales:
        uso = _json_seguro(l.uso_json)
        # Solo clientes en prueba o activos, y que tengan web (en Reformas la web es opcional)
        quiere = bool(l.direccion_web) and l.estado in ("prueba", "activo") and uso.get("tiene_web", True) is not False
        s = vigiladas.pop(l.id, None)
        # Una web en su subdominio lleva «/» al final; una con ruta (Logística: dominio/w/empresa) no, o da error
        url = (f"https://{l.direccion_web}" + ("" if "/" in l.direccion_web else "/")) if l.direccion_web else None
        if quiere and not s:
            ultimo += 1
            db.session.add(SistemaVigilado(nombre=l.nombre, url=url, tipo="web", origen="auto", local_id=l.id,
                                           sistema_cliente=sistema, orden=1000 + ultimo))
        elif quiere and s:
            s.nombre = l.nombre
            if s.url != url:
                s.url, s.ssl_comprobado = url, None
        elif not quiere and s:
            _quitar(s)
    for s in vigiladas.values():  # clientes que ya no vienen en la lista
        _quitar(s)


def _json_seguro(texto):
    import json
    try:
        valor = json.loads(texto) if texto else {}
        return valor if isinstance(valor, dict) else {}
    except ValueError:
        return {}


def _quitar(s):
    IncidenciaSistema.query.filter_by(sistema_id=s.id).delete()
    db.session.delete(s)


def cerrar_incidencias_abiertas(sistema):
    """Al pausar o borrar un sistema: su caída abierta termina ahora (para no contarla para siempre)."""
    for inc in IncidenciaSistema.query.filter_by(sistema_id=sistema.id, fin=None).all():
        inc.fin = datetime.utcnow()
    sistema.estado = "desconocido"
    sistema.fallos_seguidos = 0
    sistema.caido_desde = None


def resumen():
    """Lo que ve la pantalla «Estado de los sistemas»."""
    from app.listas import cuarentenas
    asegurar_por_defecto()
    ahora = datetime.utcnow()
    hace30 = ahora - timedelta(days=30)
    sistemas = SistemaVigilado.query.order_by(SistemaVigilado.orden, SistemaVigilado.id).all()
    lista = []
    for s in sistemas:
        # Tiempo caído en los últimos 30 días (desde que se vigila, si es más reciente)
        desde = max(hace30, s.creado or hace30)
        total = max(1.0, (ahora - desde).total_seconds())
        caido = 0.0
        for inc in IncidenciaSistema.query.filter(IncidenciaSistema.sistema_id == s.id,
                                                  db.or_(IncidenciaSistema.fin.is_(None), IncidenciaSistema.fin >= desde)).all():
            caido += ((inc.fin or ahora) - max(inc.inicio, desde)).total_seconds()
        lista.append({
            "id": s.id,
            "nombre": s.nombre,
            "url": s.url,
            "tipo": s.tipo,
            "origen": s.origen or "manual",
            "sistema_cliente": s.sistema_cliente,
            "activo": bool(s.activo),
            "estado": s.estado if s.activo else "pausado",
            "codigo": s.ultimo_codigo,
            "ms": s.ultimo_ms,
            "ms_medio": s.ms_medio,
            "error": s.ultimo_error,
            "ultima_comprobacion": (s.ultima_comprobacion.isoformat() + "Z") if s.ultima_comprobacion else None,
            "caido_desde": (s.caido_desde.isoformat() + "Z") if s.caido_desde else None,
            "disponibilidad_30d": round(max(0.0, 100 - caido * 100 / total), 2),
            "ssl_dias": (s.ssl_caduca - ahora).days if s.ssl_caduca else None,
        })
    incidencias = IncidenciaSistema.query.order_by(IncidenciaSistema.inicio.desc()).limit(40).all()
    return {"sistemas": lista, "incidencias": [i.to_dict() for i in incidencias], "intervalo_min": INTERVALO_MIN, "intervalo_auto_min": INTERVALO_AUTO_MIN,
            "silencios": silencios(), "silencio_min": SILENCIO_MIN, "cuarentenas": cuarentenas()}
