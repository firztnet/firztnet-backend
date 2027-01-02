from datetime import datetime
from flask import Blueprint, request, jsonify
from app import db, ordenes
from app.models import Reparacion, Cliente, ReparacionRepuesto, Repuesto, Firma, PlantillaMensaje, ChecklistItem, MovimientoFinanciero
from app.firmas import guardar_firma_png
from app.notificaciones import renderizar_plantilla, generar_enlace_whatsapp_texto
from app.secretos import guardar_wifi, leer, NoSePuedeLeer

reparaciones_bp = Blueprint("reparaciones", __name__)


@reparaciones_bp.app_errorhandler(ordenes.ErrorOrden)
def _error_orden(e):
    db.session.rollback()
    return jsonify(e.datos), e.codigo


def responder_wifi(objeto):
    """La contraseña WiFi solo sale por aquí, cuando la pides, y el navegador no la guarda."""
    try:
        respuesta = jsonify({"wifi_password": leer(objeto.wifi_password)})
    except NoSePuedeLeer as e:
        return jsonify({"error": str(e)}), 409
    respuesta.headers["Cache-Control"] = "no-store"
    return respuesta


def generar_numero_orden():
    """Nº correlativo por año, ej: 2026-0001, 2026-0002... (año de Madrid: la
    primera orden del 1 de enero a las 00:30 ya es del año nuevo)."""
    from app.horario import hoy_madrid
    from app.models import OrdenEliminada
    anio = hoy_madrid().year
    # Se mira el número más alto usado este año, contando también las órdenes
    # eliminadas, para no repetir nunca un número que ya existió.
    usados = [n for (n,) in db.session.query(Reparacion.numero_orden).filter(Reparacion.numero_orden.like(f"{anio}-%")).all()]
    usados += [n for (n,) in db.session.query(OrdenEliminada.numero_orden).filter(OrdenEliminada.numero_orden.like(f"{anio}-%")).all()]
    maximo = 0
    for numero in usados:
        try:
            maximo = max(maximo, int(numero.split("-")[1]))
        except (IndexError, ValueError):
            pass
    return f"{anio}-{maximo + 1:04d}"


@reparaciones_bp.get("")
def listar_reparaciones():
    """Soporta ?estado=diagnostico y ?q=busqueda para el kanban y el buscador."""
    estado = request.args.get("estado")
    q = request.args.get("q", "").strip()

    query = Reparacion.query
    # Los meses de los contratos de mantenimiento tienen su propia sección: no salen aquí.
    if request.args.get("incluir_mantenimiento") != "true":
        query = query.filter(Reparacion.contrato_id.is_(None))
    if estado:
        query = query.filter_by(estado_actual=estado)
    if q:
        query = query.join(Cliente).filter(
            db.or_(
                Reparacion.numero_orden.ilike(f"%{q}%"),
                Reparacion.equipo.ilike(f"%{q}%"),
                Cliente.nombre.ilike(f"%{q}%"),
            )
        )
    from sqlalchemy.orm import selectinload
    reparaciones = query.options(selectinload(Reparacion.movimientos)).order_by(Reparacion.fecha_recepcion.desc()).all()
    return jsonify([r.to_dict() for r in reparaciones])


