"""Los fallos de la auditoría del 1/01/2027, reproducidos. Cada prueba dice cómo DEBERÍA comportarse Central.

Hoy fallan, y se sabe: llevan la marca «pendiente» con la entrega que los arregla. Al arreglar uno, su prueba pasa, y
entonces la suite se pone en rojo hasta que se quita la marca: desde ese momento vigila que el fallo no vuelva.
«exigir» es la preparación: si falla, la prueba está mal hecha y NO cuenta como fallo conocido.
"""
import json
import threading
from datetime import date, timedelta

import pytest

from app import db
from app.models import Factura, Firma, LocalCliente, MovimientoFinanciero, Propuesta, RegistroRGPD, Reparacion, Venta
from herramientas.datos_inventados import enviar, entrar, ficha

PNG = ("data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==")


def pendiente(entrega, problema):
    return pytest.mark.xfail(strict=True, raises=AssertionError, reason=f"{problema} · se arregla en la entrega {entrega}")


def exigir(condicion, que="la preparación de la prueba no ha salido bien"):
    if not condicion:
        raise RuntimeError(que)


@pytest.fixture
def a(http):
    return entrar(http)


def mandar(http, sistema, fichas):
    exigir(enviar(http, sistema, fichas).status_code == 200)


def clientes(http, a):
    return {c["slug"]: c for c in http.get("/api/central/clientes", headers=a).get_json()}


def cobrar(http, a, i, importe=30, **mas):
    r = http.post(f"/api/central/cobros/{i}/registrar", json={"importe": importe, **mas}, headers=a)
    exigir(r.status_code in (200, 201, 409), r.status_code)
    return r.get_json()


def orden_de_taller(http, a, cobrado=None, **cambios):
    r = http.put("/api/configuracion", json={"nombre_negocio": "Firztnet de Pruebas", "nif": "X0000000X", "direccion": "Calle Falsa 1"}, headers=a)
    exigir(r.status_code == 200)
    c = http.post("/api/clientes", json={"nombre": "Cliente Inventado", "telefono": "600000001", "email": "uno@example.test", "nif": "00000001X"}, headers=a).get_json()
    r = http.post("/api/reparaciones", json={"cliente_id": c["id"], "equipo": "Portátil", "problema_reportado": "No enciende"}, headers=a).get_json()
    with http.application.app_context():
        rep = db.session.get(Reparacion, r["id"])
        for k, v in cambios.items():
            setattr(rep, k, v)
        db.session.commit()
        datos = {"id": rep.id, "token": rep.token_seguimiento, "numero": rep.numero_orden, "cliente": c["id"]}
    if cobrado:
        exigir(http.post("/api/finanzas", json={"tipo": "ingreso", "monto": cobrado, "concepto": "Cobro", "reparacion_id": r["id"]}, headers=a).status_code == 201)
    return datos


def contar(http, modelo, **filtro):
    with http.application.app_context():
        return modelo.query.filter_by(**filtro).count()


# ---------- Cobros (entrega 2) ----------

# Arreglado en la entrega 2 · C2: pulsar dos veces cobra dos veces
def test_repetir_el_mismo_cobro_no_lo_duplica(http, a, sistemas):
    mandar(http, "parking", [ficha("parking", 1)])
    i = clientes(http, a)["parking-1"]["id"]
    for _ in range(2):   # mismo número de operación, como lo mandará la pantalla
        cobrar(http, a, i, id_operacion="OP-PRUEBA-1")
    assert contar(http, Venta, local_id=i) == 1 and len(sistemas.pagos) == 1


# Arreglado en la entrega 2 · C2: ocho cobros iguales a la vez
def test_ocho_cobros_iguales_a_la_vez_son_uno(http, a, sistemas):
    mandar(http, "parking", [ficha("parking", 1)])
    i = clientes(http, a)["parking-1"]["id"]
    sistemas.espera["parking"] = 0.1
    salida, barrera = [], threading.Barrier(8)

    def uno():
        c = http.application.test_client()
        barrera.wait()
        salida.append(c.post(f"/api/central/cobros/{i}/registrar", json={"importe": 30, "id_operacion": "OP-PRUEBA-1"}, headers=a).status_code)
    hilos = [threading.Thread(target=uno) for _ in range(8)]
    [h.start() for h in hilos]
    [h.join() for h in hilos]
    exigir(len(salida) == 8)
    assert contar(http, Venta, local_id=i) == 1 and len(sistemas.pagos) == 1


