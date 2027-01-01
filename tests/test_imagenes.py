"""Qué imágenes acepta Central (entrega 7.1) y que licencias, copias, sesiones y PDF siguen funcionando."""
import base64
import io
import json
import re
import struct
from datetime import datetime, timezone

import pytest
from PIL import Image, ImageDraw

from app import db
from app.models import Firma, FotoReparacion, Reparacion
from herramientas.datos_inventados import entrar
from tests.test_fallos_conocidos import orden_de_taller


def imagen(formato, lado=(900, 600), modo="RGB", **mas):
    im = Image.new(modo, lado, "white")
    ImageDraw.Draw(im).ellipse((20, 20, lado[0] - 20, lado[1] - 20), fill="red" if modo != "1" else 0)
    b = io.BytesIO()
    im.save(b, formato, **mas)
    return b.getvalue()


def foto_de_iphone():
    """Cabecera de un HEIC. Central lo guarda sin abrirlo, así que no hace falta una foto entera."""
    return struct.pack(">I", 24) + b"ftypheic" + bytes(4) + b"mif1heic" + bytes(200)


def psd():
    """Photoshop mínimo: el formato de los avisos más graves de Pillow."""
    return b"8BPS" + struct.pack(">H6xHIIHH", 1, 3, 4, 4, 8, 3) + bytes(12) + struct.pack(">H", 0) + bytes(48)


NO_ADMITIDAS = {
    "gif": imagen("GIF", modo="P"), "bmp": imagen("BMP"), "tiff": imagen("TIFF"), "psd": psd(), "eps": imagen("EPS"),
    "jpeg2000": imagen("JPEG2000"), "html": b"<html><script>alert(1)</script></html>", "svg": b"<svg xmlns='http://www.w3.org/2000/svg'/>",
    "vacia": b"", "texto": b"hola",
}


@pytest.fixture
def a(http):
    return entrar(http)


# ---------- Fotos de productos (las abre Central) ----------

@pytest.mark.parametrize("formato", ["JPEG", "PNG", "WEBP"])
def test_las_fotos_de_producto_normales_se_convierten(formato):
    from app.routes.pos_pedidos import _foto_cuadrada
    for salida in ("WEBP", "JPEG"):
        im = Image.open(io.BytesIO(_foto_cuadrada(imagen(formato), salida)))
        assert (im.format, im.size) == (salida, (600, 600))
        r, g, b = im.convert("RGB").getpixel((300, 300))
        assert r > 200 and g < 60 and b < 60


def test_la_foto_de_producto_sale_derecha_y_sin_datos_ocultos():
    from app.routes.pos_pedidos import _foto_cuadrada
    exif = Image.Exif()
    exif[274], exif[271] = 6, "MarcaInventada"   # girada 90°, y la marca del móvil
    im = Image.open(io.BytesIO(_foto_cuadrada(imagen("JPEG", exif=exif), "JPEG")))
    assert not im.getexif() and b"MarcaInventada" not in im.tobytes()
    assert im.convert("RGB").getpixel((50, 300)) == (255, 255, 255)   # era apaisada: al girarla queda blanco a los lados


def test_una_foto_de_movil_con_varias_imagenes_dentro_vale():
    """Muchos móviles guardan el JPG con una segunda imagen dentro (formato MPO)."""
    from app.routes.pos_pedidos import _foto_cuadrada
    b = io.BytesIO()
    Image.new("RGB", (800, 800), "red").save(b, "MPO", save_all=True, append_images=[Image.new("RGB", (400, 400), "blue")])
    assert Image.open(io.BytesIO(_foto_cuadrada(b.getvalue()))).convert("RGB").getpixel((300, 300))[0] > 200


@pytest.mark.parametrize("tipo", NO_ADMITIDAS)
def test_lo_que_no_es_jpg_png_o_webp_ni_se_abre(tipo, monkeypatch):
    from PIL import BmpImagePlugin, EpsImagePlugin, GifImagePlugin, Jpeg2KImagePlugin, PsdImagePlugin, TiffImagePlugin

    from app.routes.pos_pedidos import _foto_cuadrada
    abiertos = []
    for clase in (BmpImagePlugin.BmpImageFile, EpsImagePlugin.EpsImageFile, GifImagePlugin.GifImageFile, Jpeg2KImagePlugin.Jpeg2KImageFile,
                  PsdImagePlugin.PsdImageFile, TiffImagePlugin.TiffImageFile):
        monkeypatch.setattr(clase, "_open", lambda self, *x: abiertos.append(type(self).__name__))
    with pytest.raises(Exception):  # noqa: B017
        _foto_cuadrada(NO_ADMITIDAS[tipo])
    assert abiertos == []


def test_una_imagen_gigante_se_rechaza_sin_abrirla_entera():
    from app.routes.pos_pedidos import _foto_cuadrada
    with pytest.raises(ValueError):
        _foto_cuadrada(imagen("PNG", lado=(8000, 6000), modo="1"))


# ---------- Fotos de reparaciones (se guardan tal cual) ----------

