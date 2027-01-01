# Entorno de pruebas de Firztnet Central

Preparado el 1/01/2027 (Fase 3). Aquí no hay claves ni datos reales.

## Punto de partida

| Parte | Versión publicada | Rama nueva | Carpeta |
|---|---|---|---|
| Servidor | `cbce00f9cda36533a32f8fa702b0e8ab9f9710d1` | `mejoras-central` | `2-Central\mejoras\servidor` |
| Panel | `f187cef620fc975fc1801b580dda2059551f266e` | `mejoras-central` | `2-Central\mejoras\panel` |

Las carpetas `firztnet-backend` y `firztnet-preview` siguen en `main`: lo urgente se arregla y se publica desde allí, como siempre.

Copia del código con todo su historial: `2-Central\copias\2027-01-01-antes-de-mejoras`. Para recuperarla:
`git clone -b main firztnet-backend.bundle carpeta-nueva`

## Uso

Desde `2-Central\mejoras\servidor`:

- Pasar las pruebas: `..\entorno-python\Scripts\python.exe -m pytest`
- Abrir Central de pruebas: `..\entorno-python\Scripts\python.exe herramientas\central_de_pruebas.py` (puerto 5077)
- Abrir el panel, desde `2-Central\mejoras\panel`: `npm run dev -- --port 5173`
- Restaurar una copia: `..\entorno-python\Scripts\python.exe -m herramientas.restaurar_copia copia.zip carpeta-nueva`

## Las pruebas

- `tests/test_entorno.py`: el entorno es seguro y una copia se restaura.
- `tests/test_base_datos.py` y `tests/test_ip.py`: la entrega 0.
- `tests/test_imagenes.py`: qué imágenes se aceptan, y que licencias, copias, sesión y PDF siguen igual. Las claves de
  `hecho_con_librerias_anteriores.json` son inventadas.
- `tests/test_fallos_conocidos.py`: los fallos de la auditoría. Salen como «x» (fallo conocido). Al arreglar uno, la
  suite se pone en rojo hasta que se quita su marca `pendiente`; desde entonces vigila que no vuelva.

GitHub las ejecuta en cada subida. Para que Railway las espere hay que activar «Wait for CI» en el servicio.

## Protecciones

- El servidor de pruebas no puede conectarse fuera de este ordenador: ni Telegram, ni correo, ni los sistemas reales.
- Quita las variables reales aunque estén puestas en el ordenador y usa una base propia.
- Los nueve sistemas son simulados y pueden caerse o perder una respuesta a propósito.
- Los enlaces del panel que abren una web en otra pestaña sí llevan a las webs reales.

## Variables del servidor (Railway)

| Variable | Para qué sirve | ¿Obligatoria? |
|---|---|---|
| `SECRET_KEY` | Firma las sesiones y cifra los códigos de las tiendas | Sí |
| `ADMIN_PASSWORD` | Contraseña de Central | Sí |
| `ADMIN_USERNAME` | Usuario (si falta, `admin`) | Recomendada |
| `DATABASE_URL` | Dónde está la base de datos | Sí, en el disco permanente |
| `FOTOS_DIR`, `FIRMAS_DIR` | Carpetas de fotos y firmas | Sí, en el disco permanente |
| `CLAVE_DATOS` | Cifra las contraseñas WiFi de los clientes | Recomendada |
| `BORRAR_WIFI_TERMINADOS` | Con `true`, las borra 7 días después de terminar | No |
| `POS_COPIAS_DIR` | Copias de las tiendas (si falta, usa el disco permanente) | No |
| `CLAVES_SISTEMAS` | Clave de cada uno de los nueve sistemas | Sí |
| `SISTEMAS_URLS` | Cambia la dirección de algún sistema | No |
| `POS_CLAVE_PRIVADA` | Firma las licencias del punto de venta | Sí, para las tiendas |
| `POS_SECRETO_ANTIGUO` | Migrar tiendas con licencia antigua | No |
| `TELEGRAM_BOT_TOKEN` | Avisos y copia diaria | Sí, para recibirlos |
| `RESEND_API_KEY`, `EMAIL_REMITENTE` | Correos | Para enviar correos |
| `CAMPUS_CLAVE_CENTRAL`, `CAMPUS_SUPABASE_URL`, `CAMPUS_SUPABASE_KEY` | Totales del Campus | Solo la primera |
| `FRONTEND_URL`, `ORIGENES_EXTRA` | Webs que pueden usar el servidor | No |
| `DESACTIVAR_BACKUP_AUTOMATICO`, `DESACTIVAR_VIGILANCIA` | Apagan tareas; solo para pruebas | No ponerlas en Railway |
| `PORT`, `RAILWAY_*` | Las pone Railway | No tocar |

Panel (Vercel): `VITE_API_BASE`, dirección del servidor. Si falta, usa la de Railway.

GitHub, vigilante externo: `TELEGRAM_BOT_TOKEN` y `TELEGRAM_CHAT_ID`.

Aviso: `SECRET_KEY` no se puede cambiar sin más. Además de cerrar las sesiones, los códigos de tienda guardados dejarían de poder leerse.
