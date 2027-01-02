"""Entrega 1.1, 1.2 y 1.4: qué pasa cuando un sistema manda una lista rara, a medias o con fechas malas."""
import json
from datetime import date, datetime, timedelta, timezone

import pytest

from app import db, horario, listas
from app.models import CuarentenaLista, EventoCliente, LocalCliente, SistemaVigilado
from herramientas.datos_inventados import enviar, entrar, ficha
from herramientas.entorno import CLAVES


@pytest.fixture
def a(http, monkeypatch):
    monkeypatch.setattr(listas, "SEPARACION", timedelta(0))   # en las pruebas no se esperan 5 minutos entre listas
    return entrar(http)


def fichas(n, sistema="parking"):
    return [ficha(sistema, i) for i in range(1, n + 1)]


def mandar(http, lista, sistema="parking"):
    r = enviar(http, sistema, lista)
    assert r.status_code == 200, r.get_json()
    return r.get_json()


def estados(http, a):
    return {c["slug"]: c["estado"] for c in http.get("/api/central/clientes", headers=a).get_json()}


def cuarentena(http, a):
    return http.get("/api/central/cuarentena", headers=a).get_json()


def decidir(http, a, c, decision, huella=None):
    return http.post(f"/api/central/cuarentena/{c['id']}", json={"decision": decision, "huella": huella or c["huella"]}, headers=a)


def test_una_lista_vacia_no_toca_nada_y_avisa_una_vez(http, a, telegram):
    mandar(http, fichas(3))
    antes = http.get("/api/central/clientes", headers=a).get_json()
    telegram.clear()
    for _ in range(5):
        assert mandar(http, []) == {"ok": True, "recibidos": 0, "modulos": {}}   # lo mismo que antes: los sistemas no notan nada
    assert http.get("/api/central/clientes", headers=a).get_json() == antes
    assert len(telegram) == 1 and "vacía" in telegram[0] and "Negocio Inventado 1" in telegram[0]
    (c,) = cuarentena(http, a)
    assert c["veces"] == 5 and len(c["se_van"]) == 3
    assert http.get("/api/central/salud", headers=a).get_json()["cuarentenas"][0]["sistema"] == "parking"


def test_un_sistema_recien_conectado_y_vacio_no_es_sospechoso(http, a, telegram):
    mandar(http, [])
    assert cuarentena(http, a) == [] and telegram == []


@pytest.mark.parametrize("hay,vienen,sospecha", [(10, 8, True), (10, 9, False), (11, 9, False), (4, 2, True), (1, 1, False), (2, 1, False), (30, 24, True), (30, 25, False)])
def test_cuando_una_caida_es_de_golpe(http, a, hay, vienen, sospecha):
    mandar(http, fichas(hay))
    mandar(http, fichas(vienen))
    assert bool(cuarentena(http, a)) is sospecha


def test_la_lista_sospechosa_no_se_aplica_ni_en_parte(http, a):
    mandar(http, fichas(4))
    mandar(http, [{**ficha("parking", 1), "nombre": "OTRO NOMBRE"}, ficha("parking", 2)])
    nombres = {c["nombre"] for c in http.get("/api/central/clientes", headers=a).get_json()}
    assert "OTRO NOMBRE" not in nombres and set(estados(http, a).values()) == {"activo"}


def test_muchas_bajas_dentro_de_la_lista_tambien_se_paran(http, a):
    """Reformas y Logística no quitan al que se va: lo mandan con estado «baja»."""
    mandar(http, fichas(5, "reformas"), "reformas")
    mandar(http, [ficha("reformas", n, estado="baja") for n in range(1, 6)], "reformas")
    assert set(estados(http, a).values()) == {"activo"} and len(cuarentena(http, a)[0]["se_van"]) == 5


def test_una_lista_buena_lo_arregla_sola(http, a):
    mandar(http, fichas(3))
    mandar(http, [])
    mandar(http, fichas(3))
    assert cuarentena(http, a) == [] and set(estados(http, a).values()) == {"activo"}
    with http.application.app_context():
        c = CuarentenaLista.query.one()
        assert c.estado == "resuelta" and c.lista_json is None   # los datos de la lista no se quedan guardados


