"""Columnas que se añadieron ANTES de que la base tuviera versiones (hasta el 1/01/2027).

Lista cerrada: no se añade nada más aquí. Para un cambio nuevo en la base:
    python gestionar_base.py crear "qué cambia"
Lo usa migraciones/versiones/0001_esquema_inicial.py para poner al día una base antigua. Todo va en la misma
operación: si algo falla, no queda nada a medias (ver app/base_datos.py)."""
from datetime import datetime

from sqlalchemy import inspect, text

# columna -> definición SQL a usar si hay que crearla
COLUMNAS_NUEVAS = {
    "propuestas": [
        ("forma_pago", "TEXT"),
    ],
    "clientes": [
        ("nif", "VARCHAR(20)"),
        ("es_contacto", "BOOLEAN DEFAULT 0"),
        ("negocios", "VARCHAR(60) DEFAULT 'firztnet'"),
    ],
    "firmas": [
        ("ip_aceptacion", "VARCHAR(45)"),
    ],
    "visitas_web": [
        ("dispositivo", "VARCHAR(20) DEFAULT 'desconocido'"),
    ],
    "ventas": [
        ("producto", "VARCHAR(200)"),
        ("importe_total_venta", "FLOAT"),
        ("porcentaje_comision", "FLOAT"),
        ("sistema", "VARCHAR(20)"),
        ("local_id", "INTEGER"),
    ],
    "repuestos": [
        ("activo", "BOOLEAN DEFAULT 1"),
    ],
    "solicitudes_servicio": [
        ("origen", "VARCHAR(20) DEFAULT 'existente'"),
        ("negocio", "VARCHAR(20) DEFAULT 'firztnet'"),
    ],
    "reparacion_repuestos": [
        ("numero_serie", "VARCHAR(80)"),
        ("proveedor_compra_id", "INTEGER"),
        ("numero_factura_compra", "VARCHAR(60)"),
        ("fecha_compra", "DATE"),
    ],
    "facturas": [
        ("es_rectificativa", "BOOLEAN DEFAULT 0"),
        ("factura_original_id", "INTEGER"),
        ("motivo_rectificacion", "TEXT"),
        ("cliente_nombre_congelado", "VARCHAR(120)"),
        ("cliente_nif_congelado", "VARCHAR(20)"),
        ("emisor_nombre", "VARCHAR(120)"),
        ("emisor_nif", "VARCHAR(20)"),
        ("emisor_direccion", "VARCHAR(200)"),
        ("emisor_telefono", "VARCHAR(30)"),
        ("emisor_email", "VARCHAR(120)"),
    ],
    "configuracion_negocio": [
        ("nif", "VARCHAR(20)"),
        ("iva_pct", "NUMERIC(5, 2) DEFAULT 21"),
        ("suplemento_desplazamiento", "NUMERIC(10, 2) DEFAULT 20"),
        ("tarifa_hora", "NUMERIC(10, 2) DEFAULT 25"),
        ("enlace_resenas_google", "VARCHAR(300)"),
        ("tecnicos", "VARCHAR(300)"),
        ("coste_almacenamiento_diario", "NUMERIC(10, 2) DEFAULT 1"),
        ("telegram_chat_id", "VARCHAR(40)"),
        ("telefono_bizum", "VARCHAR(20)"),
        ("visitas_vistas_hasta", "DATETIME"),
        ("precios_modulos_json", "TEXT"),
        ("impago_json", "TEXT"),
    ],
    # Firztnet Central: vigilancia automática de las webs de los clientes
    "sistemas_vigilados": [
        ("origen", "VARCHAR(10) DEFAULT 'manual'"),
        ("local_id", "INTEGER"),
        ("sistema_cliente", "VARCHAR(20)"),
    ],
    # Firztnet Central fase 4: visitas de la web y reservas por internet de cada cliente de tus sistemas
    "locales_clientes": [
        ("visitas_json", "TEXT"),
        ("reservas_json", "TEXT"),
        ("cuota_manual_cents", "INTEGER"),
        ("riesgo_pospuesto_hasta", "DATETIME"),
        ("aviso_cobro", "VARCHAR(10)"),
        ("ultima_copia", "VARCHAR(40)"),
        ("modulos_json", "TEXT"),
        ("cobro_json", "TEXT"),
        ("impago_exento", "BOOLEAN DEFAULT 0"),
        ("aviso_impago", "VARCHAR(10)"),
        ("suspendido_por_impago", "BOOLEAN DEFAULT 0"),
        ("pago_sin_aplicar_json", "TEXT"),
    ],
    "movimientos_financieros": [
        ("anulado", "BOOLEAN DEFAULT 0"),
        ("motivo_anulacion", "VARCHAR(200)"),
        ("anula_a_id", "INTEGER"),
    ],
    "pos_pedidos": [
        ("paga_justo", "BOOLEAN"),
        ("verificado_en", "TIMESTAMP"),
        ("codigo_entrega", "VARCHAR(4)"),
        ("sin_codigo", "VARCHAR(120)"),
        ("devuelto_en", "TIMESTAMP"),
        ("liquidado_en", "TIMESTAMP"),
        ("portal_en", "TIMESTAMP"),
        ("salida_id", "INTEGER"),
    ],
    "pos_repartidores": [
        ("fin_turno_en", "TIMESTAMP"),
    ],
    "pos_tiendas": [
        ("codigo_cifrado", "TEXT"),
        ("movil_hash", "VARCHAR(64)"),
        ("movil_cifrado", "TEXT"),
        ("movil_json", "TEXT"),
        ("movil_fecha", "DATETIME"),
    ],
    "pos_equipos": [
        ("actualizacion_estado", "VARCHAR(20)"),
        ("actualizacion_version", "VARCHAR(20)"),
        ("actualizacion_detalle", "VARCHAR(300)"),
        ("actualizacion_fecha", "DATETIME"),
    ],
    "reparaciones": [
        ("contrato_id", "INTEGER"),
        ("periodo", "VARCHAR(7)"), ("cuota_mes", "NUMERIC(10,2)"),
        ("token_seguimiento", "VARCHAR(40)"),
        ("presupuesto_importe", "NUMERIC(10, 2)"),
        ("presupuesto_descripcion", "TEXT"),
        ("presupuesto_estado", "VARCHAR(20)"),
        ("presupuesto_fecha", "DATETIME"),
        ("marca", "VARCHAR(60)"),
        ("modelo", "VARCHAR(60)"),
        ("urgente", "BOOLEAN DEFAULT 0"),
        ("tecnico", "VARCHAR(60)"),
        ("fecha_listo", "DATETIME"),
        ("wifi_ssid", "VARCHAR(80)"),
        ("wifi_password", "VARCHAR(120)"),
        ("tipo_trabajo", "VARCHAR(20) DEFAULT 'taller'"),
        ("direccion_servicio", "VARCHAR(200)"),
        ("categoria", "VARCHAR(40)"),
    ],
}


