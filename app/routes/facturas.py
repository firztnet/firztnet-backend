from decimal import Decimal, InvalidOperation
from flask import Blueprint, request, jsonify, send_file
from app import facturacion
from app.cobros import ErrorCobro
from app.facturacion import ErrorFactura
from app.models import Factura, Reparacion, ConfiguracionNegocio
from app.pdf_generator import generar_pdf_factura

facturas_bp = Blueprint("facturas", __name__)


def datos_emisor_incompletos(negocio):
    """Una factura tiene que llevar el nombre, el NIF y la dirección de quien la emite.
    Devuelve el mensaje de error si falta algo, o None si está todo."""
    faltan = [que for que, valor in (("el NIF", negocio.nif), ("la dirección", negocio.direccion), ("el nombre del negocio", negocio.nombre_negocio)) if not (valor or "").strip()]
    if faltan:
        return "Para emitir facturas tienes que rellenar en Ajustes " + " y ".join(faltan) + ". Una factura sin esos datos no es válida."
    return None


def congelar_emisor(factura, negocio):
    """Copia TUS datos de negocio en la factura en el momento de emitirla."""
    factura.emisor_nombre = negocio.nombre_negocio
    factura.emisor_nif = negocio.nif
    factura.emisor_direccion = negocio.direccion
    factura.emisor_telefono = negocio.telefono
    factura.emisor_email = negocio.email


def _anio_madrid():
    # Año en hora de Madrid: la primera factura del 1 de enero a las 00:30 ya es del año nuevo.
    from app.horario import hoy_madrid
    return hoy_madrid().year


@facturas_bp.errorhandler(ErrorFactura)
def _error_factura(e):
    return jsonify({"error": str(e), **e.extra}), e.codigo


@facturas_bp.errorhandler(ErrorCobro)
def _ocupado(e):
    return jsonify({"error": str(e)}), e.codigo


@facturas_bp.post("")
def emitir_factura():
    """Factura lo cobrado en la orden que aún no esté en otra factura. Si al cliente le falta el NIF se puede emitir igual."""
    data = request.get_json() or {}
    reparacion = Reparacion.query.get_or_404(data.get("reparacion_id"))
    return jsonify(facturacion.emitir(reparacion, data.get("concepto")).to_dict()), 201


@facturas_bp.get("/<int:factura_id>/pdf")
def descargar_factura(factura_id):
    factura = Factura.query.get_or_404(factura_id)
    negocio = ConfiguracionNegocio.obtener()
    buffer = generar_pdf_factura(factura, factura.reparacion, factura.cliente, negocio)
    return send_file(buffer, mimetype="application/pdf", download_name=f"factura_{factura.numero}.pdf")


@facturas_bp.get("/reparacion/<int:rep_id>")
def facturas_de_reparacion(rep_id):
    """Para no duplicar: mira si esta reparación ya tiene factura emitida."""
    facturas = Factura.query.filter_by(reparacion_id=rep_id).order_by(Factura.id.desc()).all()
    return jsonify([f.to_dict() for f in facturas])


@facturas_bp.get("/reparacion/<int:rep_id>/pendiente")
def pendiente_de_facturar(rep_id):
    return jsonify({"pendiente": float(sum((m.monto for m in facturacion.cobros_sin_facturar(rep_id)), Decimal("0")))})


@facturas_bp.get("/revision")
def revision():
    return jsonify(facturacion.revisar())


@facturas_bp.post("/revision/<numero>")
def explicar_hueco(numero):
    facturacion.explicar_hueco(numero, (request.get_json() or {}).get("causa"))
    return jsonify(facturacion.revisar()), 201


@facturas_bp.post("/<int:factura_id>/rectificar")
def rectificar_factura(factura_id):
    """Emite una RECTIFICATIVA que sustituye a la original, sin tocarla ni borrarla: así lo exige la ley."""
    original = Factura.query.get_or_404(factura_id)
    if original.es_rectificativa:
        return jsonify({"error": "Esta factura ya es una rectificativa — no se puede rectificar una rectificativa. Rectifica la factura original."}), 400
    data = request.get_json() or {}
    motivo = (data.get("motivo") or "").strip()
    if not motivo:
        return jsonify({"error": "Indica el motivo de la rectificación (obligatorio para el registro)"}), 400
    nuevo = data.get("nuevo_total")
    if nuevo is not None:
        try:
            nuevo = Decimal(str(nuevo).replace(",", ".")).quantize(Decimal("0.01"))
        except InvalidOperation:
            nuevo = Decimal("NaN")
        if not nuevo.is_finite() or not 0 <= nuevo <= facturacion.IMPORTE_MAXIMO:
            return jsonify({"error": "El importe no es válido"}), 400
    return jsonify(facturacion.rectificar(factura_id, motivo, nuevo, data.get("concepto")).to_dict()), 201
