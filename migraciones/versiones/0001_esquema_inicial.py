"""Esquema de partida: la base tal como estaba en la versión cbce00f (1/01/2027).

Vale para una base vacía (crea todo) y para la que ya existía (solo añade lo que falte, sin tocar los datos).
Está congelado: no se edita. Los cambios nuevos van en archivos nuevos.
"""
import sqlalchemy as sa
from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

INDICES = [
    ("ix_eventos_web_fecha", "eventos_web", "fecha"),
    ("ix_locales_clientes_sistema", "locales_clientes", "sistema"),
    ("ix_mensajes_central_fecha", "mensajes_central", "fecha"),
    ("ix_ordenes_eliminadas_numero_orden", "ordenes_eliminadas", "numero_orden"),
    ("ix_peticiones_ayuda_cliente_ref", "peticiones_ayuda", "cliente_ref"),
    ("ix_pos_tiendas_codigo_hash", "pos_tiendas", "codigo_hash"),
    ("ix_pos_tiendas_movil_hash", "pos_tiendas", "movil_hash"),
    ("ix_visitas_web_fecha", "visitas_web", "fecha"),
    ("ix_eventos_clientes_fecha", "eventos_clientes", "fecha"),
    ("ix_eventos_clientes_local_id", "eventos_clientes", "local_id"),
    ("ix_incidencias_sistemas_sistema_id", "incidencias_sistemas", "sistema_id"),
    ("ix_informes_mensuales_local_id", "informes_mensuales", "local_id"),
    ("ix_informes_mensuales_mes", "informes_mensuales", "mes"),
    ("ix_pos_equipos_machine_id", "pos_equipos", "machine_id"),
    ("ix_pos_equipos_tienda_id", "pos_equipos", "tienda_id"),
    ("ix_pos_equipos_token_hash", "pos_equipos", "token_hash"),
    ("ix_pos_liquidaciones_repartidor_id", "pos_liquidaciones", "repartidor_id"),
    ("ix_pos_liquidaciones_tienda_id", "pos_liquidaciones", "tienda_id"),
    ("ix_pos_pedidos_cambio", "pos_pedidos", "cambio"),
    ("ix_pos_pedidos_creado", "pos_pedidos", "creado"),
    ("ix_pos_pedidos_qr_token", "pos_pedidos", "qr_token"),
    ("ix_pos_pedidos_repartidor_id", "pos_pedidos", "repartidor_id"),
    ("ix_pos_pedidos_seguimiento_hash", "pos_pedidos", "seguimiento_hash"),
    ("ix_pos_pedidos_tienda_id", "pos_pedidos", "tienda_id"),
    ("ix_pos_repartidores_alta_hash", "pos_repartidores", "alta_hash"),
    ("ix_pos_repartidores_tienda_id", "pos_repartidores", "tienda_id"),
    ("ix_pos_repartidores_token_hash", "pos_repartidores", "token_hash"),
    ("ix_pos_salidas_repartidor_id", "pos_salidas", "repartidor_id"),
    ("ix_pos_salidas_tienda_id", "pos_salidas", "tienda_id"),
    ("ix_reparaciones_contrato_id", "reparaciones", "contrato_id"),
    ("ix_visitas_mantenimiento_reparacion_id", "visitas_mantenimiento", "reparacion_id"),
    ("ix_registros_vehiculo_vehiculo_id", "registros_vehiculo", "vehiculo_id"),
]