@reparaciones_bp.post("")
def crear_reparacion():
    """Da de alta la reparación (recepción del equipo)."""
    data = request.get_json() or {}
    for campo in ("cliente_id", "equipo"):
        if not data.get(campo):
            return jsonify({"error": f"El campo '{campo}' es obligatorio"}), 400

    reparacion = Reparacion(
        numero_orden=generar_numero_orden(),
        cliente_id=data["cliente_id"],
        equipo=data["equipo"],
        tipo_trabajo=data.get("tipo_trabajo", "taller"),
        categoria=data.get("categoria"),
        direccion_servicio=data.get("direccion_servicio"),
        marca=data.get("marca"),
        modelo=data.get("modelo"),
        urgente=bool(data.get("urgente", False)),
        tecnico=data.get("tecnico"),
        accesorios_entregados=data.get("accesorios_entregados"),
        problema_reportado=data.get("problema_reportado"),
        estado_entrada=data.get("estado_entrada"),
        estado_actual="contratado" if data.get("tipo_trabajo") == "domicilio" else "recibido",
    )
    if data.get("fecha_estimada"):
        reparacion.fecha_estimada = datetime.fromisoformat(data["fecha_estimada"])
    db.session.add(reparacion)
    db.session.commit()

    if reparacion.cliente:
        cliente = reparacion.cliente
        if cliente.es_contacto:
            from app.routes.clientes import convertir_en_cliente
            convertir_en_cliente(cliente)  # si ya le abres una reparación, es cliente
        cliente.anadir_negocio("firztnet")  # y las reparaciones son de Firztnet (aunque viniera por Firztweb)
        db.session.commit()

    if reparacion.urgente:
        from app.notificaciones import enviar_telegram
        cliente_nombre = reparacion.cliente.nombre if reparacion.cliente else "—"
        enviar_telegram(f"🚨 Aviso URGENTE nuevo: {cliente_nombre} — {reparacion.equipo} (orden {reparacion.numero_orden})")

    return jsonify(reparacion.to_dict()), 201


@reparaciones_bp.get("/<int:rep_id>")
def obtener_reparacion(rep_id):
    reparacion = Reparacion.query.get_or_404(rep_id)
    data = reparacion.to_dict()
    data["repuestos_usados"] = [rr.to_dict() for rr in reparacion.repuestos_usados]
    data["movimientos"] = [m.to_dict() for m in reparacion.movimientos]
    data["checklist"] = [c.to_dict() for c in ChecklistItem.query.filter_by(reparacion_id=rep_id).order_by(ChecklistItem.orden).all()]
    data["firmas"] = [f.to_dict() for f in Firma.query.filter_by(reparacion_id=rep_id).order_by(Firma.fecha.desc()).all()]
    from app.presupuestos_firmados import historial
    data["presupuesto_decisiones"] = [d.to_dict() for d in historial(rep_id)]
    data["historial"] = ordenes.historial(reparacion)[::-1]
    data.update(ordenes.enlaces(reparacion))
    return jsonify(data)


@reparaciones_bp.post("/<int:rep_id>/deshacer-entrega")
def deshacer_entrega(rep_id):
    """La entrega se marcó por error: vuelve a donde estaba, con el motivo apuntado."""
    data = request.get_json() or {}
    ordenes.en_turno(rep_id, lambda r: ordenes.deshacer_entrega(r, data))
    return jsonify(Reparacion.query.get_or_404(rep_id).to_dict())


@reparaciones_bp.post("/<int:rep_id>/sin-cargo")
def no_se_cobra(rep_id):
    data = request.get_json() or {}
    ordenes.en_turno(rep_id, lambda r: ordenes.no_se_cobra(r, data))
    return jsonify(Reparacion.query.get_or_404(rep_id).to_dict())


@reparaciones_bp.post("/<int:rep_id>/garantia")
def vuelve_por_garantia(rep_id):
    """El equipo entregado vuelve averiado: orden nueva unida a esta."""
    data = request.get_json() or {}

    def abrir(r):
        n, nueva = ordenes.vuelve_por_garantia(r, data)
        return n.id, nueva
    nueva_id, nueva = ordenes.en_turno(rep_id, abrir)
    return jsonify(Reparacion.query.get_or_404(nueva_id).to_dict()), 201 if nueva else 200


