"""Cobros sin duplicados: cada pago es una operación con número único, que se guarda a la vez que su venta.

Estados de una operación:
  enviando     la orden está saliendo ahora mismo
  aplicado     su sistema lo ha confirmado (o lo has comprobado tú)
  no_enviado   se sabe que no salió de Central: se puede mandar
  rechazado    su sistema contestó que no: se puede mandar otra vez cuando se arregle
  revision     no se sabe si llegó. NUNCA se reenvía solo por parecerlo: o lo contesta su sistema, o lo decides tú
  cerrado      el cliente se eliminó

Solo a un sistema que declara «pago_unico» y «pago_consulta» se le pregunta y, si dice que no consta, se le manda
otra vez el MISMO número. Aunque llegue dos veces, cuenta una.
"""
import json
import re
import secrets
from datetime import datetime, timedelta

from app import db
from app.models import ContactoSistema, IntentoCobro, LocalCliente, OperacionCobro, Venta

ABIERTOS = ("enviando", "no_enviado", "rechazado", "revision")
DUDOSOS = ("enviando", "revision")
LETRAS = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"
ENVIO_MAXIMO = timedelta(minutes=2)      # más tiempo «enviando» es que Central se cortó a mitad
ESPERA_DECISION = timedelta(minutes=15)  # antes de dar por no recibido un pago dudoso
DIAS_PROTECCION = 15
CAPACIDAD_FRESCA = timedelta(minutes=45)
DIAS_COMPARAR = 45
RUTA_CONSULTA = {"logistica": "/central/pago/consulta"}  # el resto: /api/central/pago/consulta
CLAVE_VALIDA = re.compile(r"[A-Za-z0-9_-]{8,80}")


class ErrorCobro(Exception):
    def __init__(self, mensaje, codigo=409):
        super().__init__(mensaje)
        self.codigo = codigo


def _turno():
    """Un cobro detrás de otro, también entre varios procesos."""
    from app.base_datos import cerrojo
    db.session.rollback()  # no se espera el turno con una lectura a medias
    return cerrojo(db.engine.url.render_as_string(hide_password=False), 15)


def en_turno(tarea):
    from app.base_datos import ErrorBase
    try:
        with _turno():
            db.session.expire_all()
            try:
                return tarea()
            except BaseException:
                db.session.rollback()
                raise
    except ErrorBase:
        raise ErrorCobro("Hay otro cobro guardándose: inténtalo en un momento", 503) from None


# ---------- Consultar ----------

def abiertas(l):
    """Los pagos de ese cliente que aún no constan como aplicados, del más antiguo al más nuevo."""
    return (OperacionCobro.query.filter(OperacionCobro.local_id == l.id, OperacionCobro.sistema == l.sistema,
                                        OperacionCobro.slug == l.slug, OperacionCobro.estado.in_(ABIERTOS))
            .order_by(OperacionCobro.id).all())


def _contacto(sistema):
    return db.session.get(ContactoSistema, sistema)


def _lista(texto):
    try:
        v = json.loads(texto or "[]")
    except ValueError:
        return []
    return v if isinstance(v, list) else []


def sabe_contestar(sistema):
    """¿Ese sistema ha declarado hace poco que no repite pagos y que contesta si le consta uno?"""
    c = _contacto(sistema)
    return bool(c and datetime.utcnow() - c.ultima_vez <= CAPACIDAD_FRESCA
                and {"pago_unico", "pago_consulta"} <= {x for x in _lista(c.capacidades_json) if isinstance(x, str)})


def se_puede_preguntar(op):
    """Solo por los pagos que se mandaron DESPUÉS de que su sistema supiera contestar. Uno anterior pudo aplicarse sin
    guardar el número: diría «no consta» y, al repetirlo, sumaría dos."""
    if op.origen_json or not sabe_contestar(op.sistema):
        return False
    desde = _contacto(op.sistema).capacidades_desde
    envios = [i.inicio for i in op.intentos if i.tipo == "envio"]
    return not envios or min(envios) >= desde