def subir(http, a, o, nombre, datos):
    return http.post(f"/api/reparaciones/{o['id']}/fotos", data={"foto": (io.BytesIO(datos), nombre)}, headers=a, content_type="multipart/form-data")


@pytest.mark.parametrize("nombre,datos,tipo", [
    ("a.jpg", imagen("JPEG"), "image/jpeg"), ("a.PNG", imagen("PNG"), "image/png"), ("a.webp", imagen("WEBP"), "image/webp"),
    ("IMG_1.HEIC", foto_de_iphone(), "image/heic"), ("mal-nombrada.jpg", imagen("WEBP"), "image/webp"), ("foto.jpg", foto_de_iphone(), "image/heic"),
])
def test_las_fotos_de_reparacion_se_guardan_sin_tocarlas(http, a, nombre, datos, tipo):
    o = orden_de_taller(http, a)
    r = subir(http, a, o, nombre, datos)
    assert r.status_code == 201, r.get_json()
    v = http.get(f"/api/fotos/{r.get_json()[0]['id']}/archivo", headers=a)
    contenido, _ = v.data, v.close()
    assert contenido == datos and v.mimetype == tipo and v.headers["X-Content-Type-Options"] == "nosniff"


@pytest.mark.parametrize("tipo", NO_ADMITIDAS)
def test_un_archivo_falso_con_nombre_de_foto_no_se_guarda(http, a, carpeta, tipo):
    o = orden_de_taller(http, a)
    r = subir(http, a, o, "foto.jpg", NO_ADMITIDAS[tipo])
    assert r.status_code == 400 and "formato" in r.get_json()["error"]
    assert list((carpeta / "fotos").iterdir()) == []
    with http.application.app_context():
        assert FotoReparacion.query.count() == 0


# ---------- Firmas ----------

def url(datos):
    return "data:image/png;base64," + base64.b64encode(datos).decode()


def firma_dibujada():
    im = Image.new("RGBA", (900, 330), (0, 0, 0, 0))
    ImageDraw.Draw(im).line((40, 280, 300, 40, 500, 280, 860, 60), fill=(15, 23, 42, 255), width=8)
    b = io.BytesIO()
    im.save(b, "PNG")
    return b.getvalue()


FIRMAS_MALAS = {"texto": "hola", "nada": "data:image/png;base64,", "roto": "data:image/png;base64,%%%", "jpg": url(imagen("JPEG")), "psd": url(psd()),
                "cortada": url(firma_dibujada()[:200]), "gigante": url(imagen("PNG", lado=(8000, 6000), modo="1")), "numero": 7, "lista": ["x"]}


@pytest.mark.parametrize("mala", FIRMAS_MALAS)
def test_una_firma_mala_se_rechaza_y_no_cambia_nada(http, a, carpeta, mala):
    o = orden_de_taller(http, a, presupuesto_importe=100, estado_actual="diagnostico")
    http.application.config["PROPAGATE_EXCEPTIONS"] = False
    try:
        uno = http.post(f"/api/seguimiento/{o['token']}/presupuesto/firmar", json={"aceptado": True, "firma_png": FIRMAS_MALAS[mala]})
        dos = http.post(f"/api/reparaciones/{o['id']}/firma-entrega", json={"firma_png": FIRMAS_MALAS[mala]}, headers=a)
    finally:
        http.application.config["PROPAGATE_EXCEPTIONS"] = None
    assert (uno.status_code, dos.status_code) == (400, 400)
    assert list((carpeta / "firmas").iterdir()) == []
    with http.application.app_context():
        rep = db.session.get(Reparacion, o["id"])
        assert Firma.query.count() == 0 and rep.presupuesto_estado != "aceptado" and rep.estado_actual == "diagnostico"


@pytest.mark.parametrize("mala", ["roto", "jpg", "psd", "cortada"])
def test_una_propuesta_tampoco_se_acepta_con_una_firma_mala(http, a, mala):
    from app.models import Propuesta
    with http.application.app_context():
        p = Propuesta(numero="P-1", token="t" * 20, cliente_nombre="Uno", titulo="Web", estado="enviado")
        db.session.add(p)
        db.session.commit()
    r = http.post(f"/api/propuestas/publico/{'t' * 20}/responder", json={"aceptado": True, "nombre": "Uno", "firma": FIRMAS_MALAS[mala]})
    assert r.status_code == 400
    r = http.post(f"/api/propuestas/publico/{'t' * 20}/responder", json={"aceptado": True, "nombre": "Uno", "firma": url(firma_dibujada())})
    assert r.status_code == 200, r.get_json()


def pdf_con_imagenes(r):
    assert r.status_code == 200 and r.data[:5] == b"%PDF-" and b"%%EOF" in r.data[-20:]
    return len(re.findall(rb"/Subtype /Image", r.data))


