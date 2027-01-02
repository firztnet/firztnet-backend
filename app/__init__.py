from flask import Flask
from flask_sqlalchemy import SQLAlchemy
from flask_cors import CORS
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from app.auth import PELIGROSAS, registrar_proteccion
import os

db = SQLAlchemy()
# Aviso: el almacenamiento en memoria de Flask-Limiter asume UN SOLO
# proceso (igual que el backup automático) — el Procfile actual no usa
# --workers, así que vale. Si algún día escalas a varios workers,
# habría que pasar a un almacenamiento compartido (ej. Redis).
limiter = Limiter(get_remote_address, default_limits=[])


def _origenes_permitidos():
    """De dónde puede llegar tráfico a esta API. Por defecto, solo tu
    propio panel — y localhost, para poder seguir probando en tu
    ordenador durante el desarrollo. Añade más dominios (ej. si compras
    firztnet.es) con la variable de entorno ORIGENES_EXTRA, separados
    por comas."""
    origenes = [
        os.environ.get("FRONTEND_URL", "https://central.firztnet.es").strip().rstrip("/"),
        "https://reparaciones.firztnet.es",
        # Firztnet Central con su dirección propia (10/12/2026): la misma web que reparaciones.firztnet.es
        "https://central.firztnet.es",
        # Dirección antigua: se sigue aceptando para que las etiquetas QR ya impresas sigan valiendo.
        "https://firztnet-preview.vercel.app",
        # Tarjeta digital: cuenta visitas y clics y envía el formulario «¿Te llamo yo?»
        "https://tarjeta.firztnet.es",
    ]
    if not en_railway():
        origenes += ["http://localhost:5173", "http://localhost:3000"]  # solo para probar en tu ordenador
    extra = os.environ.get("ORIGENES_EXTRA", "")
    origenes += [o.strip().rstrip("/") for o in extra.split(",") if o.strip()]
    return list(dict.fromkeys(origenes))


CLAVES_POR_DEFECTO = {
    "SECRET_KEY": "cambia-esta-clave-en-produccion",
    "ADMIN_PASSWORD": "cambia-esta-contraseña",
}


def en_railway():
    """Railway pone estas variables él solo en cada despliegue."""
    return any(os.environ.get(v) for v in ("RAILWAY_ENVIRONMENT", "RAILWAY_ENVIRONMENT_NAME", "RAILWAY_PROJECT_ID"))


def _exigir_claves_propias(app):
    """En Railway, el servidor NO arranca si falta SECRET_KEY o ADMIN_PASSWORD
    (o si siguen con el valor de ejemplo del código). Con la SECRET_KEY de
    ejemplo, cualquiera que la conozca podría fabricarse un acceso al panel
    sin saber tu contraseña. Mejor que no arranque a que arranque abierto."""
    if not en_railway():
        return  # en tu ordenador se puede probar con las de ejemplo
    problemas = []
    for nombre, valor_ejemplo in CLAVES_POR_DEFECTO.items():
        valor = app.config.get(nombre) or ""
        if not valor or valor == valor_ejemplo:
            problemas.append(f"{nombre} no está configurada en Railway (se está usando la de ejemplo del código)")
    if problemas:
        raise RuntimeError(
            "El servidor no arranca por seguridad: " + "; ".join(problemas)
            + ". Añádelas en Railway > tu servicio > Variables y vuelve a desplegar."
        )