def anotar_capacidades(sistema, data):
    """Con cada lista: qué sabe hacer ese sistema y sus últimos pagos. Si deja de decirlo (volvió a una versión
    anterior), deja de contar con ello."""
    c = _contacto(sistema)
    if not c:
        return
    caps = data.get("capacidades")
    caps = sorted({x[:40] for x in caps if isinstance(x, str)})[:20] if isinstance(caps, list) else []
    if caps != _lista(c.capacidades_json):
        c.capacidades_json, c.capacidades_desde = json.dumps(caps), datetime.utcnow()
    pagos = data.get("pagos_central")
    if isinstance(pagos, list):
        c.pagos_json = json.dumps([{k: p.get(k) for k in ("id_pago", "slug", "cuotas", "importe", "estado", "fecha")}
                                   for p in pagos[:2000] if isinstance(p, dict) and isinstance(p.get("id_pago"), str)
                                   and isinstance(p.get("importe"), (int, float))], ensure_ascii=False)
        c.pagos_en = datetime.utcnow()


def proteger(sistema, hoy):
    """A quién no debe cortar su propio sistema por impago, y hasta qué día: tiene un pago cobrado sin confirmar."""
    hasta = (hoy + timedelta(days=DIAS_PROTECCION)).isoformat()
    return {slug: hasta for slug, in db.session.query(OperacionCobro.slug).filter(
        OperacionCobro.sistema == sistema, OperacionCobro.estado.in_(ABIERTOS)).distinct()}


def a_dict(op, intentos=False):
    ultimo = max((i.inicio for i in op.intentos if i.tipo == "envio"), default=op.creada)
    d = {"id": op.id, "referencia": op.referencia, "local_id": op.local_id, "sistema": op.sistema, "nombre": op.nombre,
         "cuotas": op.cuotas, "importe_cents": op.importe_cents, "metodo": op.metodo, "fecha": op.fecha.isoformat(),
         "estado": op.estado, "motivo": op.motivo, "renueva_antes": op.renueva_antes, "renueva": op.renueva,
         "resolucion": op.resolucion, "venta_id": op.venta_id, "antiguo": bool(op.origen_json),
         "contesta": op.estado == "revision" and se_puede_preguntar(op),
         "decidir_desde": (ultimo + ESPERA_DECISION).isoformat() + "Z"}
    if intentos:
        d["intentos"] = [{"tipo": i.tipo, "fecha": i.inicio.isoformat() + "Z", "resultado": i.resultado, "detalle": i.detalle} for i in op.intentos]
    return d


# ---------- Crear ----------

def leer_clave(valor):
    """La clave de la pantalla. Sin ella (panel anterior) cada petición es un cobro distinto, como siempre."""
    if valor in (None, ""):
        return "auto-" + secrets.token_hex(16)
    if not isinstance(valor, str) or not CLAVE_VALIDA.fullmatch(valor):
        raise ErrorCobro("El número de la operación no es válido", 400)
    return valor


def ya_registrada(clave, sistema, local_id, cuotas, importe_cents):
    """El mismo cobro mandado otra vez: se devuelve el que ya hay. Con otros datos, se rechaza."""
    op = OperacionCobro.query.filter_by(clave=clave).first()
    if op and (op.sistema, op.local_id, op.cuotas, op.importe_cents) != (sistema, local_id, cuotas, importe_cents):
        raise ErrorCobro("Ese número de operación ya se usó para otro cobro. Cierra la ventana y vuelve a empezar.")
    return op


def _nueva(l, clave, cuotas, importe_cents, metodo, hoy, **mas):
    op = OperacionCobro(referencia="FZ-" + "".join(secrets.choice(LETRAS) for _ in range(8)), clave=clave, local_id=l.id,
                        sistema=l.sistema, slug=l.slug, nombre=l.nombre[:150], cuotas=cuotas, importe_cents=importe_cents,
                        metodo=metodo, fecha=hoy, renueva_antes=(l.renueva or "")[:10] or None, **mas)
    db.session.add(op)
    return op


