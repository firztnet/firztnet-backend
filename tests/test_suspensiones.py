"""Entrega 1.3: nadie se queda sin servicio por un error, ni de golpe, ni habiendo pagado."""
import threading
from datetime import date, datetime, timedelta

import pytest

from app import db
from app.models import EventoCliente, LocalCliente, Venta
from app.routes import central_extra as ce
from herramientas.datos_inventados import enviar, entrar, ficha

VIEJA = (date.today() - timedelta(days=40)).isoformat()


@pytest.fixture
def a(http):
    return entrar(http)


@pytest.fixture
def conf(http, a):
    def poner(**cambios):
        r = http.post("/api/central/impagos/config", json=cambios, headers=a)
        assert r.status_code == 200, r.get_json()
        return r.get_json()
    poner(modo="proponer", max_dia=3, max_pct=100)
    return poner


def morosos(http, n, sistema="parking", listo=True, **cambios):
    """n clientes que deben 40 días; «listo»: avisados hace 5 y con la deuda vista desde hace 2."""
    assert enviar(http, sistema, [ficha(sistema, k, **{"renueva": VIEJA, "dias": -40, "renovacion_vencida": True, **cambios}) for k in range(1, n + 1)]).status_code == 200
    with http.application.app_context():
        todos = LocalCliente.query.filter_by(sistema=sistema).all()
        for l in todos if listo else []:
            l.deuda_desde, l.aviso_impago, l.aviso_impago_en = date.today() - timedelta(days=2), l.renueva, datetime.utcnow() - timedelta(days=5)
        db.session.commit()
        return [l.id for l in todos]


def tocar(http, i, **cambios):
    with http.application.app_context():
        l = db.session.get(LocalCliente, i)
        for k, v in cambios.items():
            setattr(l, k, v)
        db.session.commit()


def mirar(http, i, campo):
    with http.application.app_context():
        return getattr(db.session.get(LocalCliente, i), campo)


def tarea(http):
    with http.application.app_context():
        return ce.tarea_diaria_impagos()


def suspender(http, a, i, **cuerpo):
    return http.post(f"/api/central/impagos/{i}/suspender", json=cuerpo, headers=a)


def cortes(sistemas):
    return [d["slug"] for _, orden, d in sistemas.ordenes if orden == "estado" and d["accion"] == "suspender"]


def plan(http, a, i):
    return next((c for c in http.get("/api/central/impagos", headers=a).get_json()["clientes"] if c["id"] == i), None)


def test_de_fabrica_esta_apagado_y_con_tus_maximos(http, a, sistemas):
    c = http.get("/api/central/impagos", headers=a).get_json()["config"]
    assert (c["modo"], c["max_dia"], c["max_pct"], c["parado"]) == ("apagado", 3, 10, False)
    (i,) = morosos(http, 1)
    tarea(http)
    assert suspender(http, a, i).status_code == 409 and cortes(sistemas) == []


@pytest.mark.parametrize("guardada,modo", [('{"activo": true, "dias": 12, "aviso_dias": 2}', "proponer"), ('{"activo": false, "dias": 12, "aviso_dias": 2}', "apagado"),
                                           ('{"modo": "automatico"}', "proponer"), ("roto", "apagado"), ("[1]", "apagado"), ('{"modo": "x", "dias": "y"}', "proponer")])
def test_lo_que_ya_tenias_guardado_nunca_suspende_solo(http, a, guardada, modo):
    with http.application.app_context():
        from app.models import ConfiguracionNegocio
        c = ConfiguracionNegocio.query.first() or ConfiguracionNegocio()
        c.impago_json = guardada
        db.session.add(c)
        db.session.commit()
    c = http.get("/api/central/impagos", headers=a).get_json()["config"]
    assert c["modo"] == modo and c["dias"] == (12 if "12" in guardada else 10)


@pytest.mark.parametrize("malo", [{"modo": "automatico"}, {"modo": "ya"}, {"max_dia": 51}, {"max_dia": -1}, {"max_pct": 0}, {"max_pct": 101}, {"dias": 0}, {"dias": "x"}, {"aviso_dias": 30}])
def test_ajustes_que_no_valen(http, a, conf, malo):
    assert http.post("/api/central/impagos/config", json=malo, headers=a).status_code == 400


def test_proponer_no_suspende_a_nadie_y_avisa_una_vez(http, a, conf, sistemas, telegram):
    morosos(http, 2)
    telegram.clear()
    tarea(http)
    tarea(http)
    assert cortes(sistemas) == [] and len(telegram) == 1 and "No se ha suspendido a nadie" in telegram[0]


