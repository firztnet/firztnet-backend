from app import create_app, db
from app.models import Estado, Cliente, Reparacion, PlantillaMensaje
from app.base_datos import cerrojo, poner_al_dia
import os
import secrets

app = create_app()

ESTADOS_INICIALES = [
    ("recibido", "Recibido", 1),
    ("diagnostico", "Diagnóstico", 2),
    ("reparacion", "En reparación", 3),
    ("listo", "Listo para entrega", 4),
    ("entregado", "Entregado", 5),
    ("no_reparable", "No reparable", 6),
    ("contratado", "Contratado", 7),
    ("en_proceso", "En proceso", 8),
    ("completado", "Completado", 9),
]

PLANTILLAS_INICIALES = [
    ("Equipo listo para retirar", "Hola {cliente}, tu equipo {equipo} está listo. Total: {monto}€. Horario de atención: 9 a 18h.", "listo"),
    ("Esperando repuesto", "Hola {cliente}, tu equipo ({equipo}, orden {numero_orden}) está a la espera de un repuesto. Te avisaremos en cuanto llegue.", None),
    ("Diagnóstico y firma", "Hola {cliente}, ya tenemos el diagnóstico de tu {equipo}. Revisa y aprueba el presupuesto aquí: {enlace_seguimiento}", "diagnostico"),
    ("Presupuesto pendiente de aprobación", "Hola {cliente}, te hemos preparado el presupuesto de tu equipo ({equipo}). Revísalo y fírmalo aquí: {enlace_seguimiento}", None),
]

# Se ejecuta siempre al importar el módulo (tanto con `python run.py` en
# local como con gunicorn en producción), para que las tablas y los
# estados iniciales existan sin depender de cómo se arranque la app.
# Con el cerrojo, dos arranques a la vez no se pisan: el segundo espera y ve que ya está hecho.
with app.app_context(), cerrojo(app.config["SQLALCHEMY_DATABASE_URI"]):
    poner_al_dia(app.config["SQLALCHEMY_DATABASE_URI"], db.metadata)  # ver app/base_datos.py

    if Estado.query.count() == 0:
        for codigo, nombre, orden in ESTADOS_INICIALES:
            db.session.add(Estado(codigo=codigo, nombre=nombre, orden=orden))
        db.session.commit()

    # Si la base de datos ya existía (con solo los 6 estados de taller),
    # añade los 3 nuevos de "servicio a domicilio" sin duplicar nada.
    codigos_existentes = {e.codigo for e in Estado.query.all()}
    for codigo, nombre, orden in ESTADOS_INICIALES:
        if codigo not in codigos_existentes:
            db.session.add(Estado(codigo=codigo, nombre=nombre, orden=orden))
    db.session.commit()

    # Asigna código a clientes ya existentes que se crearon antes de que
    # este campo existiera (por si la base de datos ya tenía clientes).
    # Los CONTACTOS (mensajes de las webs que todavía no son clientes) se saltan:
    # su código se les da al pulsar "Convertir en cliente". Y se usa el mismo contador
    # que el resto, no el id de la fila, para no repetir un código ya concedido
    # (el código es único y un choque aquí impediría arrancar el servidor).
    from app.routes.clientes import generar_codigo_cliente
    sin_codigo = Cliente.query.filter(Cliente.codigo.is_(None), Cliente.es_contacto.isnot(True)).order_by(Cliente.id).all()
    for cliente in sin_codigo:
        cliente.codigo = generar_codigo_cliente()
    if sin_codigo:
        db.session.commit()

    # Igual, pero para el token de la página pública de seguimiento.
    sin_token = Reparacion.query.filter(Reparacion.token_seguimiento.is_(None)).all()
    for reparacion in sin_token:
        reparacion.token_seguimiento = secrets.token_hex(8)
    if sin_token:
        db.session.commit()

    if PlantillaMensaje.query.count() == 0:
        for nombre, texto, estado_disparador in PLANTILLAS_INICIALES:
            db.session.add(PlantillaMensaje(nombre=nombre, texto=texto, estado_disparador=estado_disparador))
        db.session.commit()

    # Avisa por Telegram si la base de datos, fotos o firmas no están en el disco permanente.
    from app import comprobar_almacenamiento
    comprobar_almacenamiento(app)

if __name__ == "__main__":
    app.run(debug=False, host="0.0.0.0", port=int(os.environ.get("PORT", 5000)))