def _cambiar(op, estado, motivo=None, resolucion=None):
    op.estado, op.motivo, op.actualizada = estado, (str(motivo)[:250] if motivo else None), datetime.utcnow()
    if estado in ("aplicado", "cerrado"):
        op.cerrada, op.resolucion = op.actualizada, resolucion


def _empezar_envio(op):
    _cambiar(op, "enviando")
    op.intentos.append(IntentoCobro(tipo="envio", inicio=datetime.utcnow()))


def registrar(local_id, venta, clave, cuotas, importe_cents, metodo, hoy, aplicar_aqui=None):
    """Guarda la venta y la operación en una sola operación de la base. Devuelve (operación, es_nueva).
    «aplicar_aqui»: los puntos de venta viven en Central, así que su cuota avanza en esa misma operación."""
    def tarea():
        l = db.session.get(LocalCliente, local_id)
        if not l:
            raise ErrorCobro("Ese cliente ya no existe", 404)
        antes = ya_registrada(clave, l.sistema, l.id, cuotas, importe_cents)
        if antes:
            return antes, False
        dudoso = any(o.estado in DUDOSOS for o in abiertas(l))
        op = _nueva(l, clave, cuotas, importe_cents, metodo, hoy, estado="no_enviado")
        if venta is not None:
            db.session.add(venta)
            db.session.flush()
            op.venta_id = venta.id
        if aplicar_aqui:
            ok, dato = aplicar_aqui(l)
            op.intentos.append(IntentoCobro(tipo="envio", inicio=datetime.utcnow(), fin=datetime.utcnow(),
                                            resultado="aplicado" if ok else "rechazado", detalle=str(dato)[:250]))
            _cambiar(op, "aplicado" if ok else "rechazado", None if ok else dato, "sistema")
            if ok:
                op.renueva = str(dato)[:10]
        elif dudoso:
            _cambiar(op, "no_enviado", "Tiene otro pago en revisión: resuélvelo antes de mandar este")
        else:
            _empezar_envio(op)
        db.session.commit()
        return op, True
    return en_turno(tarea)


# ---------- Hablar con su sistema ----------

def _no_salio(e):
    """¿Es seguro que la orden no salió de aquí? Solo si ni siquiera se abrió la conexión."""
    import requests
    from urllib3.exceptions import MaxRetryError, NewConnectionError
    if isinstance(e, requests.exceptions.ConnectTimeout):
        return True
    causa = e.args[0] if e.args else None
    return isinstance(e, requests.exceptions.ConnectionError) and isinstance(causa, MaxRetryError) and isinstance(causa.reason, NewConnectionError)


def _llamar(sistema, ruta, datos):
    """Devuelve (código, cuerpo) o lanza la excepción de requests."""
    import requests
    from app.routes.central import _claves
    from app.routes.central_extra import _url_sistema
    url, clave = _url_sistema(sistema), _claves().get(sistema)
    if not url or not clave:
        return None, {}
    r = requests.post(url + ruta, timeout=12, json=datos, headers={"X-Firztnet-Clave": clave, "User-Agent": "FirztnetCentral"})
    cuerpo = {}
    if r.headers.get("content-type", "").startswith("application/json"):
        try:
            cuerpo = r.json()
        except ValueError:
            pass
    return r.status_code, cuerpo if isinstance(cuerpo, dict) else {}


