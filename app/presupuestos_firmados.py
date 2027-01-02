"""Lo que el cliente acepta o rechaza queda fijado: qué ponía, cuándo, quién y desde dónde, con una huella que lo prueba.

Cambiar el importe o la descripción crea una versión nueva, que el cliente tiene que aceptar otra vez. La anterior se
conserva. Lo aceptado antes de la entrega 3 sigue aceptado, pero sin huella: no se inventa.
"""
import hashlib
import json
import os
from datetime import datetime

from sqlalchemy import or_, update

from app import db
from app.firmas import guardar_firma_png, ruta_completa
from app.ip import ip_cliente
from app.ordenes import ENTREGADOS, al_aceptar, al_rechazar, volver_a_abrir
from app.models import Firma, PresupuestoDecision, Reparacion


class ErrorPresupuesto(Exception):
    def __init__(self, mensaje, codigo=409):
        super().__init__(mensaje)
        self.codigo = codigo


def version(r):
    return r.presupuesto_version or 1


def cambiar(r, importe, descripcion):
    """Devuelve False si no cambia nada de lo que ya está aceptado."""
    descripcion = (descripcion or "").strip() or None
    mismo = r.presupuesto_importe == importe and (r.presupuesto_descripcion or None) == descripcion
    if mismo and r.presupuesto_estado == "aceptado":
        return False
    if r.presupuesto_importe is not None and not mismo:
        r.presupuesto_version = version(r) + 1
    r.presupuesto_importe, r.presupuesto_descripcion = importe, descripcion
    if r.estado_actual == "no_reparable" and r.resultado == "rechazado":
        volver_a_abrir(r)  # otro presupuesto para lo que rechazó
    r.presupuesto_estado, r.presupuesto_fecha = "pendiente", datetime.utcnow()
    return True


def huella(d):
    """Cualquier cambio en lo firmado da otra huella."""
    datos = {"reparacion": d.reparacion_id, "version": d.version, "decision": d.decision, "equipo": d.equipo,
             "importe": f"{d.importe:.2f}", "descripcion": d.descripcion,
             "presupuesto_fecha": d.presupuesto_fecha.isoformat() if d.presupuesto_fecha else None,
             "decidido_en": d.decidido_en.isoformat(), "nombre": d.nombre, "ip": d.ip, "firma": d.firma_huella}
    return hashlib.sha256(json.dumps(datos, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def decidir(r, aceptado, firma_png=None, nombre=None, version_vista=None):
    """Guarda la respuesta del cliente. Devuelve False si ya había contestado lo mismo (rechazar dos veces)."""
    rep_id, decision = r.id, "aceptado" if aceptado else "rechazado"
    v = version(r)
    if version_vista is not None and version_vista != v:
        raise ErrorPresupuesto("El presupuesto ha cambiado mientras lo mirabas. Revísalo antes de contestar.")
    if r.presupuesto_estado == "rechazado" and not aceptado:
        return False
    if aceptado and not firma_png:
        raise ErrorPresupuesto("Falta la firma para aceptar el presupuesto", 400)
    db.session.rollback()
    # Un solo paso en la base: de dos respuestas a la vez solo entra una, y nunca sobre un presupuesto que acaba de cambiar
    hecho = db.session.execute(
        update(Reparacion).where(Reparacion.id == rep_id, db.func.coalesce(Reparacion.presupuesto_version, 1) == v,
                                 Reparacion.estado_actual.notin_(ENTREGADOS),
                                 or_(Reparacion.presupuesto_estado.is_(None), Reparacion.presupuesto_estado != "aceptado"))
        .values(presupuesto_estado=decision).execution_options(synchronize_session=False)).rowcount
    if not hecho:
        db.session.rollback()
        raise ErrorPresupuesto("Este presupuesto ya está aceptado o cerrado, o acaba de cambiar. Actualiza la página. Si necesitas cambiar algo, escríbenos.")
    db.session.expire_all()
    r = db.session.get(Reparacion, rep_id)
    d = PresupuestoDecision(reparacion_id=rep_id, version=v, decision=decision, equipo=r.equipo, importe=r.presupuesto_importe,
                            descripcion=r.presupuesto_descripcion, presupuesto_fecha=r.presupuesto_fecha, decidido_en=datetime.utcnow(),
                            nombre=((str(nombre) if nombre else "").strip() or (r.cliente.nombre if r.cliente else None) or "")[:120] or None,
                            ip=ip_cliente())  # solo si está comprobada (ver app/ip.py)
    ruta = None
    try:
        if aceptado:
            try:
                archivo, ruta = guardar_firma_png(firma_png, rep_id, "presupuesto")
            except ValueError:
                raise ErrorPresupuesto("La firma no ha llegado bien. Vuelve a dibujarla.", 400) from None
            with open(ruta, "rb") as f:
                d.firma_huella = hashlib.sha256(f.read()).hexdigest()
            firma = Firma(reparacion_id=rep_id, tipo="presupuesto", nombre_firmante=d.nombre, nombre_archivo=archivo, ip_aceptacion=d.ip)
            db.session.add(firma)
            db.session.flush()
            d.firma_id = firma.id
            # Con el presupuesto aceptado, la orden avanza sola
            al_aceptar(r)
        else:
            al_rechazar(r)
        d.huella = huella(d)
        db.session.add(d)
        db.session.commit()
    except BaseException:
        db.session.rollback()
        if ruta and os.path.exists(ruta):
            os.remove(ruta)  # no se queda una firma sin presupuesto
        raise
    return True


def integra(d):
    """True: está como se firmó. None: se borraron los datos personales a petición del cliente y no se puede recalcular."""
    if d.anonimizada:
        return None
    if huella(d) != d.huella:
        return False
    firma = db.session.get(Firma, d.firma_id) if d.firma_id else None
    if d.decision == "aceptado":
        ruta = ruta_completa(firma.nombre_archivo) if firma else None
        if not ruta or not os.path.exists(ruta):
            return False
        with open(ruta, "rb") as f:
            return hashlib.sha256(f.read()).hexdigest() == d.firma_huella
    return True


def historial(rep_id):
    return PresupuestoDecision.query.filter_by(reparacion_id=rep_id).order_by(PresupuestoDecision.id.desc()).all()


def firma_vigente(r):
    """La firma de lo que pone AHORA el presupuesto. Una versión nueva no hereda la firma de la anterior."""
    if r.presupuesto_estado != "aceptado":
        return None
    decisiones = historial(r.id)
    d = next((x for x in decisiones if x.version == version(r) and x.decision == "aceptado"), None)
    if d:
        return db.session.get(Firma, d.firma_id) if d.firma_id else None
    if version(r) > 1:
        return None  # aceptado de palabra: no se le pone la firma de una versión anterior
    return Firma.query.filter_by(reparacion_id=r.id, tipo="presupuesto").order_by(Firma.id.desc()).first()


def anonimizar(rep_id):
    for d in PresupuestoDecision.query.filter_by(reparacion_id=rep_id).all():
        d.nombre = d.ip = d.firma_id = None
        d.anonimizada = datetime.utcnow()