def comprobar_almacenamiento(app):
    """Al arrancar en Railway, comprueba que la base de datos, las fotos y las
    firmas se guardan en el disco permanente (el "volumen"). Si algo está fuera,
    se borraría en el siguiente despliegue: en ese caso te avisa por Telegram.
    No para el servidor; solo avisa."""
    if not en_railway():
        return
    from app.routes.fotos import FOTOS_DIR
    from app.firmas import FIRMAS_DIR

    volumen = os.environ.get("RAILWAY_VOLUME_MOUNT_PATH")
    uri = app.config["SQLALCHEMY_DATABASE_URI"]
    rutas = {"las fotos": FOTOS_DIR, "las firmas": FIRMAS_DIR}
    if uri.startswith("sqlite"):
        rutas["la base de datos"] = uri[len("sqlite:///"):]  # "sqlite:////data/x.db" -> "/data/x.db"

    if not volumen:
        fuera = list(rutas.keys())
        motivo = "porque este servicio no tiene ningún disco permanente (volumen) conectado"
    else:
        raiz = os.path.abspath(volumen)
        fuera = [que for que, ruta in rutas.items() if not os.path.abspath(ruta).startswith(raiz + os.sep) and os.path.abspath(ruta) != raiz]
        motivo = f"porque están fuera del disco permanente ({volumen})"

    if len(app.config.get("SECRET_KEY") or "") < 32:
        from app.notificaciones import enviar_telegram
        try:
            enviar_telegram("⚠️ AVISO DE SEGURIDAD de Firztnet: tu SECRET_KEY de Railway es corta. "
                            "Conviene cambiarla por una de al menos 32 caracteres (tendrás que volver a iniciar sesión).")
        except Exception:
            pass

    if fuera:
        from app.notificaciones import enviar_telegram
        try:
            enviar_telegram(
                "⚠️ AVISO DE CONFIGURACIÓN de Firztnet: " + ", ".join(fuera)
                + f" se perderían en el próximo despliegue, {motivo}. "
                "Revisa en Railway las variables DATABASE_URL, FOTOS_DIR y FIRMAS_DIR."
            )
        except Exception:
            pass


