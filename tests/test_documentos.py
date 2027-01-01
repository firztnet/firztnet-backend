"""Entrega 3: facturas, presupuestos firmados y contraseñas WiFi."""
import threading
from datetime import datetime, timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app import db, secretos
from app.models import (ContratoMantenimiento, Factura, FacturaCobro, Firma, MovimientoFinanciero, PresupuestoDecision, Reparacion)
from tests.test_fallos_conocidos import PNG, a, contar, orden_de_taller  # noqa: F401

LLAVE = "llave-inventada-para-pruebas-0123456789"


def cobrar(http, a, o, monto, **mas):  # noqa: F811
    return http.post("/api/finanzas", json={"tipo": "ingreso", "monto": monto, "concepto": "Cobro", "reparacion_id": o["id"], **mas}, headers=a)


def facturar(http, a, o):  # noqa: F811
    return http.post("/api/facturas", json={"reparacion_id": o["id"]}, headers=a)


def a_la_vez(http, n, tarea):
    salida, salir = [], threading.Barrier(n)

    def uno(i):
        cliente = http.application.test_client()
        salir.wait()
        salida.append(tarea(cliente, i).status_code)
    hilos = [threading.Thread(target=uno, args=(i,)) for i in range(n)]
    [h.start() for h in hilos]
    [h.join() for h in hilos]
    return sorted(salida)


def antigua(http, o, numero, total, hace):
    """Una factura como las de antes: sin decir de qué cobros sale."""
    with http.application.app_context():
        cliente = db.session.get(Reparacion, o["id"]).cliente_id
        db.session.add(Factura(numero=numero, reparacion_id=o["id"], cliente_id=cliente, base_imponible=total, iva_pct=21, iva_importe=0, total=total,
                               fecha_emision=datetime.utcnow() - hace))
        db.session.commit()


def fechar_cobros(http, o, hace):
    with http.application.app_context():
        MovimientoFinanciero.query.filter_by(reparacion_id=o["id"]).update({"fecha": datetime.utcnow() - hace})
        db.session.commit()


# ---------- Facturas ----------

def test_ocho_a_la_vez_la_misma_orden_una_factura(http, a):  # noqa: F811
    o = orden_de_taller(http, a, cobrado=100)
    assert a_la_vez(http, 8, lambda c, i: c.post("/api/facturas", json={"reparacion_id": o["id"]}, headers=a)) == [201] + [409] * 7
    assert contar(http, Factura) == 1


def test_ocho_ordenes_a_la_vez_ocho_numeros_seguidos(http, a):  # noqa: F811
    ordenes = [orden_de_taller(http, a, cobrado=10 + i) for i in range(8)]
    assert a_la_vez(http, 8, lambda c, i: c.post("/api/facturas", json={"reparacion_id": ordenes[i]["id"]}, headers=a)) == [201] * 8
    with http.application.app_context():
        assert sorted(int(f.numero[-4:]) for f in Factura.query) == list(range(1, 9))


def test_si_falla_a_mitad_no_queda_nada_ni_se_gasta_el_numero(http, a, monkeypatch):  # noqa: F811
    o = orden_de_taller(http, a)
    from app import facturacion
    monkeypatch.setitem(http.application.config, "PROPAGATE_EXCEPTIONS", False)
    datos = {"monto": 50, "id_operacion": "OP-CORTE-1"}
    ruta = f"/api/reparaciones/{o['id']}/cobrar-y-facturar"
    with monkeypatch.context() as m:
        m.setattr(facturacion, "FacturaCobro", lambda **k: 1 / 0)
        m.setattr(facturacion, "cobros_sin_facturar", lambda r: MovimientoFinanciero.query.filter_by(reparacion_id=r).all())
        assert http.post(ruta, json=datos, headers=a).status_code == 500
    assert contar(http, MovimientoFinanciero) == contar(http, Factura) == 0
    r = http.post(ruta, json=datos, headers=a)
    assert r.status_code == 201 and r.get_json()["factura"]["numero"].endswith("F0001")


