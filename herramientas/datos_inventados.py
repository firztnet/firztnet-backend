"""Datos de mentira para probar Central. Nombres, teléfonos y correos no pertenecen a nadie."""
from datetime import date, timedelta

from herramientas.entorno import CLAVES, CONTRASENA, SISTEMAS, USUARIO


def ficha(sistema, n, **cambios):
    hoy = date.today()
    d = {
        "slug": f"{sistema}-{n}", "nombre": f"Negocio Inventado {n} ({sistema})", "tipo": sistema, "estado": "activo",
        "dias": 20, "renueva": (hoy + timedelta(days=20)).isoformat(), "renovacion_vencida": False,
        "contacto_nombre": "Persona Inventada", "contacto_email": f"cliente{n}@example.test", "contacto_telefono": "600000000",
        "direccion_web": f"{sistema}-{n}.example.test", "alta": "2026-09-01T10:00:00Z", "ultimo_uso": f"{hoy.isoformat()}T09:00:00Z",
        "uso": {"cuota_cents": 3000, "periodo": "mensual", "empresa": {"razon_social": f"Empresa Inventada {n} SL", "nif": "B00000000", "direccion": "Calle Falsa 1"}},
        "negocios": [{"nombre": f"Local {n}", "tipo": sistema}],
        "aparatos": [{"nombre": "Caja", "tipo": "mostrador", "ultima_conexion": f"{hoy.isoformat()}T09:00:00.000Z"}],
        "visitas": [{"date": (hoy - timedelta(days=k)).isoformat(), "device": "movil", "source": "google", "visits": 3 + k % 5} for k in range(45)],
        "reservas_web": [], "ultima_copia": f"{hoy.isoformat()}T04:00:00Z",
    }
    return {**d, **cambios}


def lista(sistema):
    """Un cliente al día, uno que debe la cuota, uno en prueba y uno suspendido; Finanzas y Reciclaje, además, uno anual."""
    hoy = date.today()
    fichas = [
        ficha(sistema, 1),
        ficha(sistema, 2, dias=-4, renueva=(hoy - timedelta(days=4)).isoformat(), renovacion_vencida=True),
        ficha(sistema, 3, estado="prueba", dias=9, renueva=None, prueba_hasta=(hoy + timedelta(days=9)).isoformat()),
        ficha(sistema, 4, estado="suspendido", dias=None, motivo_suspension="Suspendido a mano (inventado)"),
    ]
    if sistema in ("finanzas", "reciclaje"):
        fichas.append(ficha(sistema, 5, uso={"cuota_cents": 36000, "periodo": "anual"}))
    return fichas


def enviar(cliente_http, sistema, fichas):
    return cliente_http.post("/api/central/entrada/locales", headers={"X-Firztnet-Clave": CLAVES[sistema]},
                             json={"locales": fichas, "copia_sistema": {"ultima": f"{date.today().isoformat()}T04:00:00Z", "detalle": "Copia inventada"}})


def entrar(cliente_http):
    r = cliente_http.post("/api/auth/login", json={"username": USUARIO, "password": CONTRASENA})
    return {"Authorization": f"Bearer {r.get_json()['token']}"}


def sembrar(cliente_http):
    """Llena Central por sus propias rutas, como lo harían los sistemas y tú desde el panel."""
    for s in SISTEMAS:
        assert enviar(cliente_http, s, lista(s)).status_code == 200, s
    a = entrar(cliente_http)

    def mandar(ruta, datos, metodo="post"):
        r = getattr(cliente_http, metodo)(ruta, json=datos, headers=a)
        assert r.status_code in (200, 201), (ruta, r.status_code, r.get_json())
        return r.get_json()

    mandar("/api/configuracion", {"nombre_negocio": "Firztnet de Pruebas", "nif": "X0000000X", "direccion": "Calle Falsa 1", "email": "pruebas@example.test"}, "put")
    ids = []
    for n in range(1, 4):
        c = mandar("/api/clientes", {"nombre": f"Cliente Inventado {n}", "telefono": f"60000000{n}", "email": f"taller{n}@example.test", "nif": f"0000000{n}X"})
        r = mandar("/api/reparaciones", {"cliente_id": c["id"], "equipo": f"Portátil inventado {n}", "problema_reportado": "No enciende"})
        ids.append((c["id"], r["id"]))
    mandar(f"/api/reparaciones/{ids[0][1]}", {"wifi_ssid": "Red-Inventada", "wifi_password": "wifi-inventada"}, "patch")
    mandar(f"/api/reparaciones/{ids[0][1]}/cobrar-y-facturar", {"monto": 121, "metodo_pago": "efectivo"})
    mandar("/api/finanzas", {"tipo": "ingreso", "monto": 50, "concepto": "Cobro inventado", "reparacion_id": ids[1][1]})
    mandar("/api/mantenimientos/contratos", {"cliente_id": ids[2][0], "servicio": "Mantenimiento inventado", "cuota": 40})
    mandar("/api/propuestas", {"cliente_nombre": "Cliente Inventado 1", "cliente_telefono": "600000001", "lineas": [{"concepto": "Web", "precio": 300}]})
    mandar("/api/ventas", {"negocio": "firztweb", "tipo": "web", "cliente_nombre": "Cliente Inventado 2", "importe": 300, "cobrado": True})
    mandar("/api/central/pos/tiendas", {"nombre": "Tienda Inventada", "modo": "cuota", "cuota": 25})
    return a
