"""Las reglas de una reparación: por dónde pasa, cómo se entrega, qué queda cerrado y cómo se cuenta."""
import threading
from datetime import datetime, timedelta

import pytest

from app import db
from app.models import Reparacion, SesionTrabajo
from herramientas.datos_inventados import entrar


@pytest.fixture
def a(http):
    with http.application.app_context():  # las pruebas miran también la base
        yield entrar(http)


class Orden:
    def __init__(self, http, a, pasos=0, precio=None, **datos):
        self.http, self.a = http, a
        c = http.post("/api/clientes", headers=a, json={"nombre": "Ana Inventada", "telefono": "600000000"}).get_json()
        self.cliente = c["id"]
        r = http.post("/api/reparaciones", headers=a, json={"cliente_id": c["id"], "equipo": "Portátil inventado", "accesorios_entregados": "Cargador", **datos})
        self.id = r.get_json()["id"]
        if precio is not None:
            self.post("presupuesto", importe=precio)
            self.post("presupuesto/de-palabra", aceptado=True)
        camino = ["contratado", "en_proceso", "completado"] if datos.get("tipo_trabajo") == "domicilio" else ["recibido", "diagnostico", "reparacion", "listo"]
        for e in camino[1:pasos + 1]:
            if self.ver()["estado_actual"] != e:
                assert self.estado(e).status_code == 200, e

    def post(self, ruta, **d):
        return self.http.post(f"/api/reparaciones/{self.id}/{ruta}", headers=self.a, json=d)

    def estado(self, e, **d):
        return self.http.patch(f"/api/reparaciones/{self.id}/estado", headers=self.a, json={"estado": e, **d})

    def editar(self, **d):
        return self.http.patch(f"/api/reparaciones/{self.id}", headers=self.a, json=d)

    def cobrar(self, importe, tipo="ingreso"):
        r = self.http.post("/api/finanzas", headers=self.a, json={"reparacion_id": self.id, "tipo": tipo, "monto": importe, "metodo_pago": "efectivo"})
        assert r.status_code == 201
        return r.get_json()["id"]

    def ver(self):
        return self.http.get(f"/api/reparaciones/{self.id}", headers=self.a).get_json()

    def entregada(self, importe=80):
        self.cobrar(importe)
        assert self.estado("entregado").status_code == 200
        return self


@pytest.fixture
def orden(http, a):
    return lambda *p, **d: Orden(http, a, *p, **d)


def leer(http, a, ruta):
    return http.get(f"/api/{ruta}", headers=a).get_json()


# ---------- Pasos ----------

def test_el_camino_normal_en_taller_y_a_domicilio(orden):
    o = orden(3, 80)
    o.cobrar(80)
    d = o.estado("entregado").get_json()
    assert (d["resultado"], d["cerrada"], d["pago"]["estado"]) == ("reparado", True, "pagado") and d["fecha_fin_garantia"]
    s = orden(2, tipo_trabajo="domicilio").ver()
    assert (s["estado_actual"], s["resultado"], s["pago"]["estado"]) == ("completado", "reparado", "pendiente")


@pytest.mark.parametrize("nuevo", ["listo", "reparacion", "entregado", "completado", "contratado", "inventado"])
def test_no_se_saltan_pasos(orden, nuevo):
    o = orden()
    assert o.estado(nuevo).status_code in (400, 409)
    assert o.ver()["estado_actual"] == "recibido"


def test_se_puede_volver_un_paso_atras(orden):
    o = orden(3)
    assert o.ver()["fecha_listo"]
    d = o.estado("reparacion").get_json()
    assert d["estado_actual"] == "reparacion" and not d["fecha_listo"]
    assert o.estado("recibido").status_code == 409


def test_al_volver_atras_no_se_prepara_el_mensaje_al_cliente(http, a, orden):
    http.post("/api/plantillas", headers=a, json={"nombre": "Prueba", "texto": "Hola {cliente}", "estado_disparador": "diagnostico"})
    o = orden()
    assert o.estado("diagnostico").get_json()["avisos"]
    o.estado("reparacion")
    assert "avisos" not in o.estado("diagnostico").get_json()


# ---------- Entregar ----------

def test_entregar_dos_veces_no_alarga_la_garantia(orden):
    o = orden(3, 80).entregada()
    r = db.session.get(Reparacion, o.id)
    r.fecha_entrega -= timedelta(days=60)
    r.fecha_fin_garantia -= timedelta(days=60)
    db.session.commit()
    antes = o.ver()
    assert o.estado("entregado").status_code == 200
    assert {k: o.ver()[k] for k in ("fecha_entrega", "fecha_fin_garantia")} == {k: antes[k] for k in ("fecha_entrega", "fecha_fin_garantia")}


