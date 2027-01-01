"""Entrega 1: cuarentena de las listas de clientes y datos para suspender por impago con seguridad.

Solo añade. El código anterior funciona igual con ella: se publica ANTES que el código que la usa.
"""
import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

COLUMNAS = (
    ("ausencias", sa.Integer()), ("ausente_visto", sa.DateTime()),
    ("deuda_renueva", sa.String(10)), ("deuda_desde", sa.Date()),
    ("aviso_impago_en", sa.DateTime()), ("aviso_impago_por", sa.String(20)),
    ("propuesto_impago", sa.String(10)), ("suspendido_impago_en", sa.DateTime()),
)


def upgrade():
    for nombre, tipo in COLUMNAS:
        op.add_column("locales_clientes", sa.Column(nombre, tipo))
    op.create_table(
        "cuarentenas_listas",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("sistema", sa.String(20), nullable=False),
        sa.Column("estado", sa.String(12), nullable=False),
        sa.Column("huella", sa.String(64), nullable=False),
        sa.Column("cambios_json", sa.Text(), nullable=False),
        sa.Column("lista_json", sa.Text()),
        sa.Column("veces", sa.Integer(), nullable=False),
        sa.Column("creada", sa.DateTime(), nullable=False),
        sa.Column("actualizada", sa.DateTime(), nullable=False),
        sa.Column("cerrada", sa.DateTime()),
        sa.Column("avisada", sa.DateTime()),
    )
    op.create_index("ix_cuarentenas_listas_sistema", "cuarentenas_listas", ["sistema"])


def downgrade():
    from app.base_datos import exigir_sin_datos
    # Las demás columnas se vuelven a calcular solas; estas guardan avisos y órdenes que no se pueden reconstruir
    for nombre in ("aviso_impago_en", "suspendido_impago_en"):
        exigir_sin_datos(op.get_bind(), "locales_clientes", nombre)
    exigir_sin_datos(op.get_bind(), "cuarentenas_listas")
    op.drop_table("cuarentenas_listas")
    for nombre, _ in reversed(COLUMNAS):
        op.drop_column("locales_clientes", nombre)
