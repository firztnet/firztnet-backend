"""Clientes reales o de prueba, plazos de la cuota (1 al 5, hasta el 10) y fecha de pago que no se corre."""
import json
from datetime import date, datetime, timedelta

import pytest

from app import cuotas, db
from app.models import EventoCliente, LocalCliente, PosTienda, ResumenDiario, Venta
from herramientas.datos_inventados import enviar, entrar, ficha


@pytest.fixture
def a(http):
    return entrar(http)


def dia(monkeypatch, hoy):
    """Cambia el «hoy» de Central en todos los módulos que lo usan."""
    import app.cobros, app.horario, app.routes.central as c, app.routes.central_ingresos as i, app.routes.pos as p  # noqa: E401
    for m in (app.horario, app.cobros, c, i, p):
        if hasattr(m, "hoy_madrid"):
            monkeypatch.setattr(m, "hoy_madrid", lambda: hoy)


def con_fecha(sistema, n, vence, **mas):
    return ficha(sistema, n, renueva=vence.isoformat(), dias=(vence - date.today()).days, renovacion_vencida=vence < date.today(), **mas)


def clientes(http, a):
    return {c["slug"]: c for c in http.get("/api/central/clientes", headers=a).get_json()}


def clasificar(http, a, **d):
    return http.post("/api/central/clientes/clase", json=d, headers=a)


# ---------- Real o de prueba ----------

def test_un_cliente_de_prueba_no_cuenta_en_ninguna_seccion(http, a):
    hoy = date.today()
    enviar(http, "parking", [con_fecha("parking", 1, hoy + timedelta(days=20)), con_fecha("parking", 2, hoy - timedelta(days=40)),
                             ficha("parking", 3, estado="prueba", dias=2, renueva=None, prueba_hasta=(hoy + timedelta(days=2)).isoformat())])
    c = clientes(http, a)
    antes = http.get("/api/central/cuadro", headers=a).get_json()
    assert (antes["ingresos_mes_cents"], antes["pagando"], antes["en_prueba"], antes["sin_clasificar"]) == (6000, 2, 1, 3)
    r = clasificar(http, a, clases={c["parking-1"]["id"]: "real", c["parking-2"]["id"]: "prueba", c["parking-3"]["id"]: "prueba"}).get_json()
    assert len(r["guardados"]) == 3 and not r["por_confirmar"]
    d = http.get("/api/central/cuadro", headers=a).get_json()
    assert (d["ingresos_mes_cents"], d["contratado_mes_cents"], d["pagando"], d["en_prueba"], d["clientes"]) == (3000, 3000, 1, 0, 1)
    assert (d["de_prueba"], d["sin_clasificar"], d["renovaciones_vencidas"], d["pendiente_cents"], d["proximos"], d["altas_mes"]) == (2, 0, 0, 0, [], 0)
    fuera = {c["parking-2"]["id"], c["parking-3"]["id"]}
    assert not [e for e in d["recientes"] if e["nombre"] != c["parking-1"]["nombre"]]
    cob = http.get("/api/central/cobros/todos", headers=a).get_json()
    assert not fuera & {x["id"] for x in cob["clientes"]} and cob["resumen"]["de_prueba"] == 2 and cob["resumen"]["total_mes_cents"] == 3000
    for ruta in ("cobros", "riesgo"):
        assert not fuera & {x["id"] for x in http.get(f"/api/central/{ruta}", headers=a).get_json()}, ruta
    assert not http.get("/api/central/impagos", headers=a).get_json()["clientes"]
    ing = http.get("/api/central/ingresos", headers=a).get_json()
    assert ing["resumen"]["cuotas_mes_cents"] == 3000 and len(next(s for s in ing["secciones"] if s["clave"] == "parking")["clientes"]) == 1
    with http.application.app_context():
        foto = ResumenDiario.query.one()
        assert (foto.ingresos_mes_cents, foto.clientes_pagando, foto.corte) == (3000, 1, True)
        from app.informes_mensuales import preparar
        assert preparar() == 1


