"""Protege toda la API menos lo público: cada petición trae una ficha firmada de una sesión que tiene que seguir abierta."""
from datetime import datetime

import jwt
from flask import g, jsonify, request

RUTAS_PUBLICAS = ("/api/auth/login", "/api/salud", "/api/estadisticas/visita", "/api/estadisticas/evento", "/api/auth/aviso-navegador")
PREFIJOS_PUBLICOS = (
    "/api/seguimiento/",  # la URL cambia por reparación (token)
    "/api/propuestas/publico/",  # el cliente abre su presupuesto con el enlace (token), sin login
    "/api/central/entrada/",  # tus otros sistemas: entran con su propia clave (CLAVES_SISTEMAS), no con login
    "/api/central/pos/entrada/",  # el punto de venta de cada tienda: entra con su credencial de equipo, no con login
)


def _dice(campo, *valores):
    datos = request.get_json(silent=True)
    return isinstance(datos, dict) and datos.get(campo) in valores


def _cambia_telegram():
    """Las copias diarias van a ese chat: cambiarlo es como descargarlas."""
    from app.models import ConfiguracionNegocio
    datos = request.get_json(silent=True)
    return isinstance(datos, dict) and "telegram_chat_id" in datos and (datos["telegram_chat_id"] or "") != (ConfiguracionNegocio.obtener().telegram_chat_id or "")


# Con el código activado, piden uno de hace menos de 10 minutos. El valor dice cuándo: siempre, o según lo que se mande.
PELIGROSAS = {
    "central.eliminar_cliente": None, "central.abrir_panel_sistema": None, "central.confirmar_suspension": None, "central.guardar_impagos": None,
    "central.cambiar_suspension": lambda: not _dice("accion", "reactivar"),
    "backup.descargar_backup": None, "configuracion.actualizar_configuracion": _cambia_telegram,
    "ventas.borrar_venta": None, "clientes.olvidar_cliente": None,
    "pos.borrar_tienda": None, "pos.desactivar_equipo": None, "pos.codigo_rescate": None, "pos.licencia_manual": None, "pos.descargar_copia": None, "pos.subir_version": None,
    "auth.cambiar_clave": None, "auth.quitar_codigo": None, "auth.nuevos_de_recuperacion": None,
}


def generar_token(usuario, ficha, caduca, secret_key):
    return jwt.encode({"sub": usuario, "jti": ficha, "exp": caduca}, secret_key, algorithm="HS256")


def registrar_proteccion(app):
    @app.before_request
    def _verificar_token():
        # El navegador manda una petición OPTIONS antes de cada POST/PUT/PATCH entre dominios distintos (CORS): si no
        # pasa siempre, bloquea también las de verdad.
        if request.method == "OPTIONS":
            return None
        if request.path in RUTAS_PUBLICAS or request.path.startswith(PREFIJOS_PUBLICOS) or not request.path.startswith("/api/"):
            return None
        from app import acceso
        cabecera = request.headers.get("Authorization", "")
        if not cabecera.startswith("Bearer "):
            return jsonify({"error": "No autorizado"}), 401
        try:
            ficha = jwt.decode(cabecera[7:], app.config["SECRET_KEY"], algorithms=["HS256"], options={"require": ["exp", "jti"]})["jti"]
        except jwt.PyJWTError:
            return jsonify({"error": "Sesión expirada o inválida"}), 401
        g.sesion = acceso.buscar_sesion(ficha)
        if not g.sesion:
            return jsonify({"error": "La sesión se ha cerrado. Vuelve a entrar."}), 401

        if request.endpoint in PELIGROSAS and acceso.codigo_activo():
            cuando = PELIGROSAS[request.endpoint]
            reciente = g.sesion["codigo_en"] and datetime.utcnow() - g.sesion["codigo_en"] < acceso.CODIGO_RECIENTE
            if not reciente and (cuando is None or cuando()):
                from app.auditoria import apuntar, sobre_de_la_ruta
                apuntar(request.endpoint, "falta el código", sobre_de_la_ruta())
                return jsonify({"error": "Escribe el código de tu aplicación para seguir", "pide_codigo_reciente": True}), 403
        return None
