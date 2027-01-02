"""Registro de operaciones: quién, qué, sobre quién, cuándo, desde dónde, antes, después y resultado.

· Cada cambio se apunta en la MISMA operación que lo guarda: o quedan los dos, o ninguno.
· Al terminar cada petición se apunta su resultado. Las peligrosas se apuntan también al empezar: si Central se corta a
  mitad, queda el «empieza» sin su final.
· Solo se añade: la base impide editar o borrar. Cada apunte lleva la huella del anterior, así que un cambio hecho por
  fuera se nota (comprobar()).
· No guarda secretos ni datos personales: de los textos solo se ve el valor de los campos de TEXTOS; del resto, que cambió.
· Lo que mandan los sistemas y las tiendas cada pocos minutos no se apunta, salvo el dinero y las suspensiones.
"""
import hashlib
import json
import secrets
from datetime import date, datetime, timezone
from decimal import Decimal

from flask import g, has_request_context, request
from sqlalchemy import event, inspect, text

INTERNAS = {"auditoria", "auditoria_cabeza", "sesiones_acceso", "acceso", "codigos_recuperacion", "visitas_web", "eventos_web"}
# Lo único que se apunta cuando no eres tú: dinero, documentos y suspensiones
CRITICAS = {"ventas": None, "facturas": None, "movimientos_financieros": None, "operaciones_cobro": None, "presupuestos_decisiones": None,
            "registros_rgpd": None, "locales_clientes": {"suspendido_impago_en", "suspendido_por_impago", "aviso_impago_en", "impago_exento"}}
TEXTOS = {"estado", "estado_actual", "sistema", "slug", "tipo", "tipo_trabajo", "negocio", "metodo", "metodo_pago", "numero", "numero_orden",
          "plan", "renueva", "renueva_antes", "presupuesto_estado", "resolucion", "referencia", "periodo", "decision", "resultado", "version",
          "clase", "impago_json", "modulos_json", "precios_modulos_json", "aviso_impago", "aviso_impago_por", "propuesto_impago"}
MIRAR = {"visitas_vistas_hasta"}  # cambian solo por abrir una pantalla
SIN_APUNTAR = {"estadisticas.marcar_vistas", "auth.login"}  # el acceso se apunta con su propio detalle


def _valor(campo, v):
    if v is None or isinstance(v, (bool, int, float)):
        return v
    if isinstance(v, Decimal):
        return float(v)
    if isinstance(v, (datetime, date)):
        return v.isoformat()
    return str(v)[:300] if campo in TEXTOS else "(texto)"


def _quien():
    if not has_request_context():
        return "Central (automático)"
    s = g.get("sesion")
    if s:
        return s["usuario"]
    ruta = request.path
    if ruta.startswith("/api/central/pos/entrada/"):
        return "tienda o reparto"
    if ruta.startswith("/api/central/entrada/"):
        return "sistema conectado"
    return "cliente (enlace público)" if ruta.startswith(("/api/seguimiento/", "/api/propuestas/publico/")) else "sin sesión"


def huella(f):
    datos = [f[k] for k in ("fecha", "peticion", "quien", "sesion_id", "ip", "accion", "sobre", "cambios", "resultado", "anterior")]
    return hashlib.sha256(json.dumps(datos, ensure_ascii=False).encode()).hexdigest()


def _anotar(con, accion, resultado, sobre=None, cambios=None, quien=None):
    """Dentro de la operación en curso. Coge primero el turno de escritura: dos apuntes a la vez no comparten «anterior»."""
    from app.ip import ip_cliente
    con.execute(text("UPDATE auditoria_cabeza SET turno = turno + 1 WHERE id = 1"))
    en_peticion = has_request_context()
    sesion = g.get("sesion") if en_peticion else None
    f = {"fecha": datetime.now(timezone.utc).isoformat(timespec="milliseconds"), "peticion": g.get("peticion") if en_peticion else None,
         "quien": str(quien or _quien())[:80], "sesion_id": sesion["id"] if sesion else None, "ip": (ip_cliente() or None) if en_peticion else None,
         "accion": accion[:80], "sobre": sobre[:160] if sobre else None,
         "cambios": json.dumps(cambios, ensure_ascii=False) if cambios else None, "resultado": str(resultado)[:20],
         "anterior": con.execute(text("SELECT huella FROM auditoria_cabeza WHERE id = 1")).scalar()}
    f["huella"] = huella(f)
    con.execute(text("INSERT INTO auditoria (fecha, peticion, quien, sesion_id, ip, accion, sobre, cambios, resultado, anterior, huella) "
                     "VALUES (:fecha, :peticion, :quien, :sesion_id, :ip, :accion, :sobre, :cambios, :resultado, :anterior, :huella)"), f)
    con.execute(text("UPDATE auditoria_cabeza SET huella = :h, ultimo_id = (SELECT MAX(id) FROM auditoria) WHERE id = 1"), {"h": f["huella"]})