def test_repetir_la_operacion_devuelve_lo_mismo_y_con_otro_importe_se_rechaza(http, a):  # noqa: F811
    o = orden_de_taller(http, a)
    ruta = f"/api/reparaciones/{o['id']}/cobrar-y-facturar"
    uno = http.post(ruta, json={"monto": 50, "id_operacion": "OP-REPETIDA"}, headers=a)
    dos = http.post(ruta, json={"monto": 50, "id_operacion": "OP-REPETIDA"}, headers=a)
    assert (uno.status_code, dos.status_code) == (201, 200) and uno.get_json() == dos.get_json()
    assert http.post(ruta, json={"monto": 51, "id_operacion": "OP-REPETIDA"}, headers=a).status_code == 409
    # Anticipo y resto: el segundo cobro tiene su propia factura, solo con lo suyo
    tres = http.post(ruta, json={"monto": 30, "id_operacion": "OP-DEL-RESTO"}, headers=a)
    assert tres.status_code == 201 and tres.get_json()["factura"]["total"] == 30
    # Un panel anterior, sin número, sigue como antes: no factura dos veces
    assert http.post(ruta, json={"monto": 30}, headers=a).status_code == 400
    assert contar(http, MovimientoFinanciero) == 2


def test_el_mismo_cobro_suelto_a_la_vez_se_guarda_una_vez(http, a):  # noqa: F811
    o = orden_de_taller(http, a)
    codigos = a_la_vez(http, 6, lambda c, i: cobrar(c, a, o, 20, id_operacion="OP-SUELTA-1"))
    assert codigos == [200] * 5 + [201] and contar(http, MovimientoFinanciero) == 1


def test_un_cobro_anulado_no_se_factura(http, a):  # noqa: F811
    o = orden_de_taller(http, a)
    mal = cobrar(http, a, o, 500).get_json()
    http.post(f"/api/finanzas/{mal['id']}/anular", json={"motivo": "error"}, headers=a)
    assert facturar(http, a, o).status_code == 400
    cobrar(http, a, o, 50)
    assert http.get(f"/api/facturas/reparacion/{o['id']}/pendiente", headers=a).get_json() == {"pendiente": 50}
    assert facturar(http, a, o).get_json()["total"] == 50
    assert http.get(f"/api/facturas/reparacion/{o['id']}/pendiente", headers=a).get_json() == {"pendiente": 0}


def test_anular_un_cobro_facturado_no_resta_en_la_siguiente(http, a):  # noqa: F811
    o = orden_de_taller(http, a)
    uno = cobrar(http, a, o, 40).get_json()
    facturar(http, a, o)
    http.post(f"/api/finanzas/{uno['id']}/anular", json={"motivo": "error", "confirmar": True}, headers=a)
    cobrar(http, a, o, 60)
    assert facturar(http, a, o).get_json()["total"] == 60   # los 40 se corrigen con una rectificativa


def test_con_una_factura_antigua_solo_se_factura_lo_cobrado_despues(http, a):  # noqa: F811
    o = orden_de_taller(http, a, cobrado=40)
    fechar_cobros(http, o, timedelta(days=3))
    antigua(http, o, "2026-F0001", 40, timedelta(days=2))
    assert facturar(http, a, o).status_code == 409
    cobrar(http, a, o, 60)
    f = facturar(http, a, o).get_json()
    assert f["total"] == 60
    assert facturar(http, a, o).status_code == 409


def test_el_numero_empieza_de_nuevo_cada_anio_y_sigue_al_mas_alto(http, a, monkeypatch):  # noqa: F811
    from app.routes import facturas
    numeros = []
    for anio in (2026, 2026, 2027, 2026):
        monkeypatch.setattr(facturas, "_anio_madrid", lambda x=anio: x)
        numeros.append(facturar(http, a, orden_de_taller(http, a, cobrado=10)).get_json()["numero"])
    assert numeros == ["2026-F0001", "2026-F0002", "2027-F0001", "2026-F0003"]


@pytest.mark.parametrize("orden", ["DELETE FROM facturas", "UPDATE facturas SET total = 1", "DELETE FROM facturas_cobros", "UPDATE facturas_cobros SET factura_id = 9"])
def test_la_base_impide_tocar_lo_emitido(http, a, orden):  # noqa: F811
    facturar(http, a, orden_de_taller(http, a, cobrado=100))
    with http.application.app_context():
        with pytest.raises(IntegrityError, match="factura"):
            db.session.execute(text(orden))
        db.session.rollback()
        assert [f.total for f in Factura.query] == [100] and FacturaCobro.query.count() == 1


def test_rectificativas(http, a):  # noqa: F811
    f = facturar(http, a, orden_de_taller(http, a, cobrado=100)).get_json()
    ruta = f"/api/facturas/{f['id']}/rectificar"
    def pedir(**d):
        return http.post(ruta, json=d, headers=a)
    uno = pedir(motivo="Importe mal", nuevo_total=80)
    assert uno.status_code == 201 and uno.get_json()["numero"].endswith("R0001") and uno.get_json()["factura_original_id"] == f["id"]
    assert pedir(motivo=" importe mal ", nuevo_total=80).status_code == 409   # la misma
    assert pedir(motivo="NIF mal").status_code == 201                          # otro motivo
    for malo in ("hola", -1, "NaN", 1e9):
        assert pedir(motivo="x", nuevo_total=malo).status_code == 400
    assert a_la_vez(http, 5, lambda c, i: c.post(ruta, json={"motivo": "Doble clic", "nuevo_total": 70}, headers=a)) == [201] + [409] * 4
    with http.application.app_context():
        assert db.session.get(Factura, f["id"]).total == 100