def _valorar(referencia, codigo, d):
    """Qué demuestra la respuesta a un envío: (estado, motivo, fecha)."""
    from app.horario import leer_fecha
    if codigo is None:
        return "no_enviado", "Ese sistema todavía no recibe los cobros desde aquí", None
    error = d.get("error") or d.get("detail")
    error = error if isinstance(error, str) else None
    if codigo == 200:
        if d.get("id_pago") not in (None, referencia):
            return "revision", "Su sistema contestó sobre otro pago", None
        if leer_fecha(d.get("renueva")):
            return "aplicado", None, str(d["renueva"])[:10]
        return "revision", "Su sistema contestó algo que no se entiende", None
    if codigo in (400, 401, 403, 404, 405, 409, 413, 415, 422, 429):
        return "rechazado", error or f"Su sistema respondió con un error ({codigo})", None
    return "revision", f"Su sistema falló al recibirlo ({codigo}){': ' + error if error else ''}", None


def _cerrar_intento(op_id, intento_id, estado, motivo, renueva, resolucion="sistema"):
    """Apunta el resultado. Un «aplicado» vale siempre; lo demás, solo si nadie la ha movido entre medias."""
    def tarea():
        op, i = db.session.get(OperacionCobro, op_id), db.session.get(IntentoCobro, intento_id)
        i.fin, i.resultado, i.detalle = datetime.utcnow(), estado, (motivo or renueva or "")[:250]
        if estado == "aplicado" and op.estado in ABIERTOS:
            _cambiar(op, "aplicado", None, resolucion)
            op.renueva = renueva
        elif op.estado == "enviando":
            _cambiar(op, estado, motivo)
        db.session.commit()
        return op
    return en_turno(tarea)


def enviar(op):
    """Manda una operación que ya está apuntada como «enviando». Nunca lanza por culpa del sistema."""
    from app.routes.central_extra import RUTA_PAGO
    intento = op.intentos[-1]
    op_id, intento_id = op.id, intento.id
    datos = {"slug": op.slug, "cuotas": op.cuotas, "importe": op.importe_cents / 100, "metodo": op.metodo,
             "id_pago": op.referencia, "nota": op.referencia}
    sistema, referencia = op.sistema, op.referencia
    db.session.rollback()  # no se espera a otro servidor con la base ocupada
    try:
        codigo, d = _llamar(sistema, RUTA_PAGO.get(sistema, "/api/central/pago"), datos)
        estado, motivo, renueva = _valorar(referencia, codigo, d)
    except Exception as e:  # noqa: BLE001
        estado, motivo, renueva = (("no_enviado", "No se pudo conectar con su sistema", None) if _no_salio(e)
                                   else ("revision", "La conexión se cortó: no se sabe si lo recibió", None))
    op = _cerrar_intento(op_id, intento_id, estado, motivo, renueva)
    if op.estado == "aplicado":
        _poner_al_dia(op)
    return op


def _poner_al_dia(op):
    """Aplicado: la ficha se actualiza ya, sin esperar a la siguiente lista, y se reactiva si estaba cortado por impago."""
    from app.horario import hoy_madrid, leer_fecha
    from app.routes.central_extra import reactivar_tras_pago
    l = db.session.get(LocalCliente, op.local_id)
    if not l or (l.sistema, l.slug) != (op.sistema, op.slug):
        return
    vence = leer_fecha(op.renueva)
    if vence and op.sistema != "pos":  # la tienda ya lo hizo al guardarse
        l.renueva, l.dias = vence.isoformat(), (vence - hoy_madrid()).days
        l.renovacion_vencida = l.dias < 0
        if l.estado in ("prueba", "prueba_vencida"):
            l.estado = "activo"
        db.session.commit()
    reactivar_tras_pago(l)
    op._reactivado = bool(getattr(l, "_reactivado", False))