def test_aceptar_aplica_lo_que_has_visto(http, a):
    mandar(http, fichas(5))
    mandar(http, fichas(2))
    (c,) = cuarentena(http, a)
    assert decidir(http, a, c, "aceptar").get_json() == []
    assert sorted(estados(http, a).values()) == ["activo"] * 2 + ["baja"] * 3
    mandar(http, fichas(2))
    assert cuarentena(http, a) == []
    assert decidir(http, a, c, "aceptar").status_code == 409   # dos veces no


def test_no_se_acepta_una_lista_que_ha_cambiado_mientras_la_mirabas(http, a):
    mandar(http, fichas(5))
    mandar(http, fichas(3))
    (vista,) = cuarentena(http, a)
    mandar(http, [])
    assert decidir(http, a, vista, "aceptar").status_code == 409
    assert set(estados(http, a).values()) == {"activo"}


def test_rechazar_la_deja_parada_y_solo_vuelve_si_cambia(http, a):
    mandar(http, fichas(5))
    mandar(http, fichas(3))
    assert decidir(http, a, cuarentena(http, a)[0], "rechazar").get_json()[0]["estado"] == "rechazada"
    mandar(http, fichas(3))
    assert cuarentena(http, a)[0]["estado"] == "rechazada"
    mandar(http, fichas(1))
    assert cuarentena(http, a)[0]["estado"] == "abierta"
    assert set(estados(http, a).values()) == {"activo"}


def test_fichas_sin_nombre_aceptadas_no_vuelven_a_preguntar(http, a, telegram):
    mandar(http, fichas(3))
    rara = [{**ficha("parking", 1), "nombre": None, "contacto_telefono": "611111111"}, *fichas(3)[1:]]
    mandar(http, rara)
    decidir(http, a, cuarentena(http, a)[0], "aceptar")
    mandar(http, rara)
    assert cuarentena(http, a) == [] and len(telegram) == 1
    uno = next(c for c in http.get("/api/central/clientes", headers=a).get_json() if c["slug"] == "parking-1")
    assert uno["nombre"] == "Negocio Inventado 1 (parking)" and uno["contacto_telefono"] == "611111111"
    mandar(http, [*rara[:1], {**rara[1], "nombre": ""}, rara[2]])   # otra distinta: sí pregunta
    assert len(cuarentena(http, a)) == 1


def test_listas_que_van_y_vienen_no_llenan_el_telegram(http, a, telegram):
    for _ in range(4):
        mandar(http, fichas(3))
        mandar(http, [])
    assert len(telegram) == 1


def test_la_baja_real_llega_a_la_tercera(http, a):
    mandar(http, fichas(10))
    vistos = []
    for _ in range(4):
        mandar(http, fichas(9))
        vistos.append(estados(http, a)["parking-10"])
    assert vistos == ["activo", "activo", "baja", "baja"]
    with http.application.app_context():
        assert EventoCliente.query.filter_by(tipo="baja").count() == 1


def test_si_vuelve_antes_la_cuenta_empieza_de_cero(http, a):
    mandar(http, fichas(10))
    for n in (9, 9, 10, 9, 9):
        mandar(http, fichas(n))
    assert estados(http, a)["parking-10"] == "activo"
    mandar(http, fichas(9))
    assert estados(http, a)["parking-10"] == "baja"
    mandar(http, fichas(10))
    assert estados(http, a)["parking-10"] == "activo"   # y si vuelve, se recupera


def test_listas_repetidas_en_el_mismo_minuto_cuentan_como_una(http, a, monkeypatch):
    monkeypatch.setattr(listas, "SEPARACION", timedelta(minutes=5))
    mandar(http, fichas(10))
    for _ in range(6):
        mandar(http, fichas(9))
    assert estados(http, a)["parking-10"] == "activo"