def apuntar(accion, resultado, sobre=None, quien=None):
    """Un apunte suelto, guardado ya."""
    from app import db
    db.session.rollback()
    with db.engine.begin() as con:
        _anotar(con, accion, resultado, sobre, quien=quien)


def _nombre(obj):
    """A qué se refiere, sin datos personales: «parking/mi-parking», «facturas 2027-F0003», «clientes 12»."""
    tabla = obj.__tablename__
    if tabla == "locales_clientes":
        return f"{obj.sistema}/{obj.slug}"
    numero = next((getattr(obj, c) for c in ("numero", "numero_orden", "referencia") if getattr(obj, c, None)), None)
    return f"{tabla} {numero or inspect(obj).mapper.primary_key_from_instance(obj)[0]}"


def _vigilar(tabla):
    """False: no se apunta. None: todo. Un conjunto: solo si cambia alguno de esos campos."""
    if tabla in INTERNAS:
        return False
    if has_request_context() and g.get("sesion"):
        return None
    return CRITICAS.get(tabla, False)


def _tras_guardar(session, _contexto):
    for que, objetos in (("crear", session.new), ("cambiar", session.dirty), ("borrar", session.deleted)):
        for obj in list(objetos):
            campos = _vigilar(obj.__tablename__)
            if campos is False:
                continue
            cambios = {}
            for c in inspect(obj).mapper.column_attrs:
                h = inspect(obj).attrs[c.key].history
                if que == "cambiar":
                    if h.has_changes():
                        cambios[c.key] = [_valor(c.key, h.deleted[0]) if h.deleted else "(no leído)", _valor(c.key, h.added[0] if h.added else None)]
                else:
                    v = obj.__dict__.get(c.key)
                    if v is not None:
                        cambios[c.key] = [None, _valor(c.key, v)] if que == "crear" else [_valor(c.key, v), None]
            if set(cambios) - MIRAR and (campos is None or campos & set(cambios)):
                _anotar(session.connection(), que, "guardado", _nombre(obj), cambios)


def _en_bloque(estado):
    """UPDATE y DELETE de muchas filas a la vez: se apunta que ha pasado, no fila a fila."""
    if not (estado.is_update or estado.is_delete):
        return
    tabla = getattr(getattr(estado.statement, "table", None), "name", None)
    campos = _vigilar(tabla)
    if tabla and (campos is None or (campos is not False and estado.is_delete)):
        _anotar(estado.session.connection(), "borrar varios" if estado.is_delete else "cambiar varios", "guardado", tabla)


def sobre_de_la_ruta():
    datos = request.view_args or {}
    if "local_id" in datos:
        from app import db
        from app.models import LocalCliente
        l = db.session.get(LocalCliente, datos["local_id"])
        if l:
            return f"{l.sistema}/{l.slug}"
    return " ".join(f"{k}={v}" for k, v in datos.items() if isinstance(v, int) or k in ("sistema", "clave", "accion", "numero")) or None


def registrar(app, db, peligrosas):
    event.listen(db.session, "after_flush", _tras_guardar)
    event.listen(db.session, "do_orm_execute", _en_bloque)

    @app.before_request
    def _empieza():
        g.peticion = secrets.token_hex(6)
        if g.get("sesion") and (request.method in ("POST", "PUT", "PATCH", "DELETE") or request.endpoint in peligrosas):
            g.apuntar = request.endpoint not in SIN_APUNTAR
            g.sobre = sobre_de_la_ruta()
            if request.endpoint in peligrosas:
                apuntar(request.endpoint, "empieza", g.sobre)

    @app.after_request
    def _termina(respuesta):
        if g.get("apuntar"):
            try:
                apuntar(request.endpoint or request.path, respuesta.status_code, g.get("sobre"))
            except Exception as e:  # noqa: BLE001  (la operación ya está hecha y su cambio ya está apuntado)
                print("Registro: no se pudo apuntar el resultado:", type(e).__name__, e, flush=True)
        return respuesta


def comprobar():
    """Repasa la cadena entera. Dice el primer apunte que no cuadra."""
    from app import db
    anterior, total, ultimo = "inicio", 0, 0
    with db.engine.connect() as con:
        cabeza = con.execute(text("SELECT ultimo_id, huella FROM auditoria_cabeza WHERE id = 1")).mappings().first()
        for f in con.execution_options(yield_per=500).execute(text("SELECT * FROM auditoria WHERE id <= :u ORDER BY id"), {"u": cabeza["ultimo_id"]}).mappings():
            if f["anterior"] != anterior or huella(f) != f["huella"]:
                return {"bien": False, "total": total, "falla_en": f["id"]}
            anterior, total, ultimo = f["huella"], total + 1, f["id"]
    bien = (ultimo, anterior) == (cabeza["ultimo_id"], cabeza["huella"])
    return {"bien": bien, "total": total, "falla_en": None if bien else ultimo + 1, "huella": anterior}