# Arreglado en la entrega 2 · C2: si se pierde la respuesta, «Aplicar» vuelve a pagar
@pytest.mark.parametrize("sistema", ["hosteleria", "logistica", "peluquerias"])
def test_una_respuesta_perdida_no_paga_dos_veces(http, a, sistemas, sistema):
    mandar(http, sistema, [ficha(sistema, 1)])
    i = clientes(http, a)[f"{sistema}-1"]["id"]
    sistemas.modo[sistema] = "pierde_respuesta"
    cobrar(http, a, i)
    exigir(len(sistemas.pagos) == 1, "el sistema tenía que haber aplicado el pago")
    sistemas.modo[sistema] = "normal"
    http.post(f"/api/central/cobros/{i}/aplicar", headers=a)
    assert len(sistemas.pagos) == 1


# Arreglado en la entrega 2 · N3: el segundo cobro pendiente tapa al primero
def test_dos_cobros_sin_aplicar_se_recuerdan_los_dos(http, a, sistemas):
    mandar(http, "talleres", [ficha("talleres", 1)])
    i = clientes(http, a)["talleres-1"]["id"]
    sistemas.modo["talleres"] = "caido"
    cobrar(http, a, i, 30)
    cobrar(http, a, i, 90, cuotas=3)
    fila = next(c for c in http.get("/api/central/cobros/todos", headers=a).get_json()["clientes"] if c["id"] == i)
    assert [p["importe_cents"] for p in fila["pagos"]] == [3000, 9000]


# Arreglado en la entrega 1 · N6: paga, no se reactiva y nadie avisa
def test_si_paga_y_no_se_puede_reactivar_te_enteras(http, a, sistemas, telegram, monkeypatch):
    mandar(http, "parking", [ficha("parking", 1)])
    i = clientes(http, a)["parking-1"]["id"]
    with http.application.app_context():
        l = db.session.get(LocalCliente, i)
        l.estado, l.suspendido_por_impago = "suspendido", True
        db.session.commit()
    from app.routes import central_extra
    monkeypatch.setattr(central_extra, "ordenar_estado_al_sistema", lambda *x, **k: (False, "caído"))
    telegram.clear()
    exigir(cobrar(http, a, i)["sistema_actualizado"] is True)
    exigir(clientes(http, a)["parking-1"]["estado"] == "suspendido")
    assert telegram


# Arreglado en la entrega 2 · I9: pide la doceava parte de una cuota anual
def test_la_cuota_anual_se_pide_entera(http, a):
    vence = (date.today() + timedelta(days=3)).isoformat()
    mandar(http, "finanzas", [ficha("finanzas", 1, dias=3, renueva=vence, uso={"cuota_cents": 36000, "periodo": "anual"})])
    filas = http.get("/api/central/cobros", headers=a).get_json()
    exigir(len(filas) == 1)
    assert filas[0]["importe_cents"] == 36000


# ---------- Datos de los sistemas y suspensiones (entrega 1) ----------

TRES = [ficha("parking", n) for n in (1, 2, 3)]


# Arreglado en la entrega 1 · C3: una lista vacía da de baja a todos
def test_una_lista_vacia_no_da_de_baja_a_nadie(http, a):
    mandar(http, "parking", TRES)
    enviar(http, "parking", [])
    assert [c["estado"] for c in clientes(http, a).values()] == ["activo"] * 3


# Arreglado en la entrega 1 · N2: un cliente que llega sin nombre pasa a baja
def test_un_cliente_sin_nombre_no_pasa_a_baja(http, a):
    mandar(http, "parking", TRES)
    enviar(http, "parking", [{**TRES[0], "nombre": ""}, *TRES[1:]])
    assert clientes(http, a)["parking-1"]["estado"] == "activo"


# Arreglado en la entrega 1 · N2: un dato que no llega borra el que había
def test_un_dato_que_no_llega_no_borra_el_anterior(http, a):
    mandar(http, "parking", TRES)
    exigir(clientes(http, a)["parking-1"]["ingreso_mes_cents"] == 3000)
    enviar(http, "parking", [{**TRES[0], "uso": None}, *TRES[1:]])
    assert clientes(http, a)["parking-1"]["ingreso_mes_cents"] == 3000


