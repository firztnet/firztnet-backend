from decimal import Decimal, InvalidOperation
from flask import Blueprint, request, jsonify, send_file
from app import db, ordenes
from app.models import Reparacion, ConfiguracionNegocio
from app.pdf_generator import generar_pdf_presupuesto
from app.firmas import ruta_completa
from app.presupuestos_firmados import cambiar, firma_vigente

presupuestos_bp = Blueprint("presupuestos", __name__)


@presupuestos_bp.post("/reparaciones/<int:rep_id>/presupuesto")
def crear_o_editar_presupuesto(rep_id):
    """Crea o cambia el presupuesto. Si cambia algo de lo que ya había, es una versión nueva y el cliente tiene que aceptarla."""
    reparacion = Reparacion.query.get_or_404(rep_id)
    ordenes.exigir_abierta(reparacion, "el presupuesto no cambia")
    data = request.get_json() or {}
    try:
        importe = Decimal(str(data.get("importe")).strip().replace(",", ".")).quantize(Decimal("0.01"))
    except InvalidOperation:
        return jsonify({"error": "Falta el importe o no es un número"}), 400
    if not importe.is_finite() or not 0 <= importe <= 100000:
        return jsonify({"error": "El importe no es válido"}), 400
    cambiar(reparacion, importe, data.get("descripcion"))
    db.session.commit()
    return jsonify(reparacion.to_dict())


@presupuestos_bp.post("/reparaciones/<int:rep_id>/presupuesto/de-palabra")
def contestar_de_palabra(rep_id):
    """El cliente te lo ha dicho en persona o por teléfono."""
    aceptado = (request.get_json() or {}).get("aceptado")
    if not isinstance(aceptado, bool):
        return jsonify({"error": "Falta indicar si lo acepta o no"}), 400
    ordenes.en_turno(rep_id, lambda r: ordenes.de_palabra(r, aceptado))
    return jsonify(Reparacion.query.get_or_404(rep_id).to_dict())


@presupuestos_bp.get("/reparaciones/<int:rep_id>/presupuesto/pdf")
def descargar_presupuesto(rep_id):
    """Para que tú (el técnico) lo veas o imprimas — regenerado al
    vuelo, incluye la firma si el cliente ya lo aceptó."""
    reparacion = Reparacion.query.get_or_404(rep_id)
    if reparacion.presupuesto_importe is None:
        return jsonify({"error": "Esta reparación todavía no tiene presupuesto"}), 400

    negocio = ConfiguracionNegocio.obtener()
    firma = firma_vigente(reparacion)
    firma_ruta = ruta_completa(firma.nombre_archivo) if firma else None

    buffer = generar_pdf_presupuesto(reparacion, negocio, firma_ruta)
    return send_file(buffer, mimetype="application/pdf", download_name=f"presupuesto_{reparacion.numero_orden}.pdf")
