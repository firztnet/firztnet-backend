"""Firztnet Central — mejoras:
 · 3 clientes en riesgo   · 4 recordatorio de cobro
 · 6 copias de seguridad vigiladas   · 7 respuestas rápidas para «Ayuda a clientes»
Las rutas van en el mismo blueprint que el resto de Central (/api/central/...).
"""
import json
import urllib.parse
from datetime import datetime, timedelta

from flask import jsonify, request

from app import cobros, cuotas, db, limiter
from app.models import ConfiguracionNegocio, CopiaSistema, LocalCliente, PeticionAyuda, PlantillaAyuda, Venta
from app.routes.central import NOMBRE_SISTEMA, _json, central_bp, cuota_de_cobro, ingreso_mensual, meses_cuota

VIVOS = ("prueba", "activo")


def _fecha(iso):
    if not iso:
        return None
    try:
        return datetime.fromisoformat(str(iso).replace("Z", "")[:26])
    except ValueError:
        try:
            return datetime.fromisoformat(str(iso)[:10])
        except ValueError:
            return None


def _euros(cents):
    return f"{cents / 100:,.2f} €".replace(",", "X").replace(".", ",").replace("X", ".")


# ====================== 7 · Respuestas rápidas ======================

PLANTILLAS_INICIALES = [
    ("Recibido, lo miramos", "Hola, hemos recibido tu petición y ya lo estamos mirando. Te decimos algo en cuanto lo tengamos."),
    ("Reiniciar la impresora", "Hola, prueba a apagar la impresora, esperar 10 segundos y volver a encenderla. Si sigue sin imprimir, dínoslo y lo vemos a distancia."),
    ("Reiniciar el aparato", "Hola, cierra la aplicación del todo, apaga el aparato (tablet o móvil), espera 10 segundos y vuelve a encenderlo. Si sigue igual, avísanos."),
    ("Comprobar internet", "Hola, parece un problema de conexión. Comprueba que el wifi o el router tienen luz y reinícialo (desenchufar 30 segundos). Si sigue igual, llámanos."),
    ("Pasamos a verlo", "Hola, pasamos a verlo en persona. ¿Te viene bien mañana por la mañana? Dinos una hora."),
    ("Solucionado", "Hola, ya está solucionado. Si vuelve a pasar, pídenos ayuda otra vez desde el panel. ¡Gracias!"),
]


def _asegurar_plantillas():
    if PlantillaAyuda.query.count() == 0:
        for i, (titulo, texto) in enumerate(PLANTILLAS_INICIALES):
            db.session.add(PlantillaAyuda(titulo=titulo, texto=texto, orden=i))
        db.session.commit()


@central_bp.get("/plantillas-ayuda")
def listar_plantillas_ayuda():
    _asegurar_plantillas()
    return jsonify([p.to_dict() for p in PlantillaAyuda.query.order_by(PlantillaAyuda.orden, PlantillaAyuda.id).all()])


def _leer_plantilla(data, p=None):
    titulo = (data.get("titulo", p.titulo if p else "") or "").strip()[:80]
    texto = (data.get("texto", p.texto if p else "") or "").strip()[:2000]
    if not titulo or not texto:
        raise ValueError("Escribe un título y el texto")
    return titulo, texto


@central_bp.post("/plantillas-ayuda")
def crear_plantilla_ayuda():
    try:
        titulo, texto = _leer_plantilla(request.get_json(silent=True) or {})
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    ultimo = db.session.query(db.func.max(PlantillaAyuda.orden)).scalar() or 0
    p = PlantillaAyuda(titulo=titulo, texto=texto, orden=ultimo + 1)
    db.session.add(p)
    db.session.commit()
    return jsonify(p.to_dict()), 201


@central_bp.patch("/plantillas-ayuda/<int:pid>")
def editar_plantilla_ayuda(pid):
    p = PlantillaAyuda.query.get_or_404(pid)
    try:
        p.titulo, p.texto = _leer_plantilla(request.get_json(silent=True) or {}, p)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    db.session.commit()
    return jsonify(p.to_dict())


@central_bp.delete("/plantillas-ayuda/<int:pid>")
def borrar_plantilla_ayuda(pid):
    db.session.delete(PlantillaAyuda.query.get_or_404(pid))
    db.session.commit()
    return jsonify({"ok": True})


@central_bp.get("/ayuda-estadisticas")
def estadisticas_ayuda():
    """Cuánto tardas en responder y en resolver (últimos 90 días)."""
    desde = datetime.utcnow() - timedelta(days=90)
    lista = PeticionAyuda.query.filter(PeticionAyuda.fecha >= desde).all()
    resp = [(p.respuesta_fecha - p.fecha).total_seconds() / 60 for p in lista if p.respuesta_fecha]
    resu = [(p.fecha_resuelta - p.fecha).total_seconds() / 3600 for p in lista if p.fecha_resuelta]
    return jsonify({
        "total_90d": len(lista),
        "respuesta_media_min": round(sum(resp) / len(resp)) if resp else None,
        "resolucion_media_h": round(sum(resu) / len(resu), 1) if resu else None,
        "resueltas": len(resu),
    })


# ====================== 3 · Clientes en riesgo ======================

def motivos_riesgo(l, ahora=None):
    """Por qué podrías perder a este cliente. Devuelve [(texto, 'alto'|'medio')]."""
    ahora = ahora or datetime.utcnow()
    uso = _json(l.uso_json, None) or {}
    alta = _fecha(l.alta)
    antiguedad = (ahora - alta).days if alta else 999
    motivos = []
    # Uso del sistema (no aplica a Reciclaje: allí el cliente solo tiene una web)
    if l.sistema != "reciclaje":
        ultimo = _fecha(l.ultimo_uso)
        if not ultimo and antiguedad >= 7:
            motivos.append(("No ha usado nunca el sistema", "alto"))
        elif ultimo and (ahora - ultimo).days >= 7:
            dias = (ahora - ultimo).days
            motivos.append((f"Lleva {dias} días sin usar el sistema", "alto" if dias >= 14 else "medio"))
    if uso.get("titular_sin_estrenar") and antiguedad >= 3:
        motivos.append(("El titular nunca ha entrado con su clave", "medio"))
    if l.sistema in ("hosteleria", "peluquerias") and uso.get("tickets_mes") == 0 and ahora.day >= 10 and antiguedad >= 30:
        motivos.append(("No ha cobrado nada este mes", "alto"))
    if cuotas.tramo(l) == "vencido":
        motivos.append(("Tiene la cuota vencida", "alto"))
    # Visitas de su web: últimas 2 semanas frente a las 2 anteriores
    visitas = _json(l.visitas_json, [])
    if visitas:
        hoy = ahora.date()
        recientes = anteriores = 0
        for v in visitas:
            try:
                d = datetime.fromisoformat(str(v.get("date"))[:10]).date()
            except ValueError:
                continue
            dias = (hoy - d).days
            if 0 <= dias < 14:
                recientes += int(v.get("visits") or 0)
            elif 14 <= dias < 28:
                anteriores += int(v.get("visits") or 0)
        if anteriores >= 10 and recientes <= anteriores * 0.5:
            motivos.append((f"Sus visitas han bajado un {round(100 - recientes * 100 / anteriores)} % en dos semanas", "medio"))
    # Muchas peticiones de ayuda seguidas: puede estar harto
    if l.direccion_web:
        n = PeticionAyuda.query.filter(PeticionAyuda.sistema == l.sistema, PeticionAyuda.cliente_ref.like(f"{l.direccion_web}#%"),
                                       PeticionAyuda.fecha >= ahora - timedelta(days=30)).count()
        if n >= 3:
            motivos.append((f"Ha pedido ayuda {n} veces en 30 días", "medio"))
    return motivos


def clientes_en_riesgo():
    ahora = datetime.utcnow()
    lista = []
    for l in LocalCliente.query.filter(LocalCliente.estado.in_(VIVOS)).all():
        if cuotas.de_prueba(l) or (l.riesgo_pospuesto_hasta and l.riesgo_pospuesto_hasta > ahora):
            continue
        motivos = motivos_riesgo(l, ahora)
        if not motivos:
            continue
        nivel = "alto" if any(n == "alto" for _, n in motivos) else "medio"
        lista.append({
            "id": l.id, "nombre": l.nombre, "sistema": l.sistema, "estado": l.estado, "dias": l.dias,
            "contacto_nombre": l.contacto_nombre, "contacto_telefono": l.contacto_telefono, "contacto_email": l.contacto_email,
            "ingreso_mes_cents": ingreso_mensual(l), "nivel": nivel, "motivos": [m for m, _ in motivos],
        })
    lista.sort(key=lambda c: (c["nivel"] != "alto", -c["ingreso_mes_cents"]))
    return lista


@central_bp.get("/riesgo")
def ver_riesgo():
    return jsonify(clientes_en_riesgo())


@central_bp.post("/riesgo/<int:local_id>/contactado")
def riesgo_contactado(local_id):
    """«Ya le he llamado»: deja de salir en riesgo durante unos días."""
    l = LocalCliente.query.get_or_404(local_id)
    dias = (request.get_json(silent=True) or {}).get("dias", 14)
    dias = dias if isinstance(dias, int) and 1 <= dias <= 90 else 14
    l.riesgo_pospuesto_hasta = datetime.utcnow() + timedelta(days=dias)
    db.session.commit()
    return jsonify({"ok": True, "hasta": l.riesgo_pospuesto_hasta.isoformat() + "Z"})


# ====================== 4 · Recordatorio de cobro ======================

def _texto_recordatorio(l, importe_cents):
    conf = ConfiguracionNegocio.query.first()
    nombre = (l.contacto_nombre or "").split(",")[0].split(" ")[0]
    hola = f"Hola {nombre}," if nombre else "Hola,"
    from app.horario import leer_fecha
    tramo = cuotas.tramo(l) or ("vencido" if l.renovacion_vencida else "proximo")
    dia = leer_fecha(l.renueva)
    fecha = dia.strftime("%d/%m/%Y") if dia else ""
    sistema = NOMBRE_SISTEMA.get(l.sistema, l.sistema)
    hasta = lambda dias: (dia + timedelta(days=dias - 1)).strftime("%d/%m/%Y")  # noqa: E731
    if tramo == "plazo" and dia:
        texto = f"{hola} te escribimos de Firztnet: ya puedes pagar la cuota de tu sistema de {sistema} ({l.nombre}), hasta el {hasta(cuotas.DIAS_PLAZO)}"
    elif tramo == "retraso" and dia:
        texto = f"{hola} te escribimos de Firztnet: está pendiente la cuota de tu sistema de {sistema} ({l.nombre}), del {fecha}. Puedes pagarla hasta el {hasta(cuotas.DIAS_VENCIDO)}"
    elif tramo != "proximo":
        texto = f"{hola} te escribimos de Firztnet: la cuota de tu sistema de {sistema} ({l.nombre}) venció el {fecha}"
    else:
        texto = f"{hola} te escribimos de Firztnet para recordarte que el {fecha} se renueva la cuota de tu sistema de {sistema} ({l.nombre})"
    if importe_cents:
        n = cuotas.cuotas_debidas(l)
        texto += f". Son {n} cuotas: {_euros(importe_cents * n)} en total" if n > 1 else f": {_euros(importe_cents)}"
    texto += "."
    if conf and conf.telefono_bizum:
        texto += f" Puedes pagarla por Bizum al {conf.telefono_bizum}."
    texto += " Si ya la has pagado, olvida este mensaje. ¡Gracias!"
    return texto


