"""Firztnet Central — Ingresos: todo lo que te han pagado, por sección y por cliente.

Junta en un solo sitio:
 · las cuotas de los sistemas (lo apuntado con «Apuntar cobro» y los cobros del Punto de venta, en «Ventas»),
 · lo cobrado en el taller (Reparaciones → Caja), cliente a cliente y orden a orden,
 · las otras ventas (webs, apps, afiliados...).
Solo lee: no cambia nada. Las rutas van en el blueprint de Central (/api/central/ingresos).
"""
from collections import defaultdict
from datetime import date, datetime

from flask import jsonify, request

from app import cuotas
from app.horario import hoy_madrid
from app.models import Cliente, LocalCliente, MovimientoFinanciero, Reparacion, Venta
from app.routes.central import NOMBRE_SISTEMA, central_bp, ingreso_mensual

ORDEN_SECCIONES = ["hosteleria", "peluquerias", "talleres", "parking", "viajes", "reformas", "logistica", "reciclaje", "finanzas", "pos", "reparaciones", "otras"]
NOMBRE_SECCION = {**NOMBRE_SISTEMA, "reparaciones": "Reparaciones (taller)", "otras": "Webs y otras ventas"}
TIPO_VENTA = {"web": "Web", "app": "App", "sistema": "Sistema", "afiliado": "Afiliados", "otro": "Otro"}


def _cents(euros):
    return int(round(float(euros or 0) * 100))


def _dia(valor):
    if isinstance(valor, datetime):
        return valor.date()
    return valor


def _leer_fecha(texto):
    try:
        return date.fromisoformat(str(texto)[:10]) if texto else None
    except ValueError:
        return None


def _estado_cobro(l):
    if cuotas.de_prueba(l):
        return "de_prueba"
    if l.estado == "suspendido":
        return "suspendido"
    if l.estado in ("prueba", "prueba_vencida"):
        return "prueba"
    if l.estado == "baja":
        return "baja"
    tramo = cuotas.tramo(l)
    if tramo in ("retraso", "vencido"):
        return "debe" if tramo == "vencido" else "retraso"
    return "al_dia" if l.renueva else "sin_fecha"


def _sistema_de_venta(v, por_nombre):
    """A qué sistema y a qué cliente pertenece una venta de cuota. Las nuevas lo llevan apuntado;
    en las antiguas se deduce de su descripción («Cuota de Peluquerías · Rudos…», «Cuota Punto de venta · …»)."""
    desc = v.descripcion or ""
    sistema = getattr(v, "sistema", None)
    if not sistema:
        if "Punto de venta ·" in desc:
            sistema = "pos"
        else:
            for clave, nombre in NOMBRE_SISTEMA.items():
                if desc.startswith(f"Cuota de {nombre}"):
                    sistema = clave
                    break
    if not sistema:
        return None, None
    local_id = getattr(v, "local_id", None)
    if not local_id:
        trozos = [t.strip() for t in desc.split("·")]
        candidatos = [trozos[1]] if len(trozos) > 1 else []
        candidatos.append((v.cliente_nombre or "").strip())
        for nombre in candidatos:
            l = por_nombre.get((sistema, nombre.lower()))
            if l:
                local_id = l.id
                break
    return sistema, local_id


