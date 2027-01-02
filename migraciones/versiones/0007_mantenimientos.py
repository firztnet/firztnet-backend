"""Mantenimientos: día de visita, día de pago y lo que queda pendiente para la próxima visita.

Solo añade. El código anterior funciona igual con ella: se publica ANTES que el código que la usa.
"""
import sqlalchemy as sa
from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None

COLUMNAS = (("dia_visita", sa.Integer()), ("dia_pago", sa.Integer()), ("pendientes", sa.Text()))


def upgrade():
    for nombre, tipo in COLUMNAS:
        op.add_column("contratos_mantenimiento", sa.Column(nombre, tipo))


def downgrade():
    from app.base_datos import exigir_sin_datos
    con = op.get_bind()
    for nombre, _ in COLUMNAS:
        exigir_sin_datos(con, "contratos_mantenimiento", nombre)
    for nombre, _ in reversed(COLUMNAS):
        op.drop_column("contratos_mantenimiento", nombre)
