# Acceso a Central y registro de operaciones (entrega 4)

## Sesiones (`app/acceso.py`, `app/auth.py`)

- Cada entrada abre una sesión guardada en el servidor: 12 horas, o 14 días si se marca «Es mi aparato».
- Ajustes → «Acceso y seguridad»: ver las abiertas, cerrar una o todas las demás. «Salir» la cierra de verdad.
- Las sesiones de antes de esta entrega dejan de valer: hay que volver a entrar una vez.

## Contraseña

- Mientras no se cambie en Ajustes, vale `ADMIN_PASSWORD` de Railway. Al cambiarla en Ajustes se guarda solo su huella (scrypt).
- Cambiarla, aquí o en Railway, cierra todas las sesiones.

## Código de 6 cifras

- No se activa al publicar. Lo activas tú en Ajustes, y solo cuando compruebas un código. Entonces se cierran las demás sesiones.
- Cada código sirve una vez. Margen de 30 segundos: el móvil tiene que llevar la hora automática.
- 10 códigos de recuperación de un solo uso. Se enseñan una vez.
- Con él activado, estas acciones piden un código de hace menos de 10 minutos: eliminar clientes, suspender, cambiar los ajustes
  de impagos, abrir un superadministrador, descargar copias, cambiar el chat de las copias, anular ventas, olvidar a un cliente,
  cambiar la contraseña o el código y, en el punto de venta, borrar tiendas, desactivar ordenadores, rescates, licencias a mano
  y subir versiones. Reactivar a un cliente no lo pide. La lista está en `PELIGROSAS` (`app/auth.py`).

## Si no puedes entrar

1. **Has perdido el móvil:** escribe un código de recuperación donde pide el código. Después, en Ajustes, quita el código y
   actívalo en el móvil nuevo.
2. **Has olvidado la contraseña:** en Railway, cambia `ADMIN_PASSWORD` por otra. Desde ese momento vale la de Railway.
3. **No tienes ni móvil ni códigos de recuperación:** en Railway, añade `ACCESO_EMERGENCIA` con el valor `sin-codigo`. Entras solo
   con la contraseña y te llega un Telegram. Quita el código en Ajustes, borra la variable y vuelve a activarlo.
4. **Bloqueado por intentos fallidos:** espera una hora, o reinicia el servicio en Railway.
5. **Se cambió `SECRET_KEY`:** el código deja de valer. Usa un código de recuperación o el paso 3.

Quien entre en tu cuenta de Railway puede hacer los pasos 2 y 3: esa cuenta necesita su propia verificación en dos pasos.

## Registro de operaciones (`app/auditoria.py`)

- Cada cambio hecho con sesión queda con quién, qué, sobre quién, cuándo, IP comprobada, antes, después y resultado. El apunte se
  guarda en la misma operación que el cambio. De los sistemas y del trabajo automático solo se apuntan altas de clientes, dinero,
  documentos y suspensiones.
- No guarda contraseñas ni datos personales: de los textos libres solo dice que cambiaron.
- La base impide editar y borrar. Cada apunte lleva la huella del anterior, y la huella final sale con la copia diaria de Telegram.
  Quien pudiera cambiar la base por fuera y rehacer la cadena entera se notaría al compararla con una de esas huellas.
- Las ventas se anulan, no se borran. No cuentan en totales, ingresos ni último cobro.

## Cabeceras del navegador

- La política de contenido (`vercel.json`) está en «solo avisar»: no bloquea nada. Lo que habría bloqueado sale en los registros de
  Railway como «Política de contenido». Tras unas semanas sin avisos propios, se puede pasar a bloquear.
- En Railway, `localhost` ya no puede llamar a Central.

## Publicar

1. Solo la base: el commit «Base 0005».
2. El resto del servidor. 3. El panel. 4. Activar el código en Ajustes, **después** del panel: el panel anterior no sabe pedirlo.

Volver al servidor anterior es posible, pero deja de pedir el código, vuelve a valer solo la contraseña de Railway y **las ventas
anuladas vuelven a contar**. Antes de volver atrás, apunta las anuladas.

## Pendiente: sesión en cookie (4.6)

Hoy la sesión se guarda en el navegador y un script malicioso dentro del panel podría leerla. Para pasarla a una cookie que los
scripts no ven hace falta que la API esté en `api.firztnet.es`: hay que añadir ese dominio en Railway y su registro en Hostinger, sin quitar la dirección actual.
