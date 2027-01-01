# Cambios en la base de datos

Cada cambio es un archivo numerado en `migraciones/versiones`. Central los aplica al arrancar, de uno en uno.

## Qué hace antes de tocar nada

1. Coge un cerrojo: si arrancan dos procesos a la vez, el segundo espera.
2. Copia la base en `copias-antes-de-migrar`, junto a la original, y comprueba la copia. Guarda las 5 últimas.
3. Aplica el cambio entero o nada.
4. Lo anota en la tabla `esquema_historial`.

Si falla, la base queda como estaba y llega un Telegram. Central arranca igual si a este código le sirve la base
anterior. Si le falta algo imprescindible, no arranca y dice qué falta.

## Hacer un cambio

1. `python gestionar_base.py crear "qué cambia"` y rellenar el archivo.
2. Solo añadir. Las columnas nuevas admiten vacío. Nunca quitar ni transformar lo que existe.
3. Publicar primero el cambio de la base. En otra publicación, el código que lo usa.
4. Un archivo ya publicado no se edita: se hace otro.

## Volver atrás

- **Lo normal:** publicar el código anterior. Funciona con la base más nueva, porque ignora lo añadido.
- **Deshacer el cambio:** `python gestionar_base.py bajar 0001`. Se niega si se perderían datos. Si se vuelve a arrancar
  el código nuevo, lo aplicará otra vez.
- **Lo peor:** recuperar una copia de `copias-antes-de-migrar`. Se pierde lo guardado después de esa copia.

`python gestionar_base.py estado` enseña la versión y el historial. Necesita `DATABASE_URL`.
