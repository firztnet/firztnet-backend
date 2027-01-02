"""Mantenimientos mensuales: la visita de cada mes, lo que queda pendiente y las cuotas que se deben."""
from datetime import date

import pytest

from app import db
from app.models import Cliente, ContratoMantenimiento, MovimientoFinanciero, Reparacion, VisitaMantenimiento
from herramientas.datos_inventados import entrar

API = "/api/mantenimientos"


@pytest.fixture
def a(http):
    with http.application.app_context():  # las pruebas miran también la base
        yield entrar(http)


@pytest.fixture
def hoy(monkeypatch):
    """Pone la fecha de Central: hoy(2027, 1, 12)."""
    import app.horario
    import app.routes.central_extra as extra
    import app.routes.mantenimientos as rutas

    def poner(*f):
        for m in (app.horario, rutas, extra):
            if hasattr(m, "hoy_madrid"):
                monkeypatch.setattr(m, "hoy_madrid", lambda: date(*f))
    poner(2027, 1, 12)
    return poner


def contrato(http, a, nombre="Bar Inventado", inicio=date(2026, 10, 1), **datos):
    c = http.post("/api/clientes", headers=a, json={"nombre": nombre, "telefono": "600000000"}).get_json()
    r = http.post(f"{API}/contratos", headers=a, json={"cliente_id": c["id"], "servicio": "Mantenimiento", "cuota": 40, "tareas": "Copias\nAntivirus", **datos})
    assert r.status_code == 201, r.get_json()
    k = ContratoMantenimiento.query.get(r.get_json()["id"])
    k.fecha_inicio = inicio
    db.session.commit()
    return k.id


def ver(http, a, i):
    return next(c for c in http.get(f"{API}/contratos", headers=a).get_json() if c["id"] == i)


def visita(http, a, i, fecha, *pasos, **datos):
    v = http.post(f"{API}/contratos/{i}/visitas", headers=a, json={"fecha": fecha}).get_json()
    for p in pasos:
        http.patch(f"{API}/visitas/{v['id']}", headers=a, json={p: True})
    if datos:
        http.patch(f"{API}/visitas/{v['id']}", headers=a, json=datos)
    return v["id"]


def pagar(http, a, mes, importe=40):
    return http.post("/api/finanzas", headers=a, json={"reparacion_id": mes, "tipo": "ingreso", "monto": importe, "metodo_pago": "bizum"}).get_json()


# ---------- la visita del mes ----------

@pytest.mark.parametrize("dia, estado", [(12, "toca"), (20, "toca"), (11, "atrasada"), (None, "sin_dia")])
def test_propone_el_dia_de_visita_sin_crear_nada(http, a, hoy, dia, estado):
    i = contrato(http, a, dia_visita=dia)
    v = ver(http, a, i)["visita_mes"]
    assert v["estado"] == estado and v["visita_id"] is None and VisitaMantenimiento.query.count() == 0
    assert v["fecha"] == (f"2027-01-{dia}" if dia else None)


def test_el_recorrido_de_una_visita(http, a, hoy):
    i = contrato(http, a, dia_visita=5)
    assert ver(http, a, i)["visita_mes"]["estado"] == "atrasada"
    v = visita(http, a, i, "2027-01-15")
    assert ver(http, a, i)["visita_mes"] == {"estado": "cita", "fecha": "2027-01-15", "visita_id": v}
    hoy(2027, 1, 16)
    assert ver(http, a, i)["visita_mes"]["estado"] == "atrasada"
    http.patch(f"{API}/visitas/{v}", headers=a, json={"fecha": "2027-01-16", "empezar": True})
    assert ver(http, a, i)["visita_mes"]["estado"] == "en_curso"
    http.patch(f"{API}/visitas/{v}", headers=a, json={"terminar": True})
    assert ver(http, a, i)["visita_mes"]["estado"] == "hecha"
    visita(http, a, i, "2027-01-25")  # vuelve otra vez el mismo mes
    assert ver(http, a, i)["visita_mes"]["estado"] == "cita"
    hoy(2027, 2, 1)
    assert ver(http, a, i)["visita_mes"] == {"estado": "toca", "fecha": "2027-02-05", "visita_id": None}


def test_una_cita_olvidada_no_molesta_si_ya_fuiste_despues(http, a, hoy):
    i = contrato(http, a)
    visita(http, a, i, "2027-01-04")
    visita(http, a, i, "2027-01-08", "terminar")
    assert ver(http, a, i)["visita_mes"]["estado"] == "hecha"


