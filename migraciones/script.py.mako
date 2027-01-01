"""${message}

Reglas: solo añadir (tablas, columnas que admitan vacío, índices). Se publica ANTES que el código que lo usa.
"""
import sqlalchemy as sa
from alembic import op

revision = ${repr(up_revision)}
down_revision = ${repr(down_revision)}
branch_labels = None
depends_on = None


def upgrade():
    raise NotImplementedError("Escribe aquí el cambio")


def downgrade():
    # Si lo nuevo ya tiene datos, no se quita: se perderían.
    #   from app.base_datos import exigir_sin_datos
    #   exigir_sin_datos(op.get_bind(), "tabla", "columna")
    raise NotImplementedError("Escribe aquí cómo se deshace")