def proximos_cobros(dias=30):
    from app.horario import leer_fecha
    lista = []
    for l in LocalCliente.query.filter(LocalCliente.estado == "activo").all():
        if cuotas.de_prueba(l) or not leer_fecha(l.renueva) or l.dias is None or l.dias > dias:
            continue
        importe = cuota_de_cobro(l)
        texto = _texto_recordatorio(l, importe)
        telefono = "".join(ch for ch in (l.contacto_telefono or "") if ch.isdigit())
        if len(telefono) == 9:
            telefono = "34" + telefono
        lista.append({
            "id": l.id, "nombre": l.nombre, "sistema": l.sistema, "renueva": l.renueva, "dias": l.dias,
            "vencida": cuotas.tramo(l) == "vencido", "tramo": cuotas.tramo(l), "cuotas_debidas": cuotas.cuotas_debidas(l),
            "importe_cents": importe, "meses_cuota": meses_cuota(l),
            "contacto_nombre": l.contacto_nombre, "contacto_email": l.contacto_email, "contacto_telefono": l.contacto_telefono,
            "texto": texto, "whatsapp": f"https://wa.me/{telefono}?text={urllib.parse.quote(texto)}" if len(telefono) >= 11 else None,
        })
    lista.sort(key=lambda c: c["dias"])
    return lista


@central_bp.get("/cobros")
def ver_cobros():
    return jsonify(proximos_cobros())


def _grupo_cobro(l):
    """En qué apartado de Cobros sale cada cliente (los de baja y los de prueba no salen)."""
    from app.horario import leer_fecha
    if l.estado == "baja" or cuotas.de_prueba(l):
        return None
    if l.estado == "suspendido":
        return "deben"
    if l.estado in ("prueba", "prueba_vencida"):
        return "prueba"
    if l.estado != "activo":
        return "sin_fecha"
    tramo = cuotas.tramo(l)
    if tramo in cuotas.TRAMOS_DEBE:
        return "deben" if tramo == "vencido" else tramo
    if not leer_fecha(l.renueva) or l.dias is None:
        return "sin_fecha"
    return "proximos" if l.dias <= 30 else "al_dia"


def _pagos_por_cliente():
    """Los pagos sin confirmar de cada cliente y el último cobro que le apuntaste (para no apuntarlo dos veces)."""
    from app.models import OperacionCobro
    pagos, ultimos = {}, {}
    for o in OperacionCobro.query.filter(OperacionCobro.estado.in_(cobros.ABIERTOS)).order_by(OperacionCobro.id).all():
        pagos.setdefault(o.local_id, []).append(o)
    for v in Venta.query.filter(Venta.local_id.isnot(None), Venta.cobrado.is_(True), Venta.anulada_en.is_(None)).order_by(Venta.fecha, Venta.id).all():
        ultimos[v.local_id] = {"fecha": v.fecha.isoformat(), "importe_cents": round((v.importe or 0) * 100)}
    return pagos, ultimos


def _pendiente_antiguo(pagos):
    """El pago sin confirmar más antiguo, como lo espera el panel anterior."""
    if not pagos:
        return None
    o = pagos[0]
    return {"cuotas": o.cuotas, "importe": o.importe_cents / 100, "metodo": o.metodo, "fecha": o.fecha.isoformat(), "motivo": o.motivo}


@central_bp.get("/cobros/todos")
def cobros_todos():
    """Todos los clientes que pagan o van a pagar, por apartados: los que deben, los próximos 30 días,
    los que están al día, los que están en prueba y los que no tienen fecha de renovación."""
    from app.horario import leer_fecha
    from app.horario import hoy_madrid
    hoy = hoy_madrid()
    cobros.poner_en_orden()
    pagos, ultimos = _pagos_por_cliente()
    clientes = []
    for l in LocalCliente.query.all():
        grupo = _grupo_cobro(l)
        if not grupo:
            continue
        importe = cuota_de_cobro(l)
        texto = whatsapp = None
        if grupo in ("deben", "retraso", "plazo", "proximos") and leer_fecha(l.renueva):
            texto = _texto_recordatorio(l, importe)
            telefono = "".join(ch for ch in (l.contacto_telefono or "") if ch.isdigit())
            if len(telefono) == 9:
                telefono = "34" + telefono
            if len(telefono) >= 11:
                whatsapp = f"https://wa.me/{telefono}?text={urllib.parse.quote(texto)}"
        clientes.append({
            "id": l.id, "nombre": l.nombre, "sistema": l.sistema, "estado": l.estado, "grupo": grupo,
            "renueva": l.renueva, "dias": l.dias, "prueba_hasta": l.prueba_hasta, "motivo_suspension": l.motivo_suspension,
            "vencida": grupo == "deben" and l.estado != "suspendido", "importe_cents": importe,
            "contacto_nombre": l.contacto_nombre, "contacto_email": l.contacto_email, "contacto_telefono": l.contacto_telefono,
            "texto": texto, "whatsapp": whatsapp, "pago_sin_aplicar": _pendiente_antiguo(pagos.get(l.id)),
            "pagos": [cobros.a_dict(o) for o in pagos.get(l.id, [])], "ultimo_cobro": ultimos.get(l.id),
            "importe_mes_cents": ingreso_mensual(l), "meses_cuota": meses_cuota(l),
            "tramo": cuotas.tramo(l), "cuotas_debidas": cuotas.cuotas_debidas(l), "clase": l.clase, "dia_pago": l.dia_pago,
            "primer_pago": cuotas.primer_pago(ingreso_mensual(l), l.dia_pago or 1, hoy) if l.sistema == "pos" and grupo == "prueba" and ingreso_mensual(l) > 0 else None,
            "fecha_mala": l.renueva if l.renueva and not leer_fecha(l.renueva) else None,  # su sistema manda una fecha que no se entiende
        })
    clientes.sort(key=lambda c: (c["dias"] is None, c["dias"] if c["dias"] is not None else 0, (c["nombre"] or "").lower()))
    deben = [c for c in clientes if c["grupo"] == "deben"]
    proximos = [c for c in clientes if c["grupo"] == "proximos"]
    en_curso = [c for c in clientes if c["grupo"] in ("plazo", "retraso")]
    locales = LocalCliente.query.all()
    return jsonify({
        "clientes": clientes,
        "resumen": {
            "total_mes_cents": sum(c["importe_mes_cents"] for c in clientes if c["estado"] == "activo"),
            "por_cobrar_cents": sum(c["importe_cents"] * c["cuotas_debidas"] for c in deben + en_curso) + sum(c["importe_cents"] for c in proximos),
            "deben": len(deben), "proximos": len(proximos), "en_curso": len(en_curso), **cuotas.cifras(locales, hoy),
            "de_prueba": sum(1 for l in locales if cuotas.de_prueba(l) and l.estado != "baja"),
        },
    })


# Dónde está cada sistema, para avisarle de un cobro (se puede cambiar con SISTEMAS_URLS: «hosteleria=https://...;...»)
URLS_SISTEMAS = {
    "hosteleria": "https://hosteleria.firztnet.es", "peluquerias": "https://peluquerias.firztnet.es",
    "logistica": "https://logistica.firztnet.es", "reciclaje": "https://admin.reciclar.firztnet.es",
    "reformas": "https://reformas.firztnet.es", "finanzas": "https://finanzas.firztnet.es",
    "talleres": "https://talleres.firztnet.es", "parking": "https://parking.firztnet.es", "viajes": "https://viajes.firztnet.es",
}
RUTA_PAGO = {"logistica": "/central/pago"}  # el resto: /api/central/pago


def _url_sistema(sistema):
    import os
    for parte in os.environ.get("SISTEMAS_URLS", "").replace(",", ";").split(";"):
        if "=" in parte and parte.split("=", 1)[0].strip().lower() == sistema:
            return parte.split("=", 1)[1].strip().rstrip("/")
    return URLS_SISTEMAS.get(sistema)


def _pago_tienda_pos(l, num_cuotas, desde=None, dia=None):
    """El Punto de venta vive aquí mismo, en Central: la cuota de la tienda avanza los meses pagados.
    No confirma: se guarda a la vez que la venta y la operación. La tienda recibe la licencia renovada en su próxima
    conexión (cada 10 minutos) y se le quita el aviso."""
    from app.horario import hoy_madrid
    from app.models import PosTienda
    from app.routes.pos import adelantar_tienda, sincronizar_ficha
    t = PosTienda.query.filter_by(slug=l.slug).first()
    if not t or t.estado == "baja":
        return False, "Esa tienda no existe o está dada de baja"
    if t.modo != "cuota":
        return False, "Esta tienda tiene licencia de pago único, no cuota: no hay renovación que adelantar"
    hoy = hoy_madrid()
    t.pagado_hasta = adelantar_tienda(t, l, num_cuotas, hoy, desde, dia)
    if t.estado == "prueba":
        t.estado = "activa"
    sincronizar_ficha(t)
    return True, t.pagado_hasta.isoformat()


def _respuesta_cobro(op, repetido=False):
    """Cómo ha quedado un cobro. Los primeros campos son los de siempre: el panel anterior sigue funcionando."""
    ok = op.estado == "aplicado"
    motivo = None if ok else (op.motivo or "Se está mandando a su sistema")
    return {"ok": True, "venta_id": op.venta_id, "sistema_actualizado": ok, "reactivado": bool(getattr(op, "_reactivado", False)),
            "renueva": op.renueva if ok else None, "motivo": motivo, "estado": op.estado, "referencia": op.referencia,
            "operacion": cobros.a_dict(op), **({"repetido": True} if repetido else {})}


@central_bp.errorhandler(cobros.ErrorCobro)
def _error_de_cobro(e):
    return jsonify({"error": str(e)}), e.codigo


@central_bp.get("/pagos")
def ver_pagos():
    """Los pagos sin confirmar, los últimos y lo que no cuadra con cada sistema."""
    from app.models import OperacionCobro
    cobros.poner_en_orden()
    abiertos = OperacionCobro.query.filter(OperacionCobro.estado.in_(cobros.ABIERTOS)).order_by(OperacionCobro.id).all()
    ultimos = OperacionCobro.query.filter(OperacionCobro.estado.notin_(cobros.ABIERTOS)).order_by(OperacionCobro.id.desc()).limit(30).all()
    return jsonify({"abiertos": [cobros.a_dict(o, True) for o in abiertos], "ultimos": [cobros.a_dict(o) for o in ultimos],
                    "diferencias": cobros.diferencias()})


@central_bp.post("/pagos/<int:op_id>/<accion>")
@limiter.limit("30 per minute")
def mover_pago(op_id, accion):
    """enviar (se sabe que no está) · consultar (que conteste su sistema) · aplicado / no-esta (lo que has visto en su panel)."""
    hacer = {"enviar": lambda: cobros.reenviar(op_id), "consultar": lambda: cobros.consultar(op_id),
             "aplicado": lambda: cobros.decidir(op_id, "aplicado"), "no-esta": lambda: cobros.decidir(op_id, "no_esta")}.get(accion)
    if not hacer:
        return jsonify({"error": "Esa acción no existe"}), 404
    return jsonify(_respuesta_cobro(hacer()))


@central_bp.post("/cobros/<int:local_id>/aplicar")
def aplicar_cobro(local_id):
    """El botón «Aplicar el pago» del panel anterior. Un pago del que no se sabe si llegó no se manda otra vez a ciegas."""
    l = LocalCliente.query.get_or_404(local_id)
    cobros.poner_en_orden()
    pendientes = cobros.abiertas(l)
    if not pendientes:
        return jsonify({"error": "Este cliente no tiene ningún pago pendiente de aplicar"}), 400
    op = pendientes[0]
    op = cobros.consultar(op.id) if op.estado == "revision" else cobros.reenviar(op.id)
    if op.estado != "aplicado":
        return jsonify({"ok": False, "error": op.motivo}), 502
    return jsonify({"ok": True, "renueva": op.renueva, "reactivado": bool(getattr(op, "_reactivado", False))})


