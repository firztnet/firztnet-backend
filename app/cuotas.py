"""Firztnet Central — las reglas de los clientes de tus sistemas, en un solo sitio (enero de 2027).

1. Clase: «real» o «prueba». La eliges tú. Un cliente de prueba no cuenta en ninguna cifra, no se le cobra, no se le
   avisa y nunca sale para suspender. Quien no está clasificado se trata como real y el panel te lo recuerda.
   No confundir con el estado «prueba» de su sistema: un cliente REAL puede estar en su mes gratis.
2. Plazos de la cuota, contados desde el día en que toca pagar (normalmente el 1):
     días 1 a 5   → «plazo»    se puede pagar, nada en rojo
     días 6 a 10  → «retraso»  aviso, todavía no se corta
     desde el 11  → «vencido»  te propone suspender; decides tú
   Con otro día de pago, los tres tramos se mueven con él.
"""
import calendar
from datetime import date, timedelta

CLASES = ("real", "prueba")
DIAS_PLAZO = 5    # del 1 al 5
DIAS_MARGEN = 5   # del 6 al 10
DIAS_VENCIDO = DIAS_PLAZO + DIAS_MARGEN  # el 11 ya han pasado 10 días
TRAMOS_DEBE = ("plazo", "retraso", "vencido")


def de_prueba(l):
    return l.clase == "prueba"


def sumar_meses(d, meses):
    mes = d.month - 1 + meses
    anio, mes = d.year + mes // 12, mes % 12 + 1
    return date(anio, mes, min(d.day, calendar.monthrange(anio, mes)[1]))


def tramo_de(vence, hoy):
    """proximo, plazo, retraso o vencido, según cuándo tocaba pagar."""
    dias = (hoy - vence).days
    return "proximo" if dias < 0 else "plazo" if dias < DIAS_PLAZO else "retraso" if dias < DIAS_VENCIDO else "vencido"


def vencimiento(l, hoy):
    """El día en que le toca pagar, o None si no se sabe."""
    from app.horario import leer_fecha
    vence = leer_fecha(l.renueva)
    if not vence and l.renovacion_vencida and l.dias is not None and l.dias < 0:
        vence = hoy + timedelta(days=l.dias)  # hay sistemas que solo mandan los días
    return vence


def tramo(l, hoy=None):
    """El tramo de un cliente activo. None: no se le cobra o no se sabe cuándo."""
    from app.horario import hoy_madrid
    if l.estado != "activo" or de_prueba(l):
        return None
    hoy = hoy or hoy_madrid()
    vence = vencimiento(l, hoy)
    return tramo_de(vence, hoy) if vence else None


def periodos_debidos(vence, hoy, meses=1):
    """Cuántas cuotas han tocado ya y están sin pagar."""
    n = 0
    while n < 60 and sumar_meses(vence, n * meses) <= hoy:
        n += 1
    return n


def cuotas_debidas(l, hoy=None):
    from app.horario import hoy_madrid
    from app.routes.central import meses_cuota
    hoy = hoy or hoy_madrid()
    vence = vencimiento(l, hoy) if l.estado in ("activo", "suspendido") and not de_prueba(l) else None
    return periodos_debidos(vence, hoy, meses_cuota(l)) if vence else 0


def resumen_cuota(l, hoy=None):
    """Lo que enseña el panel de la cuota de un cliente."""
    from app.horario import hoy_madrid
    hoy = hoy or hoy_madrid()
    t, vence = tramo(l, hoy), vencimiento(l, hoy)
    return {"clase": l.clase, "dia_pago": l.dia_pago, "tramo": t, "cuotas_debidas": cuotas_debidas(l, hoy),
            "pagar_hasta": (vence + timedelta(days=DIAS_PLAZO - 1)).isoformat() if t else None,
            "margen_hasta": (vence + timedelta(days=DIAS_VENCIDO - 1)).isoformat() if t else None}


def cifras(locales, hoy=None):
    """Lo contratado al mes y lo que está por cobrar, sin los clientes de prueba. Las mismas cifras en todas las secciones."""
    from app.horario import hoy_madrid
    from app.routes.central import cuota_de_cobro, ingreso_mensual
    hoy = hoy or hoy_madrid()
    d = {"contratado_mes_cents": 0, "pendiente_cents": 0, "plazo_cents": 0, "retraso_cents": 0, "vencido_cents": 0, "suspendido_cents": 0}
    for l in locales:
        if de_prueba(l) or l.estado not in ("activo", "suspendido"):
            continue
        if l.estado == "activo":
            d["contratado_mes_cents"] += ingreso_mensual(l)
        debe = cuota_de_cobro(l) * cuotas_debidas(l, hoy)
        if debe:
            d["pendiente_cents"] += debe
            d["suspendido_cents" if l.estado == "suspendido" else f"{tramo(l, hoy)}_cents"] += debe
    return d


# ---------- Cómo avanza una cuota ----------

def ancla(dia, hoy):
    """El último «día de pago» que ya ha llegado (hoy incluido)."""
    este = date(hoy.year, hoy.month, dia)
    return este if este <= hoy else sumar_meses(este, -1)


def primer_pago(cuota_cents, dia, hoy):
    """Quien empieza a mitad de mes paga solo los días que quedan hasta su día de pago."""
    desde = ancla(dia, hoy)
    hasta = sumar_meses(desde, 1)
    return {"dia": dia, "hasta": hasta.isoformat(), "dias": (hasta - hoy).days, "dias_mes": (hasta - desde).days,
            "importe_cents": round(cuota_cents * (hasta - hoy).days / (hasta - desde).days)}


class FaltaElegir(Exception):
    """Debe varios meses y no se ha dicho si paga los atrasos o empieza desde este."""
    def __init__(self, debidas):
        super().__init__(f"Debe {debidas} cuotas. Elige si paga los atrasos o si empieza desde este mes.")
        self.debidas = debidas


def avanzar(pagado_hasta, cuotas, hoy, desde=None, dia=None):
    """La nueva fecha tras un pago. Siempre desde la fecha anterior, NUNCA desde el día en que paga: así no se corre.
    «desde»: atrasos (paga lo más antiguo), este_mes (se perdonan los anteriores) o dia_pago (primer pago, hasta su día)."""
    if not pagado_hasta:
        return sumar_meses(ancla(dia, hoy) if desde == "dia_pago" and dia else hoy, cuotas)
    debidas = periodos_debidos(pagado_hasta, hoy)
    if desde == "este_mes" and debidas:
        return sumar_meses(pagado_hasta, debidas - 1 + cuotas)
    if debidas > cuotas and desde != "atrasos":
        raise FaltaElegir(debidas)
    return sumar_meses(pagado_hasta, cuotas)
