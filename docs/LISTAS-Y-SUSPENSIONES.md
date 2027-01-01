# Listas de clientes y suspensiones por impago (entrega 1)

## Listas (`app/listas.py`)

Cada sistema manda su lista completa cada 10 minutos. Antes de tocar nada se valora entera.

- **Cuarentena:** lista vacía, 2 o más clientes que se van de golpe y al menos el 20 %, o fichas sin nombre. No se
  aplica nada, llega un solo Telegram (como mucho uno cada 24 horas por sistema) y se decide en el inicio de Central.
  Si llega una lista buena, se cierra sola.
- **Aceptar** aplica la lista que se ha visto, con sus bajas. Si ha cambiado entre medias, hay que volver a mirarla.
- **Bajas:** un cliente que falta pasa a «baja» a la tercera lista seguida (separadas al menos 5 minutos).
- **Datos que no llegan:** no borran el último bueno. `null` en la renovación, la prueba o el motivo sí significa «nada».
- La respuesta a los sistemas es la misma de siempre: no hay que cambiar ninguno.

## Suspensiones (`central_extra.py`, «Suspensión por impago»)

Modos: apagado (de fábrica), proponer y automático. El automático está cerrado (`AUTOMATICO_LISTO = False`) hasta
que los nueve sistemas estén actualizados (ver `PAGOS.md`). Lo que estuviera encendido antes pasa a «proponer».

Las seis condiciones están en `_plan_impago` y se repiten en `_reservar_suspension`, justo antes de dar la orden.
Máximos: al día (0–50, de inicio 3) y por sistema (1–100 %, de inicio 10 %, siempre al menos 1).
«Parar todas las suspensiones» frena también las que se hacen a mano; reactivar siempre se puede.
Quien ha pagado y sigue suspendido porque su sistema falló se reintenta cada 10 minutos.

## Publicar y volver atrás

1. Primero, sola, la migración `0002` (solo añade: el código anterior funciona igual con ella).
2. Después, el código del servidor. Después, el panel (el panel anterior también funciona con el servidor nuevo).

Volver atrás: publicar el código anterior y dejar la base como está. Ojo: el código anterior vuelve a suspender solo y
sin límites si estaba encendido; antes de volver atrás, ponlo en «Apagado».