@central_bp.post("/cobros/<int:local_id>/descartar-pendiente")
def descartar_pago_pendiente(local_id):
    """El botón «Ya lo arreglé» del panel anterior: el pago más antiguo queda como aplicado a mano."""
    l = LocalCliente.query.get_or_404(local_id)
    cobros.poner_en_orden()
    for op in cobros.abiertas(l)[:1]:
        cobros.decidir(op.id, "aplicado")
    return jsonify({"ok": True})


def leer_desde(data):
    """Cómo se cuenta este pago (solo Punto de venta): desde qué cuota y, en el primero, con qué día de pago."""
    desde, dia = data.get("desde"), data.get("dia_pago")
    return desde if desde in ("atrasos", "este_mes", "dia_pago") else None, dia if isinstance(dia, int) and not isinstance(dia, bool) and 1 <= dia <= 28 else None


def falta_elegir(e):
    """No se ha guardado nada: el panel pregunta y lo manda otra vez."""
    db.session.rollback()
    return jsonify({"error": str(e), "falta_elegir": True, "cuotas_debidas": e.debidas}), 409


@central_bp.post("/cobros/<int:local_id>/registrar")
def registrar_cobro(local_id):
    """Apunta que el cliente te ha pagado: la venta cobrada y la operación se guardan juntas y, después, se manda a su
    sistema para que adelante la renovación. Mandar dos veces el mismo «id_operacion» es un solo cobro."""
    l = LocalCliente.query.get_or_404(local_id)
    data = request.get_json(silent=True) or {}
    try:
        importe = round(float(str(data.get("importe", "")).replace(",", ".")), 2)
        num_cuotas = max(1, min(24, int(data.get("cuotas") or 1)))
    except (ValueError, TypeError, OverflowError):
        return jsonify({"error": "Importe no válido"}), 400
    if not 0 < importe <= 100000:
        return jsonify({"error": "Importe no válido"}), 400
    metodo = str(data.get("metodo") or "").strip()[:40]
    clave = cobros.leer_clave(data.get("id_operacion"))
    cobros.poner_en_orden()
    from app.horario import hoy_madrid
    # Sus datos fiscales, tal como los tiene en su panel (Ajustes → Empresa): la venta queda a nombre de su empresa
    empresa = (_json(l.uso_json, None) or {}).get("empresa") or {}
    razon = str(empresa.get("razon_social") or "").strip()
    nif = str(empresa.get("nif") or "").strip()
    fiscal = (f" · {razon}" if razon and razon != l.nombre else "") + (f" · NIF {nif}" if nif else "")
    hoy = hoy_madrid()
    v = Venta(negocio="firztweb", tipo="sistema", cliente_nombre=(razon or l.nombre)[:150], importe=importe, cobrado=True, fecha=hoy,
              sistema=l.sistema, local_id=l.id,
              descripcion=f"Cuota de {NOMBRE_SISTEMA.get(l.sistema, l.sistema)} · {l.nombre}{fiscal}" + (f" · {num_cuotas} cuota(s)" if num_cuotas > 1 else "") + (f" · {metodo}" if metodo else ""))
    desde, dia = leer_desde(data)
    de_aqui = (lambda ficha: _pago_tienda_pos(ficha, num_cuotas, desde, dia)) if l.sistema == "pos" else None
    try:
        op, nueva = cobros.registrar(local_id, v, clave, num_cuotas, round(importe * 100), metodo, hoy, de_aqui)
    except cuotas.FaltaElegir as e:
        return falta_elegir(e)
    if nueva and op.estado == "enviando":
        op = cobros.enviar(op)
    return jsonify(_respuesta_cobro(op, not nueva)), 201 if nueva else 200


@central_bp.post("/cobros/<int:local_id>/correo")
@limiter.limit("20 per minute")
def recordatorio_por_correo(local_id):
    """Manda el recordatorio de cobro por correo (solo cuando tú pulsas el botón)."""
    import os
    import urllib.error
    import urllib.request
    l = LocalCliente.query.get_or_404(local_id)
    if not l.contacto_email:
        return jsonify({"error": "Este cliente no tiene correo"}), 400
    clave = os.environ.get("RESEND_API_KEY")
    if not clave:
        return jsonify({"error": "Falta configurar RESEND_API_KEY en Railway"}), 400
    remitente = os.environ.get("EMAIL_REMITENTE", "onboarding@resend.dev")
    conf = ConfiguracionNegocio.query.first()
    if cuotas.de_prueba(l):
        return jsonify({"error": "Es un cliente de prueba: no se le escribe"}), 400
    texto = _texto_recordatorio(l, cuota_de_cobro(l))
    cuerpo = {"from": f"Firztnet <{remitente}>", "to": [l.contacto_email], "reply_to": (conf.email if conf and conf.email else "contacto@firztnet.es"),
              "subject": f"Recordatorio de tu cuota de Firztnet · {l.nombre}", "text": texto}
    peticion = urllib.request.Request("https://api.resend.com/emails", data=json.dumps(cuerpo).encode("utf-8"), method="POST",
                                      headers={"Authorization": f"Bearer {clave}", "Content-Type": "application/json", "User-Agent": "Firztnet/1.0 (+https://firztnet.es)"})
    try:
        with urllib.request.urlopen(peticion, timeout=20) as r:
            r.read()
    except urllib.error.HTTPError as e:
        return jsonify({"error": f"Resend respondió {e.code}: {e.read().decode('utf-8', errors='ignore')[:200]}"}), 502
    except Exception as e:  # noqa: BLE001
        return jsonify({"error": str(e)[:200]}), 502
    return jsonify({"ok": True})


def aviso_diario_cobros():
    """Cada mañana: te avisa por Telegram de las cuotas que se renuevan en 3 días o ya vencidas (una vez por renovación)."""
    from app.notificaciones import enviar_telegram
    lineas = []
    for c in proximos_cobros(dias=3):
        l = LocalCliente.query.get(c["id"])
        if l.aviso_cobro == l.renueva:
            continue
        cuando = {"vencido": "VENCIDA", "retraso": "con retraso", "plazo": "ya se puede pagar"}.get(c["tramo"]) or ("hoy" if c["dias"] == 0 else f"en {c['dias']} día(s)")
        lineas.append(f"• {c['nombre']} ({NOMBRE_SISTEMA.get(c['sistema'], c['sistema'])}) — {cuando}" + (f" · {_euros(c['importe_cents'])}" if c["importe_cents"] else ""))
        l.aviso_cobro = l.renueva
    db.session.commit()
    if lineas:
        try:
            enviar_telegram("💶 Cuotas que se renuevan pronto:\n" + "\n".join(lineas) + "\n\nEn Reparaciones → «Cobros» tienes el mensaje preparado para cada uno.")
        except Exception:  # noqa: BLE001
            pass


# ====================== 6 · Copias de seguridad vigiladas ======================

HORAS_MAX_SIN_COPIA = 26


def guardar_copia_sistema(sistema, datos):
    """La plataforma dice cuándo hizo su última copia (o que no hace copias automáticas)."""
    if not isinstance(datos, dict):
        return
    c = CopiaSistema.query.filter_by(sistema=sistema).first() or CopiaSistema(sistema=sistema)
    c.ultima = (str(datos.get("ultima"))[:40] if datos.get("ultima") else None)
    c.sin_copias = bool(datos.get("sin_copias"))
    c.detalle = (str(datos.get("detalle"))[:200] if datos.get("detalle") else None)
    c.recibido = datetime.utcnow()
    db.session.add(c)


def estado_copias():
    ahora = datetime.utcnow()
    lista = []
    for c in CopiaSistema.query.order_by(CopiaSistema.sistema).all():
        ultima = _fecha(c.ultima)
        if c.sin_copias:
            estado = "sin_copias"
        elif not ultima:
            estado = "desconocido"
        else:
            estado = "ok" if (ahora - ultima).total_seconds() / 3600 <= HORAS_MAX_SIN_COPIA else "atrasada"
        # Clientes con cambios posteriores a su última copia de hace más de un día (plataformas con una base por cliente)
        atrasados = []
        for l in LocalCliente.query.filter(LocalCliente.sistema == c.sistema, LocalCliente.estado.in_(VIVOS)).all():
            copia, uso = _fecha(l.ultima_copia), _fecha(l.ultimo_uso)
            if not cuotas.de_prueba(l) and l.ultima_copia is not None and uso and (not copia or (uso - copia).total_seconds() / 3600 > HORAS_MAX_SIN_COPIA):
                atrasados.append(l.nombre)
        if atrasados and estado == "ok":
            estado = "atrasada"
        lista.append({"sistema": c.sistema, "nombre": NOMBRE_SISTEMA.get(c.sistema, c.sistema), "estado": estado,
                      "ultima": c.ultima, "detalle": c.detalle, "clientes_sin_copia": atrasados[:10],
                      "recibido": c.recibido.isoformat() + "Z" if c.recibido else None})
    return lista


@central_bp.get("/copias")
def ver_copias():
    return jsonify(estado_copias())


def aviso_diario_copias():
    """Una vez al día: si algún sistema lleva más de un día sin copia, te avisa por Telegram."""
    from app.notificaciones import enviar_telegram
    hoy = datetime.utcnow().strftime("%Y-%m-%d")
    malas = [c for c in estado_copias() if c["estado"] in ("atrasada",)]
    lineas = []
    for c in malas:
        fila = CopiaSistema.query.filter_by(sistema=c["sistema"]).first()
        if fila and fila.avisado != hoy:
            fila.avisado = hoy
            extra = f" (clientes: {', '.join(c['clientes_sin_copia'][:5])})" if c["clientes_sin_copia"] else ""
            lineas.append(f"• {c['nombre']}: última copia {c['ultima'] or 'desconocida'}{extra}")
    db.session.commit()
    if lineas:
        try:
            enviar_telegram("💾 Copias de seguridad atrasadas (más de un día sin copia):\n" + "\n".join(lineas))
        except Exception:  # noqa: BLE001
            pass


# ---------------- Suspensiones (10/12/2026) ----------------
# Suspender o reactivar a un cliente de tus sistemas desde Central, sin entrar en su panel de
# superadministrador. La orden va a su sistema (/api/central/estado, con la clave de ese sistema);
# allí queda apuntada y su panel de superadministrador la ve igual. Sus datos no se tocan nunca.
SISTEMAS_SUSPENDIBLES = ("hosteleria", "peluquerias", "talleres", "parking", "viajes", "reformas", "logistica", "reciclaje", "pos", "finanzas")
RUTA_ESTADO = {"logistica": "/central/estado"}  # el resto: /api/central/estado


def _estado_tienda_pos(l, accion):
    """El Punto de venta vive aquí mismo, en Central: se cambia la tienda y su licencia firmada pasa a
    «bloqueada» (o vuelve a valer). La tienda lo recibe en su próxima conexión (cada 10 minutos):
    suspendida no puede vender, pero sí consultar y exportar sus datos."""
    from app.horario import hoy_madrid
    from app.models import PosTienda
    from app.routes.pos import ESTADO_CENTRAL, sincronizar_ficha
    t = PosTienda.query.filter_by(slug=l.slug).first()
    if not t or t.estado == "baja":
        return False, "Esa tienda no existe o está dada de baja"
    if accion == "suspender":
        t.estado = "suspendida"
    elif t.estado == "suspendida":
        # Vuelve a como estaba: si era una prueba aún vigente y nunca ha pagado, sigue en prueba
        t.estado = "prueba" if (t.prueba_hasta and t.prueba_hasta >= hoy_madrid() and not t.pagado_hasta) else "activa"
    sincronizar_ficha(t)
    return True, ESTADO_CENTRAL.get(t.estado, t.estado)


