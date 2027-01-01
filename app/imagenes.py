"""Las imágenes que llegan de fuera. Todo Central las reconoce y las abre por aquí.

Manda el contenido, no el nombre del archivo. Pillow solo prueba los formatos que se le dicen: si no, intenta abrir
más de cuarenta (Photoshop, PDF, tipos de letra…), y ahí están casi todos sus fallos de seguridad.
"""
import base64
import binascii
import io

MAX_PIXELES = 40_000_000
MAX_PIXELES_FIRMA = 12_000_000
MAX_FIRMA = 1024 * 1024 * 4 // 3  # en base64: 1 MB de imagen; una firma dibujada ocupa mucho menos

TIPOS = {"jpg": "image/jpeg", "png": "image/png", "webp": "image/webp", "heic": "image/heic"}
_MARCAS_HEIC = (b"heic", b"heix", b"hevc", b"hevx", b"heim", b"heis", b"mif1", b"msf1")


def tipo_de_foto(datos):
    """«jpg», «png», «webp», «heic» o None. Solo mira los primeros bytes: no abre la imagen."""
    if datos[:3] == b"\xff\xd8\xff":
        return "jpg"
    if datos[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if datos[:4] == b"RIFF" and datos[8:12] == b"WEBP":
        return "webp"
    if datos[4:8] == b"ftyp" and datos[8:12] in _MARCAS_HEIC:
        return "heic"
    return None


def abrir(datos, formatos=("JPEG", "PNG", "WEBP"), max_pixeles=MAX_PIXELES):
    """Abre la imagen con Pillow solo si es de esos formatos y no es gigante. Si no, ValueError."""
    from PIL import Image
    try:
        im = Image.open(io.BytesIO(datos), formats=formatos)
    except Exception as e:  # noqa: BLE001  (cada formato falla a su manera)
        raise ValueError("Formato de imagen no admitido") from e
    if im.width * im.height > max_pixeles:
        raise ValueError("La imagen es demasiado grande")
    return im


def leer_firma(data_url):
    """Los bytes de una firma dibujada en pantalla («data:image/png;base64,…»), comprobando que es un PNG entero."""
    prefijo = "data:image/png;base64,"
    if not isinstance(data_url, str) or not data_url.startswith(prefijo) or len(data_url) > MAX_FIRMA:
        raise ValueError("Formato de firma no válido")
    try:
        datos = base64.b64decode(data_url[len(prefijo):], validate=True)
        abrir(datos, ("PNG",), MAX_PIXELES_FIRMA).load()
    except (ValueError, binascii.Error, OSError, SyntaxError) as e:
        raise ValueError("Formato de firma no válido") from e
    return datos


def firma_para_pdf(ruta):
    """Una firma guardada, lista para dibujarla en un PDF. ValueError si no es un PNG."""
    from reportlab.lib.utils import ImageReader
    with open(ruta, "rb") as f:
        return ImageReader(abrir(f.read(), ("PNG",), MAX_PIXELES_FIRMA))
