"""Facturas: un cobro está como mucho en una factura, y una orden puede tener varias (anticipo y resto).

Las emitidas antes de la entrega 3 no dicen de qué cobros salieron. Lo que sí se sabe es que no pueden incluir un cobro
posterior a ellas: en esas órdenes solo se factura lo cobrado después. Lo dudoso sale en revisar() y lo decide el gestor.
"""
import re
from collections import defaultdict
from decimal import Decimal

from sqlalchemy.exc import IntegrityError

from app import db
from app.cobros import CLAVE_VALIDA, en_turno
from app.models import ConfiguracionNegocio, Factura, FacturaCobro, FacturaIncidencia, MovimientoFinanciero

CERO = Decimal("0")
IMPORTE_MAXIMO = Decimal("100000")


class ErrorFactura(Exception):
    def __init__(self, mensaje, codigo=400, **extra):
        super().__init__(mensaje)
        self.codigo, self.extra = codigo, extra


def leer_operacion(valor):
    """El número único que pone la pantalla al abrir el cobro. None con un panel anterior, que no lo manda."""
    if valor in (None, ""):
        return None
    if not isinstance(valor, str) or not CLAVE_VALIDA.fullmatch(valor):
        raise ErrorFactura("El número de la operación no es válido")
    return valor


def cobro_repetido(id_operacion, reparacion_id, tipo, importe):
    """El apunte que ya se guardó con ese número. Si era con otros datos, se rechaza."""
    m = MovimientoFinanciero.query.filter_by(id_operacion=id_operacion).first() if id_operacion else None
    if m and (m.reparacion_id, m.tipo, m.monto) != (reparacion_id, tipo, importe):
        raise ErrorFactura("Ese cobro ya se guardó con otros datos. Actualiza la página antes de repetirlo.", 409)
    return m


def _validos(movimientos):
    """Un cobro anulado y su corrección no cuentan: si ya estaba facturado, lo suyo es una rectificativa."""
    return [m for m in movimientos if m.tipo == "ingreso" and not m.anulado and not m.anula_a_id]


def cobros_sin_facturar(reparacion_id):
    normales = Factura.query.filter(Factura.reparacion_id == reparacion_id, Factura.es_rectificativa.isnot(True)).all()
    enlaces = FacturaCobro.query.filter(FacturaCobro.factura_id.in_([f.id for f in normales])).all() if normales else []
    hechos, con_cobros = {e.movimiento_id for e in enlaces}, {e.factura_id for e in enlaces}
    antiguas = [f.fecha_emision for f in normales if f.id not in con_cobros and f.fecha_emision]
    corte = max(antiguas) if antiguas else None
    movimientos = MovimientoFinanciero.query.filter_by(reparacion_id=reparacion_id).order_by(MovimientoFinanciero.id).all()
    return [m for m in _validos(movimientos) if m.id not in hechos and (corte is None or (m.fecha and m.fecha > corte))]


def _siguiente(serie):
    """Se calcula dentro del turno y se guarda con la factura: si algo falla, el número no se gasta."""
    from app.routes.facturas import _anio_madrid
    prefijo = f"{_anio_madrid()}-{serie}"
    usados = [n[len(prefijo):] for n, in db.session.query(Factura.numero).filter(Factura.numero.like(prefijo + "%"))]
    return f"{prefijo}{max((int(n) for n in usados if n.isdigit()), default=0) + 1:04d}"


def _desglose(total, iva_pct):
    base = (total / (1 + iva_pct / 100)).quantize(Decimal("0.01"))
    return base, (total - base).quantize(Decimal("0.01"))


def _emisor(factura):
    from app.routes import facturas
    negocio = ConfiguracionNegocio.obtener()
    error = facturas.datos_emisor_incompletos(negocio)
    if error:
        raise ErrorFactura(error)
    facturas.congelar_emisor(factura, negocio)
    return negocio