def create_app(tareas=True):
    """«tareas=False»: sin copia diaria ni vigilancia (para gestionar la base a mano)."""
    app = Flask(__name__)
    app.config.from_object("config.Config")
    _exigir_claves_propias(app)

    # Railway pasa cada petición por su propio "proxy": sin esto, el servidor ve
    # la misma IP (la del proxy) para todo el mundo, y los límites de intentos
    # (login, seguimiento público) se compartían entre todos — un desconocido
    # podía dejarte a TI sin poder entrar. ProxyFix toma la IP real que añade Railway.
    from werkzeug.middleware.proxy_fix import ProxyFix
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1)

    db.init_app(app)
    CORS(app, origins=_origenes_permitidos())  # solo tu panel (y localhost en desarrollo) puede llamar a esta API
    registrar_proteccion(app)  # exige login (token) en toda la API
    from app.auditoria import registrar
    registrar(app, db, PELIGROSAS)  # después de la protección: ya se sabe quién es
    limiter.init_app(app)

    from app.routes.auth import auth_bp
    from app.routes.auditoria import auditoria_bp
    from app.routes.clientes import clientes_bp
    from app.routes.reparaciones import reparaciones_bp
    from app.routes.repuestos import repuestos_bp
    from app.routes.proveedores import proveedores_bp
    from app.routes.finanzas import finanzas_bp
    from app.routes.reportes import reportes_bp
    from app.routes.comprobantes import comprobantes_bp
    from app.routes.configuracion import configuracion_bp
    from app.routes.recibos import recibos_bp
    from app.routes.facturas import facturas_bp
    from app.routes.seguimiento import seguimiento_bp
    from app.routes.fotos import fotos_bp
    from app.routes.checklist import checklist_bp
    from app.routes.presupuestos import presupuestos_bp
    from app.routes.plantillas import plantillas_bp
    from app.routes.rma import rma_bp
    from app.routes.solicitudes import solicitudes_bp
    from app.routes.sugerencias import sugerencias_bp
    from app.routes.backup import backup_bp
    from app.routes.sesiones import sesiones_bp
    from app.routes.conocimiento import conocimiento_bp
    from app.routes.recordatorios import recordatorios_bp
    from app.routes.parte_trabajo import parte_trabajo_bp
    from app.routes.estadisticas import estadisticas_bp
    from app.routes.ventas import ventas_bp
    from app.routes.mantenimientos import mantenimientos_bp
    from app.routes.flota import flota_bp
    from app.routes.pos import pos_bp
    from app.routes.pos_pedidos import pedidos_bp
    from app.routes.central import central_bp
    from app.routes.propuestas import propuestas_bp
    # Ojo: «import app.routes...» aquí taparía la variable «app» (el servidor); por eso se importa así
    from app.routes import central_extra as _central_extra  # noqa: F401  (riesgo, cobros, copias, estado público, respuestas rápidas)
    from app.routes import central_ingresos as _central_ingresos  # noqa: F401  (Ingresos: lo cobrado por sección y por cliente)

    app.register_blueprint(auth_bp, url_prefix="/api/auth")
    app.register_blueprint(auditoria_bp, url_prefix="/api/auditoria")
    app.register_blueprint(clientes_bp, url_prefix="/api/clientes")
    app.register_blueprint(reparaciones_bp, url_prefix="/api/reparaciones")
    app.register_blueprint(repuestos_bp, url_prefix="/api/repuestos")
    app.register_blueprint(proveedores_bp, url_prefix="/api/proveedores")
    app.register_blueprint(finanzas_bp, url_prefix="/api/finanzas")
    app.register_blueprint(reportes_bp, url_prefix="/api/reportes")
    app.register_blueprint(comprobantes_bp, url_prefix="/api/comprobantes")
    app.register_blueprint(configuracion_bp, url_prefix="/api/configuracion")
    app.register_blueprint(recibos_bp, url_prefix="/api/recibos")
    app.register_blueprint(facturas_bp, url_prefix="/api/facturas")
    app.register_blueprint(seguimiento_bp, url_prefix="/api/seguimiento")
    app.register_blueprint(fotos_bp, url_prefix="/api")
    app.register_blueprint(checklist_bp, url_prefix="/api/checklist")
    app.register_blueprint(presupuestos_bp, url_prefix="/api")
    app.register_blueprint(plantillas_bp, url_prefix="/api/plantillas")
    app.register_blueprint(rma_bp, url_prefix="/api/rma")
    app.register_blueprint(solicitudes_bp, url_prefix="/api/solicitudes")
    app.register_blueprint(sugerencias_bp, url_prefix="/api/sugerencias")
    app.register_blueprint(backup_bp, url_prefix="/api/backup")
    app.register_blueprint(sesiones_bp, url_prefix="/api")
    app.register_blueprint(conocimiento_bp, url_prefix="/api/conocimiento")
    app.register_blueprint(recordatorios_bp, url_prefix="/api/recordatorios")
    app.register_blueprint(parte_trabajo_bp, url_prefix="/api")
    app.register_blueprint(estadisticas_bp, url_prefix="/api/estadisticas")
    app.register_blueprint(ventas_bp, url_prefix="/api/ventas")
    app.register_blueprint(mantenimientos_bp, url_prefix="/api/mantenimientos")
    app.register_blueprint(flota_bp, url_prefix="/api/flota")
    app.register_blueprint(pos_bp, url_prefix="/api/central/pos")
    app.register_blueprint(pedidos_bp, url_prefix="/api/central/pos/entrada/pedidos")  # extra «Pedidos a domicilio»: tienda, vecinos y repartidores
    app.register_blueprint(central_bp, url_prefix="/api/central")
    app.register_blueprint(propuestas_bp, url_prefix="/api/propuestas")  # presupuestos de proyectos (webs, sistemas…)

    @app.get("/api/salud")
    def salud():
        # «version»: el cambio de GitHub que está publicado (Railway lo pone él solo); sirve para confirmar cada despliegue.
        # También se comprueba que la base de datos responde: si no, «error» y código 503 (lo ve el vigilante externo).
        from sqlalchemy import text
        version = (os.environ.get("RAILWAY_GIT_COMMIT_SHA") or "local")[:7]
        try:
            db.session.execute(text("SELECT 1"))
        except Exception:
            db.session.rollback()
            return {"estado": "error", "base_de_datos": "no responde", "servicio": "Firztnet - gestión de reparaciones", "version": version}, 503
        return {"estado": "ok", "base_de_datos": "ok", "servicio": "Firztnet - gestión de reparaciones", "version": version}

    @app.get("/api/wifi/estado")
    def estado_wifi():
        from app.secretos import estado
        return estado()

    @app.errorhandler(413)
    def _archivo_demasiado_grande(e):
        from flask import jsonify
        return jsonify({"error": "El archivo (o la suma de archivos) supera el límite de 30 MB por subida."}), 413

    @app.errorhandler(429)
    def _demasiadas_peticiones(e):
        from flask import jsonify, request
        if request.path == "/api/auth/login":
            from app.notificaciones import enviar_telegram
            from app.ip import ip_para_avisos
            try:
                enviar_telegram(f"🚨 POSIBLE ATAQUE: se ha bloqueado el login por demasiados intentos fallidos seguidos.\nIP: {ip_para_avisos()}")
            except Exception:
                pass
        return jsonify({"error": "Demasiados intentos seguidos. Espera un minuto y vuelve a intentarlo."}), 429

    @app.after_request
    def _cabeceras_seguridad(response):
        """Protecciones estándar de navegador, sin coste ni configuración:
        evitan que un navegador "adivine" el tipo de un archivo subido
        (X-Content-Type-Options), que alguien intente meter tu panel
        dentro de un iframe ajeno para engañar a un usuario
        (X-Frame-Options), y refuerzan que todo vaya siempre por HTTPS
        (Strict-Transport-Security)."""
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
        response.headers["Content-Security-Policy-Report-Only"] = "default-src 'none'; frame-ancestors 'none'"  # aquí no hay páginas: solo datos
        return response

    if tareas:
        _programar_backup_automatico(app)
        _programar_vigilancia(app)

    return app


