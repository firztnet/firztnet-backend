"""Las listas de clientes que manda cada sistema cada 10 minutos (entrega 1).

Antes de tocar nada se valora la lista entera. Si es sospechosa queda en cuarentena: no se aplica NADA de ella y
tú decides en Central. Se cierra sola si después llega una buena.

· Sospechosa: vacía, con 2 o más clientes que se van de golpe y al menos el 20 %, o con fichas sin nombre.
· Un cliente que falta pasa a «baja» a la tercera lista seguida, no a la primera.
· Un dato que no llega no borra el último bueno. Hay sistemas que, si no pueden abrir la base de un cliente, mandan
  su ficha con las listas vacías: se reconoce porque llega sin ningún negocio.
La respuesta a los sistemas no cambia: no hay que tocar ninguno.
"""
import hashlib
import json
from datetime import datetime, timedelta

from app import db
from app.horario import hoy_madrid, leer_fecha
from app.models import CuarentenaLista, LocalCliente

LISTAS_PARA_BAJA = 3
SEPARACION = timedelta(minutes=5)  # un sistema que se reinicia manda varias seguidas: cuentan como una
MINIMO_SE_VAN, PARTE_SE_VAN = 2, 0.20
REPETIR_AVISO = timedelta(hours=24)
ABIERTAS = ("abierta", "rechazada")


# ---------- Valorar ----------

def _slug(d):
    return str(d["slug"])[:60] if isinstance(d, dict) and d.get("slug") else None


def _nombre(d):
    return d["nombre"].strip()[:120] if isinstance(d.get("nombre"), str) else ""


def valorar(sistema, locales):
    """Qué cambiaría esta lista: {"vacia", "se_van": [{slug, nombre}], "sin_nombre": [slug]}, y si es sospechosa."""
    vivos = {l.slug: l.nombre for l in LocalCliente.query.filter_by(sistema=sistema).all() if l.estado != "baja"}
    vienen, sin_nombre = {}, []
    for d in locales:
        slug = _slug(d)
        if slug:
            vienen[slug] = d
        if not slug or not _nombre(d):
            sin_nombre.append(slug or f"(sin identificar {sum(1 for x in sin_nombre if x.startswith('(')) + 1})")
    se_van = [s for s in vivos if s not in vienen or vienen[s].get("estado") == "baja"]
    vacia = not vienen and bool(vivos)
    golpe = len(se_van) >= MINIMO_SE_VAN and len(se_van) >= PARTE_SE_VAN * len(vivos)
    return {"vacia": vacia, "se_van": [{"slug": s, "nombre": vivos[s]} for s in sorted(se_van)] if vacia or golpe else [],
            "sin_nombre": sorted(set(sin_nombre)), "clientes": len(vivos)}


def _huella(c):
    return hashlib.sha256(json.dumps([c["vacia"], [x["slug"] for x in c["se_van"]], c["sin_nombre"]]).encode()).hexdigest()


def _sospechosa(sistema, c):
    if c["vacia"] or c["se_van"]:
        return True
    if not c["sin_nombre"]:
        return False
    # Fichas sin nombre que ya diste por buenas: no se vuelve a preguntar por las mismas
    ultima = CuarentenaLista.query.filter_by(sistema=sistema, estado="aceptada").order_by(CuarentenaLista.id.desc()).first()
    return not (ultima and set(c["sin_nombre"]) <= set(json.loads(ultima.cambios_json)["sin_nombre"]))


def resumen_cambios(c):
    partes = []
    if c["vacia"]:
        partes.append(f"La lista ha llegado vacía: {len(c['se_van'])} cliente(s) pasarían a baja")
    elif c["se_van"]:
        partes.append(f"{len(c['se_van'])} de {c['clientes']} clientes pasarían a baja de golpe")
    if c["sin_nombre"]:
        partes.append(f"{len(c['sin_nombre'])} ficha(s) sin nombre")
    return ". ".join(partes)


# ---------- Cuarentena ----------

def en_cuarentena():
    """Los sistemas con una lista sospechosa sin resolver."""
    return {c.sistema for c in CuarentenaLista.query.filter(CuarentenaLista.estado.in_(ABIERTAS)).all()}


def _cerrar(c, estado, ahora):
    c.estado, c.cerrada, c.lista_json = estado, ahora, None  # los datos de la lista no se guardan más de lo necesario