def test_veinticinco_de_golpe_son_cero_cortes(http, a, conf, sistemas, telegram, monkeypatch):
    """Ni siquiera con el modo automático abierto."""
    monkeypatch.setattr(ce, "AUTOMATICO_LISTO", True)
    conf(modo="automatico", max_pct=10)
    morosos(http, 25)
    telegram.clear()
    assert tarea(http) == [] and cortes(sistemas) == []
    assert "25 suspensiones hoy; el máximo es 3" in telegram[0] and "el máximo es 2" in telegram[0]


def test_el_automatico_dentro_del_maximo_funciona_cuando_se_abra(http, a, conf, sistemas, monkeypatch):
    monkeypatch.setattr(ce, "AUTOMATICO_LISTO", True)
    conf(modo="automatico")
    morosos(http, 3)
    assert len(tarea(http)) == 3 and len(cortes(sistemas)) == 3


def test_confirmar_uno_lo_suspende_y_al_pagar_vuelve(http, a, conf, sistemas):
    (i,) = morosos(http, 1)
    assert suspender(http, a, i).get_json() == {"ok": True, "estado": "suspendido"}
    assert plan(http, a, i)["accion"] == "suspendido"
    r = http.post(f"/api/central/cobros/{i}/registrar", json={"importe": 30}, headers=a)
    assert r.status_code == 201 and r.get_json()["reactivado"] is True and mirar(http, i, "estado") == "activo"


CONDICIONES = {
    "datos viejos": dict(sincronizado=datetime.utcnow() - timedelta(minutes=61)),
    "deuda vista solo hoy": dict(deuda_desde=date.today()),
    "deuda de otra cuota": dict(deuda_renueva="2026-01-01"),
    "sin avisar": dict(aviso_impago_en=None),
    "avisado ayer": dict(aviso_impago_en=datetime.utcnow() - timedelta(days=1)),
    "avisado de otra cuota": dict(aviso_impago="2026-01-01"),
    "pago sin aplicar": dict(pago_sin_aplicar_json='{"importe": 30}'),
    "no suspender nunca": dict(impago_exento=True),
    "dentro del margen": dict(renueva=(date.today() - timedelta(days=5)).isoformat()),
    "fecha mala": dict(renueva="31/01/2027"),
    "sin cuota": dict(uso_json="{}"),
    "en prueba": dict(estado="prueba"),
}


@pytest.mark.parametrize("que", CONDICIONES)
def test_si_falta_una_condicion_no_se_suspende(http, a, conf, sistemas, que):
    (i,) = morosos(http, 1)
    assert plan(http, a, i)["accion"] == "suspender"
    tocar(http, i, **CONDICIONES[que])
    tarea(http)
    r = suspender(http, a, i, pasar_maximo=True)   # ni pidiéndolo por encima del máximo
    assert r.status_code == 409 and r.get_json()["error"] and cortes(sistemas) == [] and mirar(http, i, "estado") != "suspendido"


@pytest.mark.parametrize("dias_desde_vencer,cobrado,se_suspende", [(3, True, False), (-10, True, False), (-11, True, True), (3, False, True)])
def test_un_cobro_apuntado_de_ese_periodo_lo_para(http, a, conf, dias_desde_vencer, cobrado, se_suspende):
    (i,) = morosos(http, 1)
    with http.application.app_context():
        db.session.add(Venta(negocio="firztweb", tipo="sistema", importe=30, cobrado=cobrado, sistema="parking", local_id=i, fecha=date.fromisoformat(VIEJA) + timedelta(days=dias_desde_vencer)))
        db.session.commit()
    assert (suspender(http, a, i).status_code == 200) is se_suspende


def test_en_cuarentena_no_se_suspende_a_nadie(http, a, conf, sistemas):
    ids = morosos(http, 4)
    enviar(http, "parking", [])
    assert "cuarentena" in plan(http, a, ids[0])["motivo_no"]
    assert suspender(http, a, ids[0]).status_code == 409 and cortes(sistemas) == []


def test_si_paga_justo_antes_no_se_corta(http, a, conf, sistemas, monkeypatch):
    """La tarea ya tiene la lista hecha y, mientras suspende al primero, el segundo paga."""
    monkeypatch.setattr(ce, "AUTOMATICO_LISTO", True)
    conf(modo="automatico")
    uno, dos = morosos(http, 2)
    de_verdad = ce.ordenar_estado_al_sistema

    def y_mientras_paga(l, accion, motivo):
        if l.id == uno:
            hilo = threading.Thread(target=tocar, args=(http, dos), kwargs={"renueva": (date.today() + timedelta(days=20)).isoformat()})
            hilo.start()
            hilo.join()
        return de_verdad(l, accion, motivo)
    monkeypatch.setattr(ce, "ordenar_estado_al_sistema", y_mientras_paga)
    tarea(http)
    assert cortes(sistemas) == ["parking-1"] and mirar(http, dos, "estado") == "activo"