@reparaciones_bp.post("/<int:rep_id>/notas")
def apuntar_nota(rep_id):
    """Notas internas: no las ve el cliente, y se pueden apuntar también con la orden entregada."""
    texto = str((request.get_json() or {}).get("texto") or "").strip()[:1000]
    if not texto:
        return jsonify({"error": "Escribe la nota"}), 400
    ordenes.en_turno(rep_id, lambda r: ordenes.apuntar(r, "nota", texto))
    return jsonify(ordenes.historial(Reparacion.query.get_or_404(rep_id))[::-1]), 201


@reparaciones_bp.post("/<int:rep_id>/wifi")
def ver_wifi(rep_id):
    return responder_wifi(Reparacion.query.get_or_404(rep_id))


@reparaciones_bp.patch("/<int:rep_id>")
def editar_reparacion(rep_id):
    """Para editar campos sueltos después de crearla, como la fecha
    estimada de entrega (si al principio no la sabías)."""
    reparacion = Reparacion.query.get_or_404(rep_id)
    data = request.get_json() or {}
    antes = {c: getattr(reparacion, c) for c in ordenes.CAMPOS if c in data}

    # Campos de texto que también se pueden corregir desde "Editar" (con su tamaño máximo).
    # El equipo no puede quedar vacío.
    if "equipo" in data:
        equipo = (data["equipo"] or "").strip()
        if not equipo:
            return jsonify({"error": "El equipo (o la descripción del servicio) no puede quedar vacío"}), 400
        if len(equipo) > 120:
            return jsonify({"error": "El equipo es demasiado largo (máximo 120 caracteres)"}), 400
        reparacion.equipo = equipo
    for campo, maximo in (("accesorios_entregados", 255), ("problema_reportado", 5000), ("estado_entrada", 5000)):
        if campo in data:
            valor = (data[campo] or "").strip()
            if len(valor) > maximo:
                return jsonify({"error": f"El texto de '{campo.replace('_', ' ')}' es demasiado largo (máximo {maximo} caracteres)"}), 400
            setattr(reparacion, campo, valor or None)

    for campo, maximo in (("marca", 60), ("modelo", 60), ("tecnico", 60), ("categoria", 40),
                          ("direccion_servicio", 200), ("wifi_ssid", 80), ("wifi_password", 120)):
        if campo in data and data[campo] and len(str(data[campo])) > maximo:
            return jsonify({"error": f"El campo '{campo.replace('_', ' ')}' es demasiado largo (máximo {maximo} caracteres)"}), 400

    if "fecha_estimada" in data:
        reparacion.fecha_estimada = datetime.fromisoformat(data["fecha_estimada"]) if data["fecha_estimada"] else None
    if "urgente" in data:
        reparacion.urgente = bool(data["urgente"])
    if "marca" in data:
        reparacion.marca = data["marca"]
    if "modelo" in data:
        reparacion.modelo = data["modelo"]
    if "direccion_servicio" in data:
        reparacion.direccion_servicio = data["direccion_servicio"]
    if "categoria" in data:
        reparacion.categoria = data["categoria"]
    if "tecnico" in data:
        reparacion.tecnico = data["tecnico"]
    if "wifi_ssid" in data:
        reparacion.wifi_ssid = data["wifi_ssid"]
    guardar_wifi(reparacion, data)
    ordenes.corregir(reparacion, {c: v for c, v in antes.items() if (getattr(reparacion, c) or None) != (v or None)}, data)
    db.session.commit()
    return jsonify(reparacion.to_dict())