def _firma_registro():
    """La huella del registro, fuera de Central: si alguien lo rehiciera entero, ya no coincidiría con la de Telegram."""
    from app.auditoria import comprobar
    try:
        c = comprobar()
        return f"\nRegistro: {c['total']} apuntes · {c['huella'][:16]}" if c["bien"] else f"\n🚨 El registro de operaciones NO cuadra desde el apunte {c['falla_en']}"
    except Exception:
        return "\n⚠️ No se ha podido comprobar el registro de operaciones"


def _programar_backup_automatico(app):
    """Backup diario automático (a las 4:00 UTC), enviado por Telegram
    si lo tienes configurado — si no, no hace nada (no rompe nada).

    Aviso: esto asume UN SOLO proceso de gunicorn (el Procfile actual
    no especifica --workers, así que por defecto es 1). Si algún día
    escalas a varios workers, esta tarea se dispararía una vez por
    worker — habría que moverla a un servicio de cron aparte en ese
    caso."""
    import os
    if os.environ.get("DESACTIVAR_BACKUP_AUTOMATICO") == "true":
        return

    try:
        from apscheduler.schedulers.background import BackgroundScheduler
    except ImportError:
        return  # si la librería no está instalada, simplemente no se programa nada

    def _tarea_backup():
        with app.app_context():
            from app.backup import crear_backup_zip
            from app.notificaciones import enviar_documento_telegram, enviar_telegram
            try:
                from app.secretos import mantenimiento
                from app.acceso import limpiar
                limpiar()
                mantenimiento()  # antes de la copia, para que las contraseñas WiFi ya vayan cifradas en ella
            except Exception as e:
                db.session.rollback()
                enviar_telegram(f"⚠️ No se han podido repasar las contraseñas WiFi guardadas: {e}")
            try:
                nombre_archivo, buffer = crear_backup_zip()
                contenido = buffer.read()
                tamano_mb = len(contenido) / (1024 * 1024)
                if tamano_mb > 49:
                    # Telegram no deja mandar archivos de más de 50 MB.
                    enviar_telegram(
                        f"❌ El backup automático de hoy NO se ha enviado: pesa {tamano_mb:.0f} MB y Telegram "
                        "solo admite 50 MB. Descárgalo a mano desde el panel (Ajustes > Copia de seguridad)."
                    )
                    return
                ok, detalle = enviar_documento_telegram(nombre_archivo, contenido, caption=f"📦 Backup automático diario — {nombre_archivo}{_firma_registro()}")
                if ok:
                    from datetime import datetime as _dt
                    from app.routes.central_extra import guardar_copia_sistema
                    guardar_copia_sistema("reparaciones", {"ultima": _dt.utcnow().isoformat() + "Z", "detalle": "Copia diaria enviada por Telegram"})
                    db.session.commit()
                if not ok:
                    enviar_telegram(f"❌ El backup automático de hoy no se pudo enviar: {detalle}")
            except Exception as e:
                # Un fallo en el backup nunca debe tumbar el servidor, pero ya no se calla: te avisa.
                try:
                    enviar_telegram(f"❌ El backup automático de hoy ha FALLADO: {e}")
                except Exception:
                    pass

    scheduler = BackgroundScheduler(daemon=True)
    scheduler.add_job(_tarea_backup, "cron", hour=4, minute=0)
    scheduler.start()