def test_la_revision_encuentra_duplicadas_y_huecos_sin_cambiar_nada(http, a):  # noqa: F811
    o = orden_de_taller(http, a, cobrado=40)
    fechar_cobros(http, o, timedelta(days=5))
    antigua(http, o, "2026-F0001", 40, timedelta(days=4))
    antigua(http, o, "2026-F0004", 40, timedelta(days=3))
    buena = orden_de_taller(http, a, cobrado=25)
    fechar_cobros(http, buena, timedelta(days=5))
    antigua(http, buena, "2026-F0005", 25, timedelta(days=4))
    r = http.get("/api/facturas/revision", headers=a).get_json()
    assert [d["numero"] for d in r["dudosas"]] == ["2026-F0004"]
    assert [h["numero"] for h in r["huecos"]] == ["2026-F0002", "2026-F0003"]
    assert http.post("/api/facturas/revision/2026-F0002", json={"causa": "Prueba anulada"}, headers=a).status_code == 201
    assert http.post("/api/facturas/revision/2026-F0002", json={"causa": "Otra"}, headers=a).status_code == 409
    assert http.post("/api/facturas/revision/2026-F0001", json={"causa": "No es hueco"}, headers=a).status_code == 404
    assert http.get("/api/facturas/revision", headers=a).get_json()["huecos"][0]["causa"] == "Prueba anulada"
    assert contar(http, Factura) == 3


# ---------- Presupuestos ----------

def poner(http, a, o, importe, texto="Cambio de pantalla"):  # noqa: F811
    return http.post(f"/api/reparaciones/{o['id']}/presupuesto", json={"importe": importe, "descripcion": texto}, headers=a)


def firmar(http, o, aceptado=True, **mas):
    return http.post(f"/api/seguimiento/{o['token']}/presupuesto/firmar", json={"aceptado": aceptado, "firma_png": PNG if aceptado else None, **mas})


def test_lo_firmado_se_conserva_y_un_cambio_pide_otra_firma(http, a, carpeta):  # noqa: F811
    o = orden_de_taller(http, a, estado_actual="diagnostico")
    poner(http, a, o, 100)
    assert firmar(http, o, version=1, nombre_firmante="Uno").get_json()["presupuesto"]["estado"] == "aceptado"
    assert poner(http, a, o, 100).get_json()["presupuesto_estado"] == "aceptado"        # guardar lo mismo no lo reabre
    nuevo = poner(http, a, o, 150).get_json()
    assert (nuevo["presupuesto_estado"], nuevo["presupuesto_version"]) == ("pendiente", 2)
    with http.application.app_context():
        from app.presupuestos_firmados import firma_vigente
        assert firma_vigente(db.session.get(Reparacion, o["id"])) is None   # el PDF nuevo no sale con la firma vieja
    assert firmar(http, o, version=1).status_code == 409                    # miraba el de 100
    assert firmar(http, o, version=2).status_code == 200
    d = http.get(f"/api/reparaciones/{o['id']}", headers=a).get_json()["presupuesto_decisiones"]
    assert [(x["version"], x["importe"], x["integra"]) for x in d] == [(2, 150, True), (1, 100, True)]
    assert http.get(f"/api/reparaciones/{o['id']}/presupuesto/pdf", headers=a).status_code == 200


def test_varias_respuestas_a_la_vez_solo_entra_una(http, a, carpeta):  # noqa: F811
    o = orden_de_taller(http, a, estado_actual="diagnostico")
    poner(http, a, o, 100)
    assert a_la_vez(http, 6, lambda c, i: firmar(c, o, nombre_firmante=f"Persona {i}")) == [200] + [409] * 5
    assert contar(http, PresupuestoDecision) == contar(http, Firma) == 1
    assert len(list((carpeta / "firmas").iterdir())) == 1                    # no quedan dibujos sueltos


def test_rechazar_y_luego_aceptar(http, a, telegram):  # noqa: F811
    o = orden_de_taller(http, a, estado_actual="diagnostico")
    poner(http, a, o, 100)
    telegram.clear()
    assert [firmar(http, o, False).status_code for _ in range(2)] == [200, 200] and len(telegram) == 1
    assert firmar(http, o).status_code == 200 and firmar(http, o, False).status_code == 409
    with http.application.app_context():
        assert [d.decision for d in PresupuestoDecision.query.order_by(PresupuestoDecision.id)] == ["rechazado", "aceptado"]


