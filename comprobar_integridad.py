"""Comprobación de que no falta nada importante antes de publicar.

El 13/11/2026 se subió la sección Flota hecha sobre una copia antigua y borró
Firztnet Central sin que nadie se diera cuenta. Esta comprobación lo impide:

· Railway la ejecuta al construir (railway.json): si falta algo, NO publica y
  sigue funcionando la versión anterior.
· GitHub la ejecuta en cada subida (.github/workflows/comprobar.yml) y, si
  falla, te llega un correo.

Solo lee el texto de los archivos: no necesita librerías ni base de datos.
Si algún día quitas algo a propósito, quítalo también de esta lista.
Uso: python comprobar_integridad.py
"""
import os
import sys

AQUI = os.path.dirname(os.path.abspath(__file__))

# archivo -> trozos de texto que tienen que estar (con una explicación de qué es)
OBLIGATORIO = {
    "app/models.py": [
        ("class PeticionAyuda", "Central: peticiones de ayuda de los sistemas"),
        ("class SistemaVigilado", "Central: sistemas y webs vigilados"),
        ("modulos_json", "Central: módulos extra de cada cliente"),
        ("cobro_json", "Central: aparatos de cobro de cada cliente"),
        ("class IncidenciaSistema", "Central: caídas de los sistemas"),
        ("class LocalCliente", "Central: fichas de los clientes de tus sistemas"),
        ("class InformeMensual", "Central: informes mensuales de visitas"),
        ("class CopiaSistema", "Central: copias de seguridad vigiladas"),
        ("class Vehiculo", "Flota: vehículos"),
        ("class RegistroVehiculo", "Flota: registros de los vehículos"),
        ("class PosTienda", "Punto de venta: tiendas"),
        ("class PosEquipo", "Punto de venta: ordenadores de cada tienda"),
        ("class ContactoSistema", "Central: alarma de silencio (último envío de cada sistema)"),
        ("class PosVersion", "Punto de venta: actualizaciones a distancia"),
        ("class Propuesta", "Presupuestos de proyectos (webs y sistemas)"),
    ],
    "app/__init__.py": [
        ("register_blueprint(central_bp", "Central: sus rutas"),
        ("central_extra", "Central: cobros, riesgo, copias y respuestas rápidas"),
        ("_programar_vigilancia(app)", "Central: vigilancia cada 2 minutos y avisos de las 9:00"),
        ("register_blueprint(flota_bp", "Flota: sus rutas"),
        ("register_blueprint(propuestas_bp", "Presupuestos de proyectos: sus rutas"),
        ("register_blueprint(pos_bp", "Punto de venta: sus rutas"),
        ("_programar_backup_automatico(app)", "Copia de seguridad diaria"),
    ],
    "app/auth.py": [
        ("acceso.buscar_sesion(", "Acceso: sesiones que se pueden cerrar"),
        ("PELIGROSAS = {", "Acceso: acciones que piden el código otra vez"),
    ],
    "app/auditoria.py": [
        ("def comprobar(", "Registro de operaciones: detecta cambios hechos por fuera"),
    ],
    "app/base_datos.py": [
        ("def poner_al_dia(", "Base de datos: cambios con versión, copia previa y vuelta atrás"),
        ("def cerrojo(", "Base de datos: un solo arranque a la vez"),
    ],
    "run.py": [("poner_al_dia(", "Base de datos: se pone al día al arrancar")],
    "migraciones/versiones/0001_esquema_inicial.py": [('revision = "0001"', "Base de datos: esquema de partida")],
    "app/imagenes.py": [("formats=formatos", "Imágenes: solo se abren los formatos admitidos")],
    "app/ip.py": [("def ip_cliente(", "IP comprobada para firmas y avisos")],
    "tests/test_fallos_conocidos.py": [("def pendiente(", "Pruebas de los fallos de la auditoría")],
    "app/auth.py": [
        ("/api/central/entrada/", "Central: los sistemas entran con su clave, sin login"),
        ("/api/seguimiento/", "Página pública de seguimiento de reparaciones"),
        ("/api/central/pos/entrada/", "Punto de venta: las tiendas entran con su credencial, sin login"),
    ],
    "app/routes/central.py": [
        ('"tarjeta": {"nombre": "Tarjeta digital"', "Central: módulo extra Tarjeta digital (peluquerías)"),
        ('"sistemas": ("peluquerias", "hosteleria", "reformas", "logistica", "talleres", "parking", "reciclaje", "viajes")}', "Central: Reseñas y Tarjeta digital en los 8 sistemas (también Hostelería, Parking, Reciclaje y Viajes)"),
        ('"web": {"nombre": "Web del taller"', "Central: módulo extra Web del taller (talleres)"),
        ('"lavados": {"nombre": "Lavados"', "Central: módulo extra Lavados (parking)"),
        ('"web_parking": {"nombre": "Web del parking"', "Central: módulo extra Web del parking"),
        ("def cambiar_precio_modulo(", "Central: precio general de cada módulo extra"),
        ("def extras_mensuales(", "Central: los módulos activados se suman a lo que paga cada cliente"),
        ("/entrada/ayuda", "Central: recibir «Pedir ayuda»"),
        ("/entrada/locales", "Central: recibir las fichas de los clientes"),
        ("def cambiar_modulo_cliente", "Central: activar o desactivar módulos extra (reseñas)"),
    ],
    "app/listas.py": [("def valorar", "Central: valorar la lista entera antes de tocar nada"), ("LISTAS_PARA_BAJA = 3", "Central: baja a la tercera lista sin venir")],
    "app/routes/central_extra.py": [("def _reservar_suspension", "Central: condiciones y máximos para suspender"), ("def reintentar_reactivaciones", "Central: reactivar a quien ya ha pagado"), ("def guardar_copia_sistema", "Central: copias de los sistemas"), ("def cambiar_suspension", "Central: suspensiones desde Central"), ("def eliminar_cliente", "Central: eliminar un cliente desde Central"), ("\"finanzas\": \"https://finanzas.firztnet.es\"", "Central: dirección de Finanzas"), ("\"talleres\": \"https://talleres.firztnet.es\"", "Central: dirección de Talleres"), ("\"parking\": \"https://parking.firztnet.es\"", "Central: dirección de Parking"), ("\"viajes\": \"https://viajes.firztnet.es\"", "Central: dirección de Viajes"), ("def clientes_taller", "Central: clientes del taller en el tablero"), ("def cobros_todos(", "Central: Cobros con todos los clientes por apartados")],
    "app/cobros.py": [("def registrar(", "Central: cobros con número único"), ("def consultar(", "Central: pagos en revisión")],
    "app/routes/central_ingresos.py": [("def ingresos(", "Central: Ingresos por sección y por cliente")],
    "app/salud.py": [("def comprobar_todo", "Central: la vigilancia de los sistemas")],
    "app/routes/flota.py": [("flota_bp", "Flota")],
    "app/routes/pos.py": [("/entrada/parte", "Punto de venta: parte de cada tienda"), ("def licencia_de", "Punto de venta: licencias firmadas"), ("/rescate", "Punto de venta: código para contraseña olvidada")],
    "app/routes/pos_pedidos.py": [("def pedir(", "Pedidos a domicilio: la web de los vecinos"), ("def sincronizar(", "Pedidos a domicilio: la tienda recibe los pedidos"), ("def reparto_entregar(", "Pedidos a domicilio: el repartidor entrega y cobra")],
    "app/webpush.py": [("def enviar(", "Pedidos a domicilio: avisos en el móvil")],
}


def faltas():
    lista = []
    for archivo, trozos in OBLIGATORIO.items():
        ruta = os.path.join(AQUI, archivo)
        if not os.path.exists(ruta):
            lista.append(f"Falta el archivo {archivo}")
            continue
        with open(ruta, encoding="utf-8", errors="replace") as f:
            texto = f.read()
        for trozo, que_es in trozos:
            if trozo not in texto:
                lista.append(f"{archivo}: falta «{trozo}» ({que_es})")
    return lista


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    problemas = faltas()
    if problemas:
        print("NO SE PUBLICA: a esta versión le faltan partes importantes.")
        print("¿Se ha subido una copia antigua? Descarga la última versión de GitHub y vuelve a hacer el cambio.\n")
        for p in problemas:
            print(" - " + p)
        sys.exit(1)
    print("Comprobación correcta: Central, Flota y copias están en su sitio.")
