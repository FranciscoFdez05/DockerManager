"""Casos de error de /api/actualizacion y coherencia de la versión que se publica."""

import json
import os
import re
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ))

import actualizacion  # noqa: E402
import seguridad  # noqa: E402

REMOTA_CAIDA = {"activo": True, "publicada": None, "hayNueva": None, "comprobado": "2026-12-15T10:00:00",
                "error": "GitHub respondió 500", "novedades": None, "errorNovedades": None}


@pytest.fixture(scope="module")
def main():
    anterior = os.getcwd()
    os.chdir(RAIZ)  # StaticFiles se monta con la ruta relativa "static"
    try:
        import main as modulo
    finally:
        os.chdir(anterior)
    return modulo


@pytest.fixture
def buzon(tmp_path, monkeypatch) -> Path:
    ruta = tmp_path / "buzon"
    ruta.mkdir()
    monkeypatch.setattr(actualizacion.cfg_ini, "UPDATE_DIR", str(ruta))
    return ruta


@pytest.fixture
def cliente(main, buzon, tmp_path, monkeypatch) -> TestClient:
    monkeypatch.setattr(main, "_credenciales", seguridad.AlmacenCredenciales(str(tmp_path / "config.json")))
    monkeypatch.setattr(main, "_sesion", seguridad.GestorSesion(str(tmp_path / "session.json"), "clave", 3600))
    monkeypatch.setattr(main.cfg_ini, "BCRYPT_COST", 4)  # bcrypt rápido en tests
    monkeypatch.setattr(actualizacion, "version_remota", lambda forzar=False: REMOTA_CAIDA)
    nuevo = TestClient(main.app)
    respuesta = nuevo.post("/api/auth/setup", json={"username": "admin", "password": "secreto123",
                                                    "confirm": "secreto123"})
    assert respuesta.status_code == 200
    return nuevo


def _latido(buzon: Path, haceSegundos: int = 0) -> None:
    (buzon / actualizacion.LATIDO).touch()
    momento = time.time() - haceSegundos
    os.utime(buzon / actualizacion.LATIDO, (momento, momento))


def _solicitud(buzon: Path, haceSegundos: int = 0) -> None:
    momento = datetime.now() - timedelta(seconds=haceSegundos)
    (buzon / actualizacion.SOLICITADA).write_text(
        json.dumps({"solicitadaEn": momento.isoformat(timespec="seconds")}), encoding="utf-8")


# ── Endpoint ──────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("metodo", ["GET", "POST"])
def testSinSesionNoSePuedeConsultarNiPedir(cliente, buzon, metodo):
    _latido(buzon)
    cliente.cookies.clear()
    assert cliente.request(metodo, "/api/actualizacion").status_code == 401
    assert not (buzon / actualizacion.SOLICITADA).exists()


@pytest.mark.parametrize("haceSegundos", [None, actualizacion.LATIDO_MAX_SEGUNDOS + 60])
def testSinVigilanteVivoNoSeDejaLaPeticion(cliente, buzon, haceSegundos):
    if haceSegundos is not None:
        _latido(buzon, haceSegundos)
    respuesta = cliente.post("/api/actualizacion")
    assert respuesta.status_code == 409
    assert "vigilante" in respuesta.json()["detail"]
    assert not (buzon / actualizacion.SOLICITADA).exists()


def testPedirDosVecesNoLanzaDosActualizaciones(cliente, buzon):
    _latido(buzon)
    primera = cliente.post("/api/actualizacion").json()
    segunda = cliente.post("/api/actualizacion").json()
    assert (primera["aceptada"], segunda["aceptada"]) == (True, False)
    assert segunda["solicitadaEn"] == primera["solicitadaEn"]


def testPeticionQueNadieRecogioCaducaYSePuedeRepetir(cliente, buzon):
    _latido(buzon)
    _solicitud(buzon, actualizacion.ESPERA_MAXIMA_SEGUNDOS + 60)
    assert cliente.get("/api/actualizacion").json()["enMarcha"] is False
    assert cliente.post("/api/actualizacion").json()["aceptada"] is True


def testConGithubCaidoElEstadoSigueRespondiendo(cliente):
    respuesta = cliente.get("/api/actualizacion")
    assert respuesta.status_code == 200
    assert respuesta.json()["version"] == actualizacion.__version__
    assert respuesta.json()["remota"]["error"] == "GitHub respondió 500"


@pytest.mark.parametrize("contenido", ["", "{a medias", "[]", "\x00\x01"])
def testEstadoCorruptoNoTumbaElEndpoint(cliente, buzon, contenido):
    for nombre in (actualizacion.ESTADO, actualizacion.PROGRESO):
        (buzon / nombre).write_text(contenido, encoding="utf-8")
    respuesta = cliente.get("/api/actualizacion")
    assert respuesta.status_code == 200
    assert respuesta.json()["enMarcha"] is False and respuesta.json()["ultimo"] is None


# ── Publicación ───────────────────────────────────────────────────────────────
def testElChangelogTieneNotasDeLaVersionActual():
    """Sin su sección, la ventana de actualización saldría sin novedades."""
    secciones = actualizacion.leer_changelog((RAIZ / "CHANGELOG.md").read_text(encoding="utf-8"))
    assert secciones[0]["version"] == actualizacion.__version__
    assert any(grupo["elementos"] for grupo in secciones[0]["grupos"])


@pytest.mark.parametrize("readme", ["README.md", "docs/README.es.md"])
def testLaInsigniaDelReadmeEsLaVersionActual(readme):
    insignia = re.search(r"badge/versi[^-]*-([\d.]+)-", (RAIZ / readme).read_text(encoding="utf-8"))
    assert insignia and insignia.group(1) == actualizacion.__version__


@pytest.mark.parametrize("fichero", ["Dockerfile", "install.sh"])
def testSeInstalanTodosLosModulosQueUsaLaApp(fichero):
    """Un módulo nuevo que no se copie deja la versión publicada sin arrancar."""
    pendientes, usados = ["main"], set()
    while pendientes:
        modulo = pendientes.pop()
        if modulo in usados:
            continue
        usados.add(modulo)
        codigo = (RAIZ / f"{modulo}.py").read_text(encoding="utf-8")
        importados = re.findall(r"^\s*(?:import|from)\s+(\w+)", codigo, re.M)
        pendientes += [nombre for nombre in importados if (RAIZ / f"{nombre}.py").exists()]
    texto = (RAIZ / fichero).read_text(encoding="utf-8")
    assert [m for m in sorted(usados) if not re.search(rf"\b{m}\.py\b", texto)] == []
