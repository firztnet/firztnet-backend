import pytest

from app.ip import ip_cliente
from tests.test_fallos_conocidos import PNG

REAL, FALSA = "203.0.113.7", "198.51.100.66"


@pytest.fixture
def railway(monkeypatch):
    monkeypatch.setenv("RAILWAY_PROJECT_ID", "prueba")


def ver(central, **cab):
    """Pasa por el servidor entero (con su ProxyFix), no solo por la función."""
    visto = {}
    entorno = {"REMOTE_ADDR": "100.64.0.2", **{"HTTP_" + k.upper(): v for k, v in cab.items()}}

    def fin(env, responder):
        with central.request_context(env):
            visto["ip"] = ip_cliente()
        responder("200 OK", [])
        return []
    from werkzeug.middleware.proxy_fix import ProxyFix
    from werkzeug.test import run_wsgi_app, EnvironBuilder
    env = EnvironBuilder("/").get_environ()
    env.update(entorno)
    assert isinstance(central.wsgi_app, ProxyFix) and central.wsgi_app.x_for == 1
    run_wsgi_app(ProxyFix(fin, x_for=1, x_proto=1), env)
    return visto["ip"]


@pytest.mark.parametrize("cabeceras, esperada", [
    (dict(x_real_ip=REAL, x_forwarded_for=REAL), REAL),                      # Railway sustituye las dos
    (dict(x_real_ip=REAL, x_forwarded_for=f"{FALSA}, {REAL}"), REAL),        # Railway añade al final lo que mandó el cliente
    (dict(x_real_ip=FALSA, x_forwarded_for=f"{FALSA}, {REAL}"), ""),         # dejó pasar una X-Real-IP falsa
    (dict(x_real_ip=f"{FALSA}, {REAL}", x_forwarded_for=REAL), ""),          # dos valores
    (dict(x_real_ip=f"{REAL}:443", x_forwarded_for=REAL), ""),
    (dict(x_real_ip="<script>", x_forwarded_for="<script>"), ""),
    (dict(x_forwarded_for=FALSA), ""), (dict(x_real_ip=FALSA), ""), ({}, ""),
    (dict(x_real_ip="2001:db8::1", x_forwarded_for="2001:0db8:0:0::1"), "2001:db8::1"),
    (dict(x_real_ip=f"::ffff:{REAL}", x_forwarded_for=REAL), REAL),
])
def test_solo_vale_si_las_dos_cabeceras_coinciden(central, railway, cabeceras, esperada):
    assert ver(central, **cabeceras) == esperada


def _presupuesto(http):
    from herramientas.datos_inventados import entrar
    a = entrar(http)
    p = http.post("/api/propuestas", json={"cliente_nombre": "Cliente Inventado", "lineas": [{"concepto": "Web", "precio": 10}]}, headers=a).get_json()
    from app import db
    from app.models import Propuesta
    with http.application.app_context():
        q = db.session.get(Propuesta, p["id"])
        q.estado = "enviado"
        db.session.commit()
        return q.token


@pytest.mark.parametrize("cabeceras, guardada", [({"X-Forwarded-For": f"{FALSA}, {REAL}", "X-Real-IP": REAL}, REAL), ({"X-Forwarded-For": FALSA}, None)])
def test_la_firma_de_un_presupuesto_no_guarda_una_ip_inventada(http, railway, cabeceras, guardada):
    token = _presupuesto(http)
    r = http.post(f"/api/propuestas/publico/{token}/responder", headers=cabeceras,
                  json={"aceptado": True, "nombre": "Cliente", "firma": PNG})
    assert r.status_code == 200, r.get_json()
    from app.models import Propuesta
    with http.application.app_context():
        assert Propuesta.query.filter_by(token=token).one().firma_ip == guardada


def test_los_limites_de_intentos_no_se_esquivan_cambiando_cabeceras(http, railway):
    codigos = [http.post("/api/auth/login", json={"username": "x", "password": "x"},
                         headers={"X-Forwarded-For": f"198.51.100.{n}, {REAL}", "X-Real-IP": f"198.51.100.{n}"}).status_code for n in range(7)]
    assert codigos[:5] == [401] * 5 and codigos[5:] == [429] * 2


def test_mi_ip_solo_con_sesion_y_ensena_lo_que_llega(http, railway):
    from herramientas.datos_inventados import entrar
    assert http.get("/api/auth/mi-ip").status_code == 401
    r = http.get("/api/auth/mi-ip", headers={**entrar(http), "X-Forwarded-For": f"{FALSA}, {REAL}", "X-Real-IP": REAL}).get_json()
    assert r == {"ip_comprobada": REAL, "para_los_limites": REAL, "x_real_ip": REAL, "x_forwarded_for": f"{FALSA}, {REAL}"}


def test_nadie_lee_las_cabeceras_por_su_cuenta():
    from herramientas.entorno import RAIZ
    for f in (RAIZ / "app").rglob("*.py"):
        if f.name not in ("ip.py", "auth.py"):
            t = f.read_text(encoding="utf-8")
            assert "X-Forwarded-For" not in t and "X-Real-IP" not in t, f