# Arreglado en la entrega 1 · I7: las visitas largas se cortan a mitad y no se pueden leer
def test_muchas_visitas_se_guardan_legibles(http, a):
    visitas = [{"date": f"2026-{1 + n // 28 % 12:02d}-{1 + n % 28:02d}", "device": "ordenador", "source": "instagram", "visits": 3} for n in range(3000)]
    exigir(len(json.dumps(visitas)) > 200000, "hacen falta más visitas para llegar al límite")
    mandar(http, "parking", [ficha("parking", 1, visitas=visitas)])
    with http.application.app_context():
        guardado = LocalCliente.query.one().visitas_json
    try:
        json.loads(guardado)
        legible = True
    except ValueError:
        legible = False
    assert legible


# Arreglado en la entrega 1 · N1: una fecha mala corta a todos los clientes de golpe
def test_no_hay_cortes_masivos(http, a, sistemas):
    vieja = (date.today() - timedelta(days=200)).isoformat()
    mandar(http, "peluquerias", [ficha("peluquerias", n, renueva=vieja, renovacion_vencida=True) for n in range(25)])
    exigir(http.post("/api/central/impagos/config", json={"activo": True, "dias": 10, "aviso_dias": 0}, headers=a).status_code == 200)
    from app.routes.central_extra import tarea_diaria_impagos
    with http.application.app_context():
        tarea_diaria_impagos()
    assert sum(1 for _, orden, d in sistemas.ordenes if orden == "estado" and d.get("accion") == "suspender") <= 3


# Arreglado en la entrega 1 · I8: una fecha mal escrita tumba «Cobros»
def test_una_fecha_mala_no_tumba_cobros(http, a):
    mandar(http, "parking", [*TRES[:2], ficha("parking", 3, renueva="31/01/2027")])
    http.application.config["PROPAGATE_EXCEPTIONS"] = False
    try:
        codigos = [http.get(f"/api/central/{r}", headers=a).status_code for r in ("cobros", "cobros/todos")]
    finally:
        http.application.config["PROPAGATE_EXCEPTIONS"] = None
    assert codigos == [200, 200]


# ---------- Documentos y datos a la vista (entrega 3) ----------

@pendiente("3.1", "I4: un presupuesto aceptado se puede rechazar después")
def test_un_presupuesto_aceptado_queda_cerrado(http, a):
    o = orden_de_taller(http, a, presupuesto_importe=100, estado_actual="diagnostico")
    ruta = f"/api/seguimiento/{o['token']}/presupuesto/firmar"
    exigir(http.post(ruta, json={"aceptado": True, "firma_png": PNG, "nombre_firmante": "Uno"}).status_code == 200)
    http.post(ruta, json={"aceptado": False})
    http.post(ruta, json={"aceptado": True, "firma_png": PNG, "nombre_firmante": "Otra persona"})
    with http.application.app_context():
        assert db.session.get(Reparacion, o["id"]).presupuesto_estado == "aceptado"
        assert [f.nombre_firmante for f in Firma.query.filter_by(reparacion_id=o["id"])] == ["Uno"]


# L7, arreglado en la entrega 7.1: una firma que no es una imagen daba error interno
def test_una_firma_falsa_se_rechaza_con_un_mensaje(http, a):
    o = orden_de_taller(http, a, presupuesto_importe=100, estado_actual="diagnostico")
    http.application.config["PROPAGATE_EXCEPTIONS"] = False
    try:
        codigo = http.post(f"/api/seguimiento/{o['token']}/presupuesto/firmar", json={"aceptado": True, "firma_png": "hola"}).status_code
    finally:
        http.application.config["PROPAGATE_EXCEPTIONS"] = None
    assert codigo == 400


@pendiente("3.2", "I5: el mismo cobro se factura dos veces")
def test_un_cobro_solo_se_factura_una_vez(http, a):
    o = orden_de_taller(http, a, cobrado=100)
    exigir(http.post("/api/facturas", json={"reparacion_id": o["id"]}, headers=a).status_code == 201)
    http.post("/api/facturas", json={"reparacion_id": o["id"]}, headers=a)
    assert contar(http, Factura, reparacion_id=o["id"]) == 1


