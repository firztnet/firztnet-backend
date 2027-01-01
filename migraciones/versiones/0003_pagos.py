"""Entrega 2: registro de los pagos que se mandan a cada sistema, con número único y todos sus intentos.

Solo añade. El código anterior funciona igual con ella: se publica ANTES que el código que la usa.
"""
import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

COLUMNAS = (
    ("capacidades_json", sa.Text()), ("capacidades_desde", sa.DateTime()),
    ("pagos_json", sa.Text()), ("pagos_en", sa.DateTime()), ("pagos_avisado", sa.String(64)),
)


def upgrade():
    for nombre, tipo in COLUMNAS:
        op.add_column("contacto_sistema", sa.Column(nombre, tipo))
    op.create_table(
        "operaciones_cobro",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("referencia", sa.String(20), nullable=False, unique=True),
        sa.Column("clave", sa.String(80), nullable=False, unique=True),
        sa.Column("local_id", sa.Integer(), nullable=False),
        sa.Column("sistema", sa.String(20), nullable=False),
        sa.Column("slug", sa.String(120), nullable=False),
        sa.Column("nombre", sa.String(150), nullable=False),
        sa.Column("venta_id", sa.Integer()),
        sa.Column("cuotas", sa.Integer(), nullable=False),
        sa.Column("importe_cents", sa.Integer(), nullable=False),
        sa.Column("metodo", sa.String(40), nullable=False),
        sa.Column("fecha", sa.Date(), nullable=False),
        sa.Column("estado", sa.String(12), nullable=False),
        sa.Column("motivo", sa.String(250)),
        sa.Column("renueva_antes", sa.String(10)),
        sa.Column("renueva", sa.String(10)),
        sa.Column("resolucion", sa.String(20)),
        sa.Column("origen_json", sa.Text()),
        sa.Column("creada", sa.DateTime(), nullable=False),
        sa.Column("actualizada", sa.DateTime(), nullable=False),
        sa.Column("cerrada", sa.DateTime()),
    )
    op.create_index("ix_operaciones_cobro_estado", "operaciones_cobro", ["estado"])
    op.create_index("ix_operaciones_cobro_local_id", "operaciones_cobro", ["local_id"])
    op.create_table(
        "intentos_cobro",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("operacion_id", sa.Integer(), sa.ForeignKey("operaciones_cobro.id"), nullable=False),
        sa.Column("tipo", sa.String(12), nullable=False),
        sa.Column("inicio", sa.DateTime(), nullable=False),
        sa.Column("fin", sa.DateTime()),
        sa.Column("resultado", sa.String(12)),
        sa.Column("detalle", sa.String(250)),
    )
    op.create_index("ix_intentos_cobro_operacion_id", "intentos_cobro", ["operacion_id"])


def downgrade():
    from app.base_datos import exigir_sin_datos
    for tabla in ("intentos_cobro", "operaciones_cobro"):
        exigir_sin_datos(op.get_bind(), tabla)
        op.drop_table(tabla)
    for nombre, _ in reversed(COLUMNAS):  # se rellenan solas con la siguiente lista
        op.drop_column("contacto_sistema", nombre)
