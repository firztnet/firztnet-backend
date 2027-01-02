"""Las reglas de una orden de reparación, en un solo sitio.

Una orden responde a tres preguntas distintas, que antes iban mezcladas en el estado:
  · dónde está el equipo     estado_actual y fecha_entrega
  · cómo acabó               resultado: reparado / sin_arreglo / rechazado (el cliente no quiso)
  · si está pagado           se calcula con sus cobros: pagado / pendiente / sin_cargo

Entregada, la orden queda cerrada: recepción, fotos, piezas y presupuesto no cambian. Siguen abiertos los cobros, la
firma y las notas. Corregir un dato o deshacer la entrega pide motivo y guarda lo que ponía antes.
"""
import json
from datetime import datetime
from decimal import Decimal

from app import db
from app.models import Reparacion, SesionTrabajo

ENTREGADOS = ("entregado", "completado")
PASOS = {"taller": ("recibido", "diagnostico", "reparacion", "listo", "entregado"),
         "domicilio": ("contratado", "en_proceso", "completado")}
NOMBRES = {"recibido": "Recibido", "diagnostico": "Diagnóstico", "reparacion": "En reparación", "listo": "Listo para entrega",
           "entregado": "Entregado", "contratado": "Contratado", "en_proceso": "En proceso", "completado": "Completado",
           "no_reparable": "No reparable"}
SIN_CARGO = {"garantia": "en garantía", "sin_arreglo": "no tenía arreglo", "rechazado": "el cliente no quiso repararlo",
             "cortesia": "cortesía"}
CAMPOS = {"equipo": "Equipo", "accesorios_entregados": "Accesorios", "problema_reportado": "Problema", "estado_entrada": "Estado de entrada",
          "marca": "Marca", "modelo": "Modelo", "categoria": "Tipo de servicio", "direccion_servicio": "Dirección",
          "fecha_estimada": "Fecha estimada", "urgente": "Urgente"}
NO_QUISO = "El cliente no ha aceptado el presupuesto"


def euros(n):
    """1234.5 -> «1.234,50 €»."""
    return f"{float(n):,.2f}".translate(str.maketrans(",.", ".,")) + " €"


class ErrorOrden(Exception):
    """`clave` la entiende el panel (por ejemplo, para preguntar); `mensaje` es lo que se lee."""
    def __init__(self, mensaje, codigo=409, clave=None, **extra):
        super().__init__(mensaje)
        self.codigo, self.datos = codigo, {"error": clave or mensaje, "mensaje": mensaje, **extra}


def en_turno(rep_id, tarea):
    """Un cambio detrás de otro, también con la misma orden abierta en dos pestañas. Si algo falla, no se guarda nada."""
    from app.base_datos import ErrorBase, cerrojo
    db.session.rollback()
    try:
        with cerrojo(db.engine.url.render_as_string(hide_password=False), 15):
            db.session.expire_all()
            r = Reparacion.query.get_or_404(rep_id)
            try:
                salida = tarea(r)
                db.session.commit()
                return salida
            except BaseException:
                db.session.rollback()
                raise
    except ErrorBase:
        raise ErrorOrden("Se está guardando otro cambio: inténtalo en un momento", 503) from None


# ---------- Leer ----------

def tipo(r):
    return "domicilio" if r.tipo_trabajo == "domicilio" else "taller"


def entregada(r):
    return r.estado_actual in ENTREGADOS


def cerrada(r):
    """Ya no hay nada que hacer con el equipo. Un servicio a domicilio no realizado no deja nada por recoger."""
    return entregada(r) or (r.estado_actual == "no_reparable" and tipo(r) == "domicilio")


def por_recoger(r):
    return tipo(r) == "taller" and r.estado_actual in ("listo", "no_reparable")


def resultado(r):
    """Las órdenes anteriores a enero de 2027 no lo llevan apuntado: se deduce, sin cambiarlas."""
    if r.resultado:
        return r.resultado
    if r.estado_actual == "no_reparable":
        return "sin_arreglo"
    if entregada(r):
        return "sin_arreglo" if r.motivo_no_reparable and not r.fecha_fin_garantia else "reparado"
    return None


def cobrado(r):
    return sum((Decimal(str(m.monto)) for m in r.movimientos if m.tipo == "ingreso"), Decimal("0"))


def total(r):
    """Lo que hay que cobrar, o None si no se ha apuntado ningún precio."""
    if r.importe_acordado is not None:
        return Decimal(str(r.importe_acordado))
    if resultado(r) in ("sin_arreglo", "rechazado"):
        return Decimal("0")  # el presupuesto era por repararlo
    if r.presupuesto_importe is not None and r.presupuesto_estado != "rechazado":
        return Decimal(str(r.presupuesto_importe))
    return None