@reparaciones_bp.patch("/<int:rep_id>/estado")
def cambiar_estado(rep_id):
    """Pasa la orden al paso siguiente (o al anterior). Las reglas están en app/ordenes.py."""
    data = request.get_json() or {}
    nuevo_estado = data.get("estado")
    if not nuevo_estado:
        return jsonify({"error": "Falta el campo 'estado'"}), 400
    movida = ordenes.en_turno(rep_id, lambda r: ordenes.mover(r, nuevo_estado, data))
    reparacion = Reparacion.query.get_or_404(rep_id)
    if movida is not True:  # al volver atrás no se le escribe al cliente
        return jsonify(reparacion.to_dict())

    respuesta = reparacion.to_dict()

    # Si hay una plantilla configurada para este estado, se devuelve ya
    # redactada y con el enlace de WhatsApp listo — sin que el técnico
    # tenga que escribir nada.
    plantillas_disparadas = PlantillaMensaje.query.filter_by(estado_disparador=nuevo_estado).all()
    if plantillas_disparadas:
        respuesta["avisos"] = []
        for plantilla in plantillas_disparadas:
            texto = renderizar_plantilla(plantilla.texto, reparacion)
            respuesta["avisos"].append({
                "nombre": plantilla.nombre,
                "texto": texto,
                "enlace_whatsapp": generar_enlace_whatsapp_texto(reparacion, texto),
            })

    return jsonify(respuesta)


@reparaciones_bp.post("/<int:rep_id>/repuestos")
def añadir_repuesto(rep_id):
    """Asocia un repuesto usado a la reparación y descuenta stock. Los
    campos de trazabilidad (numero_serie, proveedor_compra_id,
    numero_factura_compra, fecha_compra) son opcionales."""
    reparacion = Reparacion.query.get_or_404(rep_id)
    data = request.get_json() or {}
    ordenes.exigir_abierta(reparacion, "no se le añaden piezas")
    repuesto = Repuesto.query.get_or_404(data.get("repuesto_id"))
    try:
        cantidad = int(data.get("cantidad", 1))
    except (TypeError, ValueError):
        cantidad = 0
    if cantidad < 1:
        return jsonify({"error": "La cantidad tiene que ser 1 o más"}), 400

    if repuesto.stock_actual < cantidad:
        return jsonify({"error": "Stock insuficiente de ese repuesto"}), 400

    uso = ReparacionRepuesto(
        reparacion_id=reparacion.id,
        repuesto_id=repuesto.id,
        cantidad=cantidad,
        precio_aplicado=data.get("precio_aplicado", repuesto.precio_venta),
        numero_serie=data.get("numero_serie"),
        proveedor_compra_id=data.get("proveedor_compra_id") or repuesto.proveedor_id,
        numero_factura_compra=data.get("numero_factura_compra"),
        fecha_compra=datetime.fromisoformat(data["fecha_compra"]).date() if data.get("fecha_compra") else None,
    )
    repuesto.stock_actual -= cantidad
    db.session.add(uso)
    db.session.commit()
    return jsonify(uso.to_dict()), 201



@reparaciones_bp.post("/<int:rep_id>/firma-entrega")
def firmar_entrega(rep_id):
    """Firma del cliente al recoger el equipo, dibujada en el mostrador
    (tablet o móvil del negocio, con tu sesión iniciada)."""
    reparacion = Reparacion.query.get_or_404(rep_id)
    data = request.get_json() or {}
    firma_png = data.get("firma_png")
    if not firma_png:
        return jsonify({"error": "Falta la firma"}), 400

    try:
        nombre_archivo, _ = guardar_firma_png(firma_png, reparacion.id, "entrega")
    except ValueError:
        return jsonify({"error": "La firma no ha llegado bien. Vuelve a dibujarla."}), 400
    firma = Firma(
        reparacion_id=reparacion.id,
        tipo="entrega",
        nombre_firmante=data.get("nombre_firmante") or (reparacion.cliente.nombre if reparacion.cliente else None),
        nombre_archivo=nombre_archivo,
    )
    db.session.add(firma)
    db.session.commit()
    return jsonify(firma.to_dict()), 201


@reparaciones_bp.get("/<int:rep_id>/firmas")
def listar_firmas(rep_id):
    firmas = Firma.query.filter_by(reparacion_id=rep_id).order_by(Firma.fecha.desc()).all()
    return jsonify([f.to_dict() for f in firmas])