@central_bp.get("/ingresos")
def ingresos():
    hoy = hoy_madrid()
    desde = _leer_fecha(request.args.get("desde"))
    hasta = _leer_fecha(request.args.get("hasta"))

    def en_periodo(d):
        return (not desde or d >= desde) and (not hasta or d <= hasta)

    locales = LocalCliente.query.all()
    por_id = {l.id: l for l in locales}
    por_nombre = {(l.sistema, (l.nombre or "").strip().lower()): l for l in locales}

    pagos = []  # cada pago: sección, clave del cliente, nombre, fecha, céntimos, concepto, método
    for v in Venta.query.filter(Venta.cobrado.is_(True), Venta.anulada_en.is_(None)).all():
        d = _dia(v.fecha)
        if not d:
            continue
        sistema, local_id = _sistema_de_venta(v, por_nombre) if v.tipo == "sistema" else (None, None)
        if sistema:
            l = por_id.get(local_id)
            clave = f"l{local_id}" if l else f"n:{sistema}:{(v.cliente_nombre or '').lower()}"
            pagos.append({"seccion": sistema, "cliente": clave, "nombre": l.nombre if l else (v.cliente_nombre or "Sin nombre"),
                          "fecha": d, "cents": _cents(v.importe), "concepto": v.descripcion or "Cuota", "metodo": ""})
        else:
            nombre = (v.cliente_nombre or v.producto or "Sin nombre").strip()
            pagos.append({"seccion": "otras", "cliente": f"v:{nombre.lower()}", "nombre": nombre, "fecha": d, "cents": _cents(v.importe),
                          "concepto": " · ".join(x for x in [TIPO_VENTA.get(v.tipo, v.tipo), v.producto, v.descripcion] if x), "metodo": ""})

    # Taller: los cobros de la caja. Un cobro anulado y su corrección se quitan los dos (se compensan).
    reps = {r.id: r for r in Reparacion.query.all()}
    clientes_taller = {c.id: c for c in Cliente.query.all()}
    for m in MovimientoFinanciero.query.filter(MovimientoFinanciero.tipo == "ingreso").all():
        if m.anulado or m.anula_a_id:
            continue
        d = _dia(m.fecha)
        if not d:
            continue
        r = reps.get(m.reparacion_id)
        c = clientes_taller.get(r.cliente_id) if r else None
        concepto = m.concepto or "Cobro"
        if r:
            concepto = f"Orden {r.numero_orden} · {r.equipo}" + (f" · {m.concepto}" if m.concepto else "")
        pagos.append({"seccion": "reparaciones", "cliente": f"t{c.id}" if c else "t-sin", "nombre": c.nombre if c else "Sin cliente (venta suelta)",
                      "fecha": d, "cents": _cents(m.monto), "concepto": concepto, "metodo": m.metodo_pago or ""})

    # Resumen general (siempre sobre todo lo cobrado, sin filtro de fechas)
    mes_ini = hoy.replace(day=1)
    ant_fin = mes_ini.fromordinal(mes_ini.toordinal() - 1)
    ant_ini = ant_fin.replace(day=1)
    resumen = {
        "este_mes_cents": sum(p["cents"] for p in pagos if p["fecha"] >= mes_ini),
        "mes_anterior_cents": sum(p["cents"] for p in pagos if ant_ini <= p["fecha"] <= ant_fin),
        "este_ano_cents": sum(p["cents"] for p in pagos if p["fecha"].year == hoy.year),
        "total_cents": sum(p["cents"] for p in pagos),
        "cuotas_mes_cents": cuotas.cifras(locales, hoy)["contratado_mes_cents"],
        "pendiente_cents": cuotas.cifras(locales, hoy)["pendiente_cents"],
    }

    # Últimos 12 meses, por sección (para el gráfico)
    meses = []
    a, m_ = hoy.year, hoy.month
    for _ in range(12):
        meses.append(f"{a:04d}-{m_:02d}")
        a, m_ = (a, m_ - 1) if m_ > 1 else (a - 1, 12)
    meses.reverse()
    por_mes = {k: defaultdict(int) for k in meses}
    for p in pagos:
        k = p["fecha"].strftime("%Y-%m")
        if k in por_mes:
            por_mes[k][p["seccion"]] += p["cents"]
    grafico = [{"mes": k, **por_mes[k]} for k in meses]

    # Por sección y por cliente, en el periodo elegido
    clientes = defaultdict(lambda: {"total_cents": 0, "pagos": []})
    for p in pagos:
        if not en_periodo(p["fecha"]):
            continue
        c = clientes[(p["seccion"], p["cliente"])]
        c["nombre"] = p["nombre"]
        c["total_cents"] += p["cents"]
        c["pagos"].append({"fecha": p["fecha"].isoformat(), "importe_cents": p["cents"], "concepto": p["concepto"], "metodo": p["metodo"]})
    # Los clientes de los sistemas salen aunque no hayan pagado nada en el periodo (menos los de baja)
    for l in locales:
        if l.estado != "baja" and not cuotas.de_prueba(l) and l.sistema in NOMBRE_SISTEMA:
            clientes[(l.sistema, f"l{l.id}")].setdefault("nombre", l.nombre)
    secciones = {}
    for (sec, clave), c in clientes.items():
        c["pagos"].sort(key=lambda x: x["fecha"], reverse=True)
        fila = {"clave": clave, "nombre": c.get("nombre") or "Sin nombre", "total_cents": c["total_cents"], "n_pagos": len(c["pagos"]),
                "ultimo": c["pagos"][0]["fecha"] if c["pagos"] else None, "pagos": c["pagos"]}
        if clave.startswith("l") and clave[1:].isdigit() and int(clave[1:]) in por_id:
            l = por_id[int(clave[1:])]
            fila.update({"id": l.id, "cuota_mes_cents": 0 if cuotas.de_prueba(l) else ingreso_mensual(l), "estado": _estado_cobro(l), "renueva": l.renueva})
        secciones.setdefault(sec, []).append(fila)
    lista = []
    for sec in ORDEN_SECCIONES + sorted(set(secciones) - set(ORDEN_SECCIONES)):
        filas = secciones.get(sec)
        if not filas:
            continue
        filas.sort(key=lambda f: (-f["total_cents"], f["nombre"].lower()))
        lista.append({
            "clave": sec, "nombre": NOMBRE_SECCION.get(sec, sec), "total_cents": sum(f["total_cents"] for f in filas),
            "n_pagos": sum(f["n_pagos"] for f in filas), "n_clientes": len(filas),
            "cuotas_mes_cents": sum(f.get("cuota_mes_cents") or 0 for f in filas if f.get("estado") in ("al_dia", "retraso", "debe", "sin_fecha")),
            "clientes": filas,
        })
    return jsonify({"resumen": resumen, "grafico": grafico, "secciones": lista,
                    "periodo": {"desde": desde.isoformat() if desde else None, "hasta": hasta.isoformat() if hasta else None},
                    "periodo_total_cents": sum(s["total_cents"] for s in lista)})