def reenviar(op_id):
    """Manda otra vez una operación que SE SABE que no está aplicada."""
    def tarea():
        op = db.session.get(OperacionCobro, op_id)
        if not op:
            raise ErrorCobro("Ese pago no existe", 404)
        if op.estado not in ("no_enviado", "rechazado"):
            raise ErrorCobro("Ese pago ya está aplicado" if op.estado == "aplicado" else
                             "No se sabe si su sistema lo recibió: compruébalo antes en «Pagos en revisión»")
        l = db.session.get(LocalCliente, op.local_id)
        if not l or (l.sistema, l.slug) != (op.sistema, op.slug):
            raise ErrorCobro("Ese cliente ya no está en Central")
        if any(o.estado in DUDOSOS for o in abiertas(l)):
            raise ErrorCobro("Tiene otro pago en revisión: resuélvelo antes de mandar este")
        if op.sistema == "pos":
            from app.routes.central_extra import _pago_tienda_pos
            ok, dato = _pago_tienda_pos(l, op.cuotas)
            op.intentos.append(IntentoCobro(tipo="envio", inicio=datetime.utcnow(), fin=datetime.utcnow(),
                                            resultado="aplicado" if ok else "rechazado", detalle=str(dato)[:250]))
            _cambiar(op, "aplicado" if ok else "rechazado", None if ok else dato, "sistema")
            op.renueva = str(dato)[:10] if ok else None
        else:
            _empezar_envio(op)
        db.session.commit()
        return op
    op = en_turno(tarea)
    if op.sistema == "pos":
        if op.estado == "aplicado":
            _poner_al_dia(op)
        return op
    return enviar(op)


def consultar(op_id):
    """Pregunta a su sistema si le consta. Solo resuelve con una respuesta clara; si dice que no consta, se manda el
    mismo número otra vez. Devuelve la operación."""
    op = db.session.get(OperacionCobro, op_id)
    if not op or op.estado != "revision":
        raise ErrorCobro("Ese pago no está en revisión", 404 if not op else 409)
    if not se_puede_preguntar(op):
        raise ErrorCobro("Su sistema no puede contestar por este pago: compruébalo en su panel")
    sistema, slug, ref, cuotas, cents = op.sistema, op.slug, op.referencia, op.cuotas, op.importe_cents
    db.session.rollback()
    try:
        codigo, d = _llamar(sistema, RUTA_CONSULTA.get(sistema, "/api/central/pago/consulta"), {"slug": slug, "id_pago": ref})
    except Exception:  # noqa: BLE001
        codigo, d = 0, {}
    from app.horario import leer_fecha
    dice = d.get("estado") if codigo == 200 and d.get("id_pago") == ref else None
    iguales = d.get("cuotas") == cuotas and isinstance(d.get("importe"), (int, float)) and round(d["importe"] * 100) == cents

    def tarea():
        op = db.session.get(OperacionCobro, op_id)
        if op.estado != "revision":
            return op, False
        i = IntentoCobro(tipo="consulta", inicio=datetime.utcnow(), fin=datetime.utcnow(), resultado=str(dice or "sin_respuesta")[:12])
        op.intentos.append(i)
        if dice == "aplicado" and iguales and leer_fecha(d.get("renueva")):
            _cambiar(op, "aplicado", None, "consulta")
            op.renueva = str(d["renueva"])[:10]
        elif dice == "aplicado":
            _cambiar(op, "revision", "Su sistema lo tiene con otro importe u otras cuotas: míralo en su panel")
        elif dice == "anulado":
            _cambiar(op, "revision", "En su panel lo anularon: decide tú")
        elif dice == "no_consta":
            _empezar_envio(op)
        db.session.commit()
        return op, dice == "no_consta"
    op, mandar = en_turno(tarea)
    if mandar:
        return enviar(op)
    if op.estado == "aplicado":
        _poner_al_dia(op)
    return op