@reparaciones_bp.post("/<int:rep_id>/checklist")
def añadir_checklist(rep_id):
    """Añade un punto a la hoja de trabajo de campo (ej. 'Router revisado')."""
    Reparacion.query.get_or_404(rep_id)
    data = request.get_json() or {}
    if not data.get("texto"):
        return jsonify({"error": "Falta el texto del punto"}), 400

    ultimo_orden = db.session.query(db.func.max(ChecklistItem.orden)).filter_by(reparacion_id=rep_id).scalar() or 0
    item = ChecklistItem(reparacion_id=rep_id, texto=data["texto"], orden=ultimo_orden + 1)
    db.session.add(item)
    db.session.commit()
    return jsonify(item.to_dict()), 201


@reparaciones_bp.get("/buscar-serie/<numero_serie>")
def buscar_por_serie(numero_serie):
    """Trazabilidad: dado un nº de serie, dice en qué reparación se usó,
    a qué proveedor se le compró, con qué factura y en qué fecha —
    para tramitar la garantía sin buscar papeles."""
    uso = ReparacionRepuesto.query.filter_by(numero_serie=numero_serie).order_by(ReparacionRepuesto.id.desc()).first()
    if not uso:
        return jsonify({"error": "No se encontró ningún repuesto con ese número de serie"}), 404

    reparacion = Reparacion.query.get(uso.reparacion_id)
    resultado = uso.to_dict()
    resultado["reparacion"] = {
        "id": reparacion.id,
        "numero_orden": reparacion.numero_orden,
        "cliente": reparacion.cliente.to_dict() if reparacion.cliente else None,
        "equipo": reparacion.equipo,
        "fecha_entrega": (reparacion.fecha_entrega.isoformat() + "Z") if reparacion.fecha_entrega else None,
    } if reparacion else None
    return jsonify(resultado)


@reparaciones_bp.post("/<int:rep_id>/cobrar-y-facturar")
def cobrar_y_facturar(rep_id):
    """1 clic: registra el cobro Y factura lo que esté cobrado sin facturar. O se guardan los dos, o ninguno."""
    from app import facturacion
    from app.cobros import ErrorCobro
    from app.routes.finanzas import leer_importe

    reparacion = Reparacion.query.get_or_404(rep_id)
    data = request.get_json() or {}
    if data.get("monto") in (None, ""):
        return jsonify({"error": "El monto es obligatorio"}), 400
    importe, error_importe = leer_importe(data["monto"])
    if error_importe:
        return jsonify({"error": error_importe}), 400
    try:
        cobro, factura, nuevo = facturacion.cobrar_y_emitir(reparacion, importe, facturacion.leer_operacion(data.get("id_operacion")),
                                                            data.get("concepto"), data.get("metodo_pago"), data.get("concepto_factura"))
    except facturacion.ErrorFactura as e:
        aviso = " (No se ha registrado el cobro: usa \"Registrar cobro\" si solo quieres cobrar.)" if "Ajustes" in str(e) else ""
        return jsonify({"error": str(e) + aviso}), e.codigo
    except ErrorCobro as e:
        return jsonify({"error": str(e)}), e.codigo
    return jsonify({"movimiento": cobro.to_dict(), "factura": factura.to_dict()}), 201 if nuevo else 200