def test_a_un_cliente_de_prueba_ni_se_le_avisa_ni_se_le_suspende(http, a, sistemas):
    from app.routes import central_extra as x
    enviar(http, "parking", [con_fecha("parking", 1, date.today() - timedelta(days=40))])
    i = clientes(http, a)["parking-1"]["id"]
    clasificar(http, a, clases={i: "prueba"})
    http.post("/api/central/impagos/config", json={"modo": "proponer"}, headers=a)
    with http.application.app_context():
        l = db.session.get(LocalCliente, i)
        l.deuda_renueva, l.deuda_desde, l.aviso_impago, l.aviso_impago_en = l.renueva, date.today() - timedelta(days=5), l.renueva, datetime.utcnow() - timedelta(days=9)
        db.session.commit()
        assert x.tarea_diaria_impagos() == [] and x.proximos_cobros() == []
    assert http.post(f"/api/central/impagos/{i}/suspender", json={}, headers=a).status_code == 409
    assert http.post(f"/api/central/impagos/{i}/avisado", json={}, headers=a).status_code == 400
    assert clientes(http, a)["parking-1"]["estado"] == "activo"


def test_su_sistema_no_cambia_la_clase_que_has_elegido(http, a):
    enviar(http, "parking", [ficha("parking", 1)])
    i = clientes(http, a)["parking-1"]["id"]
    clasificar(http, a, clases={i: "prueba"})
    enviar(http, "parking", [ficha("parking", 1, clase="real", nombre="Otro nombre")])
    c = clientes(http, a)["parking-1"]
    assert (c["clase"], c["nombre"]) == ("prueba", "Otro nombre")


def test_quien_ya_ha_pagado_no_pasa_a_prueba_sin_confirmarlo(http, a):
    enviar(http, "parking", [ficha("parking", 1), ficha("parking", 2)])
    c = clientes(http, a)
    uno, dos = c["parking-1"]["id"], c["parking-2"]["id"]
    with http.application.app_context():
        db.session.add(Venta(negocio="firztweb", tipo="sistema", importe=30, cobrado=True, sistema="parking", local_id=uno, fecha=date.today()))
        db.session.commit()
    r = clasificar(http, a, clases={uno: "prueba", dos: "prueba"}).get_json()
    assert r["guardados"] == [dos] and r["por_confirmar"][0]["id"] == uno and r["por_confirmar"][0]["total_cents"] == 3000
    assert clientes(http, a)["parking-1"]["clase"] is None
    assert clasificar(http, a, clases={uno: "prueba"}, confirmados=[uno]).get_json()["guardados"] == [uno]
    assert http.get("/api/central/ingresos", headers=a).get_json()["resumen"]["total_cents"] == 3000  # el cobro no desaparece


@pytest.mark.parametrize("mala", [{}, {"clases": {}}, {"clases": {"1": "otra"}}, {"clases": {"x": "real"}}, {"clases": []}])
def test_clasificar_con_datos_malos_no_cambia_nada(http, a, mala):
    enviar(http, "parking", [ficha("parking", 1)])
    assert clasificar(http, a, **mala).status_code == 400 and clientes(http, a)["parking-1"]["clase"] is None
    assert http.post("/api/central/clientes/clase", json={"clases": {"1": "real"}}).status_code == 401


def test_la_comparacion_con_hace_30_dias_se_calla_tras_reclasificar(http, a):
    enviar(http, "parking", [ficha("parking", 1), ficha("parking", 2)])
    with http.application.app_context():
        db.session.add(ResumenDiario(fecha=date.today() - timedelta(days=31), ingresos_mes_cents=9000))
        db.session.commit()
    ver = lambda: http.get("/api/central/cuadro", headers=a).get_json()["ingresos_hace_30_cents"]  # noqa: E731
    c = clientes(http, a)
    assert ver() == 9000
    clasificar(http, a, clases={c["parking-1"]["id"]: "real"})
    assert ver() == 9000  # pasar de «sin clasificar» a «real» no mueve las cifras
    clasificar(http, a, clases={c["parking-2"]["id"]: "prueba"})
    assert ver() is None