def ordenar_estado_al_sistema(l, accion, motivo):
    """Devuelve (True, estado_nuevo) o (False, motivo_del_fallo). Nunca lanza."""
    import requests
    from app.routes.central import _claves
    if l.sistema not in SISTEMAS_SUSPENDIBLES:
        return False, "Ese sistema todavía no se puede suspender desde Central: hazlo en su propio panel"
    if l.sistema == "pos":
        return _estado_tienda_pos(l, accion)
    url, clave = _url_sistema(l.sistema), _claves().get(l.sistema)
    if not url or not clave:
        return False, "Falta la clave de ese sistema en Central"
    try:
        r = requests.post(url + RUTA_ESTADO.get(l.sistema, "/api/central/estado"), timeout=12, json={"slug": l.slug, "accion": accion, "motivo": motivo},
                          headers={"X-Firztnet-Clave": clave, "User-Agent": "FirztnetCentral"})
        datos = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
    except Exception:  # noqa: BLE001
        return False, "No se pudo contactar con su sistema"
    if r.status_code == 404 and not datos:
        return False, "Su sistema aún no tiene la versión que acepta suspensiones desde Central"
    if r.status_code != 200 or not datos.get("estado"):
        return False, (datos.get("error") or f"Su sistema respondió con un error ({r.status_code})")
    return True, datos["estado"]


@central_bp.get("/suspensiones")
def ver_suspensiones():
    from app.models import EventoCliente
    locales = LocalCliente.query.filter(LocalCliente.estado != "baja").order_by(LocalCliente.nombre).all()
    lista = [{
        "id": l.id, "nombre": l.nombre, "sistema": l.sistema, "estado": l.estado, "dias": l.dias, "renueva": l.renueva,
        "renovacion_vencida": bool(l.renovacion_vencida), "motivo_suspension": l.motivo_suspension,
        "importe_cents": ingreso_mensual(l), "se_puede": l.sistema in SISTEMAS_SUSPENDIBLES, "clase": l.clase, "tramo": cuotas.tramo(l),
    } for l in locales]
    nombres = {l.id: (l.nombre, l.sistema) for l in LocalCliente.query.all()}
    eventos = (EventoCliente.query.filter((EventoCliente.tipo == "suspendido") | (EventoCliente.antes == "suspendido"))
               .order_by(EventoCliente.fecha.desc()).limit(20).all())
    historial = [{"fecha": e.fecha.isoformat() + "Z", "tipo": e.tipo, "antes": e.antes,
                  "nombre": nombres.get(e.local_id, ("?", ""))[0], "sistema": nombres.get(e.local_id, ("", ""))[1]} for e in eventos]
    return jsonify({"clientes": lista, "historial": historial, "sistemas": list(SISTEMAS_SUSPENDIBLES)})


@central_bp.post("/suspensiones/<int:local_id>")
@limiter.limit("30 per minute")
def cambiar_suspension(local_id):
    from app.models import EventoCliente
    l = LocalCliente.query.get_or_404(local_id)
    data = request.get_json(silent=True) or {}
    accion = data.get("accion")
    if accion not in ("suspender", "reactivar"):
        return jsonify({"error": "La acción tiene que ser «suspender» o «reactivar»"}), 400
    if accion == "suspender" and config_impago()["parado"]:
        return jsonify({"error": "Has parado todas las suspensiones. Vuelve a permitirlas en Cobros → Suspensión por impago."}), 409
    motivo = " ".join(str(data.get("motivo") or "").split())[:200]
    ok, dato = ordenar_estado_al_sistema(l, accion, motivo)
    if not ok:
        return jsonify({"error": dato}), 502
    antes = l.estado
    l.estado = dato
    l.motivo_suspension = (motivo or "Suspendido desde Firztnet Central") if dato == "suspendido" else None
    l.suspendido_por_impago = False
    if antes != dato:
        db.session.add(EventoCliente(local_id=l.id, tipo=dato, antes=antes))
    db.session.commit()
    return jsonify({"ok": True, "estado": dato})



# ---------------- Eliminar un cliente (13/12/2026) ----------------
# Para clientes de prueba o que se han ido. La orden va a su sistema (/api/central/eliminar, con la clave
# de ese sistema): allí desaparece de su panel de superadministrador y sus datos se guardan aparte en
# «eliminados». Después se quita su ficha de Central. Los cobros ya apuntados en «Ventas» se quedan
# (son tu contabilidad). Si ya está «De baja» (lo eliminaste en su sistema), solo se quita de aquí.
SISTEMAS_ELIMINABLES = ("hosteleria", "peluquerias", "talleres", "parking", "viajes", "reformas", "logistica", "reciclaje", "finanzas")
RUTA_ELIMINAR = {"logistica": "/central/eliminar"}  # el resto: /api/central/eliminar


def _quitar_ficha_de_central(l):
    from app.models import EventoCliente, IncidenciaSistema, InformeMensual, SistemaVigilado
    vigilados = [s.id for s in SistemaVigilado.query.filter_by(local_id=l.id).all()]
    if vigilados:
        IncidenciaSistema.query.filter(IncidenciaSistema.sistema_id.in_(vigilados)).delete(synchronize_session=False)
        SistemaVigilado.query.filter(SistemaVigilado.id.in_(vigilados)).delete(synchronize_session=False)
    EventoCliente.query.filter_by(local_id=l.id).delete()
    InformeMensual.query.filter_by(local_id=l.id).delete()
    cobros.cerrar_de(l)
    db.session.delete(l)
    try:
        from app.routes.central import _foto_del_dia
        db.session.flush()
        _foto_del_dia()
    except Exception:  # noqa: BLE001  (el cuadro de mando se rehace solo con el siguiente parte)
        pass


@central_bp.post("/clientes/<int:local_id>/eliminar")
@limiter.limit("10 per minute")
def eliminar_cliente(local_id):
    import requests
    from app.routes.central import _claves
    l = LocalCliente.query.get_or_404(local_id)
    data = request.get_json(silent=True) or {}
    if str(data.get("confirm") or "").strip().lower() != (l.slug or "").lower():
        return jsonify({"error": f"Para confirmar, escribe exactamente su dirección: «{l.slug}»"}), 400
    nombre = l.nombre
    if l.estado != "baja":
        if l.sistema == "pos":
            return jsonify({"error": "Las tiendas del Punto de venta se eliminan desde la sección «Punto de venta»"}), 400
        if l.sistema not in SISTEMAS_ELIMINABLES:
            return jsonify({"error": "Ese sistema todavía no permite eliminar clientes desde Central: elimínalo en su panel de superadministrador y luego, cuando aquí salga «De baja», quítalo de Central"}), 400
        url, clave = _url_sistema(l.sistema), _claves().get(l.sistema)
        if not url or not clave:
            return jsonify({"error": "Falta la clave de ese sistema en Central"}), 502
        try:
            r = requests.post(url + RUTA_ELIMINAR.get(l.sistema, "/api/central/eliminar"), timeout=20, json={"slug": l.slug, "confirm": l.slug},
                              headers={"X-Firztnet-Clave": clave, "User-Agent": "FirztnetCentral"})
            datos = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
        except Exception:  # noqa: BLE001
            return jsonify({"error": "No se pudo contactar con su sistema: no se ha eliminado nada"}), 502
        if not isinstance(datos, dict):
            datos = {}
        if "error" not in datos and isinstance(datos.get("detail"), str):  # Logística responde con «detail»
            datos["error"] = datos["detail"]
        ya_no_esta = r.status_code == 404 and "no existe" in str(datos.get("error", ""))
        if r.status_code == 404 and not datos:
            return jsonify({"error": "Su sistema aún no tiene la versión que permite eliminar desde Central"}), 502
        if not ya_no_esta and (r.status_code != 200 or not datos.get("eliminado")):
            return jsonify({"error": datos.get("error") or f"Su sistema respondió con un error ({r.status_code}): no se ha eliminado nada"}), 502
    _quitar_ficha_de_central(l)
    db.session.commit()
    return jsonify({"ok": True, "eliminado": nombre})

# ====================== Tablero de clientes: los del taller ======================
# La pantalla «Clientes» de Central pone en columnas por estado a los clientes de tus sistemas
# y, en su pestaña, a los del taller (Reparaciones). Aquí se calcula el estado de cada uno.
ESTADOS_TALLER_CERRADOS = ("entregado", "completado", "no_reparable", "listo")


def _estado_cliente_taller(c, reps, cobrado, contratos_activos, hoy):
    """Devuelve (estado, detalle, importe_pendiente) con este orden de prioridad:
    por cobrar → listo para recoger → en curso → mantenimiento → garantía → al corriente / inactivo."""
    sin_cobrar = [r for r in reps if r.estado_actual in ("entregado", "completado") and cobrado.get(r.id, 0) <= 0]
    if sin_cobrar:
        pendiente = sum(float(r.presupuesto_importe or 0) for r in sin_cobrar if r.presupuesto_estado != "rechazado")
        return "cobrar", f"{len(sin_cobrar)} entregada{'s' if len(sin_cobrar) > 1 else ''} sin cobrar · {sin_cobrar[0].equipo}", round(pendiente, 2)
    listos = [r for r in reps if r.estado_actual == "listo"]
    if listos:
        dias = max(((hoy - r.fecha_listo).days for r in listos if r.fecha_listo), default=0)
        return "listo", f"{listos[0].equipo} · listo hace {dias} d" if dias else f"{listos[0].equipo} · listo hoy", 0
    abiertas = [r for r in reps if r.estado_actual not in ESTADOS_TALLER_CERRADOS]
    if abiertas:
        return "curso", f"{abiertas[0].equipo}" + (f" y {len(abiertas) - 1} más" if len(abiertas) > 1 else ""), 0
    if c.id in contratos_activos:
        return "mant", contratos_activos[c.id], 0
    garantia = [r for r in reps if r.fecha_fin_garantia and r.fecha_fin_garantia >= hoy]
    if garantia:
        dias = min((r.fecha_fin_garantia - hoy).days for r in garantia)
        return "garantia", f"{garantia[0].equipo} · {dias} días de garantía", 0
    fechas = [f for r in reps for f in (r.fecha_entrega, r.fecha_recepcion) if f]
    ultima = max(fechas) if fechas else c.creado_en
    if not ultima or (hoy - ultima).days > 180:
        return "inactivo", f"Sin venir desde {ultima.strftime('%d/%m/%Y')}" if ultima else "Sin reparaciones", 0
    return "corriente", f"Última visita hace {(hoy - ultima).days} d", 0


