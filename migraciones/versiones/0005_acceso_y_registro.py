"""Entrega 4: registro de operaciones, sesiones guardadas, código de acceso y ventas que se anulan en vez de borrarse.

Solo añade. El código anterior funciona igual con ella: se publica ANTES que el código que la usa.
"""
import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("ventas", sa.Column("anulada_en", sa.DateTime()))
    op.add_column("ventas", sa.Column("motivo_anulacion", sa.String(200)))
    op.create_table(
        "auditoria",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("fecha", sa.String(32), nullable=False),
        sa.Column("peticion", sa.String(16)),
        sa.Column("quien", sa.String(80), nullable=False),
        sa.Column("sesion_id", sa.Integer()),
        sa.Column("ip", sa.String(45)),
        sa.Column("accion", sa.String(80), nullable=False),
        sa.Column("sobre", sa.String(160)),
        sa.Column("cambios", sa.Text()),
        sa.Column("resultado", sa.String(20), nullable=False),
        sa.Column("anterior", sa.String(64), nullable=False),
        sa.Column("huella", sa.String(64), nullable=False),
    )
    op.create_index("ix_auditoria_peticion", "auditoria", ["peticion"])
    op.create_table(
        "auditoria_cabeza",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("turno", sa.Integer(), nullable=False),
        sa.Column("ultimo_id", sa.Integer(), nullable=False),
        sa.Column("huella", sa.String(64), nullable=False),
    )
    op.execute("INSERT INTO auditoria_cabeza (id, turno, ultimo_id, huella) VALUES (1, 0, 0, 'inicio')")
    for que, verbo in (("borrar", "DELETE"), ("editar", "UPDATE")):
        op.execute(f"CREATE TRIGGER auditoria_no_{que} BEFORE {verbo} ON auditoria BEGIN SELECT RAISE(ABORT, 'El registro no se puede {que}'); END")
    op.create_table(
        "sesiones_acceso",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("usuario", sa.String(80), nullable=False),
        sa.Column("credencial", sa.String(64), nullable=False),
        sa.Column("creada", sa.DateTime(), nullable=False),
        sa.Column("ultima", sa.DateTime(), nullable=False),
        sa.Column("caduca", sa.DateTime(), nullable=False),
        sa.Column("confianza", sa.Boolean(), nullable=False),
        sa.Column("ip", sa.String(45)),
        sa.Column("aparato", sa.String(200)),
        sa.Column("codigo_en", sa.DateTime()),
        sa.Column("cerrada", sa.DateTime()),
        sa.Column("motivo", sa.String(60)),
    )
    op.create_table(
        "acceso",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("clave_hash", sa.String(255)),
        sa.Column("clave_entorno", sa.String(64)),
        sa.Column("codigo_secreto", sa.Text()),
        sa.Column("codigo_activo_en", sa.DateTime()),
        sa.Column("codigo_ultimo", sa.Integer()),
    )
    op.execute("INSERT INTO acceso (id) VALUES (1)")
    op.create_table(
        "codigos_recuperacion",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("huella", sa.String(64), nullable=False, unique=True),
        sa.Column("usado_en", sa.DateTime()),
    )


def downgrade():
    from app.base_datos import exigir_sin_datos
    con = op.get_bind()
    for tabla, columna in (("auditoria", None), ("codigos_recuperacion", None), ("acceso", "clave_hash"), ("acceso", "codigo_secreto"), ("ventas", "anulada_en")):
        exigir_sin_datos(con, tabla, columna)
    op.execute("DROP TRIGGER auditoria_no_borrar")
    op.execute("DROP TRIGGER auditoria_no_editar")
    for tabla in ("codigos_recuperacion", "acceso", "sesiones_acceso", "auditoria_cabeza", "auditoria"):  # las sesiones se abren otra vez
        op.drop_table(tabla)
    op.drop_column("ventas", "motivo_anulacion")
    op.drop_column("ventas", "anulada_en")
