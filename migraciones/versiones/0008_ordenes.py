"""Reparaciones: cómo acabó, si no se cobra y por qué, de qué orden viene la garantía y el historial de correcciones.

Solo añade. El código anterior funciona igual con ella: se publica ANTES que el código que la usa.
Las órdenes que ya existen no se tocan: su resultado se deduce al leerlas (ver app/ordenes.py).
"""
import sqlalchemy as sa
from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None

COLUMNAS = (("resultado", sa.String(20)), ("sin_cargo", sa.String(20)), ("importe_acordado", sa.Numeric(10, 2)),
            ("garantia_de_id", sa.Integer()), ("historial", sa.Text()))


def upgrade():
    for nombre, tipo in COLUMNAS:
        op.add_column("reparaciones", sa.Column(nombre, tipo))


def downgrade():
    from app.base_datos import exigir_sin_datos
    con = op.get_bind()
    for nombre, _ in COLUMNAS:
        exigir_sin_datos(con, "reparaciones", nombre)
    for nombre, _ in reversed(COLUMNAS):
        op.drop_column("reparaciones", nombre)
