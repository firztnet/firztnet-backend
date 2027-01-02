"""Entrega 2: un cobro es uno, pase lo que pase con la conexión, con dos pulsaciones o con un corte a mitad."""
import json
import threading
import time
from datetime import date, datetime, timedelta

import pytest

from app import cobros, db
from app.horario import hoy_madrid
from app.models import ContactoSistema, IntentoCobro, LocalCliente, OperacionCobro, PosTienda, Venta
from herramientas.datos_inventados import entrar, enviar, ficha
from herramientas.entorno import CLAVES

NUEVO = ["pago_unico", "pago_consulta"]


@pytest.fixture
def a(http):
    return entrar(http)


def cliente(http, a, sistema, sabe=None, sistemas=None, **mas):
    """Da de alta un cliente. «sabe»: el sistema tiene ya la entrega 2."""
    mandar(http, sistema, [ficha(sistema, 1, **mas)], NUEVO if sabe else None)
    if sabe:
        sistemas.contestan.add(sistema)
    return next(c["id"] for c in http.get("/api/central/clientes", headers=a).get_json() if c["slug"] == f"{sistema}-1")


def mandar(http, sistema, fichas, caps=None, pagos=None):
    d = {"locales": fichas}
    if caps is not None:
        d["capacidades"] = caps
    if pagos is not None:
        d["pagos_central"] = pagos
    r = http.post("/api/central/entrada/locales", headers={"X-Firztnet-Clave": CLAVES[sistema]}, json=d)
    assert r.status_code == 200
    return r.get_json()


def cobrar(http, a, i, clave="OP-PRUEBA-1", importe=30, **mas):
    return http.post(f"/api/central/cobros/{i}/registrar", json={"importe": importe, "id_operacion": clave, **mas}, headers=a)


def mover(http, a, op, accion):
    return http.post(f"/api/central/pagos/{op}/{accion}", headers=a)


def envejecer(http, minutos=20):
    with http.application.app_context():
        antes = datetime.utcnow() - timedelta(minutes=minutos)
        for c in ContactoSistema.query.filter(ContactoSistema.capacidades_desde.isnot(None)):
            c.capacidades_desde -= timedelta(minutes=minutos + 1)
        OperacionCobro.query.update({"actualizada": antes, "creada": antes})
        IntentoCobro.query.update({"inicio": antes})
        db.session.commit()


def ops(http):
    with http.application.app_context():
        return [cobros.a_dict(o, True) for o in OperacionCobro.query.order_by(OperacionCobro.id)]


def ventas(http):
    with http.application.app_context():
        return Venta.query.count()


def ronda(http):
    with http.application.app_context():
        cobros.revisar_pagos()


# ---------- Lo normal ----------

def test_un_cobro_normal_viaja_con_su_numero(http, a, sistemas):
    i = cliente(http, a, "logistica")
    r = cobrar(http, a, i, cuotas=3, importe=90, metodo="Bizum")
    d = r.get_json()
    assert r.status_code == 201 and d["sistema_actualizado"] and d["estado"] == "aplicado"
    orden = sistemas.ordenes[-1][2]
    assert orden == {"slug": "logistica-1", "cuotas": 3, "importe": 90.0, "metodo": "Bizum", "id_pago": d["referencia"], "nota": d["referencia"]}
    op, = ops(http)
    assert op["venta_id"] == d["venta_id"] and [x["resultado"] for x in op["intentos"]] == ["aplicado"]
    with http.application.app_context():
        assert db.session.get(LocalCliente, i).renueva == sistemas.pagos[0]["renueva"]


def test_dos_pagos_de_verdad_iguales_son_dos(http, a, sistemas):
    i = cliente(http, a, "parking")
    assert [cobrar(http, a, i, c).status_code for c in ("OP-PRUEBA-1", "OP-PRUEBA-2")] == [201, 201]
    assert ventas(http) == 2 and len({p["id_pago"] for p in sistemas.pagos}) == 2


