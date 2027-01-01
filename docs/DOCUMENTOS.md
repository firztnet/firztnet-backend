# Facturas, presupuestos firmados y contraseñas WiFi (entrega 3)

## Facturas (`app/facturacion.py`)

- Un cobro está como mucho en una factura (`facturas_cobros`). Una orden puede tener varias: anticipo y resto.
- Cobro, número, factura y enlace se guardan juntos o no se guarda nada. Las emisiones van de una en una.
- La base impide editar o borrar una factura emitida. Se corrige con una rectificativa de la serie R.
- La pantalla manda `id_operacion`: el mismo cobro repetido devuelve lo que ya se hizo.
- Facturas anteriores a esta entrega: no dicen de qué cobros salen. En esas órdenes solo se factura lo cobrado después de ellas.
- Ajustes → «Facturas y datos guardados» enseña posibles duplicadas y números que faltan. No cambia ninguna factura.

## Presupuestos (`app/presupuestos_firmados.py`)

- Lo aceptado o rechazado queda en `presupuestos_decisiones`, con fecha, nombre, IP comprobada y huella.
- Cambiar importe o descripción crea una versión nueva, que hay que volver a aceptar.
- Lo aceptado antes de esta entrega sigue aceptado, sin huella.
- La huella detecta cambios, pero no es un sello de tiempo de un tercero ni una firma electrónica cualificada.

## WiFi (`app/secretos.py`)

- No sale en fichas, listados ni en la web del cliente. Solo con «Ver», con la sesión iniciada.
- `CLAVE_DATOS` (Railway): 32 caracteres o más, distinta de las demás. Sin ella todo funciona, pero se guardan sin cifrar.
  Hay que guardarla también fuera de Railway: si se pierde, las cifradas no se recuperan.
- Cada noche, antes de la copia, se cifran las antiguas. Las copias hechas antes las siguen llevando sin cifrar.
- `BORRAR_WIFI_TERMINADOS=true` las borra a los 7 días de terminar el trabajo o de la baja del contrato. Sin ella solo se cuentan.

## Publicar

1. Solo la base: el commit «Base 0004».
2. El resto del servidor.
3. El panel.

El panel anterior funciona con el servidor nuevo; al revés, no. Volver al servidor anterior es posible, pero:
repetiría cobros ya facturados si se emite otra factura, no exige volver a firmar y enseñaría las WiFi cifradas como texto `cif1:…`.