def pago(r):
    suyo, hay = total(r), cobrado(r)
    if r.sin_cargo and hay <= 0:
        estado, falta = "sin_cargo", Decimal("0")
    elif suyo is None:
        estado, falta = ("pagado", Decimal("0")) if hay > 0 else ("pendiente", None)
    elif hay >= suyo:
        estado, falta = "pagado" if hay > 0 else "sin_cargo", Decimal("0")
    else:
        estado, falta = "pendiente", suyo - hay
    return {"estado": estado, "total": float(suyo) if suyo is not None else None, "cobrado": float(hay),
            "falta": float(falta) if falta is not None else None,
            "motivo": SIN_CARGO.get(r.sin_cargo) if estado == "sin_cargo" else None}


def sin_cobrar(r):
    return entregada(r) and pago(r)["estado"] == "pendiente"


def historial(r):
    try:
        v = json.loads(r.historial or "[]")
    except ValueError:
        return []
    return v if isinstance(v, list) else []


def apuntar(r, que, texto, motivo=None, antes=None):
    linea = {"fecha": datetime.utcnow().isoformat() + "Z", "que": que, "texto": texto}
    if motivo:
        linea["motivo"] = motivo
    if antes:
        linea["antes"] = antes
    r.historial = json.dumps(historial(r) + [linea], ensure_ascii=False)


def leer_motivo(data, para):
    motivo = str(data.get("motivo") or "").strip()[:300]
    if not motivo:
        raise ErrorOrden(f"Escribe el motivo para {para}", 400, "falta_motivo")
    return motivo


def exigir_abierta(r, que):
    if entregada(r):
        raise ErrorOrden(f"La orden {r.numero_orden} ya está entregada: {que}. Si la entrega fue un error, usa «Deshacer entrega».")


# ---------- Mover ----------

def _parar_reloj(r):
    SesionTrabajo.query.filter_by(reparacion_id=r.id, fin=None).update({"fin": datetime.utcnow()}, synchronize_session=False)


def _sin_reparar(r, como, motivo):
    r.marcar_no_reparable(motivo)
    r.resultado, r.fecha_listo = como, datetime.utcnow()
    _parar_reloj(r)


def volver_a_abrir(r):
    """De «sin reparar» al taller otra vez."""
    r.resultado = r.motivo_no_reparable = r.fecha_listo = None
    r.estado_actual = "contratado" if tipo(r) == "domicilio" else "diagnostico"


def al_rechazar(r):
    """El cliente dice que no antes de empezar: a recoger sin reparar. Con el trabajo empezado lo decides tú."""
    if r.estado_actual in ("recibido", "diagnostico", "contratado"):
        _sin_reparar(r, "rechazado", NO_QUISO)


def al_aceptar(r):
    if r.estado_actual == "no_reparable" and r.resultado == "rechazado":
        volver_a_abrir(r)  # lo ha pensado mejor
    r.estado_actual = {"diagnostico": "reparacion", "contratado": "en_proceso"}.get(r.estado_actual, r.estado_actual)


def _revisar_cobro(r, data):
    """Entregar sin haber cobrado todo solo se puede diciendo por qué."""
    p, como = pago(r), data.get("cobro")
    if como not in (None, "", "pendiente", "sin_cargo"):
        raise ErrorOrden("No entiendo cómo queda el cobro", 400)
    if p["estado"] != "pendiente" and not (como == "pendiente" and p["cobrado"] <= 0):  # puede deber solo el diagnóstico
        if p["cobrado"] <= 0 and not r.sin_cargo and resultado(r) in ("sin_arreglo", "rechazado"):
            r.sin_cargo = resultado(r)
        return
    if como == "sin_cargo":
        if data.get("sin_cargo") not in SIN_CARGO:
            raise ErrorOrden("Elige por qué no se cobra", 400)
        if p["cobrado"] > 0:
            raise ErrorOrden("Ya tiene un cobro: no puede quedar sin cargo. Anula el cobro o entrégalo pendiente de pago.", 400)
        r.sin_cargo = data["sin_cargo"]
    elif como == "pendiente":
        if not p["total"]:
            from app.routes.finanzas import leer_importe
            importe, error = leer_importe(data.get("importe") or 0)
            if error:
                raise ErrorOrden("Escribe cuánto tiene que pagar", 400, "falta_importe")
            r.importe_acordado = importe
    elif p["cobrado"] <= 0:
        raise ErrorOrden("No hay ningún cobro apuntado. Cobra, o entrega «pendiente de pago» o «sin cargo».", 400, "sin_pago")
    elif not data.get("confirmar_pago_parcial"):
        raise ErrorOrden(f"Solo se han cobrado {euros(p['cobrado'])} de {euros(p['total'])}. ¿Confirmas la entrega de todos modos?", 409, "pago_parcial",
                         total_pagado=p["cobrado"], importe_total=p["total"], requiere_confirmacion=True)


