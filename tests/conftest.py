import shutil
import tempfile
from pathlib import Path

import pytest

from herramientas import entorno
from herramientas.sistemas_falsos import SistemasFalsos

_carpeta = Path(tempfile.mkdtemp(prefix="central-pruebas-"))
_falsos = SistemasFalsos()
entorno.preparar(_carpeta, _falsos.url)

import app.notificaciones as notificaciones  # noqa: E402

_telegram = []
notificaciones.enviar_telegram = lambda texto, *a, **k: (_telegram.append(texto), (True, ""))[1]

from app import db, limiter  # noqa: E402
from run import app as _app  # noqa: E402  (crea las tablas)

_limpia = _carpeta / "limpia.db"
with _app.app_context():
    db.engine.dispose()
shutil.copyfile(_carpeta / "central.db", _limpia)


def pytest_sessionfinish():
    with _app.app_context():
        db.engine.dispose()
    _falsos.cerrar()
    shutil.rmtree(_carpeta, ignore_errors=True)


@pytest.fixture
def central():
    """Central recién instalado, con la base vacía en cada prueba."""
    with _app.app_context():
        db.session.remove()
        db.engine.dispose()
    shutil.copyfile(_limpia, _carpeta / "central.db")
    for sub in ("fotos", "firmas", "pos-copias"):
        shutil.rmtree(_carpeta / sub, ignore_errors=True)
        (_carpeta / sub).mkdir()
    _falsos.reiniciar()
    _telegram.clear()
    limiter.reset()
    return _app


@pytest.fixture
def http(central):
    return central.test_client()


@pytest.fixture
def sistemas():
    return _falsos


@pytest.fixture
def telegram():
    return _telegram


@pytest.fixture
def carpeta():
    return _carpeta