# ---------- Plazos ----------

@pytest.mark.parametrize("del_mes, tramo, grupo", [(1, "plazo", "plazo"), (5, "plazo", "plazo"), (6, "retraso", "retraso"), (10, "retraso", "retraso"), (11, "vencido", "deben")])
def test_los_tres_tramos(http, a, monkeypatch, del_mes, tramo, grupo):
    enviar(http, "parking", [con_fecha("parking", 1, date(2027, 2, 1))])
    dia(monkeypatch, date(2027, 2, del_mes))
    c = clientes(http, a)["parking-1"]
    assert (c["tramo"], c["cuotas_debidas"], c["pagar_hasta"], c["margen_hasta"]) == (tramo, 1, "2027-02-05", "2027-02-10")
    x = http.get("/api/central/cobros/todos", headers=a).get_json()
    assert (x["clientes"][0]["grupo"], x["clientes"][0]["vencida"], x["resumen"][f"{tramo}_cents"], x["resumen"]["pendiente_cents"]) == (grupo, tramo == "vencido", 3000, 3000)
    texto = x["clientes"][0]["texto"]
    assert {"plazo": "hasta el 05/02/2027", "retraso": "hasta el 10/02/2027", "vencido": "venció el 01/02/2027"}[tramo] in texto
    assert bool(http.get("/api/central/cuadro", headers=a).get_json()["renovaciones_vencidas"]) == (tramo == "vencido")


def test_con_otro_dia_de_pago_los_tramos_se_mueven():
    vence = date(2027, 3, 15)
    assert [cuotas.tramo_de(vence, date(2027, 3, d)) for d in (14, 15, 19, 20, 24, 25)] == ["proximo", "plazo", "plazo", "retraso", "retraso", "vencido"]


def test_nunca_se_propone_suspender_antes_del_dia_11(http, a, monkeypatch):
    from app.models import ConfiguracionNegocio
    from app.routes import central_extra as x
    enviar(http, "parking", [con_fecha("parking", 1, date(2027, 2, 1))])
    assert http.post("/api/central/impagos/config", json={"modo": "proponer", "dias": 5, "aviso_dias": 3}, headers=a).status_code == 400
    with http.application.app_context():
        conf = ConfiguracionNegocio.query.first() or ConfiguracionNegocio()
        conf.impago_json = json.dumps({"modo": "proponer", "dias": 2, "aviso_dias": 1})  # guardado antes de esta regla
        db.session.add(conf)
        l = LocalCliente.query.one()
        l.deuda_renueva, l.deuda_desde, l.aviso_impago = l.renueva, date(2027, 2, 2), l.renueva
        l.aviso_impago_en = datetime(2027, 2, 4, 9)
        db.session.commit()
        conf = x.config_impago()
        assert x._plan_impago(l, conf, date(2027, 2, 10))["accion"] == "esperar"
        assert x._plan_impago(l, conf, date(2027, 2, 11))["accion"] == "suspender"
        l.aviso_impago_en = None
        assert [x._plan_impago(l, conf, date(2027, 2, d))["accion"] for d in (7, 8)] == ["esperar", "avisar"]


# ---------- La fecha no se corre ----------

def test_pagar_tarde_no_mueve_la_fecha():
    vence = date(2027, 1, 1)
    for paga in (date(2027, 1, 4), date(2027, 2, 7), date(2027, 3, 10), date(2027, 4, 13)):
        vence = cuotas.avanzar(vence, 1, paga)
    assert vence == date(2027, 5, 1)
    assert cuotas.avanzar(date(2027, 6, 1), 2, date(2027, 5, 20)) == date(2027, 8, 1)  # por adelantado