def test_una_visita_sin_hacer_no_es_la_ultima_visita(http, a, hoy):
    i = contrato(http, a)
    visita(http, a, i, "2026-12-10", "terminar")
    visita(http, a, i, "2027-01-08")
    c = ver(http, a, i)
    assert c["ultima_visita"] == "2026-12-10" and c["falto_mes_pasado"] is False


def test_dice_si_el_mes_pasado_no_fuiste(http, a, hoy):
    i, nuevo = contrato(http, a), contrato(http, a, "Recién llegado", inicio=date(2026, 12, 20))
    assert ver(http, a, i)["falto_mes_pasado"] is True and ver(http, a, nuevo)["falto_mes_pasado"] is False


def test_si_empieza_con_el_dia_ya_pasado_no_sale_como_atrasado(http, a, hoy):
    i = contrato(http, a, dia_visita=5, inicio=date(2027, 1, 12))
    assert ver(http, a, i)["visita_mes"]["estado"] == "sin_dia"


def test_dos_toques_no_crean_dos_visitas_y_una_baja_no_admite_ninguna(http, a, hoy):
    i = contrato(http, a)
    assert visita(http, a, i, "2027-01-15") == visita(http, a, i, "2027-01-15") and VisitaMantenimiento.query.count() == 1
    http.patch(f"{API}/contratos/{i}", headers=a, json={"estado": "baja"})
    r = http.post(f"{API}/contratos/{i}/visitas", headers=a, json={"fecha": "2027-01-20"})
    assert r.status_code == 409 and VisitaMantenimiento.query.count() == 1 and ver(http, a, i)["visita_mes"] is None


@pytest.mark.parametrize("malo", [0, 29, "x", 1.5, -3])
def test_dias_del_1_al_28(http, a, hoy, malo):
    i = contrato(http, a, dia_visita=7)
    for campo in ("dia_visita", "dia_pago"):
        assert http.patch(f"{API}/contratos/{i}", headers=a, json={campo: malo}).status_code == 400
    assert ver(http, a, i)["dia_visita"] == 7
    assert http.patch(f"{API}/contratos/{i}", headers=a, json={"dia_visita": ""}).get_json()["dia_visita"] is None


# ---------- pendientes para la próxima ----------

def test_lo_pendiente_pasa_a_la_visita_siguiente_y_se_quita_al_hacerlo(http, a, hoy):
    i = contrato(http, a)
    for _ in range(2):
        r = http.patch(f"{API}/contratos/{i}", headers=a, json={"pendiente_nuevo": "  Cambiar   el router "})
    assert r.get_json()["pendientes"] == [{"texto": "Cambiar el router", "desde": "2027-01-12"}]
    hoy(2027, 2, 3)
    assert len(ver(http, a, i)["pendientes"]) == 1
    v = visita(http, a, i, "2027-02-03", tareas_hechas=["Copias", "Cambiar el router"])
    assert ver(http, a, i)["pendientes"] == []
    http.patch(f"{API}/visitas/{v}", headers=a, json={"tareas_hechas": []})  # lo desmarca: vuelve, y «Copias» no se cuela
    assert [p["texto"] for p in ver(http, a, i)["pendientes"]] == ["Cambiar el router"]
    http.patch(f"{API}/contratos/{i}", headers=a, json={"pendiente_quitar": "Cambiar el router"})
    assert ver(http, a, i)["pendientes"] == []
    assert http.patch(f"{API}/contratos/{i}", headers=a, json={"pendiente_nuevo": "x" * 201}).status_code == 400


# ---------- cuotas ----------

@pytest.mark.parametrize("dia, tramo", [(1, "plazo"), (5, "plazo"), (6, "retraso"), (10, "retraso"), (11, "vencido")])
def test_plazos_de_la_cuota(http, a, hoy, dia, tramo):
    hoy(2027, 1, dia)
    i = contrato(http, a)
    assert ver(http, a, i)["deuda"] == {"cuotas": 1, "importe": 40.0, "tramo": tramo, "meses": [{"periodo": "2027-01", "nombre": "enero 2027", "importe": 40.0, "tramo": tramo}]}


def test_otro_dia_de_pago_y_primer_mes(http, a, hoy):
    i = contrato(http, a, dia_pago=15)
    assert ver(http, a, i)["deuda"]["cuotas"] == 0
    nuevo = contrato(http, a, "Nuevo", inicio=date(2027, 1, 10))  # empezó el 10: sus cinco días cuentan desde ahí
    assert ver(http, a, nuevo)["deuda"]["tramo"] == "plazo"