def test_ocho_entregas_a_la_vez_son_una(http, orden):
    o = orden(3, 80)
    o.cobrar(80)
    salidas = []
    hilos = [threading.Thread(target=lambda: salidas.append(http.application.test_client().patch(
        f"/api/reparaciones/{o.id}/estado", headers=o.a, json={"estado": "entregado"}).get_json())) for _ in range(8)]
    [h.start() for h in hilos]
    [h.join() for h in hilos]
    assert len(salidas) == 8 and len({s["fecha_fin_garantia"] for s in salidas}) == 1


def test_sin_cobro_pide_decir_como_queda(orden):
    o = orden(3, 80)
    r = o.estado("entregado")
    assert r.status_code == 400 and r.get_json()["error"] == "sin_pago"
    assert o.estado("entregado", cobro="sin_cargo").status_code == 400
    assert o.estado("entregado", cobro="lo que sea").status_code == 400
    d = o.estado("entregado", cobro="sin_cargo", sin_cargo="cortesia").get_json()
    assert d["estado_actual"] == "entregado" and d["pago"]["estado"] == "sin_cargo" and d["pago"]["motivo"] == "cortesía"


def test_pendiente_de_pago_se_cobra_despues(http, a, orden):
    o = orden(3, 80)
    o.cobrar(30)
    assert o.estado("entregado").get_json()["error"] == "pago_parcial"
    assert o.estado("entregado", cobro="pendiente").get_json()["pago"]["falta"] == 50
    resumen = leer(http, a, f"clientes/{o.cliente}")["resumen"]
    assert [x["id"] for x in resumen["sin_cobrar"]] == [o.id]
    taller = next(c for c in leer(http, a, "central/clientes-taller") if c["id"] == o.cliente)
    assert (taller["estado"], taller["pendiente"]) == ("cobrar", 50)
    o.cobrar(50)
    assert o.ver()["pago"]["estado"] == "pagado"
    assert leer(http, a, f"clientes/{o.cliente}")["resumen"]["sin_cobrar"] == []


def test_pendiente_sin_presupuesto_pide_el_importe(orden):
    o = orden(3)
    assert o.estado("entregado", cobro="pendiente").get_json()["error"] == "falta_importe"
    assert o.estado("entregado", cobro="pendiente", importe="-5").status_code == 400
    assert o.estado("entregado", cobro="pendiente", importe="45,50").get_json()["pago"]["falta"] == 45.5


def test_el_panel_anterior_sigue_pudiendo_entregar(orden):
    o = orden(3, 80)
    o.cobrar(30)
    assert o.estado("entregado", confirmar_pago_parcial=True).status_code == 200


def test_anular_el_cobro_lo_vuelve_a_dejar_pendiente(http, a, orden):
    o = orden(3, 80)
    m = o.cobrar(80)
    o.estado("entregado")
    assert http.post(f"/api/finanzas/{m}/anular", headers=a, json={"motivo": "error"}).status_code == 201
    assert o.ver()["pago"] == {"estado": "pendiente", "total": 80, "cobrado": 0, "falta": 80, "motivo": None}


def test_un_servicio_ya_completado_se_puede_dejar_sin_cargo(orden):
    o = orden(2, tipo_trabajo="domicilio")
    assert o.post("sin-cargo", sin_cargo="nada").status_code == 400
    assert o.post("sin-cargo", sin_cargo="garantia").get_json()["pago"]["estado"] == "sin_cargo"
    assert orden(1).post("sin-cargo", sin_cargo="garantia").status_code == 409


# ---------- Sin reparar ----------

def test_sin_arreglo_se_recoge_sin_cobrar(http, a, orden):
    o = orden(2, 120)
    assert o.estado("no_reparable").status_code == 400
    d = o.estado("no_reparable", motivo="Placa quemada").get_json()
    assert (d["resultado"], d["cerrada"]) == ("sin_arreglo", False) and d["fecha_listo"]
    taller = next(c for c in leer(http, a, "central/clientes-taller") if c["id"] == o.cliente)
    assert taller["estado"] == "listo" and "sin reparar" in taller["detalle"]
    d = o.estado("entregado").get_json()
    assert d["estado_actual"] == "entregado" and d["pago"]["estado"] == "sin_cargo" and not d["fecha_fin_garantia"]
    assert d["motivo_no_reparable"] == "Placa quemada"


