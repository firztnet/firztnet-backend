"""Firztnet Central — las reglas de los mantenimientos mensuales, en un solo sitio (enero de 2027).

Visita del mes de un contrato activo:
  hecha      ya has ido (visita terminada o firmada) y no queda otra cita por hacer
  en_curso   empezada o con tareas marcadas, pero sin terminar
  cita       tiene una visita apuntada, hoy o más adelante
  toca       sin cita todavía; se propone su «día de visita»
  atrasada   ese día ya pasó y no consta que hayas ido
  sin_dia    no tiene cita ni día de visita
Las fechas propuestas se calculan: no se crea ninguna visita hasta que la apuntas tú.

Cuota del mes: se paga desde el «día de pago» (1 si no se dice otra cosa) con los mismos plazos que los
sistemas (app/cuotas.py): 5 días en plazo, 5 más con retraso y vencida desde el día 11.
"""
import json
from datetime import date
from decimal import Decimal

from app import cuotas, db
from app.models import ContratoMantenimiento, MovimientoFinanciero, Reparacion, VisitaMantenimiento

MESES = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio",
         "agosto", "septiembre", "octubre", "noviembre", "diciembre"]
ORDEN_TRAMOS = {"proximo": 0, "plazo": 1, "retraso": 2, "vencido": 3}


def periodo_de(fecha):
    return f"{fecha.year}-{fecha.month:02d}"


def nombre_periodo(periodo):
    anio, mes = periodo.split("-")
    return f"{MESES[int(mes) - 1]} {anio}"


def _lista(texto):
    try:
        valor = json.loads(texto or "[]")
    except ValueError:
        return []
    return valor if isinstance(valor, list) else []


# ---------------- visitas ----------------

def terminada(v):
    return bool(v.fin or v.firma_archivo)


def con_trabajo(v):
    """Consta que fuiste, aunque no pulsaras «Terminar»."""
    return bool(terminada(v) or v.inicio or _lista(v.tareas_hechas))


def visitas_de(contrato, periodo=None):
    q = VisitaMantenimiento.query.join(Reparacion, VisitaMantenimiento.reparacion_id == Reparacion.id).filter(Reparacion.contrato_id == contrato.id)
    if periodo:
        q = q.filter(Reparacion.periodo == periodo)
    return q.order_by(VisitaMantenimiento.fecha, VisitaMantenimiento.id).all()


def visita_del_mes(contrato, visitas, hoy):
    """{estado, fecha, visita_id}. `visitas`: las del mes en curso, por fecha. None si el contrato no está activo."""
    if contrato.estado != "activo":
        return None

    def dato(estado, v=None, fecha=None):
        fecha = v.fecha if v else fecha
        return {"estado": estado, "fecha": fecha.isoformat() if fecha else None, "visita_id": v.id if v else None}

    a_medias = [v for v in visitas if con_trabajo(v) and not terminada(v)]
    if a_medias:
        return dato("en_curso", a_medias[-1])
    hechas = [v for v in visitas if terminada(v)]
    # Una cita vieja sin tocar no cuenta si después ya fuiste
    citas = [v for v in visitas if not con_trabajo(v) and (not hechas or v.fecha > hechas[-1].fecha)]
    if citas:
        return dato("atrasada" if citas[0].fecha < hoy else "cita", citas[0])
    if hechas:
        return dato("hecha", hechas[-1])
    if not contrato.dia_visita:
        return dato("sin_dia")
    prevista = date(hoy.year, hoy.month, contrato.dia_visita)
    if contrato.fecha_inicio and prevista < contrato.fecha_inicio:
        return dato("sin_dia")  # empezó con ese día ya pasado: este mes la fecha la pones tú
    return dato("atrasada" if prevista < hoy else "toca", fecha=prevista)


# ---------------- cuotas ----------------

def vence_cuota(contrato, periodo):
    anio, mes = (int(x) for x in periodo.split("-"))
    vence = date(anio, mes, contrato.dia_pago or 1)
    inicio = contrato.fecha_inicio
    return inicio if inicio and periodo_de(inicio) == periodo and inicio > vence else vence


def cobrado_por_mes(ids):
    """Lo cobrado en cada mes, ya descontadas las anulaciones (cuadra con Caja)."""
    if not ids:
        return {}
    filas = (db.session.query(MovimientoFinanciero.reparacion_id, MovimientoFinanciero.monto)
             .filter(MovimientoFinanciero.tipo == "ingreso", MovimientoFinanciero.reparacion_id.in_(ids)).all())
    total = {}
    for i, monto in filas:
        total[i] = total.get(i, Decimal("0")) + Decimal(str(monto or 0))
    return total