def _programar_vigilancia(app):
    """Firztnet Central — fase 2: cada 2 minutos se comprueba que tus sistemas y
    webs responden (ver app/salud.py). Como el backup, asume un solo proceso de
    gunicorn. En tu ordenador se puede apagar con DESACTIVAR_VIGILANCIA=true."""
    import os
    if os.environ.get("DESACTIVAR_VIGILANCIA") == "true":
        return
    try:
        from apscheduler.schedulers.background import BackgroundScheduler
    except ImportError:
        return

    def _ronda():
        with app.app_context():
            from app.salud import comprobar_todo
            try:
                comprobar_todo()
            except Exception as e:  # una ronda fallida nunca tumba el servidor
                db.session.rollback()
                print("Vigilancia de sistemas:", e)

    from app.salud import INTERVALO_MIN
    from datetime import datetime, timedelta
    vigilancia = BackgroundScheduler(daemon=True)
    vigilancia.add_job(_ronda, "interval", minutes=INTERVALO_MIN, max_instances=1, coalesce=True,
                       next_run_time=datetime.now() + timedelta(seconds=30))
    # Día 1 a las 8:00 (Madrid): se preparan los informes de visitas del mes anterior (no se envían solos)
    from app.informes_mensuales import tarea_dia_1
    vigilancia.add_job(lambda: tarea_dia_1(app), "cron", day=1, hour=8, minute=0, timezone="Europe/Madrid", max_instances=1)

    def _avisos_de_la_manana():
        with app.app_context():
            from app.routes.central_extra import aviso_diario_cobros, aviso_diario_copias, retirar_avisos_caducados, tarea_diaria_impagos
            from app.cobros import aviso_diario_pagos
            from app.mantenimientos import aviso_diario_mantenimientos
            for tarea in (aviso_diario_cobros, aviso_diario_pagos, aviso_diario_mantenimientos, tarea_diaria_impagos, aviso_diario_copias, retirar_avisos_caducados):
                try:
                    tarea()
                except Exception as e:  # un aviso que falla nunca tumba el servidor
                    db.session.rollback()
                    print("Aviso de la mañana:", e)

    # Cada mañana a las 7:00 (Madrid): los totales del Campus Derecho (solo números, ver app/campus.py)
    def _campus():
        with app.app_context():
            from app.campus import tarea_diaria
            tarea_diaria()
    vigilancia.add_job(_campus, "cron", hour=7, minute=0, timezone="Europe/Madrid", max_instances=1, coalesce=True)

    # Cada 10 minutos: quien ha pagado y sigue suspendido porque su sistema falló, se reactiva
    def _reactivar():
        with app.app_context():
            from app.routes.central_extra import reintentar_reactivaciones
            try:
                reintentar_reactivaciones()
            except Exception as e:
                db.session.rollback()
                print("Reactivaciones:", e)
    vigilancia.add_job(_reactivar, "interval", minutes=10, max_instances=1, coalesce=True)

    # Cada 10 minutos: envíos cortados a mitad y pagos en revisión que su propio sistema puede aclarar
    def _pagos():
        with app.app_context():
            from app.cobros import revisar_pagos
            try:
                revisar_pagos()
            except Exception as e:
                db.session.rollback()
                print("Pagos:", e)
    vigilancia.add_job(_pagos, "interval", minutes=10, max_instances=1, coalesce=True)

    # Cada mañana a las 9:00 (Madrid): cuotas que se renuevan pronto y copias de seguridad atrasadas
    vigilancia.add_job(_avisos_de_la_manana, "cron", hour=9, minute=0, timezone="Europe/Madrid", max_instances=1)
    vigilancia.start()