def test_el_panel_anterior_sin_numero_sigue_funcionando(http, a, sistemas):
    i = cliente(http, a, "parking")
    for _ in range(2):
        assert http.post(f"/api/central/cobros/{i}/registrar", json={"importe": "30,5"}, headers=a).status_code == 201
    assert ventas(http) == 2 and len(sistemas.pagos) == 2


def test_repetir_devuelve_el_mismo_y_con_otro_importe_se_rechaza(http, a, sistemas):
    i = cliente(http, a, "parking")
    uno, dos = cobrar(http, a, i).get_json(), cobrar(http, a, i)
    assert dos.status_code == 200 and dos.get_json()["repetido"] and dos.get_json()["referencia"] == uno["referencia"]
    assert cobrar(http, a, i, importe=60).status_code == 409 and cobrar(http, a, i, cuotas=2).status_code == 409
    assert ventas(http) == 1 and len(sistemas.pagos) == 1


@pytest.mark.parametrize("mal", [{"id_operacion": "corto"}, {"id_operacion": 12345678}, {"id_operacion": "x" * 81}, {"id_operacion": "con espacio"},
                                 {"importe": "nan"}, {"importe": "inf"}, {"importe": 0}, {"importe": -5}, {"importe": 200000}, {"cuotas": "x"}, {"cuotas": [1]}])
def test_datos_malos_no_guardan_nada(http, a, sistemas, mal):
    i = cliente(http, a, "parking")
    assert cobrar(http, a, i, **mal).status_code == 400 if "id_operacion" not in mal else \
        http.post(f"/api/central/cobros/{i}/registrar", json={"importe": 30, **mal}, headers=a).status_code == 400
    assert ventas(http) == 0 and not ops(http) and not sistemas.pagos


# ---------- Qué se sabe en cada fallo ----------

@pytest.mark.parametrize("modo,estado,aplicados", [("caido", "revision", 0), ("raro", "revision", 1), ("pierde_respuesta", "revision", 1), ("rechaza", "rechazado", 0)])
@pytest.mark.parametrize("sistema", ["hosteleria", "peluquerias", "talleres", "parking", "finanzas", "reciclaje", "reformas", "logistica", "viajes"])
def test_cada_fallo_en_los_nueve_sistemas(http, a, sistemas, sistema, modo, estado, aplicados):
    i = cliente(http, a, sistema)
    sistemas.modo[sistema] = modo
    d = cobrar(http, a, i).get_json()
    assert (d["estado"], d["sistema_actualizado"], ventas(http), len(sistemas.pagos)) == (estado, False, 1, aplicados)
    sistemas.modo[sistema] = "normal"
    envejecer(http)
    ronda(http)  # un sistema sin actualizar: nadie reenvía solo
    assert len(sistemas.pagos) == aplicados and ops(http)[0]["estado"] == estado


def test_sin_conexion_no_salio_y_se_puede_mandar(http, a, sistemas, monkeypatch):
    i = cliente(http, a, "hosteleria")
    with monkeypatch.context() as m:
        m.setenv("SISTEMAS_URLS", "hosteleria=http://127.0.0.1:9")
        d = cobrar(http, a, i).get_json()
    assert d["estado"] == "no_enviado" and not sistemas.pagos
    r = mover(http, a, d["operacion"]["id"], "enviar").get_json()
    assert r["estado"] == "aplicado" and len(sistemas.pagos) == 1 and ventas(http) == 1
    assert mover(http, a, d["operacion"]["id"], "enviar").status_code == 409 and len(sistemas.pagos) == 1


def test_una_lectura_que_tarda_demasiado_queda_en_revision(http, a, sistemas, monkeypatch):
    import requests
    i = cliente(http, a, "hosteleria")

    def tarda(*_, **__):
        raise requests.exceptions.ReadTimeout("tarda")
    monkeypatch.setattr(requests, "post", tarda)
    assert cobrar(http, a, i).get_json()["estado"] == "revision"