def _poner_en_cuarentena(sistema, locales, cambios, ahora):
    huella = _huella(cambios)
    c = CuarentenaLista.query.filter(CuarentenaLista.sistema == sistema, CuarentenaLista.estado.in_(ABIERTAS)).first()
    if not c:
        c = CuarentenaLista(sistema=sistema, estado="abierta", huella=huella, veces=0, creada=ahora)
        db.session.add(c)
    elif c.huella != huella:
        c.estado = "abierta"  # ya no es lo que rechazaste: hay que volver a mirarlo
    c.huella, c.cambios_json = huella, json.dumps(cambios, ensure_ascii=False)
    c.lista_json, c.actualizada, c.veces = json.dumps(locales, ensure_ascii=False), ahora, c.veces + 1
    # Un solo Telegram por caso, aunque el sistema alterne listas buenas y malas
    ya = (CuarentenaLista.query.filter(CuarentenaLista.sistema == sistema, CuarentenaLista.avisada > ahora - REPETIR_AVISO).first())
    if ya:
        return
    from app.notificaciones import enviar_telegram
    from app.routes.central import NOMBRE_SISTEMA
    nombres = ", ".join(x["nombre"] for x in cambios["se_van"][:8]) + (f" y {len(cambios['se_van']) - 8} más" if len(cambios["se_van"]) > 8 else "")
    try:
        enviado, _ = enviar_telegram(f"🛑 Lista de {NOMBRE_SISTEMA.get(sistema, sistema)} en cuarentena.\n{resumen_cambios(cambios)}."
                                     + (f"\n{nombres}" if nombres else "") + "\nNo se ha cambiado nada. Entra en Central para aceptarla o rechazarla.")
        if enviado is not False:
            c.avisada = ahora
    except Exception:  # noqa: BLE001
        pass  # se intenta otra vez con la siguiente lista


def cuarentenas():
    """Lo que enseña el panel."""
    from app.routes.central import NOMBRE_SISTEMA
    lista = []
    for c in CuarentenaLista.query.filter(CuarentenaLista.estado.in_(ABIERTAS)).order_by(CuarentenaLista.creada).all():
        cambios = json.loads(c.cambios_json)
        lista.append({"id": c.id, "sistema": c.sistema, "nombre": NOMBRE_SISTEMA.get(c.sistema, c.sistema), "estado": c.estado, "huella": c.huella,
                      "resumen": resumen_cambios(cambios), "se_van": cambios["se_van"], "sin_nombre": cambios["sin_nombre"], "veces": c.veces,
                      "creada": c.creada.isoformat() + "Z", "actualizada": c.actualizada.isoformat() + "Z"})
    return lista


def decidir(c, aceptar):
    """Aceptar aplica la lista que has visto, con sus bajas. Rechazar la deja parada hasta que llegue una buena."""
    ahora = datetime.utcnow()
    if aceptar:
        cambios = json.loads(c.cambios_json)
        aplicar(c.sistema, json.loads(c.lista_json or "[]"), c.actualizada, bajas_aceptadas={x["slug"] for x in cambios["se_van"]})
        _cerrar(c, "aceptada", ahora)
    else:
        c.estado = "rechazada"


def recibir(sistema, locales):
    """Aplica la lista o la pone en cuarentena. Devuelve los clientes reconocidos que traía."""
    ahora = datetime.utcnow()
    cambios = valorar(sistema, locales)
    if _sospechosa(sistema, cambios):
        _poner_en_cuarentena(sistema, locales, cambios, ahora)
    else:
        for c in CuarentenaLista.query.filter(CuarentenaLista.sistema == sistema, CuarentenaLista.estado.in_(ABIERTAS)).all():
            _cerrar(c, "resuelta", ahora)
        aplicar(sistema, locales, ahora)
    return {_slug(d) for d in locales if _slug(d)}


# ---------- Aplicar ----------

def lista_que_cabe(lista, maximo, quitar_primeros=False):
    """El JSON de la lista, quitando elementos hasta que quepa. Nunca se corta a mitad: no se podría leer."""
    lista, texto = list(lista), json.dumps(lista, ensure_ascii=False)
    while len(texto) > maximo and lista:
        n = max(1, int(len(lista) * (1 - maximo / len(texto))))
        lista = lista[n:] if quitar_primeros else lista[:-n]
        texto = json.dumps(lista, ensure_ascii=False)
    return texto


def _visitas(lista):
    """Solo las que se entienden, por fecha; si no caben, se quedan las más recientes."""
    buenas = []
    for v in lista:
        dia = leer_fecha(v.get("date")) if isinstance(v, dict) else None
        try:
            n = int(v.get("visits") or 0) if dia else 0
        except (TypeError, ValueError):
            continue
        if dia:
            buenas.append({**v, "date": dia.isoformat(), "visits": n})
    return lista_que_cabe(sorted(buenas, key=lambda v: v["date"])[-3000:], 200000, quitar_primeros=True)


def _uso(l, nuevo):
    from app.routes.central import _json
    antes = _json(l.uso_json, {})
    junto = {**(antes if isinstance(antes, dict) else {}), **nuevo}
    texto = json.dumps(junto)
    for clave in sorted(junto, key=lambda k: -len(json.dumps(junto[k]))):
        if len(texto) <= 4000:
            break
        if clave not in ("cuota_cents", "periodo"):
            del junto[clave]
            texto = json.dumps(junto)
    return texto