def test_suma_los_meses_atrasados_y_los_cobros_parciales(http, a, hoy):
    i = contrato(http, a)
    hoy(2027, 2, 2)
    enero, febrero = [m["reparacion_id"] for m in sorted(http.get(f"{API}/contratos/{i}", headers=a).get_json()["meses"], key=lambda m: m["periodo"])]
    pagar(http, a, enero, 15)
    d = ver(http, a, i)["deuda"]
    assert (d["cuotas"], d["importe"], d["tramo"]) == (2, 65.0, "vencido") and [m["importe"] for m in d["meses"]] == [25.0, 40.0]
    c = next(c for c in http.get("/api/central/clientes-taller", headers=a).get_json())
    assert c["pendiente"] == 65.0 and c["estado"] == "cobrar" and "2 cuotas" in c["detalle"]
    pagar(http, a, enero, 25)
    m = pagar(http, a, febrero)
    assert ver(http, a, i)["deuda"]["cuotas"] == 0
    http.post(f"/api/finanzas/{m['id']}/anular", headers=a, json={"motivo": "error"})
    assert ver(http, a, i)["deuda"]["importe"] == 40.0


def test_un_contrato_de_baja_sigue_debiendo_lo_suyo(http, a, hoy):
    i = contrato(http, a)
    http.patch(f"{API}/contratos/{i}", headers=a, json={"estado": "baja"})
    hoy(2027, 3, 1)
    assert ver(http, a, i)["deuda"]["cuotas"] == 1 and Reparacion.query.count() == 1


def test_cobrar_dos_veces_con_el_mismo_numero_apunta_un_cobro(http, a, hoy):
    i = contrato(http, a)
    mes = ver(http, a, i)["mes_actual"]["reparacion_id"]
    for _ in range(2):
        r = http.post("/api/finanzas", headers=a, json={"reparacion_id": mes, "tipo": "ingreso", "monto": 40, "metodo_pago": "bizum", "id_operacion": "panel-mant-0001"})
        assert r.status_code in (200, 201)
    assert MovimientoFinanciero.query.count() == 1


# ---------- parte y avisos ----------

def test_el_parte_sale_en_pdf_con_textos_largos(http, a, hoy):
    i = contrato(http, a, direccion="Calle Inventada 1")
    v = visita(http, a, i, "2027-01-12", "empezar", "terminar", notas="Revisado todo. " * 200, tareas_hechas=["Copias"])
    http.patch(f"{API}/contratos/{i}", headers=a, json={"pendiente_nuevo": "Cambiar el router"})
    r = http.get(f"{API}/visitas/{v}/parte", headers=a)
    assert r.status_code == 200 and r.data[:5] == b"%PDF-" and r.data.count(b"/Type /Page\n") >= 2
    assert http.get(f"{API}/visitas/{v}/parte").status_code == 401


def test_avisos_de_la_manana(http, a, hoy, telegram):
    from app.mantenimientos import aviso_diario_mantenimientos as avisar
    contrato(http, a, "Hoy Toca", dia_visita=12)
    contrato(http, a, "Se Pasó", dia_visita=11)
    http.patch(f"{API}/contratos/{contrato(http, a, 'De Baja', dia_visita=12)}", headers=a, json={"estado": "baja"})
    telegram.clear()
    avisar()
    assert len(telegram) == 1 and "hoy:\n• Hoy Toca" in telegram[0] and "• Se Pasó — era el 11/01" in telegram[0] and "De Baja" not in telegram[0]
    telegram.clear()
    hoy(2027, 1, 14)
    avisar()
    assert telegram == []  # no repite cada día
    hoy(2027, 2, 11)
    avisar()
    assert Reparacion.query.filter_by(periodo="2027-02").count() == 2  # el mes se abre aunque no entres en el panel
    assert "febrero 2027, 40,00 € · VENCIDA" in telegram[-1]


def test_olvidar_a_un_cliente_borra_tambien_lo_pendiente(http, a, hoy):
    i = contrato(http, a)
    http.patch(f"{API}/contratos/{i}", headers=a, json={"pendiente_nuevo": "Llamar a Persona Inventada"})
    r = http.post(f"/api/clientes/{Cliente.query.first().id}/rgpd/olvidar", headers=a, json={"confirmar": True})
    assert r.status_code == 200, r.get_json()
    assert ContratoMantenimiento.query.get(i).pendientes is None