def test_un_cliente_dado_de_alta_entra_a_la_primera(http, a):
    mandar(http, fichas(2))
    mandar(http, fichas(3))
    assert estados(http, a)["parking-3"] == "activo"


def test_si_el_sistema_no_pudo_abrir_su_base_no_se_pierde_nada(http, a):
    """Así llega de verdad desde Hostelería, Peluquerías y Talleres: la ficha está, pero con las listas vacías."""
    mandar(http, fichas(2))
    with http.application.app_context():
        l = LocalCliente.query.filter_by(slug="parking-1").one()
        antes = (l.aparatos_json, l.visitas_json, l.negocios_json, l.contacto_email, l.ultima_copia, json.loads(l.uso_json))
    mandar(http, [ficha("parking", 1, aparatos=[], visitas=[], negocios=[], contacto_email="", ultima_copia=None, uso={"cuota_cents": 4500, "periodo": "mensual"}), ficha("parking", 2)])
    with http.application.app_context():
        l = LocalCliente.query.filter_by(slug="parking-1").one()
        uso = json.loads(l.uso_json)
        assert (l.aparatos_json, l.visitas_json, l.negocios_json, l.contacto_email, l.ultima_copia) == antes[:5]
        assert uso["empresa"] == antes[5]["empresa"] and uso["cuota_cents"] == 4500


def test_lo_que_de_verdad_queda_vacio_se_vacia(http, a):
    mandar(http, [ficha("parking", 1, estado="suspendido", motivo_suspension="Impago"), ficha("parking", 2, aparatos=[{"nombre": "Caja"}])])
    mandar(http, [ficha("parking", 1, motivo_suspension=None, renueva=None, dias=None, contacto_telefono=""), ficha("parking", 2, aparatos=[])])
    uno, dos = sorted(http.get("/api/central/clientes", headers=a).get_json(), key=lambda c: c["slug"])
    assert (uno["estado"], uno["motivo_suspension"], uno["renueva"], uno["dias"], uno["contacto_telefono"]) == ("activo", None, None, None, None)
    assert dos["num_aparatos"] == 0


def test_los_textos_largos_nunca_se_cortan_a_mitad(http, a):
    mandar(http, [ficha("parking", 1, uso={"cuota_cents": 3000, "periodo": "mensual", "nota": "x" * 9000}, aparatos=[{"nombre": "y" * 900} for _ in range(100)],
                        negocios=[{"nombre": "z" * 900}] * 20, reservas_web=[{"mes": "2026-12", "tipo": "w" * 500, "n": 1}] * 50)])
    with http.application.app_context():
        l = LocalCliente.query.one()
        assert all(json.loads(t) for t in (l.aparatos_json, l.negocios_json, l.reservas_json)) and json.loads(l.uso_json)["cuota_cents"] == 3000
    assert http.get("/api/central/clientes", headers=a).get_json()[0]["ingreso_mes_cents"] == 3000


def test_si_sobran_visitas_se_quedan_las_mas_recientes(http, a):
    hoy = date.today()
    mandar(http, [ficha("parking", 1, visitas=[{"date": (hoy - timedelta(days=n)).isoformat(), "device": "d" * 200, "source": "s", "visits": 1} for n in range(2500)])])
    with http.application.app_context():
        v = json.loads(LocalCliente.query.one().visitas_json)
    assert v[-1]["date"] == hoy.isoformat() and len(v) > 500 and v == sorted(v, key=lambda x: x["date"])


def test_basura_en_la_lista_no_tumba_nada(http, a):
    mandar(http, fichas(2))
    mandar(http, [*fichas(2), None, 7, "hola", [], {"nombre": "Sin slug"}])
    (c,) = cuarentena(http, a)
    assert len(c["sin_nombre"]) == 5 and set(estados(http, a).values()) == {"activo"}
    decidir(http, a, c, "aceptar")
    mandar(http, [ficha("parking", 1, visitas=[None, 3, {"date": "ayer"}, {"date": "2026-12-01", "visits": "muchas"}], aparatos=["x", None], uso=[1], dias="pronto"), ficha("parking", 2)])
    for ruta in ("clientes", "cuadro", "riesgo", "cobros", "cobros/todos", "impagos", "suspensiones", "copias"):
        assert http.get(f"/api/central/{ruta}", headers=a).status_code == 200, ruta
    for cuerpo in ([], "hola", {"locales": {}}, {}):
        assert http.post("/api/central/entrada/locales", json=cuerpo, headers={"X-Firztnet-Clave": CLAVES["parking"]}).status_code == 400