def mover(r, nuevo, data):
    """Devuelve False si la orden ya estaba ahí (pulsar dos veces no entrega dos veces ni alarga la garantía) y «atras» si retrocede."""
    pasos, actual = PASOS[tipo(r)], r.estado_actual
    if nuevo not in pasos and nuevo != "no_reparable":
        raise ErrorOrden("Ese estado no existe para esta orden", 400)
    if nuevo == actual:
        return False
    exigir_abierta(r, "no cambia de estado")
    if nuevo == "no_reparable":
        motivo = str(data.get("motivo") or "").strip()
        if not motivo:
            raise ErrorOrden("Indica el motivo de no reparable", 400)
        _sin_reparar(r, "rechazado" if data.get("resultado") == "rechazado" else "sin_arreglo", motivo)
        return True
    if actual == "no_reparable":
        if nuevo == "entregado":  # se lo lleva sin reparar
            r.resultado = resultado(r)
            _revisar_cobro(r, data)
            r.marcar_entregada(con_garantia=False)
            r.fecha_fin_garantia = None
            return True
        inicio = "contratado" if tipo(r) == "domicilio" else "diagnostico"
        if nuevo != inicio:
            raise ErrorOrden("Para seguir con ella, vuelve a abrirla en " + f"«{NOMBRES[inicio]}»")
        apuntar(r, "reabrir", "Vuelve al taller: sí se va a reparar", antes={"Motivo": r.motivo_no_reparable})
        volver_a_abrir(r)
        return "atras"
    i, j = pasos.index(actual), pasos.index(nuevo)
    if abs(i - j) != 1:
        raise ErrorOrden(f"De «{NOMBRES[actual]}» no se pasa directamente a «{NOMBRES[nuevo]}». El siguiente paso es «{NOMBRES[pasos[i + 1]]}».")
    if nuevo in ("reparacion", "en_proceso") and j > i and r.presupuesto_importe is not None:
        if r.presupuesto_estado == "rechazado":
            raise ErrorOrden("El cliente ha rechazado el presupuesto. Si ha cambiado de idea, pulsa «Me ha dicho que sí» en el presupuesto.", 409, "presupuesto_rechazado")
        if r.presupuesto_estado == "pendiente" and not data.get("sin_contestar"):
            raise ErrorOrden("El cliente todavía no ha contestado al presupuesto. ¿Empezar de todos modos?", 409, "presupuesto_sin_contestar",
                             requiere_confirmacion=True)
    if nuevo == "entregado":
        _revisar_cobro(r, data)
        r.marcar_entregada()
    elif nuevo == "completado":
        r.marcar_completada()
    else:
        r.estado_actual = nuevo
        r.fecha_listo = datetime.utcnow() if nuevo == "listo" else None
    if nuevo in ENTREGADOS:
        r.resultado = "reparado"
        _parar_reloj(r)
    return True if j > i else "atras"


def deshacer_entrega(r, data):
    motivo = leer_motivo(data, "deshacer la entrega")
    if not entregada(r):
        raise ErrorOrden("Esta orden no está entregada")
    hija = Reparacion.query.filter_by(garantia_de_id=r.id).first()
    if hija:
        raise ErrorOrden(f"No se puede: el equipo ya volvió por garantía con la orden {hija.numero_orden}")
    dia = lambda f: f.strftime("%d/%m/%Y") if f else "—"  # noqa: E731
    apuntar(r, "deshacer", "Entrega deshecha", motivo,
            {"Entregado el": dia(r.fecha_entrega), "Garantía hasta": dia(r.fecha_fin_garantia), **({"Sin cargo": SIN_CARGO.get(r.sin_cargo)} if r.sin_cargo else {}),
             **({"Pendiente de pago": f"{euros(r.importe_acordado)}"} if r.importe_acordado is not None else {})})
    como = resultado(r)
    r.fecha_entrega = r.fecha_fin_garantia = r.sin_cargo = r.importe_acordado = None
    if tipo(r) == "domicilio":
        r.estado_actual, r.resultado = "en_proceso", None
    elif como == "reparado":
        r.estado_actual, r.resultado = "listo", None
        r.fecha_listo = r.fecha_listo or datetime.utcnow()
    else:
        r.estado_actual, r.resultado = "no_reparable", como