def test_si_paga_mientras_se_corta_vuelve_al_momento(http, a, conf, sistemas, monkeypatch):
    (i,) = morosos(http, 1)
    de_verdad = ce.ordenar_estado_al_sistema

    def y_paga(l, accion, motivo):
        r = de_verdad(l, accion, motivo)
        if accion == "suspender":
            hilo = threading.Thread(target=tocar, args=(http, i), kwargs={"renueva": (date.today() + timedelta(days=20)).isoformat()})
            hilo.start()
            hilo.join()
        return r
    monkeypatch.setattr(ce, "ordenar_estado_al_sistema", y_paga)
    r = suspender(http, a, i)
    assert r.status_code == 409 and "se ha reactivado" in r.get_json()["error"] and mirar(http, i, "estado") == "activo"


def test_maximo_al_dia_y_por_sistema(http, a, conf, sistemas):
    conf(max_dia=2)
    ids = morosos(http, 4)
    assert [suspender(http, a, i).status_code for i in ids[:3]] == [200, 200, 409]
    assert len(cortes(sistemas)) == 2
    assert suspender(http, a, ids[2], pasar_maximo=True).status_code == 200   # lo confirmas tú aparte
    conf(max_dia=50, max_pct=10)
    otros = morosos(http, 9, "talleres")
    assert [suspender(http, a, i).status_code for i in otros[:2]] == [200, 409]   # al menos 1 siempre
    conf(max_dia=0)
    assert suspender(http, a, otros[3]).status_code == 409


def test_dos_ordenes_a_la_vez_no_pasan_del_maximo(http, a, conf, sistemas):
    conf(max_dia=2)
    ids = morosos(http, 6)
    sistemas.espera["parking"] = 0.1
    codigos, barrera = [], threading.Barrier(6)

    def uno(i):
        barrera.wait()
        codigos.append(suspender(http.application.test_client(), a, i).status_code)
    hilos = [threading.Thread(target=uno, args=(i,)) for i in ids]
    [h.start() for h in hilos]
    [h.join() for h in hilos]
    assert sorted(codigos) == [200, 200, 409, 409, 409, 409] and len(cortes(sistemas)) == 2


def test_doble_clic_da_una_sola_orden(http, a, conf, sistemas):
    (i,) = morosos(http, 1)
    sistemas.espera["parking"] = 0.2
    hilos = [threading.Thread(target=lambda: suspender(http.application.test_client(), a, i)) for _ in range(4)]
    [h.start() for h in hilos]
    [h.join() for h in hilos]
    assert len(cortes(sistemas)) == 1
    with http.application.app_context():
        assert EventoCliente.query.filter_by(tipo="suspendido").count() == 1


def test_parar_todas(http, a, conf, sistemas):
    (i,) = morosos(http, 1)
    conf(parado=True)
    assert suspender(http, a, i, pasar_maximo=True).status_code == 409
    assert http.post(f"/api/central/suspensiones/{i}", json={"accion": "suspender"}, headers=a).status_code == 409
    assert cortes(sistemas) == []
    tocar(http, i, estado="suspendido")
    assert http.post(f"/api/central/suspensiones/{i}", json={"accion": "reactivar"}, headers=a).status_code == 200   # reactivar sí se puede
    conf(parado=False)
    assert suspender(http, a, i).status_code == 200


def test_parar_a_mitad_de_la_tarea(http, a, conf, sistemas, monkeypatch):
    monkeypatch.setattr(ce, "AUTOMATICO_LISTO", True)
    conf(modo="automatico")
    morosos(http, 3)
    de_verdad = ce.ordenar_estado_al_sistema

    def y_paras(l, accion, motivo):
        hilo = threading.Thread(target=lambda: http.application.test_client().post("/api/central/impagos/config", json={"parado": True}, headers=a))
        hilo.start()
        hilo.join()
        return de_verdad(l, accion, motivo)
    monkeypatch.setattr(ce, "ordenar_estado_al_sistema", y_paras)
    tarea(http)
    assert len(cortes(sistemas)) == 1


def test_solo_cuenta_el_aviso_que_ha_salido(http, a, conf, telegram, monkeypatch):
    (i,) = morosos(http, 1, listo=False)
    telegram.clear()
    tarea(http)   # sin correo configurado: no sale
    tarea(http)
    assert mirar(http, i, "aviso_impago_en") is None and len(telegram) == 1 and "avísale tú" in telegram[0]
    monkeypatch.setattr(ce, "_correo", lambda *x: True)
    tarea(http)
    assert mirar(http, i, "aviso_impago_por") == "correo" and plan(http, a, i)["avisado"] is True
    assert plan(http, a, i)["suspende_el"] == (date.today() + timedelta(days=3)).isoformat()


