"""Clientes reales o de prueba, día de pago de cada uno y marca en la historia del cuadro.

Solo añade. El código anterior funciona igual con ella: se publica ANTES que el código que la usa.
"""
import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("locales_clientes", sa.Column("clase", sa.String(10)))
    op.add_column("locales_clientes", sa.Column("dia_pago", sa.Integer()))
    op.add_column("resumen_diario", sa.Column("corte", sa.Boolean()))


def downgrade():
    from app.base_datos import exigir_sin_datos
    con = op.get_bind()
    for tabla, columna in (("locales_clientes", "clase"), ("locales_clientes", "dia_pago"), ("resumen_diario", "corte")):
        exigir_sin_datos(con, tabla, columna)
    op.drop_column("resumen_diario", "corte")
    op.drop_column("locales_clientes", "dia_pago")
    op.drop_column("locales_clientes", "clase")