def upgrade():
    from app.migraciones import columnas_antiguas
    op.create_table('articulos_conocimiento', *[
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('titulo', sa.String(length=160), nullable=False),
        sa.Column('contenido', sa.Text(), nullable=False),
        sa.Column('categoria', sa.String(length=40), nullable=True),
        sa.Column('creado_en', sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint('id')
    ], if_not_exists=True)
    op.create_table('campus_resumenes', *[
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('fecha', sa.Date(), nullable=False),
        sa.Column('datos_json', sa.Text(), nullable=False),
        sa.Column('creado', sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('fecha')
    ], if_not_exists=True)
    op.create_table('claves_internas', *[
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('nombre', sa.String(length=40), nullable=False),
        sa.Column('valor', sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('nombre')
    ], if_not_exists=True)
    op.create_table('clientes', *[
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('codigo', sa.String(length=20), nullable=True),
        sa.Column('nombre', sa.String(length=120), nullable=False),
        sa.Column('telefono', sa.String(length=30), nullable=True),
        sa.Column('email', sa.String(length=120), nullable=True),
        sa.Column('nif', sa.String(length=20), nullable=True),
        sa.Column('creado_en', sa.DateTime(), nullable=True),
        sa.Column('es_contacto', sa.Boolean(), nullable=True),
        sa.Column('negocios', sa.String(length=60), nullable=True),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('codigo')
    ], if_not_exists=True)
    op.create_table('configuracion_negocio', *[
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('nombre_negocio', sa.String(length=120), nullable=True),
        sa.Column('eslogan', sa.String(length=160), nullable=True),
        sa.Column('direccion', sa.String(length=200), nullable=True),
        sa.Column('telefono', sa.String(length=30), nullable=True),
        sa.Column('email', sa.String(length=120), nullable=True),
        sa.Column('nif', sa.String(length=20), nullable=True),
        sa.Column('iva_pct', sa.Numeric(precision=5, scale=2), nullable=True),
        sa.Column('suplemento_desplazamiento', sa.Numeric(precision=10, scale=2), nullable=True),
        sa.Column('tarifa_hora', sa.Numeric(precision=10, scale=2), nullable=True),
        sa.Column('enlace_resenas_google', sa.String(length=300), nullable=True),
        sa.Column('tecnicos', sa.String(length=300), nullable=True),
        sa.Column('coste_almacenamiento_diario', sa.Numeric(precision=10, scale=2), nullable=True),
        sa.Column('telegram_chat_id', sa.String(length=40), nullable=True),
        sa.Column('telefono_bizum', sa.String(length=20), nullable=True),
        sa.Column('visitas_vistas_hasta', sa.DateTime(), nullable=True),
        sa.Column('precios_modulos_json', sa.Text(), nullable=True),
        sa.Column('impago_json', sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint('id')
    ], if_not_exists=True)
    op.create_table('contacto_sistema', *[
        sa.Column('sistema', sa.String(length=20), nullable=False),
        sa.Column('ultima_vez', sa.DateTime(), nullable=False),
        sa.Column('callado_desde', sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint('sistema')
    ], if_not_exists=True)
    op.create_table('copias_sistemas', *[
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('sistema', sa.String(length=20), nullable=False),
        sa.Column('ultima', sa.String(length=40), nullable=True),
        sa.Column('sin_copias', sa.Boolean(), nullable=True),
        sa.Column('detalle', sa.String(length=200), nullable=True),
        sa.Column('recibido', sa.DateTime(), nullable=True),
        sa.Column('avisado', sa.String(length=10), nullable=True),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('sistema')
    ], if_not_exists=True)
    op.create_table('estados', *[
        sa.Column('codigo', sa.String(length=30), nullable=False),
        sa.Column('nombre', sa.String(length=60), nullable=False),
        sa.Column('orden', sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint('codigo')
    ], if_not_exists=True)
    op.create_table('eventos_web', *[
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('sitio', sa.String(length=40), nullable=False),
        sa.Column('tipo', sa.String(length=20), nullable=False),
        sa.Column('etiqueta', sa.String(length=80), nullable=False),
        sa.Column('fecha', sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint('id')
    ], if_not_exists=True)
    op.create_table('locales_clientes', *[
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('sistema', sa.String(length=20), nullable=False),
        sa.Column('slug', sa.String(length=60), nullable=False),
        sa.Column('nombre', sa.String(length=120), nullable=False),
        sa.Column('tipo', sa.String(length=20), nullable=True),
        sa.Column('estado', sa.String(length=20), nullable=True),
        sa.Column('dias', sa.Integer(), nullable=True),
        sa.Column('prueba_hasta', sa.String(length=10), nullable=True),
        sa.Column('renueva', sa.String(length=10), nullable=True),
        sa.Column('renovacion_vencida', sa.Boolean(), nullable=True),
        sa.Column('motivo_suspension', sa.String(length=300), nullable=True),
        sa.Column('contacto_nombre', sa.String(length=120), nullable=True),
        sa.Column('contacto_email', sa.String(length=160), nullable=True),
        sa.Column('contacto_telefono', sa.String(length=40), nullable=True),
        sa.Column('direccion_web', sa.String(length=200), nullable=True),
        sa.Column('alta', sa.String(length=40), nullable=True),
        sa.Column('ultimo_uso', sa.String(length=40), nullable=True),
        sa.Column('uso_json', sa.Text(), nullable=True),
        sa.Column('negocios_json', sa.Text(), nullable=True),
        sa.Column('aparatos_json', sa.Text(), nullable=True),
        sa.Column('visitas_json', sa.Text(), nullable=True),
        sa.Column('reservas_json', sa.Text(), nullable=True),
        sa.Column('notas', sa.Text(), nullable=True),
        sa.Column('sincronizado', sa.DateTime(), nullable=True),
        sa.Column('aviso_prueba', sa.String(length=10), nullable=True),
        sa.Column('cuota_manual_cents', sa.Integer(), nullable=True),
        sa.Column('riesgo_pospuesto_hasta', sa.DateTime(), nullable=True),
        sa.Column('aviso_cobro', sa.String(length=10), nullable=True),
        sa.Column('ultima_copia', sa.String(length=40), nullable=True),
        sa.Column('cobro_json', sa.Text(), nullable=True),
        sa.Column('modulos_json', sa.Text(), nullable=True),
        sa.Column('impago_exento', sa.Boolean(), nullable=True),
        sa.Column('aviso_impago', sa.String(length=10), nullable=True),
        sa.Column('suspendido_por_impago', sa.Boolean(), nullable=True),
        sa.Column('pago_sin_aplicar_json', sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('sistema', 'slug', name='uq_local_sistema_slug')
    ], if_not_exists=True)
    op.create_table('mensajes_central', *[
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('canal', sa.String(length=10), nullable=False),
        sa.Column('tipo', sa.String(length=30), nullable=True),
        sa.Column('titulo', sa.String(length=120), nullable=True),
        sa.Column('texto', sa.Text(), nullable=False),
        sa.Column('desde', sa.DateTime(), nullable=True),
        sa.Column('hasta', sa.DateTime(), nullable=True),
        sa.Column('destinos_json', sa.Text(), nullable=False),
        sa.Column('retirado', sa.DateTime(), nullable=True),
        sa.Column('fecha', sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint('id')
    ], if_not_exists=True)
    op.create_table('ordenes_eliminadas', *[
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('numero_orden', sa.String(length=20), nullable=False),
        sa.Column('cliente_nombre', sa.String(length=120), nullable=True),
        sa.Column('equipo', sa.String(length=200), nullable=True),
        sa.Column('fecha_eliminacion', sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint('id')
    ], if_not_exists=True)
    op.create_table('peticiones_ayuda', *[
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('sistema', sa.String(length=20), nullable=False),
        sa.Column('cliente_ref', sa.String(length=200), nullable=False),
        sa.Column('negocio', sa.String(length=120), nullable=False),
        sa.Column('empresa', sa.String(length=160), nullable=True),
        sa.Column('direccion_web', sa.String(length=200), nullable=True),
        sa.Column('persona', sa.String(length=80), nullable=True),
        sa.Column('rol', sa.String(length=30), nullable=True),
        sa.Column('puesto', sa.String(length=120), nullable=True),
        sa.Column('telefono', sa.String(length=30), nullable=True),
        sa.Column('tipo', sa.String(length=20), nullable=True),
        sa.Column('mensaje', sa.Text(), nullable=False),
        sa.Column('urgente', sa.Boolean(), nullable=True),
        sa.Column('pagina', sa.String(length=60), nullable=True),
        sa.Column('navegador', sa.String(length=200), nullable=True),
        sa.Column('fecha', sa.DateTime(), nullable=True),
        sa.Column('estado', sa.String(length=20), nullable=True),
        sa.Column('respuesta', sa.Text(), nullable=True),
        sa.Column('respuesta_fecha', sa.DateTime(), nullable=True),
        sa.Column('notas', sa.Text(), nullable=True),
        sa.Column('fecha_resuelta', sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint('id')
    ], if_not_exists=True)
    op.create_table('plantillas_ayuda', *[
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('titulo', sa.String(length=80), nullable=False),
        sa.Column('texto', sa.Text(), nullable=False),
        sa.Column('orden', sa.Integer(), nullable=True),
        sa.PrimaryKeyConstraint('id')
    ], if_not_exists=True)
    op.create_table('pos_tiendas', *[
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('slug', sa.String(length=60), nullable=False),
        sa.Column('nombre', sa.String(length=120), nullable=False),
        sa.Column('nif', sa.String(length=20), nullable=True),
        sa.Column('contacto_nombre', sa.String(length=120), nullable=True),
        sa.Column('contacto_telefono', sa.String(length=40), nullable=True),
        sa.Column('contacto_email', sa.String(length=160), nullable=True),
        sa.Column('modo', sa.String(length=10), nullable=True),
        sa.Column('cuota_cents', sa.Integer(), nullable=True),
        sa.Column('pagado_hasta', sa.Date(), nullable=True),
        sa.Column('prueba_hasta', sa.Date(), nullable=True),
        sa.Column('dias_gracia', sa.Integer(), nullable=True),
        sa.Column('dias_sin_conexion', sa.Integer(), nullable=True),
        sa.Column('max_equipos', sa.Integer(), nullable=True),
        sa.Column('estado', sa.String(length=12), nullable=True),
        sa.Column('codigo_hash', sa.String(length=64), nullable=True),
        sa.Column('codigo_pista', sa.String(length=4), nullable=True),
        sa.Column('codigo_cifrado', sa.Text(), nullable=True),
        sa.Column('movil_hash', sa.String(length=64), nullable=True),
        sa.Column('movil_cifrado', sa.Text(), nullable=True),
        sa.Column('movil_json', sa.Text(), nullable=True),
        sa.Column('movil_fecha', sa.DateTime(), nullable=True),
        sa.Column('notas', sa.Text(), nullable=True),
        sa.Column('creado', sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('slug')
    ], if_not_exists=True)
    op.create_table('pos_versiones', *[
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('version', sa.String(length=20), nullable=False),
        sa.Column('notas', sa.Text(), nullable=True),
        sa.Column('archivo', sa.String(length=200), nullable=False),
        sa.Column('sha256', sa.String(length=64), nullable=False),
        sa.Column('tamano', sa.Integer(), nullable=False),
        sa.Column('firma', sa.Text(), nullable=False),
        sa.Column('estado', sa.String(length=20), nullable=True),
        sa.Column('destino', sa.String(length=20), nullable=True),
        sa.Column('tiendas_json', sa.Text(), nullable=True),
        sa.Column('subida', sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('version')
    ], if_not_exists=True)
    op.create_table('proveedores', *[
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('nombre', sa.String(length=120), nullable=False),
        sa.Column('telefono', sa.String(length=30), nullable=True),
        sa.Column('email', sa.String(length=120), nullable=True),
        sa.PrimaryKeyConstraint('id')
    ], if_not_exists=True)
    op.create_table('registros_rgpd', *[
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('cliente_id', sa.Integer(), nullable=False),
        sa.Column('nombre_en_el_momento', sa.String(length=120), nullable=True),
        sa.Column('motivo', sa.Text(), nullable=True),
        sa.Column('fecha', sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint('id')
    ], if_not_exists=True)
    op.create_table('resumen_diario', *[
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('fecha', sa.Date(), nullable=False),
        sa.Column('ingresos_mes_cents', sa.Integer(), nullable=True),
        sa.Column('clientes_pagando', sa.Integer(), nullable=True),
        sa.Column('clientes_prueba', sa.Integer(), nullable=True),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('fecha')
    ], if_not_exists=True)
    op.create_table('sistemas_vigilados', *[
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('nombre', sa.String(length=80), nullable=False),
        sa.Column('url', sa.String(length=300), nullable=False),
        sa.Column('tipo', sa.String(length=20), nullable=True),
        sa.Column('activo', sa.Boolean(), nullable=True),
        sa.Column('orden', sa.Integer(), nullable=True),
        sa.Column('estado', sa.String(length=20), nullable=True),
        sa.Column('ultimo_codigo', sa.Integer(), nullable=True),
        sa.Column('ultimo_ms', sa.Integer(), nullable=True),
        sa.Column('ms_medio', sa.Integer(), nullable=True),
        sa.Column('ultimo_error', sa.String(length=200), nullable=True),
        sa.Column('ultima_comprobacion', sa.DateTime(), nullable=True),
        sa.Column('fallos_seguidos', sa.Integer(), nullable=True),
        sa.Column('caido_desde', sa.DateTime(), nullable=True),
        sa.Column('ssl_caduca', sa.DateTime(), nullable=True),
        sa.Column('ssl_comprobado', sa.DateTime(), nullable=True),
        sa.Column('origen', sa.String(length=10), nullable=True),
        sa.Column('local_id', sa.Integer(), nullable=True),
        sa.Column('sistema_cliente', sa.String(length=20), nullable=True),
        sa.Column('creado', sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint('id')
    ], if_not_exists=True)
    op.create_table('vehiculos', *[
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('matricula', sa.String(length=15), nullable=False),
        sa.Column('marca', sa.String(length=60), nullable=True),
        sa.Column('modelo', sa.String(length=60), nullable=True),
        sa.Column('anio', sa.Integer(), nullable=True),
        sa.Column('combustible', sa.String(length=20), nullable=True),
        sa.Column('km_actuales', sa.Integer(), nullable=True),
        sa.Column('fecha_matriculacion', sa.Date(), nullable=True),
        sa.Column('proxima_itv', sa.Date(), nullable=True),
        sa.Column('seguro_compania', sa.String(length=80), nullable=True),
        sa.Column('seguro_poliza', sa.String(length=60), nullable=True),
        sa.Column('seguro_vence', sa.Date(), nullable=True),
        sa.Column('proximo_mant_fecha', sa.Date(), nullable=True),
        sa.Column('proximo_mant_km', sa.Integer(), nullable=True),
        sa.Column('intervalo_mant_km', sa.Integer(), nullable=True),
        sa.Column('intervalo_mant_meses', sa.Integer(), nullable=True),
        sa.Column('notas', sa.Text(), nullable=True),
        sa.Column('activo', sa.Boolean(), nullable=True),
        sa.Column('creado_en', sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint('id')
    ], if_not_exists=True)
    op.create_table('ventas', *[
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('negocio', sa.String(length=20), nullable=False),
        sa.Column('tipo', sa.String(length=20), nullable=False),
        sa.Column('cliente_nombre', sa.String(length=150), nullable=True),
        sa.Column('producto', sa.String(length=200), nullable=True),
        sa.Column('importe_total_venta', sa.Float(), nullable=True),
        sa.Column('porcentaje_comision', sa.Float(), nullable=True),
        sa.Column('descripcion', sa.Text(), nullable=True),
        sa.Column('importe', sa.Float(), nullable=False),
        sa.Column('cobrado', sa.Boolean(), nullable=True),
        sa.Column('enlace_nota', sa.String(length=500), nullable=True),
        sa.Column('sistema', sa.String(length=20), nullable=True),
        sa.Column('local_id', sa.Integer(), nullable=True),
        sa.Column('fecha', sa.Date(), nullable=False),
        sa.Column('fecha_creacion', sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint('id')
    ], if_not_exists=True)
    op.create_table('visitas_web', *[
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('sitio', sa.String(length=40), nullable=False),
        sa.Column('ruta', sa.String(length=200), nullable=True),
        sa.Column('referido', sa.String(length=300), nullable=True),
        sa.Column('dispositivo', sa.String(length=20), nullable=True),
        sa.Column('fecha', sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint('id')
    ], if_not_exists=True)
    op.create_table('contratos_mantenimiento', *[
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('cliente_id', sa.Integer(), nullable=False),
        sa.Column('servicio', sa.String(length=100), nullable=False),
        sa.Column('direccion', sa.String(length=200), nullable=True),
        sa.Column('wifi_ssid', sa.String(length=80), nullable=True),
        sa.Column('wifi_password', sa.String(length=120), nullable=True),
        sa.Column('tareas', sa.Text(), nullable=True),
        sa.Column('cuota', sa.Numeric(precision=10, scale=2), nullable=False),
        sa.Column('estado', sa.String(length=20), nullable=False),
        sa.Column('fecha_inicio', sa.Date(), nullable=True),
        sa.Column('notas', sa.Text(), nullable=True),
        sa.Column('creado_en', sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(['cliente_id'], ['clientes.id'], ),
        sa.PrimaryKeyConstraint('id')
    ], if_not_exists=True)
    op.create_table('eventos_clientes', *[
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('local_id', sa.Integer(), nullable=False),
        sa.Column('tipo', sa.String(length=20), nullable=False),
        sa.Column('antes', sa.String(length=20), nullable=True),
        sa.Column('fecha', sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(['local_id'], ['locales_clientes.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id')
    ], if_not_exists=True)
    op.create_table('incidencias_sistemas', *[
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('sistema_id', sa.Integer(), nullable=False),
        sa.Column('inicio', sa.DateTime(), nullable=False),
        sa.Column('fin', sa.DateTime(), nullable=True),
        sa.Column('motivo', sa.String(length=200), nullable=True),
        sa.ForeignKeyConstraint(['sistema_id'], ['sistemas_vigilados.id'], ),
        sa.PrimaryKeyConstraint('id')
    ], if_not_exists=True)
    op.create_table('informes_mensuales', *[
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('local_id', sa.Integer(), nullable=False),
        sa.Column('mes', sa.String(length=7), nullable=False),
        sa.Column('email', sa.String(length=160), nullable=True),
        sa.Column('asunto', sa.String(length=200), nullable=True),
        sa.Column('html', sa.Text(), nullable=True),
        sa.Column('visitas', sa.Integer(), nullable=True),
        sa.Column('cambio_pct', sa.Integer(), nullable=True),
        sa.Column('estado', sa.String(length=12), nullable=True),
        sa.Column('error', sa.String(length=300), nullable=True),
        sa.Column('creado', sa.DateTime(), nullable=True),
        sa.Column('enviado', sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(['local_id'], ['locales_clientes.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('local_id', 'mes', name='uq_informe_local_mes')
    ], if_not_exists=True)
    op.create_table('plantillas_mensaje', *[
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('nombre', sa.String(length=80), nullable=False),
        sa.Column('texto', sa.Text(), nullable=False),
        sa.Column('estado_disparador', sa.String(length=30), nullable=True),
        sa.ForeignKeyConstraint(['estado_disparador'], ['estados.codigo'], ),
        sa.PrimaryKeyConstraint('id')
    ], if_not_exists=True)
    op.create_table('pos_equipos', *[
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('tienda_id', sa.Integer(), nullable=False),
        sa.Column('machine_id', sa.String(length=20), nullable=False),
        sa.Column('nombre', sa.String(length=80), nullable=True),
        sa.Column('token_hash', sa.String(length=64), nullable=True),
        sa.Column('clave_copias', sa.String(length=60), nullable=True),
        sa.Column('activo', sa.Boolean(), nullable=True),
        sa.Column('alta', sa.DateTime(), nullable=True),
        sa.Column('ultimo_parte', sa.DateTime(), nullable=True),
        sa.Column('version', sa.String(length=20), nullable=True),
        sa.Column('ultima_copia', sa.String(length=40), nullable=True),
        sa.Column('reloj_atrasado', sa.Boolean(), nullable=True),
        sa.Column('datos_json', sa.Text(), nullable=True),
        sa.Column('actualizacion_estado', sa.String(length=20), nullable=True),
        sa.Column('actualizacion_version', sa.String(length=20), nullable=True),
        sa.Column('actualizacion_detalle', sa.String(length=300), nullable=True),
        sa.Column('actualizacion_fecha', sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(['tienda_id'], ['pos_tiendas.id'], ),
        sa.PrimaryKeyConstraint('id')
    ], if_not_exists=True)
    op.create_table('pos_liquidaciones', *[
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('tienda_id', sa.Integer(), nullable=False),
        sa.Column('repartidor_id', sa.Integer(), nullable=False),
        sa.Column('creado', sa.DateTime(), nullable=True),
        sa.Column('fondo_cents', sa.Integer(), nullable=True),
        sa.Column('efectivo_cents', sa.Integer(), nullable=True),
        sa.Column('esperado_cents', sa.Integer(), nullable=True),
        sa.Column('recibido_cents', sa.Integer(), nullable=True),
        sa.Column('entregas', sa.Integer(), nullable=True),
        sa.Column('incidencias', sa.Integer(), nullable=True),
        sa.Column('perdidos', sa.Integer(), nullable=True),
        sa.Column('detalle_json', sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(['tienda_id'], ['pos_tiendas.id'], ),
        sa.PrimaryKeyConstraint('id')
    ], if_not_exists=True)
    op.create_table('pos_pedidos', *[
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('tienda_id', sa.Integer(), nullable=False),
        sa.Column('numero', sa.Integer(), nullable=False),
        sa.Column('estado', sa.String(length=12), nullable=False),
        sa.Column('cambio', sa.Integer(), nullable=False),
        sa.Column('entrega', sa.String(length=10), nullable=False),
        sa.Column('nombre', sa.String(length=80), nullable=False),
        sa.Column('telefono', sa.String(length=20), nullable=False),
        sa.Column('calle', sa.String(length=120), nullable=True),
        sa.Column('vivienda', sa.String(length=8), nullable=True),
        sa.Column('portal', sa.String(length=12), nullable=True),
        sa.Column('planta', sa.String(length=16), nullable=True),
        sa.Column('puerta', sa.String(length=12), nullable=True),
        sa.Column('escalera', sa.String(length=12), nullable=True),
        sa.Column('nota', sa.String(length=200), nullable=True),
        sa.Column('espera_portal', sa.Boolean(), nullable=True),
        sa.Column('lat', sa.Float(), nullable=True),
        sa.Column('lng', sa.Float(), nullable=True),
        sa.Column('dia', sa.Date(), nullable=True),
        sa.Column('franja', sa.String(length=11), nullable=True),
        sa.Column('pago', sa.String(length=10), nullable=True),
        sa.Column('paga_con_cents', sa.Integer(), nullable=True),
        sa.Column('paga_justo', sa.Boolean(), nullable=True),
        sa.Column('verificado_en', sa.DateTime(), nullable=True),
        sa.Column('codigo_entrega', sa.String(length=4), nullable=True),
        sa.Column('sin_codigo', sa.String(length=120), nullable=True),
        sa.Column('devuelto_en', sa.DateTime(), nullable=True),
        sa.Column('liquidado_en', sa.DateTime(), nullable=True),
        sa.Column('portal_en', sa.DateTime(), nullable=True),
        sa.Column('salida_id', sa.Integer(), nullable=True),
        sa.Column('lineas_json', sa.Text(), nullable=False),
        sa.Column('subtotal_cents', sa.Integer(), nullable=True),
        sa.Column('envio_cents', sa.Integer(), nullable=True),
        sa.Column('total_cents', sa.Integer(), nullable=True),
        sa.Column('total_final_cents', sa.Integer(), nullable=True),
        sa.Column('pago_final', sa.String(length=10), nullable=True),
        sa.Column('motivo', sa.String(length=200), nullable=True),
        sa.Column('repartidor_id', sa.Integer(), nullable=True),
        sa.Column('venta_equipo', sa.Integer(), nullable=True),
        sa.Column('seguimiento_hash', sa.String(length=64), nullable=True),
        sa.Column('qr_token', sa.String(length=40), nullable=True),
        sa.Column('qr_codigo', sa.String(length=8), nullable=True),
        sa.Column('entrega_lat', sa.Float(), nullable=True),
        sa.Column('entrega_lng', sa.Float(), nullable=True),
        sa.Column('creado', sa.DateTime(), nullable=True),
        sa.Column('aceptado_en', sa.DateTime(), nullable=True),
        sa.Column('salida_en', sa.DateTime(), nullable=True),
        sa.Column('cerrado_en', sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(['tienda_id'], ['pos_tiendas.id'], ),
        sa.PrimaryKeyConstraint('id')
    ], if_not_exists=True)
    op.create_table('pos_pedidos_tienda', *[
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('tienda_id', sa.Integer(), nullable=False),
        sa.Column('ajustes_json', sa.Text(), nullable=False),
        sa.Column('catalogo_json', sa.Text(), nullable=False),
        sa.Column('catalogo_fecha', sa.DateTime(), nullable=True),
        sa.Column('seq', sa.Integer(), nullable=False),
        sa.Column('cambios', sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(['tienda_id'], ['pos_tiendas.id'], ),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('tienda_id')
    ], if_not_exists=True)
    op.create_table('pos_pruebas', *[
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('machine_id', sa.String(length=20), nullable=False),
        sa.Column('negocio', sa.String(length=120), nullable=True),
        sa.Column('inicio', sa.DateTime(), nullable=True),
        sa.Column('tienda_id', sa.Integer(), nullable=True),
        sa.ForeignKeyConstraint(['tienda_id'], ['pos_tiendas.id'], ),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('machine_id')
    ], if_not_exists=True)
    op.create_table('pos_repartidores', *[
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('tienda_id', sa.Integer(), nullable=False),
        sa.Column('nombre', sa.String(length=60), nullable=False),
        sa.Column('alta_hash', sa.String(length=64), nullable=True),
        sa.Column('alta_caduca', sa.DateTime(), nullable=True),
        sa.Column('token_hash', sa.String(length=64), nullable=True),
        sa.Column('activo', sa.Boolean(), nullable=True),
        sa.Column('avisos', sa.Boolean(), nullable=True),
        sa.Column('push_json', sa.Text(), nullable=True),
        sa.Column('en_servicio', sa.Boolean(), nullable=True),
        sa.Column('lat', sa.Float(), nullable=True),
        sa.Column('lng', sa.Float(), nullable=True),
        sa.Column('posicion_en', sa.DateTime(), nullable=True),
        sa.Column('fin_turno_en', sa.DateTime(), nullable=True),
        sa.Column('creado', sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(['tienda_id'], ['pos_tiendas.id'], ),
        sa.PrimaryKeyConstraint('id')
    ], if_not_exists=True)
    op.create_table('pos_salidas', *[
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('tienda_id', sa.Integer(), nullable=False),
        sa.Column('repartidor_id', sa.Integer(), nullable=False),
        sa.Column('creado', sa.DateTime(), nullable=True),
        sa.Column('fondo_cents', sa.Integer(), nullable=False),
        sa.Column('paquetes', sa.Integer(), nullable=False),
        sa.Column('liquidado_en', sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(['tienda_id'], ['pos_tiendas.id'], ),
        sa.PrimaryKeyConstraint('id')
    ], if_not_exists=True)
    op.create_table('propuestas', *[
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('numero', sa.String(length=20), nullable=False),
        sa.Column('token', sa.String(length=40), nullable=False),
        sa.Column('negocio', sa.String(length=20), nullable=False),
        sa.Column('titulo', sa.String(length=160), nullable=False),
        sa.Column('cliente_id', sa.Integer(), nullable=True),
        sa.Column('cliente_nombre', sa.String(length=150), nullable=False),
        sa.Column('cliente_telefono', sa.String(length=30), nullable=True),
        sa.Column('cliente_email', sa.String(length=120), nullable=True),
        sa.Column('cliente_negocio', sa.String(length=150), nullable=True),
        sa.Column('introduccion', sa.Text(), nullable=True),
        sa.Column('condiciones', sa.Text(), nullable=True),
        sa.Column('forma_pago', sa.Text(), nullable=True),
        sa.Column('validez_dias', sa.Integer(), nullable=True),
        sa.Column('iva_incluido', sa.Boolean(), nullable=True),
        sa.Column('iva_pct', sa.Float(), nullable=True),
        sa.Column('estado', sa.String(length=20), nullable=True),
        sa.Column('creado', sa.DateTime(), nullable=True),
        sa.Column('enviado', sa.DateTime(), nullable=True),
        sa.Column('visto', sa.DateTime(), nullable=True),
        sa.Column('respondido', sa.DateTime(), nullable=True),
        sa.Column('motivo_rechazo', sa.Text(), nullable=True),
        sa.Column('firma_nombre', sa.String(length=120), nullable=True),
        sa.Column('firma_png', sa.Text(), nullable=True),
        sa.Column('firma_ip', sa.String(length=60), nullable=True),
        sa.ForeignKeyConstraint(['cliente_id'], ['clientes.id'], ),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('numero'),
        sa.UniqueConstraint('token')
    ], if_not_exists=True)
    op.create_table('repuestos', *[
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('nombre', sa.String(length=120), nullable=False),
        sa.Column('categoria', sa.String(length=60), nullable=True),
        sa.Column('proveedor_id', sa.Integer(), nullable=True),
        sa.Column('stock_actual', sa.Integer(), nullable=True),
        sa.Column('stock_minimo', sa.Integer(), nullable=True),
        sa.Column('precio_compra', sa.Numeric(precision=10, scale=2), nullable=True),
        sa.Column('precio_venta', sa.Numeric(precision=10, scale=2), nullable=True),
        sa.Column('activo', sa.Boolean(), nullable=True),
        sa.ForeignKeyConstraint(['proveedor_id'], ['proveedores.id'], ),
        sa.PrimaryKeyConstraint('id')
    ], if_not_exists=True)
    op.create_table('solicitudes_servicio', *[
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('cliente_id', sa.Integer(), nullable=False),
        sa.Column('mensaje', sa.Text(), nullable=True),
        sa.Column('fecha', sa.DateTime(), nullable=True),
        sa.Column('atendida', sa.Boolean(), nullable=True),
        sa.Column('origen', sa.String(length=20), nullable=True),
        sa.Column('negocio', sa.String(length=20), nullable=True),
        sa.ForeignKeyConstraint(['cliente_id'], ['clientes.id'], ),
        sa.PrimaryKeyConstraint('id')
    ], if_not_exists=True)
    op.create_table('lineas_propuesta', *[
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('propuesta_id', sa.Integer(), nullable=False),
        sa.Column('orden', sa.Integer(), nullable=True),
        sa.Column('concepto', sa.String(length=200), nullable=False),
        sa.Column('detalle', sa.Text(), nullable=True),
        sa.Column('tipo', sa.String(length=10), nullable=True),
        sa.Column('cantidad', sa.Float(), nullable=True),
        sa.Column('precio', sa.Float(), nullable=True),
        sa.ForeignKeyConstraint(['propuesta_id'], ['propuestas.id'], ),
        sa.PrimaryKeyConstraint('id')
    ], if_not_exists=True)
    op.create_table('reparaciones', *[
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('numero_orden', sa.String(length=20), nullable=False),
        sa.Column('cliente_id', sa.Integer(), nullable=False),
        sa.Column('equipo', sa.String(length=120), nullable=False),
        sa.Column('tipo_trabajo', sa.String(length=20), nullable=True),
        sa.Column('categoria', sa.String(length=40), nullable=True),
        sa.Column('direccion_servicio', sa.String(length=200), nullable=True),
        sa.Column('wifi_ssid', sa.String(length=80), nullable=True),
        sa.Column('wifi_password', sa.String(length=120), nullable=True),
        sa.Column('marca', sa.String(length=60), nullable=True),
        sa.Column('modelo', sa.String(length=60), nullable=True),
        sa.Column('urgente', sa.Boolean(), nullable=True),
        sa.Column('tecnico', sa.String(length=60), nullable=True),
        sa.Column('accesorios_entregados', sa.String(length=255), nullable=True),
        sa.Column('problema_reportado', sa.Text(), nullable=True),
        sa.Column('estado_entrada', sa.Text(), nullable=True),
        sa.Column('estado_actual', sa.String(length=30), nullable=True),
        sa.Column('motivo_no_reparable', sa.Text(), nullable=True),
        sa.Column('fecha_recepcion', sa.DateTime(), nullable=True),
        sa.Column('fecha_estimada', sa.DateTime(), nullable=True),
        sa.Column('fecha_entrega', sa.DateTime(), nullable=True),
        sa.Column('fecha_listo', sa.DateTime(), nullable=True),
        sa.Column('fecha_fin_garantia', sa.DateTime(), nullable=True),
        sa.Column('token_seguimiento', sa.String(length=40), nullable=True),
        sa.Column('presupuesto_importe', sa.Numeric(precision=10, scale=2), nullable=True),
        sa.Column('presupuesto_descripcion', sa.Text(), nullable=True),
        sa.Column('presupuesto_estado', sa.String(length=20), nullable=True),
        sa.Column('presupuesto_fecha', sa.DateTime(), nullable=True),
        sa.Column('contrato_id', sa.Integer(), nullable=True),
        sa.Column('periodo', sa.String(length=7), nullable=True),
        sa.Column('cuota_mes', sa.Numeric(precision=10, scale=2), nullable=True),
        sa.ForeignKeyConstraint(['cliente_id'], ['clientes.id'], ),
        sa.ForeignKeyConstraint(['contrato_id'], ['contratos_mantenimiento.id'], ),
        sa.ForeignKeyConstraint(['estado_actual'], ['estados.codigo'], ),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('numero_orden'),
        sa.UniqueConstraint('token_seguimiento')
    ], if_not_exists=True)
    op.create_table('checklist_items', *[
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('reparacion_id', sa.Integer(), nullable=False),
        sa.Column('texto', sa.String(length=160), nullable=False),
        sa.Column('completado', sa.Boolean(), nullable=True),
        sa.Column('orden', sa.Integer(), nullable=True),
        sa.ForeignKeyConstraint(['reparacion_id'], ['reparaciones.id'], ),
        sa.PrimaryKeyConstraint('id')
    ], if_not_exists=True)
    op.create_table('comprobantes', *[
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('reparacion_id', sa.Integer(), nullable=False),
        sa.Column('tipo', sa.String(length=20), nullable=False),
        sa.Column('url_pdf', sa.String(length=255), nullable=True),
        sa.Column('enlace_seguimiento', sa.String(length=255), nullable=True),
        sa.Column('fecha_generado', sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(['reparacion_id'], ['reparaciones.id'], ),
        sa.PrimaryKeyConstraint('id')
    ], if_not_exists=True)
    op.create_table('facturas', *[
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('numero', sa.String(length=20), nullable=False),
        sa.Column('reparacion_id', sa.Integer(), nullable=False),
        sa.Column('cliente_id', sa.Integer(), nullable=False),
        sa.Column('concepto', sa.String(length=200), nullable=True),
        sa.Column('base_imponible', sa.Numeric(precision=10, scale=2), nullable=False),
        sa.Column('iva_pct', sa.Numeric(precision=5, scale=2), nullable=False),
        sa.Column('iva_importe', sa.Numeric(precision=10, scale=2), nullable=False),
        sa.Column('total', sa.Numeric(precision=10, scale=2), nullable=False),
        sa.Column('fecha_emision', sa.DateTime(), nullable=True),
        sa.Column('es_rectificativa', sa.Boolean(), nullable=True),
        sa.Column('factura_original_id', sa.Integer(), nullable=True),
        sa.Column('motivo_rectificacion', sa.Text(), nullable=True),
        sa.Column('cliente_nombre_congelado', sa.String(length=120), nullable=True),
        sa.Column('cliente_nif_congelado', sa.String(length=20), nullable=True),
        sa.Column('emisor_nombre', sa.String(length=120), nullable=True),
        sa.Column('emisor_nif', sa.String(length=20), nullable=True),
        sa.Column('emisor_direccion', sa.String(length=200), nullable=True),
        sa.Column('emisor_telefono', sa.String(length=30), nullable=True),
        sa.Column('emisor_email', sa.String(length=120), nullable=True),
        sa.ForeignKeyConstraint(['cliente_id'], ['clientes.id'], ),
        sa.ForeignKeyConstraint(['factura_original_id'], ['facturas.id'], ),
        sa.ForeignKeyConstraint(['reparacion_id'], ['reparaciones.id'], ),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('numero')
    ], if_not_exists=True)
    op.create_table('firmas', *[
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('reparacion_id', sa.Integer(), nullable=False),
        sa.Column('tipo', sa.String(length=20), nullable=False),
        sa.Column('nombre_firmante', sa.String(length=120), nullable=True),
        sa.Column('nombre_archivo', sa.String(length=120), nullable=False),
        sa.Column('ip_aceptacion', sa.String(length=45), nullable=True),
        sa.Column('fecha', sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(['reparacion_id'], ['reparaciones.id'], ),
        sa.PrimaryKeyConstraint('id')
    ], if_not_exists=True)
    op.create_table('fotos_reparacion', *[
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('reparacion_id', sa.Integer(), nullable=False),
        sa.Column('nombre_archivo', sa.String(length=120), nullable=False),
        sa.Column('fecha_subida', sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(['reparacion_id'], ['reparaciones.id'], ),
        sa.PrimaryKeyConstraint('id')
    ], if_not_exists=True)
    op.create_table('movimientos_financieros', *[
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('reparacion_id', sa.Integer(), nullable=True),
        sa.Column('tipo', sa.String(length=10), nullable=False),
        sa.Column('concepto', sa.String(length=120), nullable=True),
        sa.Column('monto', sa.Numeric(precision=10, scale=2), nullable=False),
        sa.Column('metodo_pago', sa.String(length=30), nullable=True),
        sa.Column('fecha', sa.DateTime(), nullable=True),
        sa.Column('anulado', sa.Boolean(), nullable=True),
        sa.Column('motivo_anulacion', sa.String(length=200), nullable=True),
        sa.Column('anula_a_id', sa.Integer(), nullable=True),
        sa.ForeignKeyConstraint(['anula_a_id'], ['movimientos_financieros.id'], ),
        sa.ForeignKeyConstraint(['reparacion_id'], ['reparaciones.id'], ),
        sa.PrimaryKeyConstraint('id')
    ], if_not_exists=True)
    op.create_table('recordatorios', *[
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('reparacion_id', sa.Integer(), nullable=True),
        sa.Column('cliente_id', sa.Integer(), nullable=False),
        sa.Column('texto', sa.String(length=200), nullable=False),
        sa.Column('fecha_programada', sa.Date(), nullable=False),
        sa.Column('cumplido', sa.Boolean(), nullable=True),
        sa.Column('creado_en', sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(['cliente_id'], ['clientes.id'], ),
        sa.ForeignKeyConstraint(['reparacion_id'], ['reparaciones.id'], ),
        sa.PrimaryKeyConstraint('id')
    ], if_not_exists=True)
    op.create_table('reparacion_repuestos', *[
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('reparacion_id', sa.Integer(), nullable=False),
        sa.Column('repuesto_id', sa.Integer(), nullable=False),
        sa.Column('cantidad', sa.Integer(), nullable=True),
        sa.Column('precio_aplicado', sa.Numeric(precision=10, scale=2), nullable=True),
        sa.Column('numero_serie', sa.String(length=80), nullable=True),
        sa.Column('proveedor_compra_id', sa.Integer(), nullable=True),
        sa.Column('numero_factura_compra', sa.String(length=60), nullable=True),
        sa.Column('fecha_compra', sa.Date(), nullable=True),
        sa.ForeignKeyConstraint(['proveedor_compra_id'], ['proveedores.id'], ),
        sa.ForeignKeyConstraint(['reparacion_id'], ['reparaciones.id'], ),
        sa.ForeignKeyConstraint(['repuesto_id'], ['repuestos.id'], ),
        sa.PrimaryKeyConstraint('id')
    ], if_not_exists=True)
    op.create_table('rmas', *[
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('repuesto_id', sa.Integer(), nullable=True),
        sa.Column('proveedor_id', sa.Integer(), nullable=False),
        sa.Column('reparacion_id', sa.Integer(), nullable=True),
        sa.Column('numero_serie', sa.String(length=80), nullable=True),
        sa.Column('motivo', sa.Text(), nullable=False),
        sa.Column('estado', sa.String(length=20), nullable=True),
        sa.Column('resultado', sa.String(length=200), nullable=True),
        sa.Column('importe_recuperado', sa.Numeric(precision=10, scale=2), nullable=True),
        sa.Column('fecha_envio', sa.DateTime(), nullable=True),
        sa.Column('fecha_resolucion', sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(['proveedor_id'], ['proveedores.id'], ),
        sa.ForeignKeyConstraint(['reparacion_id'], ['reparaciones.id'], ),
        sa.ForeignKeyConstraint(['repuesto_id'], ['repuestos.id'], ),
        sa.PrimaryKeyConstraint('id')
    ], if_not_exists=True)
    op.create_table('sesiones_trabajo', *[
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('reparacion_id', sa.Integer(), nullable=False),
        sa.Column('inicio', sa.DateTime(), nullable=True),
        sa.Column('fin', sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(['reparacion_id'], ['reparaciones.id'], ),
        sa.PrimaryKeyConstraint('id')
    ], if_not_exists=True)
    op.create_table('visitas_mantenimiento', *[
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('reparacion_id', sa.Integer(), nullable=False),
        sa.Column('fecha', sa.Date(), nullable=False),
        sa.Column('inicio', sa.DateTime(), nullable=True),
        sa.Column('fin', sa.DateTime(), nullable=True),
        sa.Column('tareas_hechas', sa.Text(), nullable=True),
        sa.Column('notas', sa.Text(), nullable=True),
        sa.Column('firma_archivo', sa.String(length=120), nullable=True),
        sa.Column('nombre_firmante', sa.String(length=120), nullable=True),
        sa.Column('creado_en', sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(['reparacion_id'], ['reparaciones.id'], ),
        sa.PrimaryKeyConstraint('id')
    ], if_not_exists=True)
    op.create_table('registros_vehiculo', *[
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('vehiculo_id', sa.Integer(), nullable=False),
        sa.Column('tipo', sa.String(length=20), nullable=False),
        sa.Column('fecha', sa.Date(), nullable=False),
        sa.Column('km', sa.Integer(), nullable=True),
        sa.Column('coste', sa.Numeric(precision=10, scale=2), nullable=True),
        sa.Column('litros', sa.Numeric(precision=8, scale=2), nullable=True),
        sa.Column('resultado', sa.String(length=20), nullable=True),
        sa.Column('lugar', sa.String(length=100), nullable=True),
        sa.Column('descripcion', sa.Text(), nullable=True),
        sa.Column('movimiento_id', sa.Integer(), nullable=True),
        sa.Column('creado_en', sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(['movimiento_id'], ['movimientos_financieros.id'], ),
        sa.ForeignKeyConstraint(['vehiculo_id'], ['vehiculos.id'], ),
        sa.PrimaryKeyConstraint('id')
    ], if_not_exists=True)

    # Las columnas que se fueron añadiendo antes de que hubiera versiones
    columnas_antiguas(op.get_bind())
    for nombre, tabla, columna in INDICES:
        op.create_index(nombre, tabla, [columna], unique=False, if_not_exists=True)


def downgrade():
    raise RuntimeError("El esquema de partida no se puede deshacer: borraría todos los datos")