@reparaciones_bp.delete("/<int:rep_id>")
def eliminar_reparacion(rep_id):
    """Borra una reparación por completo (botón "Eliminar" del menú ⋮ de las tablas).

    Solo se permite si NO tiene factura ni movimientos de caja (cobros o gastos):
    una factura emitida no se puede borrar nunca (obligación fiscal) y los cobros
    son parte de la contabilidad. En esos casos se devuelve un 409 con el motivo.

    Si se puede borrar, se borra con todo lo suyo: fotos y firmas (archivo y fila),
    comprobantes, checklist, tiempos de trabajo y recordatorios. Los repuestos que
    tenía asignados vuelven al stock. Las garantías con proveedores (RMA) que la
    mencionaban se conservan, solo se desvinculan de la orden."""
    import os
    from app.models import Factura, FotoReparacion, Comprobante, SesionTrabajo, Recordatorio, RMA, OrdenEliminada
    from app.firmas import ruta_completa as ruta_firma
    from app.routes.fotos import FOTOS_DIR

    reparacion = Reparacion.query.get_or_404(rep_id)
    numero = reparacion.numero_orden

    if Factura.query.filter_by(reparacion_id=rep_id).first():
        return jsonify({
            "error": "tiene_factura",
            "mensaje": f"La orden {numero} ya tiene una factura emitida y una factura no se puede borrar nunca (obligación fiscal). Si fue un error, emite una factura rectificativa.",
        }), 409

    if MovimientoFinanciero.query.filter_by(reparacion_id=rep_id).first():
        return jsonify({
            "error": "tiene_cobros",
            "mensaje": f"La orden {numero} tiene cobros o gastos registrados en Caja, así que no se puede borrar sin descuadrar la contabilidad. Si no se va a hacer, márcala como \"No reparable\".",
        }), 409

    # Archivos en disco: se recogen ahora y se borran DESPUÉS de confirmar el
    # borrado en la base de datos, para no quedarnos sin fotos si algo falla a medias.
    archivos_a_borrar = []

    for foto in FotoReparacion.query.filter_by(reparacion_id=rep_id).all():
        archivos_a_borrar.append(os.path.join(FOTOS_DIR, foto.nombre_archivo))
        db.session.delete(foto)

    for firma in Firma.query.filter_by(reparacion_id=rep_id).all():
        archivos_a_borrar.append(ruta_firma(firma.nombre_archivo))
        db.session.delete(firma)

    repuestos_devueltos = 0
    for uso in ReparacionRepuesto.query.filter_by(reparacion_id=rep_id).all():
        repuesto = Repuesto.query.get(uso.repuesto_id)
        if repuesto:
            repuesto.stock_actual += uso.cantidad
            repuestos_devueltos += uso.cantidad
        db.session.delete(uso)

    from app.models import PresupuestoDecision, VisitaMantenimiento
    PresupuestoDecision.query.filter_by(reparacion_id=rep_id).delete()
    for visita in VisitaMantenimiento.query.filter_by(reparacion_id=rep_id).all():
        if visita.firma_archivo:
            archivos_a_borrar.append(ruta_firma(visita.firma_archivo))
        db.session.delete(visita)
    Comprobante.query.filter_by(reparacion_id=rep_id).delete()
    ChecklistItem.query.filter_by(reparacion_id=rep_id).delete()
    SesionTrabajo.query.filter_by(reparacion_id=rep_id).delete()
    Recordatorio.query.filter_by(reparacion_id=rep_id).delete()
    RMA.query.filter_by(reparacion_id=rep_id).update({"reparacion_id": None})
    Reparacion.query.filter_by(garantia_de_id=rep_id).update({"garantia_de_id": None})
    # Primero se borra todo lo que cuelga de la orden y DESPUÉS la orden: si la base
    # de datos es PostgreSQL (que vigila estas relaciones), al revés daría error.
    db.session.flush()

    # Queda apuntado qué se borró (y así su número de orden no se reutiliza).
    db.session.add(OrdenEliminada(
        numero_orden=numero,
        cliente_nombre=reparacion.cliente.nombre if reparacion.cliente else None,
        equipo=reparacion.equipo,
    ))
    db.session.delete(reparacion)
    db.session.commit()

    for ruta in archivos_a_borrar:
        try:
            if os.path.exists(ruta):
                os.remove(ruta)
        except OSError:
            pass  # si un archivo no se puede borrar, la orden ya está eliminada igualmente

    return jsonify({"eliminado": True, "numero_orden": numero, "repuestos_devueltos": repuestos_devueltos})