def no_se_cobra(r, data):
    """Una orden ya cerrada que no se va a cobrar. Si luego le apuntas un cobro, cuenta el cobro."""
    if not entregada(r) or pago(r)["estado"] != "pendiente" or cobrado(r) > 0:
        raise ErrorOrden("Solo se marca «sin cargo» una orden entregada y sin ningún cobro")
    if data.get("sin_cargo") not in SIN_CARGO:
        raise ErrorOrden("Elige por qué no se cobra", 400)
    r.sin_cargo = data["sin_cargo"]
    apuntar(r, "sin_cargo", "No se cobra: " + SIN_CARGO[r.sin_cargo])


def de_palabra(r, aceptado):
    """El cliente contesta en persona o por teléfono. Sin firma no hay prueba de él: queda apuntado que lo dijiste tú."""
    exigir_abierta(r, "el presupuesto no cambia")
    if r.presupuesto_importe is None:
        raise ErrorOrden("Esta orden no tiene presupuesto", 400)
    nuevo = "aceptado" if aceptado else "rechazado"
    if r.presupuesto_estado == nuevo:
        return
    if r.presupuesto_estado == "aceptado":
        raise ErrorOrden("El cliente ya aceptó este presupuesto. Si ya no lo quiere, márcala como «El cliente no quiere repararlo».")
    r.presupuesto_estado = nuevo
    apuntar(r, "presupuesto", f"Presupuesto de {euros(r.presupuesto_importe)} {nuevo} de palabra")
    (al_aceptar if aceptado else al_rechazar)(r)


def vuelve_por_garantia(r, data):
    """Una orden nueva unida a la anterior, que no se toca. Devuelve (orden, es_nueva)."""
    if not entregada(r) or resultado(r) != "reparado":
        raise ErrorOrden("Solo vuelve por garantía lo que se entregó reparado")
    abierta = next((h for h in Reparacion.query.filter_by(garantia_de_id=r.id).all() if not cerrada(h)), None)
    if abierta:
        return abierta, False
    problema = str(data.get("problema") or "").strip()[:5000]
    if not problema:
        raise ErrorOrden("Escribe qué le pasa ahora al equipo", 400)
    if (not r.fecha_fin_garantia or r.fecha_fin_garantia < datetime.utcnow()) and not data.get("confirmar"):
        raise ErrorOrden("La garantía de esta reparación ya ha terminado. ¿Abrirla como garantía de todos modos?", 409, "garantia_terminada",
                         requiere_confirmacion=True)
    from app.routes.reparaciones import generar_numero_orden
    n = Reparacion(numero_orden=generar_numero_orden(), garantia_de_id=r.id, problema_reportado=problema,
                   estado_actual=PASOS[tipo(r)][0],
                   **{c: getattr(r, c) for c in ("cliente_id", "equipo", "marca", "modelo", "tipo_trabajo", "categoria", "direccion_servicio", "tecnico")})
    db.session.add(n)
    db.session.flush()
    return n, True


def corregir(r, antes, data):
    """Después de entregar, un dato se corrige diciendo por qué. `antes` es lo que ponía en los campos que cambian."""
    if antes and entregada(r):
        apuntar(r, "corregir", "Dato corregido: " + ", ".join(CAMPOS[c] for c in antes), leer_motivo(data, "corregir un dato ya entregado"),
                {CAMPOS[c]: _texto(v) for c, v in antes.items()})


def _texto(v):
    if isinstance(v, datetime):
        return v.strftime("%d/%m/%Y")
    if isinstance(v, bool):
        return "sí" if v else "no"
    return str(v) if v not in (None, "") else "(vacío)"


def enlaces(r):
    """De qué orden viene y cuáles han salido de ella por garantía."""
    corta = lambda x: {"id": x.id, "numero_orden": x.numero_orden, "estado_actual": x.estado_actual}  # noqa: E731
    madre = db.session.get(Reparacion, r.garantia_de_id) if r.garantia_de_id else None
    return {"garantia_de": corta(madre) if madre else None,
            "garantias": [corta(x) for x in Reparacion.query.filter_by(garantia_de_id=r.id).order_by(Reparacion.id)]}


def recuento(consulta):
    """Cada orden en un solo grupo, así suman el total."""
    c = {"total": 0, "en_curso": 0, "por_recoger": 0, "entregadas": 0, "no_reparables": 0, "rechazadas": 0}
    for r in consulta:
        c["total"] += 1
        if cerrada(r):
            c[{"reparado": "entregadas", "rechazado": "rechazadas"}.get(resultado(r), "no_reparables")] += 1
        else:
            c["en_curso"] += 1
            c["por_recoger"] += por_recoger(r)
    return c