def test_sin_arreglo_con_diagnostico_cobrado_o_pendiente(orden):
    o = orden(1)
    o.estado("no_reparable", motivo="Sin piezas")
    o.cobrar(15)
    assert o.estado("entregado").get_json()["pago"] == {"estado": "pagado", "total": 0, "cobrado": 15, "falta": 0, "motivo": None}
    p = orden(1)
    p.estado("no_reparable", motivo="Sin piezas")
    assert p.estado("entregado", cobro="pendiente", importe=15).get_json()["pago"]["falta"] == 15


def test_se_puede_volver_a_abrir_lo_que_no_tenia_arreglo(orden):
    o = orden(2)
    o.estado("no_reparable", motivo="Sin piezas")
    assert o.estado("listo").status_code == 409
    d = o.estado("diagnostico").get_json()
    assert d["resultado"] is None and d["motivo_no_reparable"] is None and d["fecha_listo"] is None
    assert o.ver()["historial"][0]["antes"] == {"Motivo": "Sin piezas"}


# ---------- Presupuesto ----------

def rechazar(http, o):
    return http.post(f"/api/seguimiento/{o.ver()['token_seguimiento']}/presupuesto/firmar", json={"aceptado": False})


def test_si_el_cliente_dice_que_no_pasa_a_recoger_sin_reparar(http, orden, telegram):
    o = orden(1)
    o.post("presupuesto", importe=90)
    publico = rechazar(http, o).get_json()
    assert publico["resultado"] == "rechazado" and "recogerlo" in publico["estado_label"]
    assert o.ver()["estado_actual"] == "no_reparable"
    assert o.estado("entregado").get_json()["pago"]["estado"] == "sin_cargo"
    o2 = orden(1)
    o2.post("presupuesto", importe=90)
    rechazar(http, o2)
    o2.post("presupuesto", importe=60)  # otro precio
    assert (o2.ver()["estado_actual"], o2.ver()["presupuesto_estado"]) == ("diagnostico", "pendiente")


def test_si_cambia_de_idea_de_palabra_sigue_adelante(http, orden, telegram):
    o = orden(1)
    o.post("presupuesto", importe=90)
    rechazar(http, o)
    d = o.post("presupuesto/de-palabra", aceptado=True).get_json()
    assert (d["estado_actual"], d["presupuesto_estado"], d["resultado"]) == ("reparacion", "aceptado", None)
    assert "de palabra" in o.ver()["historial"][0]["texto"]


def test_rechazado_con_el_trabajo_empezado_no_lo_mueve_solo(http, orden, telegram):
    o = orden(2)
    o.post("presupuesto", importe=90)
    rechazar(http, o)
    assert o.ver()["estado_actual"] == "reparacion"


def test_sin_contestar_avisa_antes_de_empezar(orden):
    o = orden(1)
    o.post("presupuesto", importe=90)
    r = o.estado("reparacion")
    assert r.status_code == 409 and r.get_json()["error"] == "presupuesto_sin_contestar"
    assert o.estado("reparacion", sin_contestar=True).status_code == 200


def test_aceptado_de_palabra_no_lleva_la_firma_de_la_version_anterior(http, a, orden):
    from app.models import Firma
    from app.presupuestos_firmados import firma_vigente
    o = orden(1)
    o.post("presupuesto", importe=90)
    r = db.session.get(Reparacion, o.id)
    r.presupuesto_estado = "aceptado"  # firmado antes de guardar las versiones
    db.session.add(Firma(reparacion_id=o.id, tipo="presupuesto", nombre_archivo="antigua.png"))
    db.session.commit()
    assert firma_vigente(r)
    o.post("presupuesto", importe=120)
    o.post("presupuesto/de-palabra", aceptado=True)
    db.session.expire_all()
    assert firma_vigente(db.session.get(Reparacion, o.id)) is None


# ---------- Cerrada ----------