def _guardar(tarea):
    """Una factura detrás de otra. O se guarda todo (cobro, número, factura y enlace) o nada."""
    def dentro():
        resultado = tarea()
        try:
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
            raise ErrorFactura("Ese cobro se acaba de facturar en otra ventana. Actualiza la página.", 409) from None
        return resultado
    return en_turno(dentro)


def _nueva_factura(reparacion, concepto):
    factura = Factura(reparacion_id=reparacion.id, cliente_id=reparacion.cliente.id)
    negocio = _emisor(factura)
    cobros = cobros_sin_facturar(reparacion.id)
    total = sum((m.monto for m in cobros), CERO)
    if total <= 0:
        ultima = Factura.query.filter_by(reparacion_id=reparacion.id).order_by(Factura.id.desc()).first()
        if ultima:
            raise ErrorFactura(f"Todos los cobros de esta orden ya están facturados (última factura: {ultima.numero})", 409)
        raise ErrorFactura("No hay ningún cobro registrado en esta reparación todavía")
    factura.iva_pct = negocio.iva_pct if negocio.iva_pct is not None else Decimal("21")
    # Lo cobrado ya lleva el IVA incluido: la base se calcula hacia atrás
    factura.base_imponible, factura.iva_importe = _desglose(total, factura.iva_pct)
    factura.total = total
    factura.concepto = (concepto or f"Reparación de {reparacion.equipo}")[:200]
    factura.cliente_nombre_congelado, factura.cliente_nif_congelado = reparacion.cliente.nombre, reparacion.cliente.nif
    factura.numero = _siguiente("F")
    db.session.add(factura)
    db.session.flush()
    db.session.add_all([FacturaCobro(movimiento_id=m.id, factura_id=factura.id) for m in cobros])
    return factura


def emitir(reparacion, concepto=None):
    if not reparacion.cliente:
        raise ErrorFactura("Esta reparación no tiene cliente asociado")
    return _guardar(lambda: _nueva_factura(reparacion, concepto))


def cobrar_y_emitir(reparacion, importe, id_operacion, concepto, metodo_pago, concepto_factura):
    """Devuelve (cobro, factura, nuevo). El mismo número de operación devuelve siempre lo que ya se hizo."""
    if not reparacion.cliente:
        raise ErrorFactura("Esta reparación no tiene cliente asociado")

    def tarea():
        previo = cobro_repetido(id_operacion, reparacion.id, "ingreso", importe)
        if previo:
            enlace = db.session.get(FacturaCobro, previo.id)
            if not enlace:
                raise ErrorFactura("Ese cobro ya está guardado, pero sin factura. Usa «Emitir factura».", 409)
            return previo, db.session.get(Factura, enlace.factura_id), False
        if not id_operacion and Factura.query.filter_by(reparacion_id=reparacion.id).first():
            # Panel anterior: sin número no se distingue un segundo cobro de un doble clic
            raise ErrorFactura("Esta reparación ya tiene una factura emitida. Actualiza la página para facturar otro cobro.")
        cobro = MovimientoFinanciero(reparacion_id=reparacion.id, tipo="ingreso", concepto=(concepto or "Reparación")[:120],
                                     monto=importe, metodo_pago=metodo_pago, id_operacion=id_operacion)
        db.session.add(cobro)
        db.session.flush()
        return cobro, _nueva_factura(reparacion, concepto_factura), True
    return _guardar(tarea)