def _actualizar(l, d):
    """Pasa a la ficha lo que trae la lista. Solo se cambia lo que llega."""
    def texto(campo, largo):
        valor = d[campo]
        return (str(valor)[:largo] or None) if valor is not None else None

    a_medias = d.get("negocios") == [] and bool(l.negocios_json) and l.negocios_json != "[]"
    l.nombre = _nombre(d) or l.nombre
    for campo, largo in (("tipo", 20), ("estado", 20)):
        if d.get(campo):
            setattr(l, campo, texto(campo, largo))
    # En estos, «nada» es una respuesta normal: ya no está en prueba, no renueva, ya no está suspendido
    for campo, largo in (("prueba_hasta", 10), ("renueva", 10), ("motivo_suspension", 300)):
        if campo in d:
            setattr(l, campo, texto(campo, largo))
    if "dias" in d:
        l.dias = d["dias"] if isinstance(d["dias"], int) and abs(d["dias"]) < 100000 else None
    if "renovacion_vencida" in d:
        l.renovacion_vencida = bool(d["renovacion_vencida"])
    for campo, largo in (("contacto_nombre", 120), ("contacto_email", 160), ("contacto_telefono", 40), ("direccion_web", 200), ("alta", 40), ("ultimo_uso", 40)):
        if campo in d and (d[campo] or not a_medias):
            setattr(l, campo, texto(campo, largo))
    if d.get("ultima_copia"):
        l.ultima_copia = texto("ultima_copia", 40)
    if isinstance(d.get("uso"), dict):
        l.uso_json = _uso(l, d["uso"])
    if isinstance(d.get("negocios"), list) and not a_medias:
        l.negocios_json = lista_que_cabe(d["negocios"][:20], 4000)
    if isinstance(d.get("aparatos"), list) and (d["aparatos"] or not a_medias):
        l.aparatos_json = lista_que_cabe([a for a in d["aparatos"] if isinstance(a, dict)][:100], 20000)
    if isinstance(d.get("visitas"), list) and (d["visitas"] or not a_medias):
        l.visitas_json = _visitas(d["visitas"])
    if isinstance(d.get("reservas_web"), list) and (d["reservas_web"] or not a_medias):
        l.reservas_json = lista_que_cabe(d["reservas_web"][:50], 5000)


def anotar_deuda(l, hoy):
    """Desde qué día llega esta misma cuota como vencida. Hace falta verla en dos días distintos para suspender."""
    vence = leer_fecha(l.renueva)
    if l.estado != "activo" or not vence or vence >= hoy:
        l.deuda_renueva = l.deuda_desde = None
    elif l.deuda_renueva != l.renueva:
        l.deuda_renueva, l.deuda_desde = l.renueva, hoy


def aplicar(sistema, locales, ahora, bajas_aceptadas=()):
    from app.routes.central import _anotar_cobro, _anotar_evento, _avisar_fin_de_prueba, _foto_del_dia
    from app.salud import sincronizar_webs_clientes
    hoy, vistos = hoy_madrid(), set()
    fichas = {l.slug: l for l in LocalCliente.query.filter_by(sistema=sistema).all()}
    for d in locales:
        slug = _slug(d)
        if not slug:
            continue
        vistos.add(slug)
        l = fichas.get(slug)
        nuevo = l is None
        antes = None if nuevo else l.estado
        if nuevo:
            l = fichas[slug] = LocalCliente(sistema=sistema, slug=slug, nombre=_nombre(d) or slug)
            db.session.add(l)
        _actualizar(l, d)
        _anotar_cobro(l, d.get("cobro"))
        l.sincronizado = ahora
        l.ausencias = l.ausente_visto = None
        anotar_deuda(l, hoy)
        # La marca «lo suspendió Central por impago» se quita cuando su sistema confirma que está abierto
        if l.estado == "activo" and l.suspendido_por_impago and (not l.suspendido_impago_en or ahora - l.suspendido_impago_en > timedelta(minutes=30)):
            l.suspendido_por_impago = False
        _avisar_fin_de_prueba(l, sistema)
        db.session.flush()
        _anotar_evento(l, nuevo, antes)
    for l in fichas.values():
        if l.slug in vistos or l.estado == "baja":
            continue
        if not l.ausente_visto or ahora - l.ausente_visto >= SEPARACION:
            l.ausencias, l.ausente_visto = (l.ausencias or 0) + 1, ahora
        if l.slug in bajas_aceptadas or l.ausencias >= LISTAS_PARA_BAJA:
            _anotar_evento(l, False, l.estado, "baja")
            l.estado, l.dias = "baja", None
    db.session.flush()
    _foto_del_dia()
    sincronizar_webs_clientes(sistema, list(fichas.values()))  # vigilancia automática de la web de cada cliente