def test_lo_entregado_queda_cerrado(http, a, orden):
    import io
    o = orden(3, 80).entregada()
    pieza = http.post("/api/repuestos", headers=a, json={"nombre": "Pantalla", "stock_actual": 5}).get_json()["id"]
    assert o.estado("recibido").status_code == 409
    assert o.estado("no_reparable", motivo="x").status_code == 409
    assert o.post("presupuesto", importe=10).status_code == 409
    assert o.post("presupuesto/de-palabra", aceptado=False).status_code == 409
    assert o.post("repuestos", repuesto_id=pieza, cantidad=1).status_code == 409
    assert o.post("sesiones/iniciar").status_code == 409
    foto = http.post(f"/api/reparaciones/{o.id}/fotos", headers=a, data={"foto": (io.BytesIO(b"\xff\xd8\xff\xe0" + b"0" * 50), "f.jpg")})
    assert foto.status_code == 409
    assert o.editar(accesorios_entregados="Nada").status_code == 400
    d = o.ver()
    assert (d["accesorios_entregados"], d["presupuesto_importe"], d["estado_actual"]) == ("Cargador", 80, "entregado")


def test_corregir_un_dato_guarda_lo_que_ponia(orden):
    o = orden(3, 80).entregada()
    assert o.editar(accesorios_entregados="Cargador y funda", motivo="Faltaba la funda").status_code == 200
    h = o.ver()["historial"][0]
    assert h["antes"] == {"Accesorios": "Cargador"} and h["motivo"] == "Faltaba la funda"
    assert o.editar(accesorios_entregados="Cargador y funda").status_code == 200  # nada cambia: nada que explicar
    assert len([x for x in o.ver()["historial"] if x["que"] == "corregir"]) == 1


def test_con_la_orden_entregada_siguen_las_notas(orden):
    o = orden(3, 80).entregada()
    assert o.post("notas", texto="  ").status_code == 400
    assert o.post("notas", texto="Llamó para dar las gracias").get_json()[0]["texto"] == "Llamó para dar las gracias"


def test_deshacer_la_entrega_pide_motivo_y_la_devuelve_a_su_sitio(orden):
    o = orden(3, 80).entregada()
    assert o.post("deshacer-entrega").status_code == 400
    d = o.post("deshacer-entrega", motivo="Me equivoqué de orden").get_json()
    assert d["estado_actual"] == "listo" and not d["fecha_entrega"] and not d["fecha_fin_garantia"] and d["pago"]["cobrado"] == 80
    assert o.ver()["historial"][0]["antes"]["Entregado el"]
    assert o.post("deshacer-entrega", motivo="otra vez").status_code == 409
    s = orden(1)
    s.estado("no_reparable", motivo="Placa")
    s.estado("entregado")
    d = s.post("deshacer-entrega", motivo="Aún está aquí").get_json()
    assert (d["estado_actual"], d["resultado"], d["motivo_no_reparable"]) == ("no_reparable", "sin_arreglo", "Placa")


# ---------- Garantía ----------

def test_vuelve_por_garantia_con_una_orden_nueva(orden):
    o = orden(3, 80).entregada()
    antes = o.ver()
    assert o.post("garantia").status_code == 400
    r = o.post("garantia", problema="Se apaga otra vez")
    n = r.get_json()
    assert r.status_code == 201 and n["garantia_de_id"] == o.id and n["estado_actual"] == "recibido" and n["equipo"] == "Portátil inventado"
    assert o.post("garantia", problema="Se apaga otra vez").get_json()["id"] == n["id"]  # pulsar dos veces
    ahora = o.ver()
    assert ahora["garantias"] == [{"id": n["id"], "numero_orden": n["numero_orden"], "estado_actual": "recibido"}]
    assert {k: ahora[k] for k in ("estado_actual", "fecha_entrega", "fecha_fin_garantia")} == {k: antes[k] for k in ("estado_actual", "fecha_entrega", "fecha_fin_garantia")}
    assert o.post("deshacer-entrega", motivo="x").status_code == 409


def test_garantia_terminada_o_sin_reparar(orden):
    o = orden(3, 80).entregada()
    db.session.get(Reparacion, o.id).fecha_fin_garantia = datetime.utcnow() - timedelta(days=1)
    db.session.commit()
    assert o.post("garantia", problema="Falla").get_json()["error"] == "garantia_terminada"
    assert o.post("garantia", problema="Falla", confirmar=True).status_code == 201
    s = orden(1)
    s.estado("no_reparable", motivo="Placa")
    s.estado("entregado")
    assert s.post("garantia", problema="Falla", confirmar=True).status_code == 409


# ---------- Reloj, piezas e informes ----------

def test_terminar_para_el_reloj(orden):
    o = orden(1, tipo_trabajo="domicilio")
    o.post("sesiones/iniciar")
    o.estado("completado")
    assert SesionTrabajo.query.filter_by(reparacion_id=o.id, fin=None).count() == 0


