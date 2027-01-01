# Pagos sin duplicados (entrega 2)

Un pago es una fila de `operaciones_cobro`, creada a la vez que su venta, con un número único `FZ-XXXXXXXX`. Ese número
viaja al sistema del cliente, que lo guarda en la misma operación que la cuota. Aunque llegue diez veces, cuenta una.
El código está en `app/cobros.py`; cada envío queda anotado en `intentos_cobro`.

## Estados

| Estado | Qué significa | Qué se puede hacer |
|---|---|---|
| `enviando` | La orden está saliendo | Esperar. Si Central se corta a mitad, pasa a `revision` |
| `aplicado` | Su sistema lo confirmó, o lo has comprobado tú | Nada |
| `no_enviado` | Seguro que no salió de Central | Enviar |
| `rechazado` | Su sistema contestó que no | Arreglar la causa y enviar |
| `revision` | No se sabe si llegó | Preguntar a su sistema, o decidir tú pasados 15 minutos |
| `cerrado` | El cliente se eliminó | Nada |

Un pago en `revision` **nunca** se reenvía por parecerlo ni se da por bueno mirando fechas de renovación. Cada 10 minutos
Central pregunta al sistema por ese número: si lo tiene, `aplicado`; si no consta, manda el **mismo** número.

Solo se pregunta si el sistema declara `pago_unico` y `pago_consulta`, y solo por pagos enviados después de que empezara
a declararlo: uno enviado a la versión vieja pudo aplicarse sin guardar el número, y repetirlo lo duplicaría.

## Lo que se dicen Central y los sistemas

- `POST /api/central/pago` · `{slug, cuotas, importe, metodo, id_pago, nota}` → `{ok, renueva, id_pago, repetido?}`.
  El mismo número con otro importe o cuotas, o ya anulado: 409.
- `POST /api/central/pago/consulta` · `{slug, id_pago}` → `{ok, id_pago, estado: aplicado | anulado | no_consta, renueva, cuotas, importe}`.
- En su lista de cada 10 minutos: `capacidades` y `pagos_central` (los de los últimos 60 días).
- En la respuesta a la lista: `proteger: {slug: fecha}`. Con un pago abierto, su sistema no lo corta por impago.

En Logística las rutas van sin `/api`. Todo es opcional: un sistema sin actualizar sigue funcionando como antes.
Un cliente suspendido a mano sigue suspendido al pagar: reactivarlo se decide aparte.

Cada mañana se comparan los pagos de Central con los de cada sistema. Si no cuadran, llega un Telegram; no se cambia nada.

## Publicar

1. Central: la migración `0003` sola. Después, el código del servidor. Después, el panel.
2. Hostelería, Peluquerías, Talleres, Parking. Después Finanzas, Reciclaje y Viajes. Después Reformas.
3. **Logística, la última y en dos veces:** primero su migración (`f5a6b7c8d9e0`), después el código.

El orden no es obligatorio para que funcione: Central trata a cada sistema según lo que declara.

## Volver atrás

- **Central:** antes, resolver los pagos en `revision` (el código anterior no los ve). Publicar el código anterior y dejar
  la base como está. Ojo: el código anterior vuelve a repetir un pago sin confirmar si se pulsa otra vez.
- **Logística:** volver a la publicación de la migración, **nunca** a la de antes. `alembic upgrade head` no arranca si la
  base tiene una versión que el código no conoce.
- **Los demás:** publicar el código anterior. Ignora las tablas nuevas. Los pagos de mientras tanto no guardan número.

## Probarlo todo junto

`python -X utf8 -m herramientas.prueba_conjunta <carpeta con los nueve sistemas>` arranca Central y los nueve, corta la
conexión en los dos sentidos, los reinicia y comprueba que nada se repite ni se pierde. Solo con copias sin `.env` y un
PostgreSQL desechable. Con `--publicados`, comprueba los que aún no están actualizados.