def deuda(contrato, hoy, meses=None):
    """Cuotas que ya han tocado y no están cobradas del todo, de la más antigua a la más nueva."""
    meses = meses if meses is not None else Reparacion.query.filter_by(contrato_id=contrato.id).all()
    cobrado = cobrado_por_mes([m.id for m in meses])
    debe = []
    for m in sorted(meses, key=lambda x: x.periodo or ""):
        falta = Decimal(str(m.cuota_mes if m.cuota_mes is not None else (contrato.cuota or 0))) - cobrado.get(m.id, Decimal("0"))
        tramo = cuotas.tramo_de(vence_cuota(contrato, m.periodo), hoy)
        if falta >= Decimal("0.01") and tramo != "proximo":
            debe.append({"periodo": m.periodo, "nombre": nombre_periodo(m.periodo), "importe": float(falta), "tramo": tramo})
    return {
        "cuotas": len(debe), "importe": round(sum(d["importe"] for d in debe), 2), "meses": debe,
        "tramo": max((d["tramo"] for d in debe), key=ORDEN_TRAMOS.get, default=None),
    }


# ---------------- pendientes para la próxima visita ----------------

def pendientes(contrato):
    return [p for p in _lista(contrato.pendientes) if isinstance(p, dict) and p.get("texto")]


def _guardar_pendientes(contrato, lista):
    contrato.pendientes = json.dumps(lista, ensure_ascii=False) if lista else None


def apuntar_pendiente(contrato, texto, hoy):
    texto = " ".join(str(texto or "").split())
    if not texto:
        raise ValueError("Escribe qué queda pendiente")
    if len(texto) > 200:
        raise ValueError("Es demasiado largo (máximo 200 caracteres)")
    lista = pendientes(contrato)
    if any(p["texto"].lower() == texto.lower() for p in lista):
        return
    if len(lista) >= 50:
        raise ValueError("Ya hay 50 cosas pendientes: quita alguna")
    _guardar_pendientes(contrato, lista + [{"texto": texto, "desde": hoy.isoformat()}])


def quitar_pendiente(contrato, texto):
    _guardar_pendientes(contrato, [p for p in pendientes(contrato) if p["texto"] != texto])


def repasar_pendientes(contrato, antes, ahora, hoy):
    """Al marcar en una visita algo que estaba pendiente, deja de estarlo; si lo desmarcas, vuelve."""
    fijas = contrato.lista_tareas()
    for texto in set(ahora) - set(antes):
        quitar_pendiente(contrato, texto)
    for texto in antes:
        if texto not in ahora and texto not in fijas:
            apuntar_pendiente(contrato, texto, hoy)


# ---------------- aviso de cada mañana ----------------

def aviso_diario_mantenimientos():
    """Abre el mes en curso y avisa por Telegram: visitas de hoy, las que se han pasado (al día siguiente y cada
    semana) y cuotas que entran en retraso o vencen. Cada aviso sale solo el día que toca, así que no se repite."""
    from app.horario import hoy_madrid
    from app.notificaciones import enviar_telegram
    from app.routes.mantenimientos import asegurar_mes
    hoy = hoy_madrid()
    de_hoy, pasadas, sin_dia, dinero = [], [], [], []
    for c in ContratoMantenimiento.query.order_by(ContratoMantenimiento.id).all():
        nombre = c.cliente.nombre if c.cliente else c.servicio
        if c.estado == "activo":
            asegurar_mes(c, periodo_de(hoy))
            v = visita_del_mes(c, visitas_de(c, periodo_de(hoy)), hoy)
            if v["estado"] == "sin_dia":
                sin_dia.append(nombre)
            elif v["estado"] in ("cita", "toca") and v["fecha"] == hoy.isoformat():
                de_hoy.append(f"• {nombre}" + (f" — {c.direccion}" if c.direccion else ""))
            elif v["estado"] == "atrasada":
                dias = (hoy - date.fromisoformat(v["fecha"])).days
                if dias % 7 == 1:
                    pasadas.append(f"• {nombre} — era el {date.fromisoformat(v['fecha']).strftime('%d/%m')}")
        for m in deuda(c, hoy)["meses"]:
            dias = (hoy - vence_cuota(c, m["periodo"])).days
            if dias in (cuotas.DIAS_PLAZO, cuotas.DIAS_VENCIDO):
                dinero.append(f"• {nombre} — {m['nombre']}, {m['importe']:.2f} €".replace(".", ",") + (" · VENCIDA" if m["tramo"] == "vencido" else " · con retraso"))
    db.session.commit()
    partes = []
    if de_hoy:
        partes.append("🗓 Mantenimientos de hoy:\n" + "\n".join(de_hoy))
    if pasadas:
        partes.append("⏰ Visitas que se te han pasado:\n" + "\n".join(pasadas))
    if sin_dia and hoy.day == 1:
        partes.append("❔ Sin día de visita este mes:\n" + "\n".join(f"• {n}" for n in sin_dia))
    if dinero:
        partes.append("💶 Cuotas de mantenimiento sin cobrar:\n" + "\n".join(dinero))
    if partes:
        enviar_telegram("\n\n".join(partes) + "\n\nEn Reparaciones → «Mantenimientos».")