def columnas_antiguas(con):
    inspector = inspect(con)
    tablas_existentes = inspector.get_table_names()

    creadas = set()
    for tabla, columnas in COLUMNAS_NUEVAS.items():
        if tabla not in tablas_existentes:
            continue  # la tabla se acaba de crear entera: no hace falta nada más
        columnas_actuales = {c["name"] for c in inspector.get_columns(tabla)}
        for nombre_columna, tipo_sql in columnas:
            if nombre_columna not in columnas_actuales:
                con.execute(text(f"ALTER TABLE {tabla} ADD COLUMN {nombre_columna} {tipo_sql}"))
                creadas.add((tabla, nombre_columna))

    # Solo el día que se crea la columna (nunca en reinicios posteriores, para no pisar lo que
    # edites a mano después): se deduce a qué negocio pertenecía cada cliente que ya existía.
    if ("clientes", "negocios") in creadas:
        _rellenar_negocios_clientes(con)

    # Solo el día que se crean estas columnas: las facturas ya emitidas se quedan con tus
    # datos de negocio de ese momento (los que se venían usando para dibujarlas), y las que
    # no tenían copiados los datos del cliente los copian ahora (salvo clientes ya borrados por RGPD).
    if ("facturas", "emisor_nif") in creadas:
        _congelar_facturas_antiguas(con)

    # Al activarse el aviso de visitas, lo anterior cuenta como ya visto (si no, la primera vez
    # la campana te avisaría de todas las visitas de la historia).
    if ("configuracion_negocio", "visitas_vistas_hasta") in creadas:
        con.execute(text("UPDATE configuracion_negocio SET visitas_vistas_hasta = :ahora"), {"ahora": datetime.utcnow()})


def _congelar_facturas_antiguas(con):
    con.execute(text(
        "UPDATE facturas SET "
        "emisor_nombre = (SELECT nombre_negocio FROM configuracion_negocio WHERE id = 1), "
        "emisor_nif = (SELECT nif FROM configuracion_negocio WHERE id = 1), "
        "emisor_direccion = (SELECT direccion FROM configuracion_negocio WHERE id = 1), "
        "emisor_telefono = (SELECT telefono FROM configuracion_negocio WHERE id = 1), "
        "emisor_email = (SELECT email FROM configuracion_negocio WHERE id = 1) "
        "WHERE emisor_nif IS NULL"
    ))
    con.execute(text(
        "UPDATE facturas SET "
        "cliente_nombre_congelado = (SELECT c.nombre FROM clientes c WHERE c.id = facturas.cliente_id), "
        "cliente_nif_congelado = (SELECT c.nif FROM clientes c WHERE c.id = facturas.cliente_id) "
        "WHERE cliente_nombre_congelado IS NULL "
        "AND (SELECT c.nombre FROM clientes c WHERE c.id = facturas.cliente_id) NOT LIKE 'Cliente eliminado (RGPD%'"
    ))


def _rellenar_negocios_clientes(con):
    """Cliente con reparaciones -> Firztnet. Cliente que escribió por Firztweb -> Firztweb.
    Los dos casos a la vez -> ambos. Sin ninguna pista -> Firztnet (lo que eran todos hasta ahora)."""
    filas = con.execute(text(
        "SELECT c.id, "
        "EXISTS(SELECT 1 FROM reparaciones r WHERE r.cliente_id = c.id), "
        "EXISTS(SELECT 1 FROM solicitudes_servicio s WHERE s.cliente_id = c.id AND s.negocio = 'firztweb') "
        "FROM clientes c"
    )).fetchall()
    for cliente_id, tiene_reparaciones, pidio_web in filas:
        if pidio_web and tiene_reparaciones:
            valor = "firztnet,firztweb"
        elif pidio_web:
            valor = "firztweb"
        else:
            valor = "firztnet"
        con.execute(text("UPDATE clientes SET negocios = :v WHERE id = :i"), {"v": valor, "i": cliente_id})