@central_bp.get("/clientes-taller")
def clientes_taller():
    from sqlalchemy import func
    from app.models import Cliente, ContratoMantenimiento, MovimientoFinanciero, Reparacion
    hoy = datetime.utcnow()
    clientes = Cliente.query.filter(Cliente.es_contacto.isnot(True)).order_by(Cliente.nombre).all()
    reps_de = {}
    for r in Reparacion.query.filter(Reparacion.contrato_id.is_(None)).all():
        reps_de.setdefault(r.cliente_id, []).append(r)
    cobrado = dict(db.session.query(MovimientoFinanciero.reparacion_id, func.sum(MovimientoFinanciero.monto))
                   .filter(MovimientoFinanciero.tipo == "ingreso", MovimientoFinanciero.reparacion_id.isnot(None))
                   .group_by(MovimientoFinanciero.reparacion_id).all())
    cobrado = {k: float(v or 0) for k, v in cobrado.items()}
    contratos = {}
    for k in ContratoMantenimiento.query.filter_by(estado="activo").all():
        contratos.setdefault(k.cliente_id, f"{k.servicio} · {float(k.cuota or 0):.0f} €/mes")
    # Lo que deben de sus cuotas de mantenimiento, también de meses anteriores o de un contrato ya de baja
    from app.horario import hoy_madrid
    from app.mantenimientos import deuda
    debe_mant = {}
    for k in ContratoMantenimiento.query.all():
        d = deuda(k, hoy_madrid())
        if d["cuotas"]:
            debe_mant.setdefault(k.cliente_id, []).append(d)
    salida = []
    for c in clientes:
        reps = sorted(reps_de.get(c.id, []), key=lambda r: r.fecha_recepcion or hoy, reverse=True)
        estado, detalle, pendiente = _estado_cliente_taller(c, reps, cobrado, contratos, hoy)
        deudas = debe_mant.get(c.id, [])
        pendiente = round(pendiente + sum(d["importe"] for d in deudas), 2)
        if estado in ("mant", "garantia", "corriente", "inactivo") and any(d["tramo"] in ("retraso", "vencido") for d in deudas):
            n = sum(d["cuotas"] for d in deudas)
            estado, detalle = "cobrar", f"Mantenimiento · {n} cuota{'s' if n > 1 else ''} sin cobrar"
        salida.append({
            "id": c.id, "codigo": c.codigo, "nombre": c.nombre, "telefono": c.telefono, "email": c.email,
            "estado": estado, "detalle": detalle, "pendiente": pendiente,
            "reparaciones": len(reps), "gastado": round(sum(cobrado.get(r.id, 0) for r in reps), 2),
        })
    return jsonify(salida)


# ---------------- Paneles (19/12/2026) ----------------
# Los paneles de superadministrador de tus sistemas, abiertos dentro de Central. Central pide a cada
# sistema un pase de un solo uso (con la clave de ese sistema) y el panel lo abre en su marco: el sistema
# crea allí la sesión de su superadministrador, sin pedir contraseña. El pase caduca en 60 segundos.
SISTEMAS_PANELES = ("peluquerias", "hosteleria", "talleres", "parking", "viajes", "reformas", "logistica", "reciclaje", "finanzas")
RUTA_ACCESO = {"logistica": "/central/superadmin-acceso"}  # el resto: /api/central/superadmin-acceso


@central_bp.get("/paneles")
def paneles_sistemas():
    """Qué paneles se pueden abrir desde aquí (hace falta la clave de cada sistema en Central)."""
    from app.routes.central import _claves
    claves = _claves()
    return jsonify([{"sistema": s, "nombre": NOMBRE_SISTEMA.get(s, s), "conectado": bool(claves.get(s) and _url_sistema(s)),
                     "url": _url_sistema(s)} for s in SISTEMAS_PANELES])


@central_bp.post("/paneles/<sistema>/abrir")
@limiter.limit("40 per minute")
def abrir_panel_sistema(sistema):
    import requests
    from app.routes.central import _claves
    if sistema not in SISTEMAS_PANELES:
        return jsonify({"error": "Ese sistema no tiene panel"}), 404
    url, clave = _url_sistema(sistema), _claves().get(sistema)
    if not url or not clave:
        return jsonify({"error": "Falta la clave de ese sistema en Central"}), 409
    try:
        r = requests.post(url + RUTA_ACCESO.get(sistema, "/api/central/superadmin-acceso"), timeout=12, json={},
                          headers={"X-Firztnet-Clave": clave, "User-Agent": "FirztnetCentral"})
        datos = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
    except Exception:  # noqa: BLE001
        return jsonify({"error": "No se pudo contactar con su sistema"}), 502
    if r.status_code in (404, 405) and not datos.get("error"):
        return jsonify({"error": "Su sistema aún no tiene la versión que se abre desde Central", "url": url}), 502
    ruta = datos.get("ruta") if isinstance(datos, dict) else None
    if r.status_code != 200 or not isinstance(ruta, str) or not ruta.startswith("/"):
        return jsonify({"error": (datos.get("error") or datos.get("detail") if isinstance(datos, dict) else None) or f"Su sistema respondió con un error ({r.status_code})", "url": url}), 502
    return jsonify({"url": url + ruta, "direccion": url})



# ---------------- Suspensión por impago (20/12/2026; condiciones y límites, enero de 2027) ----------------
# Tres modos, en «Cobros»: apagado; proponer (Central prepara la lista y tú confirmas) y automático, que espera a
# la entrega 2 (pagos seguros). Para suspender a alguien se tienen que cumplir TODAS las condiciones:
#   1. Su sistema mandó sus datos hace menos de 1 hora y no está en cuarentena (app/listas.py).
#   2. La misma cuota vencida ha llegado en listas de dos días distintos.
#   3. No tiene un pago sin aplicar ni un cobro apuntado para ese periodo.
#   4. Se le avisó hace 3 días o más, y consta que el aviso salió.
#   5. No está marcado «no suspender nunca».
#   6. Justo antes de dar la orden se comprueba todo otra vez; y justo después, por si pagó entre medias.
# Además: un máximo al día, otro por sistema y un botón que lo para todo.
# Al apuntar su pago en Cobros, si lo había suspendido Central por esto, se reactiva solo.
MODOS_IMPAGO = ("apagado", "proponer", "automatico")
AUTOMATICO_LISTO = False  # se abre con la entrega 2, cuando un pago ya no se pueda perder ni repetir
IMPAGO_INICIAL = {"modo": "apagado", "dias": 10, "aviso_dias": 3, "max_dia": 3, "max_pct": 10, "parado": False}
DATOS_FRESCOS = timedelta(hours=1)
DIAS_TRAS_AVISO = 3
DIAS_PAGO_ANTICIPADO = 10  # un cobro apuntado hasta 10 días antes de vencer puede ser el de este periodo


def _entero(valor, minimo, maximo, defecto):
    try:
        return max(minimo, min(maximo, int(valor)))
    except (TypeError, ValueError):
        return defecto


def config_impago():
    conf = ConfiguracionNegocio.query.first()
    g = _json(conf.impago_json, None) if conf else None
    g = g if isinstance(g, dict) else {}
    # Lo guardado antes de enero de 2027 solo decía «activo»: pasa a «proponer»
    modo = g.get("modo") or ("proponer" if g.get("activo") else "apagado")
    if modo not in MODOS_IMPAGO or (modo == "automatico" and not AUTOMATICO_LISTO):
        modo = "proponer"
    dias = max(cuotas.DIAS_VENCIDO, _entero(g.get("dias"), 1, 90, IMPAGO_INICIAL["dias"]))  # nunca antes de que acabe su margen
    return {"modo": modo, "activo": modo != "apagado", "dias": dias, "aviso_dias": _entero(g.get("aviso_dias"), 0, dias, min(dias, IMPAGO_INICIAL["aviso_dias"])),
            "max_dia": _entero(g.get("max_dia"), 0, 50, IMPAGO_INICIAL["max_dia"]), "max_pct": _entero(g.get("max_pct"), 1, 100, IMPAGO_INICIAL["max_pct"]),
            "parado": bool(g.get("parado")), "automatico_listo": AUTOMATICO_LISTO}


def _avisado_el(l):
    """El día en que se le avisó de verdad de la suspensión por ESTA cuota, o None."""
    from app.horario import a_madrid
    return a_madrid(l.aviso_impago_en).date() if l.aviso_impago_en and l.aviso_impago and l.aviso_impago == l.renueva else None


def _pago_en_camino(l, vence):
    """Por qué podría estar pagado ya, o None. Ante la duda, no se suspende."""
    if l.pago_sin_aplicar_json or cobros.abiertas(l):
        return "Tiene un pago cobrado sin confirmar: resuélvelo en Cobros"
    v = (Venta.query.filter(Venta.local_id == l.id, Venta.cobrado.is_(True), Venta.anulada_en.is_(None), Venta.fecha >= vence - timedelta(days=DIAS_PAGO_ANTICIPADO))
         .order_by(Venta.fecha.desc()).first())
    return f"Tiene un cobro apuntado el {v.fecha.strftime('%d/%m/%Y')}: comprueba si es de esta cuota" if v else None


def _plan_impago(l, conf, hoy, cuarentena=None):
    """Qué le toca a un cliente: None (no debe nada), o {atraso, suspende_el, accion, motivo_no}."""
    from app.horario import leer_fecha
    from app.listas import en_cuarentena
    vence = leer_fecha(l.renueva)
    if cuotas.de_prueba(l) or l.estado != "activo" or not vence or vence >= hoy:
        return None
    atraso, avisado = (hoy - vence).days, _avisado_el(l)
    suspende_el = max(vence + timedelta(days=conf["dias"]), (avisado or hoy) + timedelta(days=DIAS_TRAS_AVISO))
    cuarentena = en_cuarentena() if cuarentena is None else cuarentena
    no = None
    if l.impago_exento:
        no = "Marcado «no suspender nunca»"
    elif ingreso_mensual(l) <= 0:
        no = "No tiene cuota apuntada"
    elif l.sistema == "pos":
        no = "El punto de venta ya se bloquea solo por impago (días de gracia de la tienda)"
    elif l.sistema not in SISTEMAS_SUSPENDIBLES:
        no = "Su sistema no se puede suspender desde Central"
    elif l.sistema in cuarentena:
        no = "La lista de su sistema está en cuarentena: resuélvela antes"
    elif not l.sincronizado or datetime.utcnow() - l.sincronizado > DATOS_FRESCOS:
        no = "Su sistema no manda sus datos hace más de 1 hora"
    else:
        no = _pago_en_camino(l, vence)
    motivo = no
    if no:
        accion = "nada"
    elif not avisado:
        accion = "avisar" if atraso >= conf["dias"] - max(conf["aviso_dias"], DIAS_TRAS_AVISO) else "esperar"
    elif hoy < suspende_el:
        accion = "esperar"
    elif l.deuda_renueva != l.renueva or not l.deuda_desde or l.deuda_desde >= hoy:
        accion, motivo = "esperar", "Hoy es el primer día que llega esta deuda: se confirma mañana"
    else:
        accion = "suspender"
    return {"atraso": atraso, "suspende_el": suspende_el.isoformat(), "accion": accion, "motivo_no": motivo}


