"""Entrega 4: registro de operaciones, sesiones, código de 6 cifras y acciones que lo piden otra vez. Todo inventado."""
import base64
import json
import sqlite3
import threading
import time

import pytest
from sqlalchemy import text

from app import acceso, auditoria, db
from app.auth import PELIGROSAS
from app.models import Auditoria, SesionAcceso, Venta
from herramientas.datos_inventados import entrar
from herramientas.entorno import CONTRASENA, USUARIO


@pytest.fixture
def a(http):
    return entrar(http)


@pytest.fixture
def app(http):
    return http.application


def login(http, **mas):
    return http.post("/api/auth/login", json={"username": USUARIO, "password": CONTRASENA, **mas})


def cabecera(r):
    return {"Authorization": "Bearer " + r.get_json()["token"]}


def codigo(secreto, mover=0):
    return acceso._codigo(base64.b32decode(secreto), int(time.time()) // 30 + mover)


def olvidar_usado(app):
    """Como si hubieran pasado 30 segundos."""
    with app.app_context():
        acceso._datos().codigo_ultimo = None
        db.session.commit()


def activar(http, a, app):
    s = http.post("/api/auth/codigo/preparar", json={"clave": CONTRASENA}, headers=a).get_json()
    r = http.post("/api/auth/codigo/activar", json={"codigo": codigo(s["secreto"])}, headers=a)
    assert r.status_code == 200
    olvidar_usado(app)
    return s["secreto"], r.get_json()["recuperacion"]


def quitar_lo_reciente(app):
    with app.app_context():
        SesionAcceso.query.update({"codigo_en": None})
        db.session.commit()


def apuntes(app):
    with app.app_context():
        return [(f.accion, f.resultado, f.sobre, json.loads(f.cambios or "{}"), f.quien) for f in Auditoria.query.order_by(Auditoria.id)]


def nueva_venta(http, a, **mas):
    return http.post("/api/ventas", json={"tipo": "web", "cliente_nombre": "Ana Secreta", "importe": 100, "cobrado": True, **mas}, headers=a).get_json()["id"]


# ---------- Registro ----------

def test_cada_cambio_deja_quien_que_antes_y_despues(http, a, app):
    v = nueva_venta(http, a)
    http.patch(f"/api/ventas/{v}", json={"importe": 80}, headers=a)
    todo = apuntes(app)
    assert ("entrar", "aceptado") in [x[:2] for x in todo]
    assert any(x[0] == "crear" and x[2] == f"ventas {v}" and x[3]["importe"] == [None, 100.0] and x[4] == USUARIO for x in todo)
    assert any(x[0] == "cambiar" and x[2] == f"ventas {v}" and x[3]["importe"] == [100.0, 80.0] for x in todo)
    assert ("ventas.actualizar_venta", "200", f"venta_id={v}") in [x[:3] for x in todo]
    vistos = http.get("/api/auditoria", headers=a).get_json()["apuntes"]
    assert vistos[0]["id"] > vistos[-1]["id"] and vistos[0]["fecha"].endswith("+00:00")
    assert http.get("/api/auditoria").status_code == 401


def test_el_registro_no_guarda_secretos_ni_datos_personales(http, a, app):
    nueva_venta(http, a, descripcion="nota privada")
    secreto, recuperacion = activar(http, a, app)
    http.post("/api/auth/clave", json={"actual": CONTRASENA, "nueva": "Otra-Clave-Inventada-99"}, headers=a)
    with app.app_context():
        todo = json.dumps([list(f) for f in db.session.execute(text("SELECT * FROM auditoria"))], ensure_ascii=False)
        guardado = json.dumps([list(f) for t in ("acceso", "codigos_recuperacion", "sesiones_acceso") for f in db.session.execute(text(f"SELECT * FROM {t}"))])
    for malo in (CONTRASENA, "Otra-Clave-Inventada-99", secreto, recuperacion[0], recuperacion[0].replace("-", ""), a["Authorization"][7:], "Ana Secreta", "nota privada"):
        assert malo not in todo and malo not in guardado


def test_si_la_operacion_se_deshace_su_apunte_tambien(http, a, app):
    with app.app_context():
        antes = Auditoria.query.count()
        from flask import g
        with app.test_request_context("/api/ventas", method="POST"):
            g.sesion, g.peticion = {"id": 1, "usuario": "x"}, "p"
            db.session.add(Venta(negocio="firztweb", tipo="web", cliente_nombre="x", importe=1))
            db.session.flush()
            assert Auditoria.query.count() == antes + 1
            db.session.rollback()
        assert Auditoria.query.count() == antes


def test_lo_rutinario_de_los_sistemas_no_llena_el_registro(http, a, app):
    from herramientas.datos_inventados import enviar, ficha
    enviar(http, "parking", [ficha("parking", 1)])  # el alta de un cliente sí queda
    antes = len(apuntes(app))
    enviar(http, "parking", [ficha("parking", 1)])
    enviar(http, "parking", [ficha("parking", 1)])
    assert len(apuntes(app)) == antes


def test_el_registro_no_se_puede_editar_ni_borrar_y_se_nota_si_alguien_lo_hace(http, a, app, carpeta):
    nueva_venta(http, a)
    assert http.get("/api/auditoria/comprobar", headers=a).get_json()["bien"] is True
    con = sqlite3.connect(carpeta / "central.db")
    try:
        for orden in ("UPDATE auditoria SET quien = 'otro' WHERE id = 2", "DELETE FROM auditoria WHERE id = 2"):
            with pytest.raises(sqlite3.DatabaseError):
                con.execute(orden)
        con.rollback()
        con.execute("DROP TRIGGER auditoria_no_editar")
        con.execute("DROP TRIGGER auditoria_no_borrar")
        original = con.execute("SELECT quien FROM auditoria WHERE id = 2").fetchone()[0]
        con.execute("UPDATE auditoria SET quien = 'otro' WHERE id = 2")
        con.commit()
        with app.app_context():
            assert auditoria.comprobar()["falla_en"] == 2
        con.execute("UPDATE auditoria SET quien = ? WHERE id = 2", (original,))
        con.commit()
        with app.app_context():
            assert auditoria.comprobar()["bien"]
        con.execute("DELETE FROM auditoria WHERE id = (SELECT MAX(id) FROM auditoria)")  # quitar los del final también se nota
        con.commit()
        with app.app_context():
            assert not auditoria.comprobar()["bien"]
    finally:
        con.close()


def test_apuntes_a_la_vez_no_rompen_la_cadena(app, http, a):
    fallos = []

    def muchos():
        try:
            with app.app_context():
                for _ in range(15):
                    auditoria.apuntar("prueba", "bien")
        except Exception as e:  # noqa: BLE001
            fallos.append(e)
    hilos = [threading.Thread(target=muchos) for _ in range(6)]
    [h.start() for h in hilos]
    [h.join() for h in hilos]
    with app.app_context():
        r = auditoria.comprobar()
    assert not fallos and r["bien"] and r["total"] >= 90


def test_una_venta_se_anula_no_se_borra(http, a, app):
    v = nueva_venta(http, a)
    assert http.delete(f"/api/ventas/{v}", json={"motivo": "Me equivoqué"}, headers=a).status_code == 200
    assert http.get("/api/ventas", headers=a).get_json() == []
    anulada = http.get("/api/ventas?anuladas=si", headers=a).get_json()[0]
    assert anulada["id"] == v and anulada["motivo_anulacion"] == "Me equivoqué" and anulada["importe"] == 100
    assert http.get("/api/ventas/resumen", headers=a).get_json()["firztweb"]["total"] == 0
    assert http.patch(f"/api/ventas/{v}", json={"importe": 1}, headers=a).status_code == 409
    assert http.delete(f"/api/ventas/{v}", json={"motivo": "otro"}, headers=a).status_code == 200
    assert http.get("/api/ventas?anuladas=si", headers=a).get_json()[0]["motivo_anulacion"] == "Me equivoqué"


# ---------- Sesiones ----------

def test_cerrar_una_sesion_y_cerrar_las_demas(http, a):
    b, c = cabecera(login(http)), cabecera(login(http))
    lista = http.get("/api/auth/sesiones", headers=a).get_json()
    assert len(lista) == 3 and sum(s["actual"] for s in lista) == 1
    de_b = [s["id"] for s in http.get("/api/auth/sesiones", headers=b).get_json() if s["actual"]][0]
    http.post(f"/api/auth/sesiones/{de_b}/cerrar", headers=a)
    assert http.get("/api/ventas", headers=b).status_code == 401 and http.get("/api/ventas", headers=c).status_code == 200
    assert http.post("/api/auth/sesiones/cerrar-las-demas", headers=a).get_json() == {"cerradas": 1}
    assert http.get("/api/ventas", headers=c).status_code == 401 and http.get("/api/ventas", headers=a).status_code == 200
    http.post("/api/auth/salir", headers=a)
    assert http.get("/api/ventas", headers=a).status_code == 401


def test_doce_horas_o_catorce_dias(http, app):
    login(http), login(http, confianza=True), login(http, confianza="si")
    with app.app_context():
        horas = [round((s.caduca - s.creada).total_seconds() / 3600) for s in SesionAcceso.query.order_by(SesionAcceso.id)]
        assert horas == [12, 336, 12]
        SesionAcceso.query.update({"caduca": SesionAcceso.creada})
        db.session.commit()


def test_una_sesion_caducada_en_el_servidor_no_vale(http, a, app):
    with app.app_context():
        SesionAcceso.query.update({"caduca": SesionAcceso.creada})
        db.session.commit()
    assert http.get("/api/ventas", headers=a).status_code == 401


def test_cambiar_la_contrasena(http, a):
    nueva = "Otra-Clave-Inventada-99"
    assert http.post("/api/auth/clave", json={"actual": "no es", "nueva": nueva}, headers=a).status_code == 400
    assert http.post("/api/auth/clave", json={"actual": CONTRASENA, "nueva": "corta"}, headers=a).status_code == 400
    assert http.post("/api/auth/clave", json={"actual": CONTRASENA, "nueva": nueva}, headers=a).status_code == 200
    assert http.get("/api/ventas", headers=a).status_code == 401
    assert login(http).status_code == 401
    b = cabecera(login(http, password=nueva))
    assert http.get("/api/ventas", headers=a).status_code == 401  # la vieja no cierra la nueva
    assert http.get("/api/ventas", headers=b).status_code == 200


def test_si_la_olvidas_cambiar_la_de_railway_vuelve_a_mandar(http, a, app, monkeypatch):
    http.post("/api/auth/clave", json={"actual": CONTRASENA, "nueva": "Otra-Clave-Inventada-99"}, headers=a)
    monkeypatch.setitem(app.config, "ADMIN_PASSWORD", "La-De-Railway-Nueva-1")
    assert login(http, password="Otra-Clave-Inventada-99").status_code == 401
    assert login(http, password="La-De-Railway-Nueva-1").status_code == 200


# ---------- Código de 6 cifras ----------

@pytest.mark.parametrize("segundo,esperado", [(59, "287082"), (1111111109, "081804"), (1111111111, "050471"), (1234567890, "005924"), (2000000000, "279037")])
def test_los_codigos_son_los_de_la_norma(segundo, esperado):
    assert acceso._codigo(b"12345678901234567890", segundo // 30) == esperado


def test_solo_se_activa_despues_de_comprobar_uno(http, a):
    assert http.post("/api/auth/codigo/preparar", json={"clave": "mal"}, headers=a).status_code == 400
    s = http.post("/api/auth/codigo/preparar", json={"clave": CONTRASENA}, headers=a).get_json()
    assert s["qr"].startswith("data:image/png;base64,")
    assert login(http).status_code == 200  # sin comprobarlo no cambia nada
    assert http.post("/api/auth/codigo/activar", json={"codigo": "12345"}, headers=a).status_code == 400
    assert http.get("/api/auth/seguridad", headers=a).get_json()["codigo_activo"] is False
    r = http.post("/api/auth/codigo/activar", json={"codigo": codigo(s["secreto"])}, headers=a)
    assert len(set(r.get_json()["recuperacion"])) == 10 and r.headers["Cache-Control"] == "no-store"
    assert http.post("/api/auth/codigo/preparar", json={"clave": CONTRASENA}, headers=a).status_code == 409


def test_activarlo_cierra_las_demas_sesiones(http, a, app):
    b = cabecera(login(http))
    activar(http, a, app)
    assert http.get("/api/ventas", headers=a).status_code == 200 and http.get("/api/ventas", headers=b).status_code == 401


def test_sin_codigo_no_entra_y_cada_uno_vale_una_vez(http, a, app, telegram):
    secreto, _ = activar(http, a, app)
    r = login(http)
    assert r.status_code == 403 and r.get_json()["pide_codigo"] is True and "token" not in r.get_json()
    mal = f"{(int(codigo(secreto)) + 1) % 1_000_000:06d}"
    assert login(http, codigo=mal).status_code in (401,)
    bueno = codigo(secreto)
    assert login(http, codigo=bueno).status_code == 200
    assert login(http, codigo=bueno).status_code == 401
    assert login(http, password="mal", codigo=codigo(secreto)).get_json() == {"error": "Usuario o contraseña incorrectos"}


def test_el_mismo_codigo_a_la_vez_entra_una_sola_vez(http, a, app):
    secreto, recuperacion = activar(http, a, app)
    for valor in (codigo(secreto), recuperacion[0]):
        salen = []

        def probar():
            with app.app_context():
                salen.append(acceso.comprobar_codigo(valor)[0])
        hilos = [threading.Thread(target=probar) for _ in range(6)]
        [h.start() for h in hilos]
        [h.join() for h in hilos]
        assert sorted(salen) == [False] * 5 + [True]


def test_reloj_movido(http, a, app):
    secreto, _ = activar(http, a, app)
    assert login(http, codigo=codigo(secreto, -1)).status_code == 200  # 30 segundos de margen
    r = login(http, codigo=codigo(secreto, 10))  # 5 minutos adelantado
    assert r.status_code == 401 and "hora" in r.get_json()["error"]


def test_codigos_de_recuperacion(http, a, app):
    _, diez = activar(http, a, app)
    assert login(http, codigo=diez[0].lower()).status_code == 200
    assert login(http, codigo=diez[0]).status_code == 401
    assert http.get("/api/auth/seguridad", headers=a).get_json()["recuperacion"] == 9
    nuevos = http.post("/api/auth/codigo/recuperacion", headers=a).get_json()["recuperacion"]
    assert login(http, codigo=diez[1]).status_code == 401 and login(http, codigo=nuevos[0]).status_code == 200


def test_emergencia_deja_entrar_sin_codigo_pero_no_sin_contrasena(http, a, app, monkeypatch):
    activar(http, a, app)
    monkeypatch.setenv("ACCESO_EMERGENCIA", "sin-codigo")
    assert login(http, password="mal").status_code == 401
    b = cabecera(login(http))
    assert http.get("/api/auth/seguridad", headers=b).get_json()["emergencia"] is True
    monkeypatch.delenv("ACCESO_EMERGENCIA")
    assert login(http).status_code == 403


# ---------- Acciones peligrosas ----------

def test_las_peligrosas_piden_el_codigo_y_vale_diez_minutos(http, a, app):
    v = nueva_venta(http, a)
    secreto, _ = activar(http, a, app)
    quitar_lo_reciente(app)
    r = http.delete(f"/api/ventas/{v}", json={}, headers=a)
    assert r.status_code == 403 and r.get_json()["pide_codigo_reciente"] is True
    assert len(http.get("/api/ventas", headers=a).get_json()) == 1
    assert http.get("/api/backup/descargar", headers=a).status_code == 403
    assert http.post("/api/auth/codigo/confirmar", json={"codigo": "000"}, headers=a).status_code == 400
    assert http.post("/api/auth/codigo/confirmar", json={"codigo": codigo(secreto)}, headers=a).status_code == 200
    assert http.delete(f"/api/ventas/{v}", json={}, headers=a).status_code == 200
    with app.app_context():
        from datetime import datetime, timedelta
        SesionAcceso.query.update({"codigo_en": datetime.utcnow() - timedelta(minutes=11)})
        db.session.commit()
    assert http.get("/api/backup/descargar", headers=a).status_code == 403


def test_suspender_lo_pide_y_reactivar_no(http, a, app):
    activar(http, a, app)
    quitar_lo_reciente(app)
    assert http.post("/api/central/suspensiones/999", json={"accion": "suspender"}, headers=a).status_code == 403
    assert http.post("/api/central/suspensiones/999", json={}, headers=a).status_code == 403
    assert http.post("/api/central/suspensiones/999", json={"accion": "reactivar"}, headers=a).status_code == 404


def test_cambiar_el_chat_de_las_copias_lo_pide_y_lo_demas_no(http, a, app):
    activar(http, a, app)
    quitar_lo_reciente(app)
    assert http.put("/api/configuracion", json={"telegram_chat_id": "999"}, headers=a).status_code == 403
    assert http.put("/api/configuracion", json={"eslogan": "hola"}, headers=a).status_code == 200


def test_sin_activar_el_codigo_todo_sigue_como_antes(http, a):
    assert http.delete(f"/api/ventas/{nueva_venta(http, a)}", headers=a).status_code == 200


def test_la_lista_de_peligrosas_existe_y_deja_apunte_al_empezar(http, a, app):
    assert not [e for e in PELIGROSAS if e not in app.view_functions]
    v = nueva_venta(http, a)
    http.delete(f"/api/ventas/{v}", headers=a)
    assert [x[1] for x in apuntes(app) if x[0] == "ventas.borrar_venta"] == ["empieza", "200"]


def test_toda_la_api_sigue_pidiendo_sesion(http, app):
    """Recorre todas las direcciones: las que contestan sin sesión son solo las públicas de siempre."""
    from app.auth import PREFIJOS_PUBLICOS, RUTAS_PUBLICAS
    for regla in app.url_map.iter_rules():
        ruta = regla.rule
        if not ruta.startswith("/api/") or ruta in RUTAS_PUBLICAS or ruta.startswith(PREFIJOS_PUBLICOS):
            continue
        for t in ("int:", "path:", "string:"):
            ruta = ruta.replace(t, "")
        import re
        ruta = re.sub(r"<[^>]+>", "1", ruta)
        metodo = sorted(regla.methods - {"HEAD", "OPTIONS"})[0]
        assert http.open(ruta, method=metodo).status_code == 401, (metodo, regla.rule)


# ---------- Cabeceras ----------

def test_localhost_no_vale_en_railway(app, monkeypatch):
    import app as modulo
    assert any("localhost" in o for o in modulo._origenes_permitidos())
    monkeypatch.setattr(modulo, "en_railway", lambda: True)
    monkeypatch.delenv("FRONTEND_URL")
    assert not any("localhost" in o for o in modulo._origenes_permitidos())


def test_avisos_del_navegador(http, capsys):
    def mandar(cuerpo):
        return http.post("/api/auth/aviso-navegador", data=cuerpo, content_type="application/csp-report").status_code
    uno = json.dumps({"csp-report": {"effective-directive": "img-src", "blocked-uri": "https://malo.test/x?clave=1", "document-uri": "https://central.test/ajustes?t=secreto"}})
    assert [mandar(uno), mandar(uno), mandar("{}"), mandar("[1]"), mandar("no")] == [204] * 5
    salida = capsys.readouterr().out
    assert salida.count("malo.test") == 1 and "secreto" not in salida and "clave" not in salida