def decidir(op_id, decision):
    """Lo que has visto tú en su panel: «aplicado» la cierra; «no_esta» la manda otra vez (con el mismo número)."""
    def tarea():
        op = db.session.get(OperacionCobro, op_id)
        if not op:
            raise ErrorCobro("Ese pago no existe", 404)
        if op.estado not in ABIERTOS:
            raise ErrorCobro("Ese pago ya está resuelto")
        if op.estado == "enviando":
            raise ErrorCobro("Se está mandando ahora mismo: espera dos minutos")
        if decision == "no_esta":
            if op.estado != "revision":
                raise ErrorCobro("Ese pago no está en revisión")
            ultimo = max((i.inicio for i in op.intentos if i.tipo == "envio"), default=op.creada)
            if datetime.utcnow() - ultimo < ESPERA_DECISION:
                raise ErrorCobro("Espera 15 minutos desde el último intento: su sistema podría estar todavía guardándolo")
            _cambiar(op, "no_enviado", "Comprobaste en su panel que no estaba")
        else:
            _cambiar(op, "aplicado", None, "a_mano")
        op.intentos.append(IntentoCobro(tipo="decision", inicio=datetime.utcnow(), fin=datetime.utcnow(), resultado=decision))
        db.session.commit()
        return op
    op = en_turno(tarea)
    return reenviar(op.id) if decision == "no_esta" else op


def cerrar_de(l):
    """El cliente se elimina: sus pagos abiertos se cierran (la venta y la operación se conservan)."""
    for op in abiertas(l):
        _cambiar(op, "cerrado", "El cliente se eliminó", "eliminado")


# ---------- Mantenimiento ----------

def poner_en_orden():
    """Envíos que Central dejó a mitad → revisión. Pagos sin aplicar de antes de la entrega 2 → revisión."""
    limite = datetime.utcnow() - ENVIO_MAXIMO
    if not (OperacionCobro.query.filter(OperacionCobro.estado == "enviando", OperacionCobro.actualizada < limite).first()
            or LocalCliente.query.filter(LocalCliente.pago_sin_aplicar_json.isnot(None)).first()):
        return

    def tarea():
        for op in OperacionCobro.query.filter(OperacionCobro.estado == "enviando", OperacionCobro.actualizada < limite).all():
            _cambiar(op, "revision", "Central se cortó a mitad: no se sabe si su sistema lo recibió")
        for l in LocalCliente.query.filter(LocalCliente.pago_sin_aplicar_json.isnot(None)).all():
            _traer_antiguo(l)
        db.session.commit()
    en_turno(tarea)


def _traer_antiguo(l):
    from app.horario import hoy_madrid, leer_fecha
    crudo, l.pago_sin_aplicar_json = l.pago_sin_aplicar_json, None
    try:
        p = json.loads(crudo)
        p = p if isinstance(p, dict) else {}
    except ValueError:
        p = {}
    try:
        cuotas, cents = max(1, int(p.get("cuotas") or 1)), round(float(p.get("importe") or 0) * 100)
    except (TypeError, ValueError):
        cuotas, cents = 1, 0
    dia = leer_fecha(p.get("fecha")) or hoy_madrid()
    usadas = {v for v, in db.session.query(OperacionCobro.venta_id).filter(OperacionCobro.venta_id.isnot(None))}
    venta = next((v for v in Venta.query.filter_by(local_id=l.id, fecha=dia, anulada_en=None).order_by(Venta.id.desc())
                  if round((v.importe or 0) * 100) == cents and v.id not in usadas), None)
    motivo = str(p.get("motivo") or "Su sistema no lo confirmó")
    _nueva(l, "antes-" + secrets.token_hex(12), cuotas, cents, str(p.get("metodo") or "")[:40], dia, estado="revision",
           motivo=f"De antes de esta versión. {motivo}"[:250], venta_id=venta.id if venta else None, origen_json=crudo)


def revisar_pagos():
    """Cada 10 minutos: lo que Central dejó a mitad y lo que su sistema puede contestar por sí mismo."""
    poner_en_orden()
    espera = datetime.utcnow() - ENVIO_MAXIMO
    casos = [(o.id, o.estado) for o in OperacionCobro.query.filter(
        OperacionCobro.estado.in_(("revision", "no_enviado")), OperacionCobro.actualizada < espera).order_by(OperacionCobro.id).limit(500)
        if se_puede_preguntar(o)]
    for op_id, estado in casos:
        try:
            consultar(op_id) if estado == "revision" else reenviar(op_id)
        except ErrorCobro:
            pass
        except Exception as e:  # noqa: BLE001  (uno que falla no frena a los demás)
            db.session.rollback()
            print("Pagos en revisión:", type(e).__name__)