def limites_impago(locales, conf, hoy):
    """Qué máximos se pasarían al suspender a estos clientes hoy. Lista vacía = ninguno."""
    from collections import Counter

    from app.horario import limites_dia_utc
    hechas = Counter(s for s, in db.session.query(LocalCliente.sistema).filter(
        LocalCliente.suspendido_impago_en >= limites_dia_utc(hoy)[0], LocalCliente.id.notin_([l.id for l in locales])).all())
    nuevas = Counter(l.sistema for l in locales)
    pasa = []
    if sum(hechas.values()) + sum(nuevas.values()) > conf["max_dia"]:
        pasa.append(f"{sum(hechas.values()) + sum(nuevas.values())} suspensiones hoy; el máximo es {conf['max_dia']}")
    for s, n in sorted(nuevas.items()):
        total = LocalCliente.query.filter(LocalCliente.sistema == s, LocalCliente.estado != "baja").count()
        maximo = max(1, total * conf["max_pct"] // 100)
        if hechas[s] + n > maximo:
            pasa.append(f"{hechas[s] + n} de los {total} clientes de {NOMBRE_SISTEMA.get(s, s)}; el máximo es {maximo}")
    return pasa


def _texto_aviso_impago(l, suspende_el):
    from app.horario import leer_fecha
    conf = ConfiguracionNegocio.query.first()
    nombre = (l.contacto_nombre or "").split(",")[0].split(" ")[0]
    fecha = leer_fecha(l.renueva).strftime("%d/%m/%Y")
    texto = (f"{'Hola ' + nombre + ',' if nombre else 'Hola,'} te escribimos de Firztnet: la cuota de tu sistema de "
             f"{NOMBRE_SISTEMA.get(l.sistema, l.sistema)} ({l.nombre}) venció el {fecha}")
    importe = cuota_de_cobro(l)
    if importe:
        n = cuotas.cuotas_debidas(l)
        texto += f" ({n} cuotas, {_euros(importe * n)})" if n > 1 else f" ({_euros(importe)})"
    texto += f". Si no está pagada antes del {datetime.fromisoformat(suspende_el).strftime('%d/%m/%Y')}, el sistema quedará suspendido hasta que se pague."
    if conf and conf.telefono_bizum:
        texto += f" Puedes pagarla por Bizum al {conf.telefono_bizum}."
    return texto + " Si ya la has pagado, olvida este mensaje. ¡Gracias!"


def _correo(destino, asunto, texto):
    """Manda un correo con Resend. Devuelve True si salió. Nunca lanza."""
    import os
    import urllib.request
    clave = os.environ.get("RESEND_API_KEY")
    if not clave or not destino:
        return False
    conf = ConfiguracionNegocio.query.first()
    remitente = os.environ.get("EMAIL_REMITENTE", "onboarding@resend.dev")
    cuerpo = {"from": f"Firztnet <{remitente}>", "to": [destino], "reply_to": (conf.email if conf and conf.email else "contacto@firztnet.es"),
              "subject": asunto, "text": texto}
    peticion = urllib.request.Request("https://api.resend.com/emails", data=json.dumps(cuerpo).encode("utf-8"), method="POST",
                                      headers={"Authorization": f"Bearer {clave}", "Content-Type": "application/json", "User-Agent": "Firztnet/1.0 (+https://firztnet.es)"})
    try:
        with urllib.request.urlopen(peticion, timeout=20) as r:
            r.read()
        return True
    except Exception:  # noqa: BLE001
        return False


def _telegram(texto):
    """Un aviso que no sale nunca para lo que se estaba haciendo."""
    from app.notificaciones import enviar_telegram
    try:
        enviar_telegram(texto)
    except Exception:  # noqa: BLE001
        pass


def reactivar_tras_pago(l, avisar=True):
    """Si Central lo suspendió por impago y ya ha pagado (su renovación vuelve a estar en el futuro), se reactiva."""
    from app.models import EventoCliente
    if l.estado != "suspendido" or not l.suspendido_por_impago:
        return
    ok, dato = ordenar_estado_al_sistema(l, "reactivar", "Cuota pagada")
    if not ok:
        if avisar:
            _telegram(f"⚠️ {l.nombre} ({NOMBRE_SISTEMA.get(l.sistema, l.sistema)}) ha pagado, pero sigue suspendido: {dato}.\n"
                      "Central lo intenta cada 10 minutos. Si corre prisa, reactívalo en su propio panel.")
        return
    antes = l.estado
    l.estado = dato
    l.motivo_suspension = None
    l.suspendido_por_impago = False
    l._reactivado = True
    if antes != dato:
        db.session.add(EventoCliente(local_id=l.id, tipo=dato, antes=antes))
    db.session.commit()


def _reactivaciones_pendientes():
    """Los suspendidos por impago que ya tienen la cuota al día."""
    from app.horario import hoy_madrid, leer_fecha
    hoy = hoy_madrid()
    return [l for l in LocalCliente.query.filter_by(estado="suspendido", suspendido_por_impago=True).all()
            if leer_fecha(l.renueva) and leer_fecha(l.renueva) >= hoy]


def reintentar_reactivaciones():
    """Cada 10 minutos: quien ya ha pagado no se queda suspendido porque su sistema fallara en ese momento."""
    for l in _reactivaciones_pendientes():
        reactivar_tras_pago(l, avisar=False)
        if getattr(l, "_reactivado", False):
            _telegram(f"✅ {l.nombre} ({NOMBRE_SISTEMA.get(l.sistema, l.sistema)}) ya está reactivado: había pagado.")


def _reservar_suspension(local_id, pasar_maximo):
    """Comprueba todo otra vez (condición 6) y deja apuntada la orden ANTES de darla, así dos a la vez no pasan del
    máximo y, si se pierde la respuesta, consta. Devuelve (ficha, fecha de la cuota) o (None, por qué no)."""
    from app.horario import hoy_madrid, leer_fecha
    db.session.expire_all()
    l, conf, hoy = db.session.get(LocalCliente, local_id), config_impago(), hoy_madrid()
    if not l:
        return None, "Ese cliente ya no existe"
    if conf["parado"]:
        return None, "Las suspensiones están paradas"
    if not conf["activo"]:
        return None, "La suspensión por impago está apagada"
    if l.suspendido_impago_en and datetime.utcnow() - l.suspendido_impago_en < timedelta(minutes=2):
        return None, "Ya se ha dado esta orden hace un momento: espera dos minutos"
    plan = _plan_impago(l, conf, hoy)
    if not plan or plan["accion"] != "suspender":
        return None, (plan or {}).get("motivo_no") or "Ya no cumple las condiciones para suspenderlo"
    pasa = limites_impago([l], conf, hoy)
    if pasa and not pasar_maximo:
        return None, "Se pasa el máximo: " + "; ".join(pasa)
    l.suspendido_por_impago, l.suspendido_impago_en = True, datetime.utcnow()
    db.session.commit()
    return l, leer_fecha(l.renueva)


def suspender_por_impago(local_id, pasar_maximo=False):
    """La única forma de suspender por impago. Devuelve (True, estado) o (False, por qué no)."""
    from app.base_datos import ErrorBase, cerrojo
    from app.horario import hoy_madrid, leer_fecha
    from app.models import EventoCliente
    db.session.rollback()  # no se espera el turno con una lectura a medias
    try:
        with cerrojo(db.engine.url.render_as_string(hide_password=False), 15):
            l, vence = _reservar_suspension(local_id, pasar_maximo)
    except ErrorBase:
        return False, "Hay otra suspensión en marcha: inténtalo en un momento"
    if l is None:
        return False, vence
    hoy = hoy_madrid()
    motivo = f"Cuota sin pagar desde el {vence.strftime('%d/%m/%Y')}"
    ok, dato = ordenar_estado_al_sistema(l, "suspender", motivo)
    if not ok:
        return False, dato
    db.session.refresh(l)
    antes, l.estado, l.motivo_suspension = l.estado, dato, motivo
    if antes != dato:
        db.session.add(EventoCliente(local_id=l.id, tipo=dato, antes=antes))
    db.session.commit()
    nueva = leer_fecha(l.renueva)
    if _pago_en_camino(l, vence) or (nueva and nueva >= hoy):  # pagó mientras se daba la orden
        reactivar_tras_pago(l)
        return False, "Ha pagado mientras se suspendía: " + ("se ha reactivado" if getattr(l, "_reactivado", False) else "REACTÍVALO a mano en Suspensiones, no se ha podido solo")
    return True, dato


def lista_impagos():
    from app.horario import hoy_madrid
    from app.listas import en_cuarentena
    conf, hoy, cuarentena = config_impago(), hoy_madrid(), en_cuarentena()
    filas, pendientes = [], _reactivaciones_pendientes()
    for l in LocalCliente.query.filter(LocalCliente.estado != "baja").all():
        if l.estado == "suspendido" and l.suspendido_por_impago:
            filas.append({"id": l.id, "nombre": l.nombre, "sistema": l.sistema, "renueva": l.renueva, "atraso": None,
                          "suspende_el": None, "accion": "suspendido", "motivo_no": None, "exento": bool(l.impago_exento),
                          "importe_cents": cuota_de_cobro(l), "avisado": bool(_avisado_el(l)), "avisado_el": _avisado_el(l).isoformat() if _avisado_el(l) else None, "reactivacion_pendiente": l in pendientes})
            continue
        plan = _plan_impago(l, conf, hoy, cuarentena)
        if plan:
            filas.append({"id": l.id, "nombre": l.nombre, "sistema": l.sistema, "renueva": l.renueva, **plan, "exento": bool(l.impago_exento),
                          "importe_cents": cuota_de_cobro(l), "avisado": bool(_avisado_el(l)), "avisado_el": _avisado_el(l).isoformat() if _avisado_el(l) else None})
    orden = {"suspender": 0, "avisar": 1, "esperar": 2, "nada": 3, "suspendido": 4}
    filas.sort(key=lambda f: (orden[f["accion"]], -(f["atraso"] or 0)))
    return {"config": conf, "clientes": filas, "pasa": limites_impago([l for l in LocalCliente.query.filter(LocalCliente.id.in_([f["id"] for f in filas if f["accion"] == "suspender"])).all()], conf, hoy),
            "exentos": [{"id": l.id, "nombre": l.nombre, "sistema": l.sistema} for l in LocalCliente.query.filter(LocalCliente.impago_exento.is_(True), LocalCliente.estado != "baja").all()]}


@central_bp.get("/impagos")
def ver_impagos():
    return jsonify(lista_impagos())


@central_bp.post("/impagos/config")
def guardar_impagos():
    data = request.get_json(silent=True) or {}
    actual = config_impago()
    modo = data.get("modo", actual["modo"])
    if modo == actual["modo"] and "activo" in data and bool(data["activo"]) != actual["activo"]:
        modo = "proponer" if data["activo"] else "apagado"  # el panel anterior solo sabe encender y apagar
    if modo not in MODOS_IMPAGO:
        return jsonify({"error": "El modo tiene que ser «apagado», «proponer» o «automatico»"}), 400
    if modo == "automatico" and not AUTOMATICO_LISTO:
        return jsonify({"error": "El modo automático se abrirá cuando los pagos sean seguros de principio a fin. Mientras, usa «Proponer»."}), 400
    try:
        nueva = {"modo": modo, "parado": bool(data.get("parado", actual["parado"])), **{k: int(data.get(k, actual[k])) for k in ("dias", "aviso_dias", "max_dia", "max_pct")}}
    except (TypeError, ValueError):
        return jsonify({"error": "Los días y los máximos tienen que ser un número"}), 400
    if not cuotas.DIAS_VENCIDO <= nueva["dias"] <= 90:
        return jsonify({"error": f"Los días de margen van de {cuotas.DIAS_VENCIDO} a 90: hasta entonces el cliente está en plazo"}), 400
    if not 0 <= nueva["aviso_dias"] <= nueva["dias"]:
        return jsonify({"error": "El aviso tiene que ser antes de la suspensión"}), 400
    if not 0 <= nueva["max_dia"] <= 50:
        return jsonify({"error": "El máximo al día va de 0 a 50"}), 400
    if not 1 <= nueva["max_pct"] <= 100:
        return jsonify({"error": "El máximo por sistema va del 1 al 100 %"}), 400
    conf = ConfiguracionNegocio.query.first()
    if not conf:
        conf = ConfiguracionNegocio()
        db.session.add(conf)
    conf.impago_json = json.dumps({**nueva, "activo": modo != "apagado"})
    db.session.commit()
    return jsonify(lista_impagos())


@central_bp.post("/impagos/<int:local_id>/suspender")
@limiter.limit("60 per minute")
def confirmar_suspension(local_id):
    """Tú confirmas a uno de los propuestos. Se vuelve a comprobar todo antes de dar la orden."""
    LocalCliente.query.get_or_404(local_id)
    ok, dato = suspender_por_impago(local_id, pasar_maximo=(request.get_json(silent=True) or {}).get("pasar_maximo") is True)
    return (jsonify({"ok": True, "estado": dato}), 200) if ok else (jsonify({"error": dato}), 409)


@central_bp.post("/impagos/<int:local_id>/avisado")
def apuntar_aviso_impago(local_id):
    """Le has avisado tú (WhatsApp, teléfono): desde hoy cuentan los días que faltan para poder suspenderlo."""
    from app.horario import hoy_madrid, leer_fecha
    l = LocalCliente.query.get_or_404(local_id)
    vence = leer_fecha(l.renueva)
    if cuotas.de_prueba(l) or l.estado != "activo" or not vence or vence >= hoy_madrid():
        return jsonify({"error": "Este cliente no tiene la cuota vencida"}), 400
    if not _avisado_el(l):
        l.aviso_impago, l.aviso_impago_en, l.aviso_impago_por = l.renueva, datetime.utcnow(), "a mano"
        db.session.commit()
    return jsonify(lista_impagos())


@central_bp.post("/impagos/<int:local_id>/exento")
def cambiar_exento(local_id):
    l = LocalCliente.query.get_or_404(local_id)
    l.impago_exento = bool((request.get_json(silent=True) or {}).get("exento"))
    db.session.commit()
    return jsonify(lista_impagos())


def _avisar_impago(l, plan):
    """Avisa al cliente por correo. Solo cuenta como avisado si el correo ha salido. Devuelve la línea para tu Telegram."""
    salio = _correo(l.contacto_email, f"Tu cuota de Firztnet está pendiente · {l.nombre}", _texto_aviso_impago(l, plan["suspende_el"]))
    repetido = not salio and l.aviso_impago == l.renueva  # el correo sigue sin salir: ya te lo dije
    l.aviso_impago = l.renueva
    # Si no sale, se borra la fecha: la que hubiera era de otra cuota y no vale para esta
    l.aviso_impago_en, l.aviso_impago_por = (datetime.utcnow(), "correo") if salio else (None, None)
    db.session.commit()
    if repetido:
        return None
    return f"• {l.nombre} ({NOMBRE_SISTEMA.get(l.sistema, l.sistema)})" + (" · avisado por correo" if salio else " · el correo no ha salido: avísale tú y pulsa «Ya le he avisado» en Cobros")


def tarea_diaria_impagos():
    """Cada mañana (9:00 Madrid): avisa a quien debe y te propone a quién suspender. Apagado no hace nada."""
    from app.horario import hoy_madrid
    from app.listas import en_cuarentena
    conf, hoy, cuarentena = config_impago(), hoy_madrid(), en_cuarentena()
    pendientes = _reactivaciones_pendientes()
    if pendientes:
        _telegram("⚠️ Han pagado y siguen suspendidos porque su sistema no acepta la orden:\n" + "\n".join(f"• {l.nombre} ({NOMBRE_SISTEMA.get(l.sistema, l.sistema)})" for l in pendientes))
    if not conf["activo"]:
        return []
    suspendidos, avisados, fallos, listos = [], [], [], []
    for l in LocalCliente.query.filter(LocalCliente.estado == "activo").all():
        plan = _plan_impago(l, conf, hoy, cuarentena)
        if plan and plan["accion"] == "avisar":
            avisados.append(_avisar_impago(l, plan))
        elif plan and plan["accion"] == "suspender":
            listos.append((l, f"• {l.nombre} ({NOMBRE_SISTEMA.get(l.sistema, l.sistema)}) — {plan['atraso']} días sin pagar"))
    partes, pasa = [], limites_impago([l for l, _ in listos], conf, hoy) if listos else []
    if conf["modo"] == "automatico" and not pasa and not conf["parado"]:
        for i, linea in [(l.id, linea) for l, linea in listos]:
            ok, dato = suspender_por_impago(i)
            (suspendidos if ok else fallos).append(linea if ok else f"{linea}: {dato}")
    elif any(l.propuesto_impago != l.renueva for l, _ in listos):  # solo si hay alguien nuevo
        partes.append("✋ Para suspender por impago, si tú lo confirmas en Central → Cobros:\n" + "\n".join(linea for _, linea in listos)
                      + (f"\nSon más de lo normal ({'; '.join(pasa)}): revísalo bien." if pasa else "") + "\nNo se ha suspendido a nadie.")
        for l, _ in listos:
            l.propuesto_impago = l.renueva
        db.session.commit()
    avisados = [a for a in avisados if a]
    if suspendidos:
        partes.append("⛔ Suspendidos hoy por impago:\n" + "\n".join(suspendidos) + "\nAl apuntar su pago en Cobros, se reactivan solos.")
    if avisados:
        partes.append("⏳ Tienen la cuota vencida:\n" + "\n".join(avisados))
    if fallos:
        partes.append("⚠️ No se han suspendido:\n" + "\n".join(fallos))
    if partes:
        _telegram("\n\n".join(partes))
    return suspendidos


# ====================== Nuevo cliente desde Central (20/12/2026) ======================
# Un solo botón «Nuevo cliente»: eliges el sistema, rellenas sus datos y Central le pide a ese sistema que
# lo dé de alta, igual que su superadministrador. El sistema genera la clave temporal del titular y la
# devuelve una sola vez: Central la enseña y no la guarda (ni en la base ni en los registros).
# En pocos segundos el sistema manda su lista y el cliente aparece en Central con su ficha.
SISTEMAS_ALTA = ("peluquerias", "hosteleria", "talleres", "parking", "viajes", "reformas", "logistica", "reciclaje", "finanzas")
RUTA_ALTA = {"logistica": "/central/alta"}  # el resto: /api/central/alta
# Datos propios de cada sistema que se pueden mandar en «opciones»
OPCIONES_ALTA = {
    "hosteleria": {"carta": ("vacia", "agora")},
    "parking": {"plazas": int},
    "viajes": {"pais": ("colombia", "espana"), "ciudad": str},
    "reciclaje": {"barrio": str, "telefono2": str},
    "finanzas": {"perfil": ("aut", "emp", "asa")},
    "reformas": {"web": bool},
}


@central_bp.get("/alta/sistemas")
def sistemas_para_alta():
    from app.routes.central import NOMBRE_SISTEMA, _claves
    claves = _claves()
    return jsonify({"sistemas": [{"sistema": s, "nombre": NOMBRE_SISTEMA.get(s, s), "listo": bool(_url_sistema(s) and claves.get(s))}
                                 for s in SISTEMAS_ALTA]})


def _opciones_alta(sistema, datos):
    salida = {}
    for clave, tipo in OPCIONES_ALTA.get(sistema, {}).items():
        v = datos.get(clave)
        if v is None or v == "":
            continue
        if isinstance(tipo, tuple):
            if v in tipo:
                salida[clave] = v
        elif tipo is int:
            try:
                salida[clave] = max(1, min(500, int(v)))
            except (TypeError, ValueError):
                pass
        elif tipo is bool:
            salida[clave] = v is True
        else:
            salida[clave] = str(v).strip()[:80]
    return salida


def _apuntar_alta(sistema, cuerpo, datos, d):
    """Su ficha se crea ya, con la clase y el día de pago que has elegido: no llega a estar «sin clasificar».
    Lo demás lo completa su sistema en la siguiente lista. Si algo falla aquí, el alta ya está hecha: no se pierde."""
    from app.routes.central import _anotar_evento
    clase, dia = d.get("clase"), leer_desde(d)[1]
    if clase not in cuotas.CLASES and not dia:
        return
    try:
        slug = str(datos.get("slug") or cuerpo["slug"])[:60]
        l = LocalCliente.query.filter_by(sistema=sistema, slug=slug).first()
        if not l:
            l = LocalCliente(sistema=sistema, slug=slug, nombre=str(datos.get("nombre") or cuerpo["nombre"])[:120],
                             estado=datos.get("estado") if datos.get("estado") in ("prueba", "activo") else "prueba",
                             prueba_hasta=str(datos.get("prueba_hasta") or "")[:10] or None, contacto_nombre=cuerpo["titular_nombre"] or None,
                             contacto_email=cuerpo["titular_email"], contacto_telefono=cuerpo["telefono"] or None, alta=datetime.utcnow().isoformat() + "Z")
            db.session.add(l)
            db.session.flush()
            _anotar_evento(l, True, None)
        l.clase = clase if clase in cuotas.CLASES else l.clase
        l.dia_pago = dia or l.dia_pago
        db.session.commit()
    except Exception:  # noqa: BLE001
        db.session.rollback()


@central_bp.post("/alta")
@limiter.limit("20 per minute")
def alta_cliente():
    import requests
    from app.routes.central import NOMBRE_SISTEMA, _claves
    d = request.get_json(silent=True) or {}
    sistema = str(d.get("sistema") or "").strip().lower()
    if sistema == "pos":
        return jsonify({"error": "Las tiendas del Punto de venta se dan de alta en la sección «Punto de venta»"}), 400
    if sistema not in SISTEMAS_ALTA:
        return jsonify({"error": "Elige el sistema del cliente"}), 400
    texto = lambda k, n: str(d.get(k) or "").strip()[:n]  # noqa: E731
    slug, nombre, correo = texto("slug", 40).lower(), texto("nombre", 80), texto("titular_email", 160).lower()
    if not nombre:
        return jsonify({"error": "Escribe el nombre del negocio"}), 400
    if not slug:
        return jsonify({"error": "Escribe su dirección (el subdominio)"}), 400
    if "@" not in correo:
        return jsonify({"error": "Escribe el correo del titular: con él entra en su panel"}), 400
    try:
        dias = int(d.get("dias_prueba")) if d.get("dias_prueba") not in (None, "") else 30
    except (TypeError, ValueError):
        return jsonify({"error": "Los días de prueba tienen que ser un número"}), 400
    url, clave = _url_sistema(sistema), _claves().get(sistema)
    if not url or not clave:
        return jsonify({"error": f"Falta la clave de {NOMBRE_SISTEMA.get(sistema, sistema)} en Central"}), 502
    cuerpo = {
        "slug": slug, "nombre": nombre, "titular_nombre": texto("titular_nombre", 80), "titular_email": correo,
        "telefono": texto("telefono", 30), "dias_prueba": max(0, min(365, dias)), "cuota": texto("cuota", 12),
        "razon_social": texto("razon_social", 120), "nif": texto("nif", 20), "notas": texto("notas", 1000),
        "opciones": _opciones_alta(sistema, d.get("opciones") if isinstance(d.get("opciones"), dict) else {}),
    }
    try:
        r = requests.post(url + RUTA_ALTA.get(sistema, "/api/central/alta"), timeout=25, json=cuerpo,
                          headers={"X-Firztnet-Clave": clave, "User-Agent": "FirztnetCentral"})
        datos = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
    except Exception:  # noqa: BLE001
        return jsonify({"error": "No se pudo contactar con su sistema: no se ha creado nada"}), 502
    if not isinstance(datos, dict):
        datos = {}
    if r.status_code in (404, 405) and (not datos or datos.get("detail") in ("Not Found", "Method Not Allowed")):
        datos = {}
    if "error" not in datos and isinstance(datos.get("detail"), str):  # Logística responde con «detail»
        datos["error"] = datos["detail"]
    if r.status_code in (404, 405) and not datos:
        return jsonify({"error": "Su sistema aún no tiene la versión que permite dar de alta desde Central"}), 502
    if r.status_code not in (200, 201) or not datos.get("ok"):
        codigo = r.status_code if r.status_code in (400, 409) else 502
        return jsonify({"error": datos.get("error") or f"Su sistema respondió con un error ({r.status_code}): no se ha creado nada"}), codigo
    acceso = datos.get("acceso") if isinstance(datos.get("acceso"), dict) else {}
    _apuntar_alta(sistema, cuerpo, datos, d)
    respuesta = jsonify({
        "ok": True, "sistema": sistema, "nombre_sistema": NOMBRE_SISTEMA.get(sistema, sistema),
        "slug": datos.get("slug") or slug, "nombre": datos.get("nombre") or nombre, "estado": datos.get("estado"),
        "prueba_hasta": datos.get("prueba_hasta"), "direccion": datos.get("direccion") or "",
        "acceso": {"usuario": acceso.get("usuario") or correo, "clave_temporal": acceso.get("clave_temporal") or "", "panel": acceso.get("panel") or ""},
    })
    respuesta.headers["Cache-Control"] = "no-store"
    return respuesta, 201



# ---------------- Mensajes a tus clientes (20/12/2026) ----------------
# Dos formas, una sección: «WhatsApp» (plantillas que se rellenan con los datos de cada cliente; se abren uno a
# uno porque WhatsApp no deja mandar en masa gratis, y aquí se apunta a quién) y «Aviso en su sistema» (un
# comunicado que sale dentro del panel de todos los clientes de los sistemas elegidos; cada sistema lo publica
# con su clave en POST /api/central/comunicado y se retira con /api/central/comunicado/retirar).
SISTEMAS_AVISO = ("peluquerias", "hosteleria", "talleres", "parking", "viajes", "reformas", "logistica", "reciclaje", "finanzas")
RUTA_COMUNICADO = {"logistica": "/central/comunicado"}  # el resto: /api/central/comunicado
TIPOS_AVISO = ("aviso", "novedad", "mantenimiento")
SIN_CADUCIDAD = ("reformas",)  # allí el comunicado no caduca solo: Central lo retira al pasar su fecha


def _mensaje_dict(m, nombres=None):
    destinos = _json(m.destinos_json, [])
    d = {"id": m.id, "canal": m.canal, "tipo": m.tipo, "titulo": m.titulo, "texto": m.texto,
         "desde": (m.desde.isoformat() + "Z") if m.desde else None, "hasta": (m.hasta.isoformat() + "Z") if m.hasta else None,
         "retirado": (m.retirado.isoformat() + "Z") if m.retirado else None, "fecha": m.fecha.isoformat() + "Z"}
    if m.canal == "whatsapp":
        d["enviados"] = len(destinos)
        d["clientes"] = [nombres.get(i, "Cliente eliminado") for i in destinos][:50] if nombres is not None else []
    else:
        d["sistemas"] = [{"sistema": x.get("sistema"), "nombre": NOMBRE_SISTEMA.get(x.get("sistema"), x.get("sistema")),
                          "ok": bool(x.get("ok")), "error": x.get("error")} for x in destinos if isinstance(x, dict)]
        d["vigente"] = bool(not m.retirado and m.hasta and m.hasta > datetime.utcnow() and any(x["ok"] for x in d["sistemas"]))
    return d


def retirar_avisos_caducados():
    """Cada mañana a las 9:00: en los sistemas donde los avisos no caducan solos, se retiran
    los que ya pasaron su fecha. En el resto desaparecen solos."""
    from app.models import MensajeCentral
    pendientes = MensajeCentral.query.filter(MensajeCentral.canal == "aviso", MensajeCentral.retirado.is_(None),
                                             MensajeCentral.hasta < datetime.utcnow()).all()
    for m in pendientes:
        destinos = _json(m.destinos_json, [])
        cambio = False
        for x in destinos:
            if x.get("sistema") in SIN_CADUCIDAD and x.get("ok") and not x.get("retirado"):
                ok, _ = _llamar_sistema(x["sistema"], RUTA_COMUNICADO.get(x["sistema"], "/api/central/comunicado") + "/retirar", {"id": x.get("id")})
                if ok:
                    x["retirado"] = cambio = True
        if cambio:
            m.destinos_json = json.dumps(destinos)
    db.session.commit()


@central_bp.get("/mensajes")
def ver_mensajes():
    from app.models import MensajeCentral
    from app.routes.central import _claves
    claves = _claves()
    nombres = {l.id: l.nombre for l in LocalCliente.query.all()}
    historial = MensajeCentral.query.order_by(MensajeCentral.fecha.desc()).limit(60).all()
    return jsonify({
        "historial": [_mensaje_dict(m, nombres) for m in historial],
        "sistemas": [{"sistema": s, "nombre": NOMBRE_SISTEMA.get(s, s), "listo": bool(_url_sistema(s) and claves.get(s))} for s in SISTEMAS_AVISO],
    })


@central_bp.post("/mensajes/whatsapp")
@limiter.limit("120 per minute")
def apuntar_whatsapp():
    """Apunta que has abierto el WhatsApp de un cliente con ese mensaje. La primera vez crea la tanda; después
    se le pasa su «id» para que todos los de la misma tanda queden juntos en el historial."""
    from app.models import MensajeCentral
    d = request.get_json(silent=True) or {}
    l = LocalCliente.query.get(int(d.get("local_id") or 0)) if str(d.get("local_id") or "").isdigit() else None
    if not l:
        return jsonify({"error": "Ese cliente no existe"}), 404
    m = MensajeCentral.query.get(int(d["id"])) if str(d.get("id") or "").isdigit() else None
    if m is None or m.canal != "whatsapp":
        texto = str(d.get("texto") or "").strip()[:4000]
        if not texto:
            return jsonify({"error": "El mensaje está vacío"}), 400
        m = MensajeCentral(canal="whatsapp", tipo=str(d.get("plantilla") or "libre")[:30], titulo=str(d.get("titulo") or "")[:120] or None,
                           texto=texto, destinos_json="[]")
        db.session.add(m)
    destinos = _json(m.destinos_json, [])
    if l.id not in destinos:
        destinos.append(l.id)
    m.destinos_json = json.dumps(destinos)
    db.session.commit()
    return jsonify({"ok": True, "id": m.id, "enviados": len(destinos)})


def _fecha_aviso(valor, nombre):
    try:
        f = datetime.fromisoformat(str(valor).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        raise ValueError(f"{nombre} no es válida")
    if f.tzinfo:  # se guarda en UTC sin zona, como el resto de fechas de Central
        f = (f - f.utcoffset()).replace(tzinfo=None)
    return f


def _llamar_sistema(sistema, ruta, cuerpo):
    """(ok, datos) — nunca lanza."""
    import requests
    from app.routes.central import _claves
    url, clave = _url_sistema(sistema), _claves().get(sistema)
    if not url or not clave:
        return False, {"error": "Falta la clave de ese sistema en Central"}
    try:
        r = requests.post(url + ruta, timeout=15, json=cuerpo, headers={"X-Firztnet-Clave": clave, "User-Agent": "FirztnetCentral"})
        datos = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
    except Exception:  # noqa: BLE001
        return False, {"error": "No se pudo contactar con su sistema"}
    if not isinstance(datos, dict):
        datos = {}
    if r.status_code in (404, 405) and (not datos or datos.get("detail") in ("Not Found", "Method Not Allowed")):
        return False, {"error": "Su sistema aún no tiene la versión que recibe avisos de Central"}
    if "error" not in datos and isinstance(datos.get("detail"), str):
        datos["error"] = datos["detail"]
    if r.status_code not in (200, 201) or not datos.get("ok"):
        return False, {"error": datos.get("error") or f"Su sistema respondió con un error ({r.status_code})"}
    return True, datos


@central_bp.post("/mensajes/aviso")
@limiter.limit("20 per minute")
def publicar_aviso():
    from app.models import MensajeCentral
    d = request.get_json(silent=True) or {}
    tipo = d.get("tipo")
    if tipo not in TIPOS_AVISO:
        return jsonify({"error": "Elige si es un aviso, una novedad o un mantenimiento"}), 400
    titulo = " ".join(str(d.get("titulo") or "").split())[:120]
    texto = str(d.get("texto") or "").strip()[:1000]
    if not titulo:
        return jsonify({"error": "Escribe el título del aviso"}), 400
    sistemas = [s for s in (d.get("sistemas") or []) if s in SISTEMAS_AVISO]
    if not sistemas:
        return jsonify({"error": "Elige al menos un sistema"}), 400
    try:
        hasta = _fecha_aviso(d.get("hasta"), "La fecha hasta la que se ve")
        desde = _fecha_aviso(d.get("desde"), "La hora de inicio") if tipo == "mantenimiento" else None
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    if hasta <= datetime.utcnow():
        return jsonify({"error": "Esa fecha ya ha pasado"}), 400
    if desde and hasta <= desde:
        return jsonify({"error": "El fin tiene que ser después del inicio"}), 400
    cuerpo = {"tipo": tipo, "titulo": titulo, "texto": texto, "hasta": hasta.isoformat() + "Z",
              "desde": (desde.isoformat() + "Z") if desde else None}
    destinos = []
    for s in sistemas:
        ok, datos = _llamar_sistema(s, RUTA_COMUNICADO.get(s, "/api/central/comunicado"), cuerpo)
        destinos.append({"sistema": s, "ok": ok, "id": datos.get("id") if ok else None, "error": None if ok else datos.get("error")})
    if not any(x["ok"] for x in destinos):
        return jsonify({"error": "No se ha publicado en ningún sistema", "sistemas": [
            {"sistema": x["sistema"], "nombre": NOMBRE_SISTEMA.get(x["sistema"], x["sistema"]), "ok": False, "error": x["error"]} for x in destinos]}), 502
    m = MensajeCentral(canal="aviso", tipo=tipo, titulo=titulo, texto=texto, desde=desde, hasta=hasta, destinos_json=json.dumps(destinos))
    db.session.add(m)
    db.session.commit()
    return jsonify(_mensaje_dict(m)), 201


@central_bp.post("/mensajes/<int:mensaje_id>/retirar")
@limiter.limit("20 per minute")
def retirar_aviso(mensaje_id):
    from app.models import MensajeCentral
    m = MensajeCentral.query.get_or_404(mensaje_id)
    if m.canal != "aviso":
        return jsonify({"error": "Un WhatsApp ya enviado no se puede retirar"}), 400
    destinos = _json(m.destinos_json, [])
    fallos = []
    for x in destinos:
        if not x.get("ok") or x.get("retirado"):
            continue
        ruta = RUTA_COMUNICADO.get(x["sistema"], "/api/central/comunicado") + "/retirar"
        ok, datos = _llamar_sistema(x["sistema"], ruta, {"id": x.get("id")})
        if ok:
            x["retirado"] = True
        else:
            fallos.append(f"{NOMBRE_SISTEMA.get(x['sistema'], x['sistema'])}: {datos.get('error')}")
    m.destinos_json = json.dumps(destinos)
    if not fallos:
        m.retirado = datetime.utcnow()
    db.session.commit()
    if fallos:
        return jsonify({"error": "No se pudo retirar en " + "; ".join(fallos)}), 502
    return jsonify(_mensaje_dict(m))