@pytest.mark.parametrize("donde", ["antes de salir", "después de aplicarse"])
def test_si_central_se_corta_a_mitad_queda_en_revision(http, a, sistemas, monkeypatch, donde):
    i = cliente(http, a, "hosteleria")
    bueno = cobros._llamar if donde == "antes de salir" else cobros._cerrar_intento

    def corte(*_, **__):
        raise SystemExit("corte")
    monkeypatch.setattr(cobros, "_llamar" if donde == "antes de salir" else "_cerrar_intento", corte)
    with pytest.raises(SystemExit):
        cobrar(http, a, i)
    monkeypatch.setattr(cobros, "_llamar" if donde == "antes de salir" else "_cerrar_intento", bueno)
    assert ops(http)[0]["estado"] == "enviando" and ventas(http) == 1
    assert cobrar(http, a, i).get_json()["repetido"]  # volver a pulsar no lo manda
    envejecer(http, 3)
    http.get("/api/central/cobros/todos", headers=a)
    assert ops(http)[0]["estado"] == "revision" and len(sistemas.pagos) == (donde != "antes de salir")


def test_si_falla_al_guardar_no_queda_ni_venta_ni_operacion(http, a, sistemas, monkeypatch):
    i = cliente(http, a, "parking")
    monkeypatch.setattr(cobros, "_empezar_envio", lambda op: (_ for _ in ()).throw(RuntimeError("disco lleno")))
    http.application.config["PROPAGATE_EXCEPTIONS"] = False
    try:
        assert cobrar(http, a, i).status_code == 500
    finally:
        http.application.config["PROPAGATE_EXCEPTIONS"] = None
    assert ventas(http) == 0 and not ops(http) and not sistemas.pagos


# ---------- Revisión ----------

def dudoso(http, a, sistemas, sistema="hosteleria", modo="pierde_respuesta", **mas):
    i = cliente(http, a, sistema, sistemas=sistemas, **mas)
    sistemas.modo[sistema] = modo
    d = cobrar(http, a, i).get_json()
    sistemas.modo[sistema] = "normal"
    return i, d["operacion"]["id"]


def test_en_revision_no_se_manda_ni_este_ni_otro(http, a, sistemas):
    i, op = dudoso(http, a, sistemas)
    assert mover(http, a, op, "enviar").status_code == 409
    assert mover(http, a, op, "consultar").status_code == 409  # su sistema aún no sabe contestar
    otro = cobrar(http, a, i, "OP-PRUEBA-2").get_json()
    assert otro["estado"] == "no_enviado" and ventas(http) == 2 and len(sistemas.pagos) == 1
    assert mover(http, a, otro["operacion"]["id"], "enviar").status_code == 409
    assert mover(http, a, op, "aplicado").get_json()["estado"] == "aplicado"
    assert mover(http, a, otro["operacion"]["id"], "enviar").get_json()["estado"] == "aplicado"
    assert len(sistemas.pagos) == 2


def test_no_esta_solo_despues_de_15_minutos_y_con_el_mismo_numero(http, a, sistemas):
    _, op = dudoso(http, a, sistemas, modo="caido")
    ref = ops(http)[0]["referencia"]
    assert mover(http, a, op, "no-esta").status_code == 409 and not sistemas.pagos
    envejecer(http, 16)
    assert mover(http, a, op, "no-esta").get_json()["estado"] == "aplicado"
    assert [p["id_pago"] for p in sistemas.pagos] == [ref]
    assert [(x["tipo"], x["resultado"]) for x in ops(http)[0]["intentos"]] == [("envio", "revision"), ("decision", "no_esta"), ("envio", "aplicado")]
    assert mover(http, a, op, "no-esta").status_code == 409 and mover(http, a, op, "aplicado").status_code == 409


