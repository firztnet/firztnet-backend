"""La IP de quien hace la petición, en un solo sitio.

Una cabecera la puede escribir cualquiera, así que aquí no se cree ninguna por sí sola. Railway pone dos: «X-Real-IP»
y el último valor de «X-Forwarded-For» (el que ProxyFix deja en remote_addr). Solo si las dos dicen la misma IP se
da por buena. Si no coinciden o falta una, es «desconocida»: mejor no saberla que guardar una inventada.

La IP nunca da permiso para nada: es un dato de apoyo.
"""
import ipaddress

from flask import request


def _una_ip(valor):
    """Una sola IP bien escrita, o "" (listas, textos y puertos no valen)."""
    try:
        ip = ipaddress.ip_address((valor or "").strip())
    except ValueError:
        return ""
    return str(getattr(ip, "ipv4_mapped", None) or ip)


def ip_cliente():
    """La IP comprobada, o "" si no se puede asegurar."""
    from app import en_railway
    del_proxy = _una_ip(request.remote_addr)
    if not en_railway():
        return del_proxy  # en tu ordenador no hay proxy
    return del_proxy if del_proxy and del_proxy == _una_ip(request.headers.get("X-Real-IP")) else ""


def ip_para_avisos():
    """Para leerla tú en un aviso: si no está comprobada, lo dice."""
    return ip_cliente() or f"{_una_ip(request.remote_addr) or 'desconocida'} (sin comprobar)"