def test_los_pdf_se_hacen_con_logo_firma_y_qr(http, a, carpeta):
    o = orden_de_taller(http, a, cobrado=50, presupuesto_importe=100, estado_actual="diagnostico")
    sin_firma = pdf_con_imagenes(http.get(f"/api/reparaciones/{o['id']}/presupuesto/pdf", headers=a))
    assert http.post(f"/api/seguimiento/{o['token']}/presupuesto/firmar", json={"aceptado": True, "firma_png": url(firma_dibujada())}).status_code == 200
    con_firma = pdf_con_imagenes(http.get(f"/api/reparaciones/{o['id']}/presupuesto/pdf", headers=a))
    assert sin_firma >= 1 and con_firma > sin_firma
    assert pdf_con_imagenes(http.get(f"/api/recibos/reparacion/{o['id']}/pdf", headers=a)) >= 1
    c = http.post("/api/comprobantes", json={"reparacion_id": o["id"]}, headers=a).get_json()
    assert pdf_con_imagenes(http.get(f"/api/comprobantes/{c['id']}/pdf", headers=a)) == 0   # este no lleva logo
    for ruta in ("parte-trabajo", "etiqueta-qr"):
        assert pdf_con_imagenes(http.get(f"/api/reparaciones/{o['id']}/{ruta}/pdf", headers=a)) >= 1
    # una firma guardada hace tiempo que no es un PNG de verdad: el PDF sale, pero sin abrirla
    (archivo,) = (carpeta / "firmas").iterdir()
    archivo.write_bytes(imagen("JPEG"))
    assert pdf_con_imagenes(http.get(f"/api/reparaciones/{o['id']}/presupuesto/pdf", headers=a)) == sin_firma


# ---------- Licencias, copias, avisos y sesión: hechos con las librerías ANTERIORES ----------
# Claves inventadas para esta prueba; no se usan en ningún sitio.

ANTIGUO = json.loads((__import__("pathlib").Path(__file__).parent / "hecho_con_librerias_anteriores.json").read_text(encoding="utf-8"))


def test_una_licencia_se_firma_igual_que_antes(monkeypatch, central):
    from app.routes import pos
    monkeypatch.setenv("POS_CLAVE_PRIVADA", ANTIGUO["clave_pos"])
    assert pos._firmar(ANTIGUO["licencia"]) == ANTIGUO["licencia_firmada"]   # letra por letra: las tiendas no notan nada


def test_una_copia_antigua_se_descifra():
    from cryptography.fernet import Fernet
    assert Fernet(ANTIGUO["clave_copia"]).decrypt(ANTIGUO["copia"].encode()) == b"pos.db inventada"


def test_la_clave_de_avisos_al_movil_guardada_sigue_valiendo(http):
    from app import webpush
    from app.models import ClaveInterna
    with http.application.app_context():
        db.session.add(ClaveInterna(nombre="vapid", valor=ANTIGUO["vapid_pem"]))
        db.session.commit()
        privada, publica = webpush._claves()
        assert publica == ANTIGUO["vapid_publica"]
        assert webpush._vapid("https://avisos.example.test/x", privada, publica).startswith("vapid t=")
        assert len(webpush._cifrar({"keys": {"p256dh": publica, "auth": "AAAAAAAAAAAAAAAAAAAAAA"}}, b"hola")) > 100


def test_las_sesiones_de_antes_dejan_de_valer(http, monkeypatch):
    monkeypatch.setitem(http.application.config, "SECRET_KEY", ANTIGUO["secreto"])
    import jwt
    reloj = datetime(2027, 1, 2, tzinfo=timezone.utc)

    class Reloj(datetime):
        @classmethod
        def now(cls, tz=None):
            return reloj
    monkeypatch.setattr(jwt.api_jwt, "datetime", Reloj)
    cab = {"Authorization": "Bearer " + ANTIGUO["sesion"]}
    assert http.get("/api/clientes", headers=cab).status_code == 401  # entrega 4: hay que volver a entrar una vez
    cabeza, cuerpo, firma = ANTIGUO["sesion"].split(".")
    otra = base64.urlsafe_b64encode(json.dumps({"sub": "otro", "exp": 4102444800}).encode()).decode().rstrip("=")
    nula = base64.urlsafe_b64encode(b'{"alg":"none","typ":"JWT"}').decode().rstrip("=")
    for falsa in (f"{cabeza}.{otra}.{firma}", f"{nula}.{otra}.", f"{nula}.{cuerpo}.{firma}"):
        assert http.get("/api/clientes", headers={"Authorization": "Bearer " + falsa}).status_code == 401


@pytest.mark.parametrize("origen,entra", [("https://central.firztnet.es", True), ("https://tarjeta.firztnet.es", True), ("https://firztnet-preview.vercel.app", True),
                                          ("https://central.firztnet.es.malo.test", False), ("https://malo.test", False), ("null", False)])
def test_solo_las_webs_propias_pueden_llamar_desde_el_navegador(http, origen, entra):
    for r in (http.options("/api/clientes", headers={"Origin": origen, "Access-Control-Request-Method": "POST", "Access-Control-Request-Headers": "authorization,content-type",
                                                     "Access-Control-Request-Private-Network": "true"}), http.get("/api/salud", headers={"Origin": origen})):
        assert (r.headers.get("Access-Control-Allow-Origin") == origen) is entra
        assert "Access-Control-Allow-Private-Network" not in r.headers or r.headers["Access-Control-Allow-Private-Network"] != "true"