def test_con_un_pago_sin_confirmar_ni_suspender_ni_cortar(http, a, sistemas):
    hoy = hoy_madrid()
    i, op = dudoso(http, a, sistemas, "parking", renueva=(hoy - timedelta(days=30)).isoformat(), dias=-30, renovacion_vencida=True)
    hasta = (hoy + timedelta(days=15)).isoformat()
    r = mandar(http, "parking", [ficha("parking", 1, renueva=(hoy - timedelta(days=30)).isoformat(), dias=-30, renovacion_vencida=True)])
    assert r["proteger"] == {"parking-1": hasta}
    fila, = http.get("/api/central/impagos", headers=a).get_json()["clientes"]
    assert fila["accion"] == "nada" and "sin confirmar" in fila["motivo_no"]
    mover(http, a, op, "aplicado")
    assert "proteger" not in mandar(http, "parking", [ficha("parking", 1)])


def test_los_botones_del_panel_anterior(http, a, sistemas):
    i, op = dudoso(http, a, sistemas)
    fila = next(c for c in http.get("/api/central/cobros/todos", headers=a).get_json()["clientes"] if c["id"] == i)
    assert fila["pago_sin_aplicar"]["importe"] == 30 and fila["pago_sin_aplicar"]["cuotas"] == 1
    assert http.post(f"/api/central/cobros/{i}/aplicar", headers=a).status_code == 409 and len(sistemas.pagos) == 1
    assert http.post(f"/api/central/cobros/{i}/descartar-pendiente", headers=a).status_code == 200
    assert ops(http)[0]["resolucion"] == "a_mano"
    assert http.post(f"/api/central/cobros/{i}/aplicar", headers=a).status_code == 400


# ---------- Sistemas que ya saben contestar ----------

@pytest.mark.parametrize("modo,antes", [("pierde_respuesta", 1), ("caido", 0), ("raro", 1)])
def test_un_sistema_nuevo_lo_aclara_solo(http, a, sistemas, modo, antes):
    i = cliente(http, a, "logistica", True, sistemas)
    sistemas.modo["logistica"] = modo
    assert cobrar(http, a, i).get_json()["estado"] == "revision" and len(sistemas.pagos) == antes
    sistemas.modo["logistica"] = "normal"
    envejecer(http, 3)
    ronda(http)
    op, = ops(http)
    assert op["estado"] == "aplicado" and len(sistemas.pagos) == 1 and ventas(http) == 1


def test_si_lo_anularon_o_no_coincide_decides_tu(http, a, sistemas):
    i = cliente(http, a, "logistica", True, sistemas)
    sistemas.modo["logistica"] = "pierde_respuesta"
    op = cobrar(http, a, i).get_json()["operacion"]["id"]
    sistemas.modo["logistica"] = "normal"
    sistemas.pagos[0]["estado"] = "anulado"
    assert mover(http, a, op, "consultar").get_json()["estado"] == "revision"
    sistemas.pagos[0].update(estado="aplicado", importe=99)
    d = mover(http, a, op, "consultar").get_json()
    assert d["estado"] == "revision" and "otro importe" in d["motivo"] and len(sistemas.pagos) == 1


def test_un_sistema_que_vuelve_atras_deja_de_contar(http, a, sistemas):
    i = cliente(http, a, "logistica", True, sistemas)
    sistemas.modo["logistica"] = "caido"
    op = cobrar(http, a, i).get_json()["operacion"]["id"]
    sistemas.modo["logistica"] = "normal"
    sistemas.contestan.clear()  # la versión anterior, pero Central aún no lo sabe: la consulta da «no encontrado»
    envejecer(http)
    ronda(http)
    assert ops(http)[0]["estado"] == "revision" and not sistemas.pagos
    mandar(http, "logistica", [ficha("logistica", 1)])
    assert mover(http, a, op, "consultar").status_code == 409


def test_un_pago_de_antes_de_actualizar_su_sistema_no_se_repite(http, a, sistemas):
    """La versión anterior lo aplicó sin guardar el número: la nueva dirá «no consta», pero está."""
    i, op = dudoso(http, a, sistemas, "hosteleria")
    sistemas.pagos[0]["id_pago"] = None
    sistemas.contestan.add("hosteleria")
    mandar(http, "hosteleria", [ficha("hosteleria", 1)], NUEVO)
    with http.application.app_context():
        o = db.session.get(OperacionCobro, op)
        o.actualizada = datetime.utcnow() - timedelta(minutes=30)
        db.session.commit()
    ronda(http)
    assert mover(http, a, op, "consultar").status_code == 409
    assert ops(http)[0]["estado"] == "revision" and not ops(http)[0]["contesta"] and len(sistemas.pagos) == 1


