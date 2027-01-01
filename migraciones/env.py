"""Alembic entra por aquí. La conexión (ya con la operación abierta) la pone app/base_datos.py."""
from alembic import context

conexion = context.config.attributes.get("conexion")
if conexion is None:
    raise RuntimeError("Usa «python gestionar_base.py», no la orden «alembic»: así hay cerrojo, copia previa y registro")
context.configure(connection=conexion, target_metadata=context.config.attributes.get("modelos"), render_as_batch=True)
with context.begin_transaction():
    context.run_migrations()
