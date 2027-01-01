# La IP de quien entra

Todo Central usa `app/ip.py`. Solo da por buena una IP si coinciden las dos cabeceras que pone Railway. Si no, en una
firma queda vacía y en un aviso sale «sin comprobar». La IP nunca da permiso para nada.

Los límites de intentos siguen usando el último valor de `X-Forwarded-For`, como hasta ahora.

## Comprobación tras publicar (pendiente)

Con la sesión iniciada en Central, abrir `/api/auth/mi-ip` dos veces: una normal y otra enviando `X-Real-IP` y
`X-Forwarded-For` con la IP inventada `198.51.100.66`.

- `ip_comprobada` tiene que ser tu IP en la primera.
- En la segunda, tu IP o nada. Nunca `198.51.100.66`.
- `para_los_limites` nunca puede ser `198.51.100.66`.

Si en la primera sale vacía, Railway manda las dos cabeceras distintas: hay que revisarlo antes de seguir.