def test_una_capacidad_vieja_no_vale(http, a, sistemas):
    cliente(http, a, "logistica", True, sistemas)
    with http.application.app_context():
        assert cobros.sabe_contestar("logistica")
        db.session.get(ContactoSistema, "logistica").ultima_vez = datetime.utcnow() - timedelta(hours=1)
        db.session.commit()
        assert not cobros.sabe_contestar("logistica")


def test_dos_rondas_a_la_vez_mandan_una(http, a, sistemas):
    i = cliente(http, a, "logistica", True, sistemas)
    sistemas.modo["logistica"] = "caido"
    cobrar(http, a, i)
    sistemas.modo["logistica"] = "normal"
    sistemas.contestan.add("logistica")
    envejecer(http)
    hilos = [threading.Thread(target=ronda, args=(http,)) for _ in range(4)]
    [h.start() for h in hilos]
    [h.join() for h in hilos]
    assert len(sistemas.pagos) == 1 and ops(http)[0]["estado"] == "aplicado"


def test_ocho_pulsaciones_de_enviar_mandan_una(http, a, sistemas, monkeypatch):
    i = cliente(http, a, "hosteleria")
    sistemas.modo["hosteleria"] = "rechaza"
    op = cobrar(http, a, i).get_json()["operacion"]["id"]
    sistemas.modo["hosteleria"] = "normal"
    empezar = cobros._empezar_envio
    monkeypatch.setattr(cobros, "_empezar_envio", lambda o: (time.sleep(0.05), empezar(o))[1])  # entre comprobar y apuntar
    barrera = threading.Barrier(8)

    def uno():
        c = http.application.test_client()
        barrera.wait()
        mover(c, a, op, "enviar")
    hilos = [threading.Thread(target=uno) for _ in range(8)]
    [h.start() for h in hilos]
    [h.join() for h in hilos]
    assert len(sistemas.pagos) == 1 and ops(http)[0]["estado"] == "aplicado"


# ---------- Puntos de venta ----------

def tienda(http, a, **mas):
    d = http.post("/api/central/pos/tiendas", json={"nombre": "Tienda Inventada", "modo": "cuota", "cuota": 20, **mas}, headers=a).get_json()
    return d["id"] if "id" in d else d["tienda"]["id"]


def pagado(http, t):
    with http.application.app_context():
        return db.session.get(PosTienda, t).pagado_hasta


def test_la_tienda_avanza_una_vez_en_los_dos_botones(http, a):
    t = tienda(http, a)
    antes = pagado(http, t)
    i = next(c["id"] for c in http.get("/api/central/clientes", headers=a).get_json() if c["sistema"] == "pos")
    for _ in range(2):
        assert http.post(f"/api/central/pos/tiendas/{t}/pago", json={"meses": 1, "importe": 20, "id_operacion": "OP-TIENDA-1"}, headers=a).status_code == 200
    uno = pagado(http, t)
    assert ventas(http) == 1 and uno > (antes or date.min)
    for _ in range(2):
        cobrar(http, a, i, "OP-TIENDA-2", 20)
    assert ventas(http) == 2 and (pagado(http, t) - uno).days in range(28, 32)
    assert [o["estado"] for o in ops(http)] == ["aplicado"] * 2


