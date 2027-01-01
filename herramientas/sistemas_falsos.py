"""Los nueve sistemas, simulados en este ordenador.

Responden a Central como los de verdad (pago, estado, eliminar, alta, comunicado) y pueden fallar a propósito:
  normal            todo bien
  caido             responde con error 503
  rechaza           contesta que no (400)
  raro              contesta 200 con una página, no con datos
  pierde_respuesta  hace el trabajo, pero la respuesta no llega (el caso más peligroso en los cobros)
"""
import json
import threading
import time
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from herramientas.entorno import CLAVES, SISTEMAS

# A 1/01/2027, los que ya saben ignorar un pago repetido si Central les manda «id_pago»
CON_ID_PAGO = {"peluquerias", "talleres", "parking", "viajes"}


def sumar_meses(d, n):
    import calendar
    m = d.month - 1 + n
    a, m = d.year + m // 12, m % 12 + 1
    return date(a, m, min(d.day, calendar.monthrange(a, m)[1]))


class SistemasFalsos:
    def __init__(self, puerto=0):
        self.con_id_pago = set(CON_ID_PAGO)
        self.contestan = set()  # los que ya tienen la entrega 2: no repiten y saben decir si les consta un pago
        self.cerrojo = threading.Lock()
        self.reiniciar()
        falso = self

        class Manejador(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def _contestar(self, codigo, datos):
                cuerpo = json.dumps(datos).encode()
                self.send_response(codigo)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(cuerpo)))
                self.end_headers()
                self.wfile.write(cuerpo)

            def do_POST(self):
                cuerpo = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                _, sistema, *resto = self.path.split("?")[0].split("/")
                if sistema not in SISTEMAS:
                    return self._contestar(404, {})
                if self.headers.get("X-Firztnet-Clave") != CLAVES[sistema]:
                    return self._contestar(401, {"error": "Clave no válida"})
                modo = falso.modo.get(sistema, "normal")
                time.sleep(falso.espera.get(sistema, 0))
                if modo == "caido":
                    return self._contestar(503, {"error": "Sistema caído (simulado)"})
                if modo == "rechaza":
                    return self._contestar(400, {"error": "Cliente desconocido (simulado)"})
                with falso.cerrojo:
                    codigo, datos = falso.atender(sistema, "/".join(resto[-2:]), json.loads(cuerpo or b"{}"))
                if modo == "pierde_respuesta":
                    self.close_connection = True
                    return self.connection.close()
                self._contestar(codigo, "<html>" if modo == "raro" else datos)

        self.servidor = ThreadingHTTPServer(("127.0.0.1", puerto), Manejador)
        self.servidor.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.servidor.server_address[1]}"
        threading.Thread(target=self.servidor.serve_forever, daemon=True).start()

    def reiniciar(self):
        self.contestan = set()
        self.modo, self.espera, self.pagos, self.ordenes, self.renueva = {}, {}, [], [], {}

    def atender(self, sistema, ruta, d):
        orden, slug = ruta.split("/")[-1], d.get("slug")
        self.ordenes.append((sistema, orden, d))
        if orden == "consulta" and sistema in self.contestan:
            p = next((p for p in self.pagos if (p["sistema"], p["slug"], p["id_pago"]) == (sistema, slug, d.get("id_pago"))), None)
            return 200, {"ok": True, "id_pago": d.get("id_pago"), **({"estado": p.get("estado", "aplicado"), "renueva": p["renueva"],
                         "cuotas": p["cuotas"], "importe": p["importe"]} if p else {"estado": "no_consta"})}
        if orden == "pago":
            id_pago = d.get("id_pago")
            if id_pago and sistema in self.con_id_pago | self.contestan:
                for p in self.pagos:
                    if (p["sistema"], p["slug"], p["id_pago"]) == (sistema, slug, id_pago):
                        return 200, {"ok": True, "renueva": p["renueva"], "repetido": True}
            desde = max(self.renueva.get((sistema, slug), date.today()), date.today())
            nueva = self.renueva[(sistema, slug)] = sumar_meses(desde, int(d.get("cuotas") or 1))
            self.pagos.append({"sistema": sistema, "slug": slug, "id_pago": id_pago, "importe": d.get("importe"), "cuotas": int(d.get("cuotas") or 1), "renueva": nueva.isoformat()})
            return 200, {"ok": True, "renueva": nueva.isoformat(), **({"id_pago": id_pago} if sistema in self.contestan else {})}
        if orden == "estado":
            return 200, {"ok": True, "estado": "suspendido" if d.get("accion") == "suspender" else "activo"}
        if orden == "eliminar":
            return 200, {"ok": True, "eliminado": True}
        if orden == "alta":
            return 201, {"ok": True, "slug": slug, "nombre": d.get("nombre"), "estado": "prueba", "direccion": f"https://{slug}.example.test",
                         "acceso": {"usuario": d.get("titular_email"), "clave_temporal": "inventada-1234"}}
        if orden in ("comunicado", "retirar"):
            return 201, {"ok": True, "id": len(self.ordenes)}
        return 404, {}

    def cerrar(self):
        self.servidor.shutdown()
        self.servidor.server_close()
