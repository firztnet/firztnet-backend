"""Abre un Central de mentira en http://localhost:5077, con los nueve sistemas simulados.

    python -m herramientas.central_de_pruebas [carpeta-de-datos]

La base se crea de cero en cada arranque, en una carpeta que solo usa este programa.
"""
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from herramientas import entorno  # noqa: E402
from herramientas.sistemas_falsos import SistemasFalsos  # noqa: E402

if __name__ == "__main__":
    datos = Path(sys.argv[1] if len(sys.argv) > 1 else entorno.RAIZ.parent / "datos-de-prueba").resolve()
    marca = datos / "ESTO-SON-DATOS-DE-PRUEBA.txt"
    if datos.exists() and any(datos.iterdir()) and not marca.exists():
        sys.exit(f"{datos} tiene archivos que no son de prueba: no se toca.")
    shutil.rmtree(datos, ignore_errors=True)
    datos.mkdir(parents=True)
    marca.write_text("Carpeta del entorno de pruebas de Central. Se borra en cada arranque.\n", encoding="utf-8")
    falsos = SistemasFalsos(5078)
    entorno.preparar(datos, falsos.url)
    from run import app
    from herramientas.datos_inventados import sembrar
    sembrar(app.test_client())
    print(f"Central de pruebas: http://localhost:5077 · usuario {entorno.USUARIO} · contraseña en herramientas/entorno.py", flush=True)
    app.run(host="127.0.0.1", port=5077, debug=False, threaded=False)   # de una en una, como en Railway