def test_ocho_pagos_distintos_de_tienda_a_la_vez_no_pierden_ninguno(http, a, monkeypatch):
    t = tienda(http, a)
    http.post(f"/api/central/pos/tiendas/{t}/pago", json={"meses": 1, "importe": 20}, headers=a)
    antes = pagado(http, t)
    from app import cuotas
    sumar = cuotas.sumar_meses
    monkeypatch.setattr(cuotas, "sumar_meses", lambda d, n: (time.sleep(0.05), sumar(d, n))[1])  # entre leer y guardar

    def uno(n):
        http.application.test_client().post(f"/api/central/pos/tiendas/{t}/pago", json={"meses": 1, "importe": 20, "id_operacion": f"OP-TIENDA-{n}"}, headers=a)
    hilos = [threading.Thread(target=uno, args=(n,)) for n in range(8)]
    [h.start() for h in hilos]
    [h.join() for h in hilos]
    despues = pagado(http, t)
    assert (despues.year - antes.year) * 12 + despues.month - antes.month == 8 and ventas(http) == 9


def test_tienda_de_pago_unico_queda_sin_aplicar_y_no_se_bloquea(http, a):
    t = tienda(http, a, modo="unico", cuota=0)
    i = next(c["id"] for c in http.get("/api/central/clientes", headers=a).get_json() if c["sistema"] == "pos")
    d = cobrar(http, a, i).get_json()
    assert d["estado"] == "rechazado" and "pago único" in d["motivo"]
    with http.application.app_context():
        from app.routes import pos
        x = db.session.get(PosTienda, t)
        x.modo, x.estado, x.pagado_hasta, x.dias_gracia = "cuota", "activa", hoy_madrid() - timedelta(days=40), 0
        db.session.commit()
        import base64
        visto = []
        pos._firmar, firmar = (lambda d: visto.append(d) or d), pos._firmar
        try:
            pos.licencia_de(x, "123456")
            cobros.decidir(d["operacion"]["id"], "aplicado")
            pos.licencia_de(db.session.get(PosTienda, t), "123456")
        finally:
            pos._firmar = firmar
        assert base64 and [v["hasta"] for v in visto] == [(hoy_madrid() + timedelta(days=15)).isoformat(), (hoy_madrid() - timedelta(days=31)).isoformat()]  # 40 días atrás + los 9 de margen mínimo


# ---------- Pagos pendientes de antes ----------

def test_los_pagos_sin_aplicar_de_antes_pasan_a_revision_sin_perder_nada(http, a, sistemas):
    i = cliente(http, a, "hosteleria")
    viejo = {"cuotas": 2, "importe": 60.0, "metodo": "Bizum", "fecha": "2026-12-30", "motivo": "No se pudo contactar con su sistema"}
    with http.application.app_context():
        v = Venta(negocio="firztweb", tipo="sistema", importe=60, cobrado=True, sistema="hosteleria", local_id=i, fecha=date(2026, 12, 30))
        db.session.add(v)
        db.session.get(LocalCliente, i).pago_sin_aplicar_json = json.dumps(viejo)
        db.session.commit()
        vid = v.id
    envejecer(http)
    ronda(http)
    ronda(http)
    op, = ops(http)
    assert (op["estado"], op["cuotas"], op["importe_cents"], op["venta_id"], op["antiguo"], op["fecha"]) == ("revision", 2, 6000, vid, True, "2026-12-30")
    assert not sistemas.pagos and ventas(http) == 1
    with http.application.app_context():
        assert json.loads(OperacionCobro.query.one().origen_json) == viejo


def test_un_pago_antiguo_ilegible_tambien_se_conserva(http, a):
    i = cliente(http, a, "hosteleria")
    with http.application.app_context():
        db.session.get(LocalCliente, i).pago_sin_aplicar_json = "{roto"
        db.session.commit()
    assert http.get("/api/central/cobros/todos", headers=a).status_code == 200
    with http.application.app_context():
        assert OperacionCobro.query.one().origen_json == "{roto"


# ---------- Importes, eliminar y comparación ----------

@pytest.mark.parametrize("uso,manual,importe,mes", [({"cuota_cents": 36000, "periodo": "anual"}, None, 36000, 3000), ({"cuota_cents": 9000, "periodo": "trimestral"}, None, 9000, 3000),
                                                    ({"cuota_cents": 10000, "periodo": "anual"}, None, 10000, 833), ({"cuota_cents": 3000, "periodo": "mensual"}, None, 3000, 3000),
                                                    ({"cuota_cents": 36000, "periodo": "anual"}, 2500, 30000, 2500)])