def test_una_firma_mala_no_cambia_nada(http, a):  # noqa: F811
    o = orden_de_taller(http, a, estado_actual="diagnostico")
    poner(http, a, o, 100)
    assert firmar(http, o, firma_png="data:image/png;base64,AAAA").status_code == 400
    grande = "data:image/png;base64," + "A" * 1_500_000
    assert firmar(http, o, firma_png=grande).status_code == 400
    with http.application.app_context():
        r = db.session.get(Reparacion, o["id"])
        assert (r.presupuesto_estado, r.estado_actual, PresupuestoDecision.query.count()) == ("pendiente", "diagnostico", 0)


def test_la_manipulacion_se_impide_o_se_nota(http, a, carpeta):  # noqa: F811
    o = orden_de_taller(http, a, estado_actual="diagnostico")
    poner(http, a, o, 100)
    firmar(http, o)
    with http.application.app_context():
        with pytest.raises(IntegrityError, match="no se cambia"):
            db.session.execute(text("UPDATE presupuestos_decisiones SET importe = 999"))
        db.session.rollback()
    def integra():
        return http.get(f"/api/reparaciones/{o['id']}", headers=a).get_json()["presupuesto_decisiones"][0]["integra"]
    assert integra() is True
    dibujo = next((carpeta / "firmas").iterdir())
    dibujo.write_bytes(dibujo.read_bytes() + b"x")
    assert integra() is False


def test_lo_aceptado_antes_de_la_entrega_sigue_cerrado(http, a):  # noqa: F811
    o = orden_de_taller(http, a, presupuesto_importe=100, presupuesto_estado="aceptado")
    with http.application.app_context():
        db.session.add(Firma(reparacion_id=o["id"], tipo="presupuesto", nombre_archivo="antigua.png"))
        db.session.commit()
        from app.presupuestos_firmados import firma_vigente
        assert firma_vigente(db.session.get(Reparacion, o["id"])).nombre_archivo == "antigua.png"
    assert firmar(http, o, False).status_code == 409 and contar(http, PresupuestoDecision) == 0


def test_olvidar_quita_los_datos_de_quien_firmo_y_eliminar_la_orden_funciona(http, a):  # noqa: F811
    o = orden_de_taller(http, a, estado_actual="diagnostico")
    poner(http, a, o, 100)
    firmar(http, o, nombre_firmante="Persona Inventada")
    rutas = [r.rule for r in http.application.url_map.iter_rules() if r.endpoint.startswith("clientes.") and "POST" in r.methods and "cliente_id" in r.rule]
    ruta = next(r for r in rutas if "olvid" in r or "rgpd" in r.lower())
    assert http.post(ruta.replace("<int:cliente_id>", str(o["cliente"])), json={}, headers=a).status_code == 200
    with http.application.app_context():
        d = PresupuestoDecision.query.one()
        assert (d.nombre, d.ip, d.firma_id, float(d.importe)) == (None, None, None, 100)
        assert d.to_dict()["integra"] is None
    assert http.delete(f"/api/reparaciones/{o['id']}", headers=a).status_code == 200
    assert contar(http, PresupuestoDecision) == 0


# ---------- WiFi ----------

SECRETA = "clave-wifi-inventada"


def contrato(http, a, o, **mas):  # noqa: F811
    r = http.post("/api/mantenimientos/contratos", json={"cliente_id": o["cliente"], "servicio": "Mantenimiento", "cuota": 30, "wifi_ssid": "Red", "wifi_password": SECRETA, **mas}, headers=a)
    assert r.status_code == 201, r.get_json()
    return r.get_json()["id"]