@pendiente("3.2", "I5: la segunda factura vuelve a incluir el anticipo ya facturado")
def test_anticipo_y_resto_son_dos_facturas_sin_repetir_importe(http, a):
    o = orden_de_taller(http, a, cobrado=40)
    exigir(http.post("/api/facturas", json={"reparacion_id": o["id"]}, headers=a).status_code == 201)
    exigir(http.post("/api/finanzas", json={"tipo": "ingreso", "monto": 60, "concepto": "Resto", "reparacion_id": o["id"]}, headers=a).status_code == 201)
    exigir(http.post("/api/facturas", json={"reparacion_id": o["id"]}, headers=a).status_code == 201)
    with http.application.app_context():
        assert sorted(float(f.total) for f in Factura.query.filter_by(reparacion_id=o["id"])) == [40, 60]


@pendiente("3.2", "N8: cobrar y facturar dos veces A LA VEZ (una detrás de otra ya se rechaza)")
def test_cobrar_y_facturar_a_la_vez_no_duplica(http, a, monkeypatch):
    o = orden_de_taller(http, a)
    from app.routes import facturas
    original, cruce = facturas.datos_emisor_incompletos, threading.Barrier(2)

    def esperar_al_otro(negocio):   # justo entre «¿ya hay factura?» y guardar: el peor momento posible
        try:
            cruce.wait(timeout=2)
        except threading.BrokenBarrierError:
            pass   # el otro ya no llega hasta aquí: es lo que se busca
        return original(negocio)
    monkeypatch.setattr(facturas, "datos_emisor_incompletos", esperar_al_otro)
    monkeypatch.setitem(http.application.config, "PROPAGATE_EXCEPTIONS", False)
    salida = []

    def uno():
        r = http.application.test_client().post(f"/api/reparaciones/{o['id']}/cobrar-y-facturar", json={"monto": 50, "metodo_pago": "efectivo", "id_operacion": "OP-PRUEBA-1"}, headers=a)
        salida.append(r.status_code)
    hilos = [threading.Thread(target=uno) for _ in range(2)]
    [h.start() for h in hilos]
    [h.join() for h in hilos]
    exigir(201 in salida, salida)
    assert (contar(http, MovimientoFinanciero, reparacion_id=o["id"]), contar(http, Factura, reparacion_id=o["id"])) == (1, 1)


@pendiente("3.3", "I3: la contraseña WiFi sale en la consulta pública")
def test_la_wifi_no_sale_en_el_seguimiento_publico(http, a):
    o = orden_de_taller(http, a, wifi_ssid="Red-Inventada", wifi_password="clave-wifi-inventada")
    r = http.post("/api/seguimiento/buscar", json={"numero_orden": o["numero"], "identificador": "600000001"})
    exigir(r.status_code == 200)
    assert "clave-wifi-inventada" not in r.get_data(as_text=True)


# ---------- Acceso, registro y privacidad (entregas 4 y 7) ----------

@pendiente("4.2", "N4: cambiar la contraseña no cierra las sesiones abiertas")
def test_cambiar_la_contrasena_cierra_las_sesiones(http, a, monkeypatch):
    exigir(http.get("/api/central/clientes", headers=a).status_code == 200)
    monkeypatch.setitem(http.application.config, "ADMIN_PASSWORD", "Otra-Contrasena-Inventada-2027")
    assert http.get("/api/central/clientes", headers=a).status_code == 401


@pendiente("4.1", "N5: una venta cobrada desaparece sin dejar rastro")
def test_una_venta_cobrada_no_desaparece(http, a):
    mandar(http, "parking", TRES)
    v = cobrar(http, a, clientes(http, a)["parking-1"]["id"])["venta_id"]
    http.delete(f"/api/ventas/{v}", headers=a)
    assert contar(http, Venta, id=v) == 1


@pendiente("7.2", "I7: tras «olvidar» a un cliente quedan sus datos")
def test_olvidar_a_un_cliente_no_deja_restos(http, a):
    o = orden_de_taller(http, a)
    exigir(http.post("/api/propuestas", json={"cliente_nombre": "Cliente Inventado", "cliente_telefono": "600000001", "cliente_email": "uno@example.test",
                                              "lineas": [{"concepto": "Web", "precio": 10}]}, headers=a).status_code == 201)
    exigir(http.post(f"/api/clientes/{o['cliente']}/rgpd/olvidar", json={}, headers=a).status_code == 200)
    with http.application.app_context():
        p, r = Propuesta.query.one(), RegistroRGPD.query.first()
        exigir(r is not None)
        assert not any("Inventado" in str(x) or "600000001" in str(x) or "uno@" in str(x) for x in (p.cliente_nombre, p.cliente_telefono, p.cliente_email, r.nombre_en_el_momento))