def test_importe_a_cobrar_y_equivalente_al_mes(http, a, uso, manual, importe, mes):
    i = cliente(http, a, "finanzas", uso=uso)
    if manual:
        assert http.patch(f"/api/central/clientes/{i}", json={"cuota_manual_cents": manual}, headers=a).status_code == 200
    r = http.get("/api/central/cobros/todos", headers=a).get_json()
    c, = r["clientes"]
    assert (c["importe_cents"], c["importe_mes_cents"], r["resumen"]["total_mes_cents"], r["resumen"]["por_cobrar_cents"]) == (importe, mes, mes, importe)
    assert http.get("/api/central/cuadro", headers=a).get_json()["ingresos_mes_cents"] == mes


def test_eliminar_el_cliente_cierra_el_pago_y_conserva_la_venta(http, a, sistemas):
    i, _ = dudoso(http, a, sistemas)
    r = http.post(f"/api/central/clientes/{i}/eliminar", json={"confirmar": "Negocio Inventado 1 (hosteleria)", "confirm": "hosteleria-1", "nombre": "Negocio Inventado 1 (hosteleria)"}, headers=a)
    assert r.status_code == 200, r.get_json()
    assert ops(http)[0]["estado"] == "cerrado" and ventas(http) == 1


def test_comparacion_diaria(http, a, sistemas, telegram):
    i = cliente(http, a, "logistica", True, sistemas)
    refs = [cobrar(http, a, i, f"OP-PRUEBA-{n}").get_json()["referencia"] for n in range(4)]
    with http.application.app_context():
        OperacionCobro.query.update({"cerrada": datetime.utcnow() - timedelta(hours=1)})
        db.session.get(ContactoSistema, "logistica").capacidades_desde = datetime.utcnow() - timedelta(days=1)
        db.session.commit()
    p = lambda ref, **k: {"id_pago": ref, "slug": "logistica-1", "cuotas": 1, "importe": 30.0, "estado": "aplicado", **k}  # noqa: E731
    buenos = [p(r) for r in refs]
    mandar(http, "logistica", [ficha("logistica", 1)], NUEVO, buenos)
    assert http.get("/api/central/pagos", headers=a).get_json()["diferencias"] == []
    mandar(http, "logistica", [ficha("logistica", 1)], NUEVO, [buenos[0], p(refs[1], estado="anulado"), p(refs[2], importe=60), p("FZ-DESCONOC")])
    d = http.get("/api/central/pagos", headers=a).get_json()["diferencias"]
    assert {x["referencia"] for x in d} == {refs[1], refs[2], refs[3], "FZ-DESCONOC"}
    telegram.clear()
    with http.application.app_context():
        cobros.aviso_diario_pagos()
        cobros.aviso_diario_pagos()  # al día siguiente, lo mismo: no se repite
    assert len(telegram) == 1 and all(r in telegram[0] for r in refs[1:])


@pytest.mark.parametrize("datos", [{"capacidades": "pago_unico"}, {"capacidades": [1, None]}, {"pagos_central": {"a": 1}}, {"pagos_central": [None, 3, {"id_pago": 5}, {"id_pago": "FZ-A", "importe": "x"}]}])
def test_datos_raros_en_la_lista_no_rompen_nada(http, a, datos):
    r = http.post("/api/central/entrada/locales", headers={"X-Firztnet-Clave": CLAVES["parking"]}, json={"locales": [ficha("parking", 1)], **datos})
    assert r.status_code == 200 and http.get("/api/central/pagos", headers=a).status_code == 200


def test_aviso_de_la_manana_con_lo_que_falta(http, a, sistemas, telegram):
    dudoso(http, a, sistemas)
    telegram.clear()
    with http.application.app_context():
        cobros.aviso_diario_pagos()
    assert len(telegram) == 1 and ops(http)[0]["referencia"] in telegram[0]