def test_apuntar_que_le_has_avisado_tu(http, a, conf):
    (i,) = morosos(http, 1, listo=False)
    c = next(x for x in http.post(f"/api/central/impagos/{i}/avisado", json={}, headers=a).get_json()["clientes"] if x["id"] == i)
    assert c["avisado"] and c["accion"] == "esperar" and mirar(http, i, "aviso_impago_por") == "a mano"
    tocar(http, i, renueva=(date.today() + timedelta(days=3)).isoformat())
    assert http.post(f"/api/central/impagos/{i}/avisado", json={}, headers=a).status_code == 400


def test_la_deuda_se_confirma_en_dos_dias_distintos(http, a, conf, monkeypatch):
    from app import listas
    hoy = date.today()
    (i,) = morosos(http, 1, listo=False)
    assert mirar(http, i, "deuda_desde") == hoy
    monkeypatch.setattr(listas, "hoy_madrid", lambda: hoy + timedelta(days=1))
    morosos(http, 1, listo=False)
    assert mirar(http, i, "deuda_desde") == hoy   # no se reinicia con cada lista
    morosos(http, 1, listo=False, renueva=(hoy + timedelta(days=30)).isoformat())
    assert mirar(http, i, "deuda_desde") is None


def test_una_reactivacion_que_falla_se_repite_hasta_lograrla(http, a, conf, sistemas, telegram):
    (i,) = morosos(http, 1)
    assert suspender(http, a, i).status_code == 200
    sistemas.modo["parking"] = "caido"
    tocar(http, i, renueva=(date.today() + timedelta(days=20)).isoformat())
    telegram.clear()
    with http.application.app_context():
        ce.reactivar_tras_pago(db.session.get(LocalCliente, i))
        ce.reintentar_reactivaciones()
    assert mirar(http, i, "estado") == "suspendido" and len(telegram) == 1 and plan(http, a, i)["reactivacion_pendiente"] is True
    sistemas.modo["parking"] = "normal"
    with http.application.app_context():
        ce.reintentar_reactivaciones()
        ce.reintentar_reactivaciones()
    assert mirar(http, i, "estado") == "activo" and len(telegram) == 2 and "ya está reactivado" in telegram[1]


def test_si_se_pierde_la_respuesta_consta_y_al_pagar_vuelve(http, a, conf, sistemas):
    (i,) = morosos(http, 1)
    sistemas.modo["parking"] = "pierde_respuesta"
    assert suspender(http, a, i).status_code == 409 and len(cortes(sistemas)) == 1
    sistemas.modo["parking"] = "normal"
    enviar(http, "parking", [ficha("parking", 1, renueva=VIEJA, estado="suspendido", dias=None)])
    enviar(http, "parking", [ficha("parking", 1, estado="suspendido", dias=None)])   # paga
    with http.application.app_context():
        ce.reintentar_reactivaciones()
    assert mirar(http, i, "estado") == "activo"


def test_lo_que_suspendes_a_mano_no_se_reactiva_solo(http, a, conf, sistemas):
    enviar(http, "parking", [ficha("parking", 1)])
    i = http.get("/api/central/clientes", headers=a).get_json()[0]["id"]
    assert http.post(f"/api/central/suspensiones/{i}", json={"accion": "suspender", "motivo": "Otro"}, headers=a).status_code == 200
    with http.application.app_context():
        ce.reintentar_reactivaciones()
    assert mirar(http, i, "estado") == "suspendido"


def test_piden_sesion(http, a, conf, sistemas):
    (i,) = morosos(http, 1)
    for ruta in (f"{i}/suspender", f"{i}/avisado", "config"):
        assert http.post(f"/api/central/impagos/{ruta}", json={}).status_code == 401
    assert cortes(sistemas) == []


def test_el_panel_anterior_sigue_valiendo(http, a, conf):
    """Mientras no se publica el panel nuevo, el antiguo devuelve toda la configuración con «activo» cambiado."""
    c = conf(modo="apagado")["config"]
    c = http.post("/api/central/impagos/config", json={**c, "activo": True}, headers=a).get_json()["config"]
    assert c["modo"] == "proponer"
    c = http.post("/api/central/impagos/config", json={**c, "activo": False}, headers=a).get_json()["config"]
    assert c["modo"] == "apagado" and c["max_dia"] == 3