def test_el_primer_mes_es_proporcional():
    p = cuotas.primer_pago(3000, 1, date(2027, 1, 17))
    assert (p["importe_cents"], p["hasta"], p["dias"]) == (1452, "2027-02-01", 15)
    assert cuotas.primer_pago(3000, 1, date(2027, 1, 1))["importe_cents"] == 3000
    assert cuotas.primer_pago(3000, 20, date(2027, 1, 17))["hasta"] == "2027-01-20"


def tienda(http, a, monkeypatch, pagado, estado="activa", gracia=7):
    d = http.post("/api/central/pos/tiendas", json={"nombre": "Tienda Inventada", "modo": "cuota", "cuota": 30, "clase": "real", "dia_pago": 1}, headers=a).get_json()
    with http.application.app_context():
        from app.routes.pos import sincronizar_ficha
        t = db.session.get(PosTienda, d["id"])
        t.pagado_hasta, t.estado, t.dias_gracia = pagado, estado, gracia
        sincronizar_ficha(t)
        db.session.commit()
        return d["id"], LocalCliente.query.filter_by(sistema="pos").one().id


def hasta(http, t):
    with http.application.app_context():
        return db.session.get(PosTienda, t).pagado_hasta


@pytest.mark.parametrize("por_cobros", [True, False])
def test_la_tienda_mantiene_su_dia_y_si_debe_varios_meses_pregunta(http, a, monkeypatch, por_cobros):
    dia(monkeypatch, date(2027, 4, 8))
    t, i = tienda(http, a, monkeypatch, date(2027, 4, 1))

    def paga(op, **mas):
        if por_cobros:
            return http.post(f"/api/central/cobros/{i}/registrar", json={"importe": 30, "cuotas": 1, "id_operacion": op, **mas}, headers=a)
        return http.post(f"/api/central/pos/tiendas/{t}/pago", json={"importe": 30, "meses": 1, "id_operacion": op, **mas}, headers=a)
    assert paga("OP-INVENTADA-1").status_code in (200, 201) and hasta(http, t) == date(2027, 5, 1)
    dia(monkeypatch, date(2027, 7, 3))  # debe mayo, junio y julio
    r = paga("OP-INVENTADA-2")
    assert r.status_code == 409 and r.get_json()["falta_elegir"] and r.get_json()["cuotas_debidas"] == 3
    with http.application.app_context():
        assert Venta.query.count() == 1  # preguntar no apunta nada
    assert hasta(http, t) == date(2027, 5, 1)
    assert paga("OP-INVENTADA-2", desde="atrasos").status_code in (200, 201) and hasta(http, t) == date(2027, 6, 1)
    assert paga("OP-INVENTADA-3", desde="este_mes").status_code in (200, 201) and hasta(http, t) == date(2027, 8, 1)
    assert paga("OP-INVENTADA-3", desde="este_mes").status_code in (200, 201) and hasta(http, t) == date(2027, 8, 1)  # repetido: un solo pago


def test_primer_pago_de_una_tienda_en_prueba(http, a, monkeypatch):
    dia(monkeypatch, date(2027, 1, 17))
    t, i = tienda(http, a, monkeypatch, None, "prueba")
    c = http.get("/api/central/cobros/todos", headers=a).get_json()["clientes"][0]
    assert (c["primer_pago"]["importe_cents"], c["primer_pago"]["hasta"]) == (1452, "2027-02-01")
    r = http.post(f"/api/central/cobros/{i}/registrar", json={"importe": 14.52, "cuotas": 1, "id_operacion": "OP-PRIMERA-1", "desde": "dia_pago", "dia_pago": 1}, headers=a)
    assert r.status_code == 201 and hasta(http, t) == date(2027, 2, 1)


def test_ninguna_tienda_se_bloquea_antes_del_dia_11(http, a, monkeypatch):
    dia(monkeypatch, date(2027, 2, 3))
    t, _ = tienda(http, a, monkeypatch, date(2027, 2, 1), gracia=0)
    with http.application.app_context():
        from app.routes import pos
        visto = []
        monkeypatch.setattr(pos, "_firmar", lambda d: visto.append(d) or d)
        pos.licencia_de(db.session.get(PosTienda, t), "123456")
        assert visto[0]["hasta"] == "2027-02-10"