@pytest.mark.parametrize("cantidad", [-2, 0, "nada", None])
def test_las_piezas_de_una_en_adelante(http, a, orden, cantidad):
    pieza = http.post("/api/repuestos", headers=a, json={"nombre": "Pantalla", "stock_actual": 5}).get_json()["id"]
    assert orden(2).post("repuestos", repuesto_id=pieza, cantidad=cantidad).status_code == 400
    assert next(p for p in leer(http, a, "repuestos") if p["id"] == pieza)["stock_actual"] == 5


def test_los_informes_cuentan_cada_cosa_en_su_sitio(http, a, orden):
    antes, mes = leer(http, a, "reportes/contador"), leer(http, a, "reportes/mensual")
    orden(3, 80, tecnico="Leo").entregada()
    orden(1)
    espera = orden(1)
    espera.estado("no_reparable", motivo="Placa")
    for como in ("sin_arreglo", "rechazado"):
        o = orden(1, tecnico="Leo")
        o.estado("no_reparable", motivo="x", resultado=como)
        o.estado("entregado")
    d = {k: v - antes[k] for k, v in leer(http, a, "reportes/contador").items()}
    assert d == {"total": 5, "en_curso": 2, "por_recoger": 1, "entregadas": 1, "no_reparables": 1, "rechazadas": 1}
    m = leer(http, a, "reportes/mensual")
    assert [m[k] - mes[k] for k in ("reparaciones_entregadas", "reparaciones_no_reparables", "reparaciones_rechazadas")] == [1, 2, 1]
    assert next(t for t in leer(http, a, "reportes/rendimiento") if t["tecnico"] == "Leo")["completados"] == 1


def test_la_rentabilidad_resta_los_gastos(http, a, orden):
    o = orden(3, 80, categoria="prueba_gastos")
    o.cobrar(30, "gasto")
    o.entregada()
    g = next(x for x in leer(http, a, "reportes/rentabilidad") if x["categoria"] == "prueba_gastos")
    assert (g["ingresos"], g["gastos"], g["margen"]) == (80, 30, 50)


def test_sin_reparar_y_sin_recoger_tambien_avisa(http, a, orden):
    o = orden(1)
    o.estado("no_reparable", motivo="Placa")
    db.session.get(Reparacion, o.id).fecha_listo = datetime.utcnow() - timedelta(days=40)
    db.session.commit()
    aviso = next(x for x in leer(http, a, "reportes/abandonados?dias=30") if x["id"] == o.id)
    assert "sin reparar" in aviso["mensaje_sugerido"]


def test_las_ordenes_antiguas_se_entienden_sin_tocarlas(http, a, orden):
    o = orden()
    for estado, motivo, garantia, esperado in (("entregado", None, True, "reparado"), ("entregado", "Placa", False, "sin_arreglo"), ("no_reparable", "Placa", False, "sin_arreglo"),
                                               ("completado", None, True, "reparado"), ("diagnostico", None, False, None)):
        r = db.session.get(Reparacion, o.id)
        r.estado_actual, r.motivo_no_reparable, r.resultado = estado, motivo, None
        r.fecha_fin_garantia = datetime.utcnow() if garantia else None
        db.session.commit()
        assert o.ver()["resultado"] == esperado
        assert db.session.get(Reparacion, o.id).resultado is None


def test_los_papeles_de_lo_devuelto_sin_reparar(http, a, orden):
    o = orden(1)
    o.estado("no_reparable", motivo="Placa", resultado="rechazado")
    for tipo in ("no_reparable", "entrega"):
        c = http.post("/api/comprobantes", headers=a, json={"reparacion_id": o.id, "tipo": tipo}).get_json()
        assert http.get(f"/api/comprobantes/{c['id']}/pdf", headers=a).data[:4] == b"%PDF"
        assert "reparado%20y%20listo" not in (c.get("enlace_whatsapp") or "")


def test_olvidar_al_cliente_borra_las_notas(http, a, orden):
    o = orden(3, 80).entregada()
    o.post("notas", texto="Vive en la calle tal")
    ruta = next(str(x) for x in http.application.url_map.iter_rules() if "olvid" in str(x))
    http.post(ruta.replace("<int:cliente_id>", str(o.cliente)), headers=a, json={"motivo": "lo pide"})
    db.session.expire_all()
    assert db.session.get(Reparacion, o.id).historial is None