# ---------- Comparación diaria ----------

def diferencias():
    """Pagos que Central da por aplicados y su sistema no tiene igual, y al revés. Solo avisa: no cambia nada."""
    lista, ahora = [], datetime.utcnow()
    for c in ContactoSistema.query.filter(ContactoSistema.pagos_json.isnot(None)).all():
        if not sabe_contestar(c.sistema) or not c.pagos_en or ahora - c.pagos_en > CAPACIDAD_FRESCA:
            continue
        suyos = {p["id_pago"]: p for p in _lista(c.pagos_json)}
        desde = max(c.capacidades_desde, ahora - timedelta(days=DIAS_COMPARAR))
        hasta = c.pagos_en - timedelta(minutes=5)
        conocidos = {r for r, in db.session.query(OperacionCobro.referencia).filter(OperacionCobro.sistema == c.sistema)}
        for op in OperacionCobro.query.filter(OperacionCobro.sistema == c.sistema, OperacionCobro.estado == "aplicado",
                                              OperacionCobro.resolucion.in_(("sistema", "consulta")),
                                              OperacionCobro.creada >= desde, OperacionCobro.cerrada < hasta).all():
            p = suyos.get(op.referencia)
            vivo = db.session.get(LocalCliente, op.local_id)
            if not vivo or vivo.slug != op.slug:
                continue  # el cliente se eliminó
            if not p:
                que = "Central lo da por aplicado, pero su sistema no lo tiene"
            elif p.get("estado") == "anulado":
                que = "En su panel lo anularon; en «Ventas» sigue cobrado"
            elif p.get("slug") != op.slug or p.get("cuotas") != op.cuotas or round(p["importe"] * 100) != op.importe_cents:
                que = "Su sistema lo tiene con otros datos"
            else:
                continue
            lista.append({"referencia": op.referencia, "sistema": op.sistema, "nombre": op.nombre, "importe_cents": op.importe_cents, "que": que})
        for ref, p in suyos.items():
            if ref not in conocidos and ref.startswith("FZ-"):
                lista.append({"referencia": ref, "sistema": c.sistema, "nombre": str(p.get("slug") or "")[:120],
                              "importe_cents": round(p["importe"] * 100), "que": "Su sistema lo tiene, pero en Central no consta"})
    return lista


def aviso_diario_pagos():
    """Cada mañana, por Telegram: pagos sin resolver y diferencias nuevas."""
    import hashlib
    from app.notificaciones import enviar_telegram
    from app.routes.central_extra import NOMBRE_SISTEMA, _euros
    poner_en_orden()
    linea = lambda d, que: f"• {d['nombre']} ({NOMBRE_SISTEMA.get(d['sistema'], d['sistema'])}) · {_euros(d['importe_cents'])} · {d['referencia']}: {que}"  # noqa: E731
    sin = [linea(a_dict(o), o.motivo or "sin confirmar") for o in OperacionCobro.query.filter(OperacionCobro.estado.in_(ABIERTOS)).order_by(OperacionCobro.id).all()]
    if sin:
        enviar_telegram("💶 Pagos cobrados que su sistema no ha confirmado:\n" + "\n".join(sin[:15])
                        + (f"\n…y {len(sin) - 15} más" if len(sin) > 15 else "") + "\n\nResuélvelos en Central → «Cobros».")
    todas = diferencias()
    for c in ContactoSistema.query.all():
        suyas = [d for d in todas if d["sistema"] == c.sistema]
        huella = hashlib.sha256(json.dumps(suyas, sort_keys=True).encode()).hexdigest() if suyas else None
        if suyas and huella != c.pagos_avisado:
            enviar_telegram("⚠️ Pagos que no cuadran:\n" + "\n".join(linea(d, d["que"]) for d in suyas[:15]))
        c.pagos_avisado = huella
    db.session.commit()