def test_la_wifi_no_sale_en_ninguna_respuesta_salvo_al_pedirla(http, a, monkeypatch):  # noqa: F811
    monkeypatch.setenv("CLAVE_DATOS", LLAVE)
    o = orden_de_taller(http, a, tipo_trabajo="domicilio")
    ruta = f"/api/reparaciones/{o['id']}"
    assert SECRETA not in http.patch(ruta, json={"wifi_ssid": "Red", "wifi_password": SECRETA}, headers=a).get_data(as_text=True)
    k = contrato(http, a, o)
    miradas = 0
    for regla in http.application.url_map.iter_rules():
        if "GET" not in regla.methods or regla.rule.startswith("/static"):
            continue
        url = regla.rule.replace("<token>", o["token"]).replace("<int:rep_id>", str(o["id"])).replace("<int:cliente_id>", str(o["cliente"])).replace("<int:contrato_id>", str(k))
        if "<" in url or "sse" in url or "exportar" in url:
            continue
        r = http.get(url, headers=a)
        assert SECRETA.encode() not in r.data, url
        miradas += 1
    assert miradas > 60
    for u in (f"{ruta}/wifi", f"/api/mantenimientos/contratos/{k}/wifi"):
        r = http.post(u, headers=a)
        assert r.get_json() == {"wifi_password": SECRETA} and r.headers["Cache-Control"] == "no-store"
        assert http.application.test_client().post(u).status_code == 401
    assert http.application.test_client().get("/api/wifi/estado").status_code == 401
    with http.application.app_context():
        for m in (Reparacion, ContratoMantenimiento):
            assert db.session.query(m.wifi_password).filter(m.wifi_password.isnot(None)).scalar().startswith("cif1:")


def test_el_panel_anterior_no_la_borra_sin_querer(http, a):  # noqa: F811
    o = orden_de_taller(http, a, wifi_password=SECRETA)
    ruta = f"/api/reparaciones/{o['id']}"
    for vacio in ("", None, "  "):
        http.patch(ruta, json={"wifi_password": vacio}, headers=a)
    assert http.post(f"{ruta}/wifi", headers=a).get_json()["wifi_password"] == SECRETA
    http.patch(ruta, json={"borrar_wifi_password": True}, headers=a)
    assert http.post(f"{ruta}/wifi", headers=a).get_json()["wifi_password"] is None


def test_clave_equivocada_avisa_y_no_estropea_nada(http, a, monkeypatch):  # noqa: F811
    monkeypatch.setenv("CLAVE_DATOS", LLAVE)
    o = orden_de_taller(http, a)
    ruta = f"/api/reparaciones/{o['id']}"
    http.patch(ruta, json={"wifi_password": SECRETA}, headers=a)
    for mala in (LLAVE + "x", ""):
        monkeypatch.setenv("CLAVE_DATOS", mala)
        r = http.post(f"{ruta}/wifi", headers=a)
        assert r.status_code == 409 and "CLAVE_DATOS" in r.get_json()["error"]
        assert http.get("/api/wifi/estado", headers=a).get_json()["ilegibles"] == 1
        with http.application.app_context():
            secretos.mantenimiento()
    monkeypatch.setenv("CLAVE_DATOS", LLAVE)
    assert http.post(f"{ruta}/wifi", headers=a).get_json()["wifi_password"] == SECRETA


def test_las_antiguas_se_cifran_y_solo_se_borran_si_lo_activas(http, a, monkeypatch):  # noqa: F811
    hace = datetime.utcnow() - timedelta(days=8)
    acabada = orden_de_taller(http, a, wifi_password=SECRETA, estado_actual="completado", fecha_entrega=hace)
    reciente = orden_de_taller(http, a, wifi_password=SECRETA, estado_actual="completado", fecha_entrega=datetime.utcnow())
    abierta = orden_de_taller(http, a, wifi_password=SECRETA, estado_actual="en_proceso")
    activo, baja = contrato(http, a, acabada), contrato(http, a, acabada)
    http.patch(f"/api/mantenimientos/contratos/{baja}", json={"estado": "baja"}, headers=a)

    def pasar():
        with http.application.app_context():
            secretos.mantenimiento()
            return ([db.session.get(Reparacion, x["id"]).wifi_password is not None for x in (acabada, reciente, abierta)]
                    + [db.session.get(ContratoMantenimiento, x).wifi_password is not None for x in (activo, baja)])
    assert pasar() == [True] * 5
    estado = http.get("/api/wifi/estado", headers=a).get_json()
    assert (estado["sin_cifrar"], estado["por_borrar"], estado["borrado_activo"], estado["llave"]) == (5, 1, False, False)
    monkeypatch.setenv("CLAVE_DATOS", LLAVE)
    assert pasar() == [True] * 5
    assert http.get("/api/wifi/estado", headers=a).get_json()["cifradas"] == 5
    monkeypatch.setenv("BORRAR_WIFI_TERMINADOS", "true")
    assert pasar() == [False, True, True, True, True]
    with http.application.app_context():
        db.session.get(ContratoMantenimiento, baja).baja_en = hace
        db.session.commit()
    assert pasar() == [False, True, True, True, False]


def test_el_plazo_de_verifactu_es_el_vigente():
    from app.routes.central import MODULOS_EXTRA
    assert "6 de octubre de 2028" in MODULOS_EXTRA["verifactu"]["detalle"]