def test_cambiar_el_dia_de_pago_avisa_y_nunca_quita_dias(http, a, monkeypatch):
    dia(monkeypatch, date(2027, 4, 20))
    t, i = tienda(http, a, monkeypatch, date(2027, 5, 13))
    r = http.put(f"/api/central/clientes/{i}/dia-pago", json={"dia": 1}, headers=a)
    d = r.get_json()
    assert r.status_code == 409 and (d["nueva"], d["dias"], d["importe_cents"]) == ("2027-06-01", 19, 1839) and hasta(http, t) == date(2027, 5, 13)
    assert http.put(f"/api/central/clientes/{i}/dia-pago", json={"dia": 1, "confirmar": True}, headers=a).status_code == 200
    assert hasta(http, t) == date(2027, 6, 1)
    dia(monkeypatch, date(2027, 6, 3))
    assert http.put(f"/api/central/clientes/{i}/dia-pago", json={"dia": 15, "confirmar": True}, headers=a).status_code == 409  # debe una cuota
    for malo in (0, 29, 31, "1", None, True):
        assert http.put(f"/api/central/clientes/{i}/dia-pago", json={"dia": malo}, headers=a).status_code == 400


def test_en_otro_sistema_el_dia_se_apunta_sin_tocar_su_fecha(http, a):
    enviar(http, "parking", [ficha("parking", 1)])
    c = clientes(http, a)["parking-1"]
    r = http.put(f"/api/central/clientes/{c['id']}/dia-pago", json={"dia": 1}, headers=a).get_json()
    assert r["dia_pago"] == 1 and r["renueva"] == c["renueva"]


def test_dar_de_alta_guarda_la_clase_y_su_lista_la_respeta(http, a):
    """La ficha nace clasificada y la primera lista de su sistema completa los datos sin duplicarla."""
    from app.routes.central_extra import _apuntar_alta
    cuerpo = {"slug": "parking-7", "nombre": "Nuevo", "titular_nombre": "Persona", "titular_email": "n@example.test", "telefono": "600000000"}
    with http.application.app_context():
        _apuntar_alta("parking", cuerpo, {"slug": "parking-7", "estado": "prueba", "prueba_hasta": "2027-02-01"}, {"clase": "prueba", "dia_pago": 1})
    enviar(http, "parking", [ficha("parking", 7)])
    c = clientes(http, a)
    assert len(c) == 1 and (c["parking-7"]["clase"], c["parking-7"]["dia_pago"], c["parking-7"]["estado"]) == ("prueba", 1, "activo")
    with http.application.app_context():
        assert EventoCliente.query.filter_by(tipo="alta").count() == 1


def test_a_quien_debe_varias_cuotas_se_le_pide_el_total(http, a):
    enviar(http, "parking", [con_fecha("parking", 1, cuotas.sumar_meses(date.today(), -2)), con_fecha("parking", 2, date.today() + timedelta(days=12), estado="suspendido")])
    d = http.get("/api/central/cobros/todos", headers=a).get_json()
    c = {x["nombre"][:19]: x for x in d["clientes"]}
    assert "Son 3 cuotas: 90,00 € en total" in c["Negocio Inventado 1"]["texto"] and d["resumen"]["pendiente_cents"] == 9000
    assert d["resumen"]["por_cobrar_cents"] == 9000  # al suspendido todavía no le ha tocado pagar


def test_la_pantalla_de_tiendas_sabe_cual_es_de_prueba_y_su_dia_de_pago(http, a):
    r = http.post("/api/central/pos/tiendas", headers=a, json={"nombre": "Tienda de pega", "modo": "cuota", "cuota": 30, "estado": "prueba", "clase": "prueba", "dia_pago": 15})
    assert r.status_code == 201
    t = http.get("/api/central/pos/tiendas", headers=a).get_json()[0]
    assert t["clase"] == "prueba" and t["primer_pago"]["dia"] == 15
