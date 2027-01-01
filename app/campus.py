"""Firztnet Central — Campus Derecho: solo los totales, una vez al día.

El Campus no es un sistema con clientes (no manda nada cada 10 minutos): sus alumnos
están en Supabase. Una vez al día Central llama a la función campus_resumen_central
(archivo Desktop/Derecho/supabase-resumen-central.sql), que solo devuelve números,
y guarda la foto del día para ver la evolución.

Variables de entorno:
· CAMPUS_CLAVE_CENTRAL  → la clave que sale al ejecutar el SQL (obligatoria; sin ella no se pide nada).
· CAMPUS_SUPABASE_URL / CAMPUS_SUPABASE_KEY → opcionales: por defecto las públicas de campus.firztnet.es.
"""
import json
import os
import urllib.error
import urllib.request
from datetime import date, timedelta

from app import db
from app.horario import hoy_madrid
from app.models import CampusResumen

# Las mismas que lleva la web del Campus a la vista de todos (clave publicable, no secreta)
URL_POR_DEFECTO = "https://czskesruiyrmrgfwukbv.supabase.co"
KEY_POR_DEFECTO = "sb_publishable_2lBXhGkjIlnA4Tg2egBBWA_BNsPrqGh"
CAMPOS_NUMERO = ("cuentas", "confirmadas", "activas", "desactivadas", "entraron_7d", "entraron_30d", "usaron_7d",
                 "altas_mes", "altas_mes_pasado", "uni", "fp", "personal", "sin_perfil")


def configurado():
    return len(os.environ.get("CAMPUS_CLAVE_CENTRAL", "").strip()) >= 32


def _limpiar(d):
    """Solo se guardan números y la lista de carreras: si algún día la función devolviera
    algo más, aquí no entra."""
    if not isinstance(d, dict):
        raise ValueError("Respuesta inesperada del Campus")
    limpio = {k: int(d.get(k) or 0) for k in CAMPOS_NUMERO}
    limpio["registro_abierto"] = bool(d.get("registro_abierto", True))
    carreras = d.get("carreras") if isinstance(d.get("carreras"), list) else []
    limpio["carreras"] = [{"nombre": str(c.get("nombre", ""))[:80], "cuentas": int(c.get("cuentas") or 0)}
                          for c in carreras[:8] if isinstance(c, dict)]
    return limpio


def pedir():
    """Llama a Supabase y devuelve los totales limpios. Lanza ValueError con un texto claro si falla."""
    if not configurado():
        raise ValueError("Falta CAMPUS_CLAVE_CENTRAL en Railway")
    url = os.environ.get("CAMPUS_SUPABASE_URL", URL_POR_DEFECTO).rstrip("/") + "/rest/v1/rpc/campus_resumen_central"
    key = os.environ.get("CAMPUS_SUPABASE_KEY", KEY_POR_DEFECTO)
    cuerpo = json.dumps({"p_clave": os.environ["CAMPUS_CLAVE_CENTRAL"].strip()}).encode()
    req = urllib.request.Request(url, data=cuerpo, method="POST", headers={
        "apikey": key, "Authorization": f"Bearer {key}", "Content-Type": "application/json", "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return _limpiar(json.loads(r.read().decode("utf-8")))
    except urllib.error.HTTPError as e:
        texto = e.read().decode("utf-8", "replace")[:300]
        if "Clave no válida" in texto:
            raise ValueError("El Campus no acepta la clave: revisa CAMPUS_CLAVE_CENTRAL") from None
        if e.code == 404 or "campus_resumen_central" in texto:
            raise ValueError("Falta ejecutar supabase-resumen-central.sql en Supabase") from None
        raise ValueError(f"El Campus respondió con error {e.code}") from None
    except (urllib.error.URLError, TimeoutError):
        raise ValueError("No se pudo conectar con el Campus") from None


def guardar_hoy():
    """Pide los totales y guarda (o actualiza) la foto de hoy."""
    datos = pedir()
    hoy = hoy_madrid()
    fila = CampusResumen.query.filter_by(fecha=hoy).first() or CampusResumen(fecha=hoy, datos_json="{}")
    fila.datos_json = json.dumps(datos, ensure_ascii=False)
    db.session.add(fila)
    db.session.commit()
    return fila


def tarea_diaria():
    if not configurado():
        return
    try:
        guardar_hoy()
    except Exception as e:  # nunca tumba el servidor
        db.session.rollback()
        print("Campus (totales del día):", e)


def resumen(dias=90):
    """Para el panel: la última foto, la de hace 7 y 30 días para comparar, y la evolución."""
    filas = (CampusResumen.query.filter(CampusResumen.fecha >= hoy_madrid() - timedelta(days=dias))
             .order_by(CampusResumen.fecha).all())
    historia = [{"fecha": f.fecha.isoformat(), **json.loads(f.datos_json)} for f in filas]
    ultima = historia[-1] if historia else None

    def hace(n):
        if not ultima:
            return None
        limite = (date.fromisoformat(ultima["fecha"]) - timedelta(days=n)).isoformat()
        previas = [h for h in historia if h["fecha"] <= limite]
        return previas[-1] if previas else None

    return {
        "configurado": configurado(),
        "ultima": ultima,
        "hace_7": hace(7),
        "hace_30": hace(30),
        "historia": [{"fecha": h["fecha"], "cuentas": h["cuentas"], "entraron_7d": h["entraron_7d"]} for h in historia],
    }