def test_en_cuarentena_se_sigue_vigilando_su_web(http, a):
    mandar(http, fichas(3))
    mandar(http, [])
    with http.application.app_context():
        assert SistemaVigilado.query.filter_by(origen="auto").count() == 3


def test_la_cuarentena_de_un_sistema_no_para_a_los_demas(http, a):
    mandar(http, fichas(3))
    mandar(http, fichas(2, "talleres"), "talleres")
    mandar(http, [])
    mandar(http, fichas(3, "talleres"), "talleres")
    assert estados(http, a)["talleres-3"] == "activo"


def test_la_cuarentena_pide_sesion_y_una_decision_valida(http, a):
    mandar(http, fichas(3))
    mandar(http, [])
    (c,) = cuarentena(http, a)
    assert http.get("/api/central/cuarentena").status_code == 401
    assert http.post(f"/api/central/cuarentena/{c['id']}", json={"decision": "aceptar", "huella": c["huella"]}).status_code == 401
    assert decidir(http, a, c, "borrar").status_code == 400


# ---------- Fechas (1.4) ----------

@pytest.mark.parametrize("texto,sale", [("2027-01-31", date(2027, 1, 31)), ("2028-02-29", date(2028, 2, 29)), ("2027-02-29", None), ("2027-01-31T23:30:00Z", date(2027, 1, 31)),
                                        ("31/01/2027", None), ("", None), (None, None), ("mañana", None), (20270131, date(2027, 1, 31)), ("0000-00-00", None), ([], None)])
def test_leer_fecha_ni_falla_ni_adivina(texto, sale):
    assert horario.leer_fecha(texto) == sale


@pytest.mark.parametrize("utc,dia", [("2027-01-01T22:30", "2027-01-01"), ("2027-01-01T23:30", "2027-01-02"), ("2027-07-01T21:30", "2027-07-01"), ("2027-07-01T22:30", "2027-07-02"),
                                     ("2027-03-27T23:30", "2027-03-28"), ("2027-03-28T22:30", "2027-03-29"), ("2027-10-30T22:30", "2027-10-31"), ("2027-10-31T22:30", "2027-10-31"), ("2028-02-28T23:30", "2028-02-29")])
def test_hoy_es_el_dia_de_madrid(monkeypatch, utc, dia):
    momento = datetime.fromisoformat(utc).replace(tzinfo=timezone.utc)

    class Reloj(datetime):
        @classmethod
        def now(cls, tz=None):
            return momento.astimezone(tz)
    monkeypatch.setattr(horario, "datetime", Reloj)
    assert horario.hoy_madrid().isoformat() == dia


@pytest.mark.parametrize("mala", ["31/01/2027", "2027-02-30", "pronto", "0"])
def test_una_fecha_mala_se_marca_en_ese_cliente_y_el_resto_sigue(http, a, mala):
    ayer = (date.today() - timedelta(days=1)).isoformat()
    mandar(http, [ficha("parking", 1), ficha("parking", 2, renueva=mala), ficha("parking", 3, renueva=ayer, dias=-1, renovacion_vencida=True)])
    filas = {c["nombre"][18:19]: c for c in http.get("/api/central/cobros/todos", headers=a).get_json()["clientes"]}
    assert filas["2"]["fecha_mala"] == mala and filas["2"]["grupo"] == "sin_fecha"
    assert filas["1"]["fecha_mala"] is None and filas["3"]["grupo"] == "plazo" and filas["3"]["texto"]
    assert len(http.get("/api/central/cobros", headers=a).get_json()) == 2
