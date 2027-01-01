"""Entrega 3: de qué cobro sale cada factura, presupuestos firmados que no cambian y fecha de baja de los contratos.

Solo añade. El código anterior funciona igual con ella: se publica ANTES que el código que la usa.
"""
import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None

COLUMNAS = (
    ("movimientos_financieros", "id_operacion", sa.String(80)),
    ("reparaciones", "presupuesto_version", sa.Integer()),
    ("contratos_mantenimiento", "baja_en", sa.DateTime()),
)
# Lo impide la propia base, no solo el programa. Ningún código publicado edita ni borra estas filas.
REGLAS = (
    ("facturas_no_borrar", "BEFORE DELETE ON facturas", "Una factura emitida no se borra"),
    ("facturas_no_editar", "BEFORE UPDATE ON facturas", "Una factura emitida no se edita: emite una rectificativa"),
    ("facturas_cobros_no_borrar", "BEFORE DELETE ON facturas_cobros", "El cobro de una factura no se borra"),
    ("facturas_cobros_no_editar", "BEFORE UPDATE ON facturas_cobros", "El cobro de una factura no se cambia"),
    ("presupuestos_decisiones_no_editar",
     "BEFORE UPDATE OF reparacion_id, version, decision, equipo, importe, descripcion, presupuesto_fecha, decidido_en, firma_huella, huella "
     "ON presupuestos_decisiones", "Lo que aceptó o rechazó el cliente no se cambia"),
)


def upgrade():
    for tabla, nombre, tipo in COLUMNAS:
        op.add_column(tabla, sa.Column(nombre, tipo))
    op.create_index("ux_movimientos_id_operacion", "movimientos_financieros", ["id_operacion"], unique=True)
    op.create_table(
        "facturas_cobros",
        sa.Column("movimiento_id", sa.Integer(), sa.ForeignKey("movimientos_financieros.id"), primary_key=True, autoincrement=False),
        sa.Column("factura_id", sa.Integer(), sa.ForeignKey("facturas.id"), nullable=False),
    )
    op.create_index("ix_facturas_cobros_factura_id", "facturas_cobros", ["factura_id"])
    op.create_table(
        "facturas_incidencias",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("numero", sa.String(20), nullable=False, unique=True),
        sa.Column("causa", sa.String(300), nullable=False),
        sa.Column("creada", sa.DateTime(), nullable=False),
    )
    op.create_table(
        "presupuestos_decisiones",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("reparacion_id", sa.Integer(), sa.ForeignKey("reparaciones.id"), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("decision", sa.String(10), nullable=False),
        sa.Column("equipo", sa.String(120), nullable=False),
        sa.Column("importe", sa.Numeric(10, 2), nullable=False),
        sa.Column("descripcion", sa.Text()),
        sa.Column("presupuesto_fecha", sa.DateTime()),
        sa.Column("decidido_en", sa.DateTime(), nullable=False),
        sa.Column("nombre", sa.String(120)),
        sa.Column("ip", sa.String(45)),
        sa.Column("firma_id", sa.Integer()),
        sa.Column("firma_huella", sa.String(64)),
        sa.Column("huella", sa.String(64), nullable=False),
        sa.Column("anonimizada", sa.DateTime()),
    )
    op.create_index("ix_presupuestos_decisiones_reparacion_id", "presupuestos_decisiones", ["reparacion_id"])
    op.create_index("ux_presupuestos_aceptado", "presupuestos_decisiones", ["reparacion_id", "version"], unique=True,
                    sqlite_where=sa.text("decision = 'aceptado'"))
    for nombre, cuando, mensaje in REGLAS:
        op.execute(f"CREATE TRIGGER {nombre} {cuando} BEGIN SELECT RAISE(ABORT, '{mensaje}'); END")


def downgrade():
    from app.base_datos import exigir_sin_datos
    con = op.get_bind()
    for tabla in ("facturas_cobros", "facturas_incidencias", "presupuestos_decisiones"):
        exigir_sin_datos(con, tabla)
    for tabla, nombre, _ in COLUMNAS:
        exigir_sin_datos(con, tabla, nombre)
    for nombre, _, _ in REGLAS:
        op.execute(f"DROP TRIGGER {nombre}")
    for tabla in ("presupuestos_decisiones", "facturas_incidencias", "facturas_cobros"):
        op.drop_table(tabla)
    op.drop_index("ux_movimientos_id_operacion", "movimientos_financieros")
    for tabla, nombre, _ in reversed(COLUMNAS):
        op.drop_column(tabla, nombre)