def rectificar(original_id, motivo, nuevo_total=None, concepto=None):
    """Sustituye a la original sin tocarla. Puede haber varias, con motivos distintos; la misma no se repite."""
    def tarea():
        original = db.session.get(Factura, original_id)
        r = Factura(reparacion_id=original.reparacion_id, cliente_id=original.cliente_id, es_rectificativa=True,
                    factura_original_id=original.id, motivo_rectificacion=motivo, iva_pct=original.iva_pct,
                    concepto=(concepto or original.concepto or "")[:200] or None)
        _emisor(r)
        # Los datos ACTUALES de su ficha (por si se corrige el NIF). Si se borró por RGPD, los de la original
        c = original.cliente
        r.cliente_nombre_congelado, r.cliente_nif_congelado = (
            (c.nombre, c.nif) if c and not (c.nombre or "").startswith("Cliente eliminado (RGPD")
            else (original.cliente_nombre_congelado, original.cliente_nif_congelado))
        if nuevo_total is None:  # el error no era de dinero
            r.base_imponible, r.iva_importe, r.total = original.base_imponible, original.iva_importe, original.total
        else:
            r.total = nuevo_total
            r.base_imponible, r.iva_importe = _desglose(nuevo_total, original.iva_pct)

        def igual(f):
            return ((f.motivo_rectificacion or "").strip().lower(), f.total, f.concepto, f.cliente_nombre_congelado, f.cliente_nif_congelado)
        for otra in Factura.query.filter_by(factura_original_id=original.id).all():
            if igual(otra) == igual(r):
                raise ErrorFactura(f"Esa misma rectificativa ya está emitida: {otra.numero}", 409)
        r.numero = _siguiente("R")
        db.session.add(r)
        return r
    return _guardar(tarea)


def revisar():
    """Lo que no cuadra en lo ya emitido. Solo mira: no cambia, no borra y no renumera nada."""
    facturas = Factura.query.order_by(Factura.id).all()
    explicados = {i.numero: i.causa for i in FacturaIncidencia.query.all()}
    series, rotos = defaultdict(set), []
    for f in facturas:
        m = re.fullmatch(r"(\d{4}-[FR])(\d+)", f.numero or "")
        series[m[1]].add(int(m[2])) if m else rotos.append(f.numero)
    huecos = [{"numero": n, "causa": explicados.get(n)} for s in sorted(series)
              for n in (f"{s}{i:04d}" for i in range(1, max(series[s])) if i not in series[s])]

    enlazadas = {i for i, in db.session.query(FacturaCobro.factura_id).distinct()}
    antiguas = defaultdict(list)
    for f in facturas:
        if not f.es_rectificativa and f.id not in enlazadas:
            antiguas[f.reparacion_id].append(f)
    cobros = defaultdict(list)
    for m in MovimientoFinanciero.query.filter(MovimientoFinanciero.tipo == "ingreso", MovimientoFinanciero.reparacion_id.isnot(None)):
        cobros[m.reparacion_id].append(m)
    dudosas = []
    for rep, lista in antiguas.items():
        anterior = CERO
        for f in lista:  # cada una llevaba TODO lo cobrado hasta ese momento, también lo de la anterior
            hasta = sum((m.monto for m in cobros[rep] if m.fecha and f.fecha_emision and m.fecha <= f.fecha_emision), CERO)
            motivo = None
            if f is not lista[0]:
                motivo = f"Puede repetir {min(anterior, f.total):.2f} € que ya estaban en {lista[lista.index(f) - 1].numero}"
            elif f.total != hasta:
                motivo = f"La factura es de {f.total:.2f} € y lo cobrado hasta entonces, {hasta:.2f} €"
            if motivo:
                dudosas.append({"id": f.id, "numero": f.numero, "orden": f.reparacion.numero_orden if f.reparacion else None,
                                "total": float(f.total), "motivo": motivo,
                                "rectificativas": [x.numero for x in facturas if x.factura_original_id == f.id]})
            anterior = f.total
    return {"total": len(facturas), "huecos": huecos, "dudosas": dudosas, "numeros_raros": rotos}


def explicar_hueco(numero, causa):
    """Un número que falta ni se rellena ni se renumera: se anota por qué falta."""
    causa = (causa or "").strip()
    if not causa or len(causa) > 300:
        raise ErrorFactura("Escribe la causa (máximo 300 caracteres)")
    pendiente = {h["numero"]: h["causa"] for h in revisar()["huecos"]}
    if numero not in pendiente:
        raise ErrorFactura("Ese número no es un hueco", 404)
    if pendiente[numero]:
        raise ErrorFactura("Ese hueco ya tiene su causa anotada", 409)
    db.session.add(FacturaIncidencia(numero=numero, causa=causa))
    db.session.commit()
