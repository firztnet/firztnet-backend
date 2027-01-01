import json

from flask import Blueprint, jsonify, request
from app.auditoria import comprobar
from app.models import Auditoria

auditoria_bp = Blueprint("auditoria", __name__)
POR_PAGINA = 60


@auditoria_bp.get("")
def listar():
    """Del más nuevo al más antiguo. ?antes_de=id para seguir; ?q= busca en la acción y en sobre quién."""
    q = Auditoria.query
    antes = request.args.get("antes_de", type=int)
    if antes:
        q = q.filter(Auditoria.id < antes)
    busca = (request.args.get("q") or "").strip()[:80]
    if busca:
        q = q.filter(Auditoria.accion.contains(busca, autoescape=True) | Auditoria.sobre.contains(busca, autoescape=True) | Auditoria.quien.contains(busca, autoescape=True))
    filas = q.order_by(Auditoria.id.desc()).limit(POR_PAGINA + 1).all()
    return jsonify({"hay_mas": len(filas) > POR_PAGINA, "apuntes": [
        {"id": f.id, "fecha": f.fecha, "peticion": f.peticion, "quien": f.quien, "sesion_id": f.sesion_id, "ip": f.ip, "accion": f.accion,
         "sobre": f.sobre, "cambios": json.loads(f.cambios) if f.cambios else None, "resultado": f.resultado} for f in filas[:POR_PAGINA]]})


@auditoria_bp.get("/comprobar")
def repasar():
    return jsonify(comprobar())
