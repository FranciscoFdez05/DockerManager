"""Tests de docker-update.sh y del vigilante del host, con `docker` y `git` falsos.

Se ejecutan los scripts de verdad sobre una copia en un directorio temporal. El
`docker` falso guarda en un fichero qué versión está «en marcha», así que se
puede comprobar a cuál se llega cuando la nueva falla en cada punto.
"""

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import actualizacion  # noqa: E402

RAIZ = Path(__file__).resolve().parent.parent
VIGILANTE = "tools/actualizador/dockermanager-actualizador.sh"
SOLICITADA_EN = "2026-12-15T10:00:00"

pytestmark = pytest.mark.skipif(shutil.which("sh") is None, reason="hace falta un shell POSIX")

# FALLA_UP: «up» de esa versión sale con error sin recrear el contenedor.
# FALLA_SALUD: esa versión arranca pero no responde.
DOCKER_FALSO = r"""#!/bin/sh
echo "$*" >> falso/llamadas
cat data/actualizacion/progreso.json >> falso/progresos 2>/dev/null
enMarcha=$(cat falso/enMarcha)
case "$*" in
    inspect*) echo "dockermanager:$enMarcha" ;;
    "image inspect"*) exit 0 ;;
    "compose up"*)
        [ "$DOCKERMANAGER_VERSION" = "$FALLA_UP" ] && exit 1
        echo "$DOCKERMANAGER_VERSION" > falso/enMarcha ;;
    "compose exec -T dockermanager"*)
        [ "$enMarcha" = "$FALLA_SALUD" ] && exit 1
        printf '{"status":"ok","docker":true,"version":"%s"}' "$enMarcha" ;;
    "compose exec -T caddy test"*) exit 1 ;;
esac
exit 0
"""

# CUELGA_PULL: el pull no termina, como con la red cortada a mitad.
# FALLA_PULL: el pull sale con error.
GIT_FALSO = r"""#!/bin/sh
[ "$1" = pull ] && [ -n "$CUELGA_PULL" ] && exec sleep 60
[ "$1" = pull ] && [ -n "$FALLA_PULL" ] && exit 1
[ "$1" = pull ] && echo '__version__ = "1.3.0"' > version.py
exit 0
"""


def _escribirScript(ruta: Path, texto: str) -> None:
    ruta.write_text(texto, encoding="utf-8", newline="\n")
    ruta.chmod(0o755)


@pytest.fixture
def proyecto(tmp_path: Path) -> Path:
    """Copia mínima del repositorio con la 1.2.0 en marcha y la 1.3.0 publicada."""
    for carpeta in ("falso", "data/actualizacion", "tools/actualizador"):
        (tmp_path / carpeta).mkdir(parents=True)
    guion = (RAIZ / "docker-update.sh").read_text(encoding="utf-8")
    # El socket de Docker puede no existir donde corren los tests, y esperar un
    # minuto a una versión rota no aporta nada.
    for original, cambiado in (
        ('if [ ! -S "$DOCKER_SOCK" ]', 'if [ ! -e "$DOCKER_SOCK" ]'),
        ("DOCKER_SOCK=/var/run/docker.sock", "DOCKER_SOCK=falso/socket"),
        ("ESPERA_SALUD=60", "ESPERA_SALUD=1"),
        ("ESPERA_DESCARGA=180", "ESPERA_DESCARGA=5"),
    ):
        assert original in guion
        guion = guion.replace(original, cambiado)
    # Sin permiso de ejecución, como lo deja un git pull que reemplaza el fichero.
    (tmp_path / "docker-update.sh").write_text(guion, encoding="utf-8", newline="\n")
    (tmp_path / "docker-update.sh").chmod(0o644)
    for fichero in ("docker-puertos.sh", VIGILANTE):
        (tmp_path / fichero).write_text((RAIZ / fichero).read_text(encoding="utf-8"), encoding="utf-8", newline="\n")
    _escribirScript(tmp_path / "falso/docker", DOCKER_FALSO)
    _escribirScript(tmp_path / "falso/git", GIT_FALSO)
    (tmp_path / "falso/socket").touch()
    (tmp_path / "falso/enMarcha").write_text("1.2.0\n", encoding="utf-8")
    (tmp_path / "version.py").write_text('__version__ = "1.2.0"\n', encoding="utf-8")
    (tmp_path / ".env").write_text("SECRET_KEY=x\n", encoding="utf-8")
    (tmp_path / "docker-compose.yml").touch()
    (tmp_path / "config.ini").write_text("[server]\nport = 3080\n", encoding="utf-8")
    return tmp_path


def _pasada(proyecto: Path, solicitar: bool = True, **entorno: str) -> subprocess.CompletedProcess:
    """Una pasada del temporizador, con la petición ya dejada por la web."""
    if solicitar:
        (proyecto / "data/actualizacion/solicitada.json").write_text(
            json.dumps({"solicitadaEn": SOLICITADA_EN}), encoding="utf-8")
    ruta = str(proyecto / "falso") + os.pathsep + os.environ["PATH"]
    return subprocess.run(["sh", VIGILANTE], cwd=proyecto, env={**os.environ, **entorno, "PATH": ruta},
                          capture_output=True, text=True, encoding="utf-8", timeout=90)


def _estado(proyecto: Path) -> dict:
    return json.loads((proyecto / "data/actualizacion/estado.json").read_text(encoding="utf-8"))


def _enMarcha(proyecto: Path) -> str:
    return (proyecto / "falso/enMarcha").read_text(encoding="utf-8").strip()


def _progresos(proyecto: Path) -> list[dict]:
    lineas = (proyecto / "falso/progresos").read_text(encoding="utf-8").splitlines()
    return [json.loads(linea) for linea in lineas]


def testActualizaAunqueElScriptNoSeaEjecutable(proyecto):
    resultado = _pasada(proyecto)
    estado = _estado(proyecto)
    assert estado["estado"] == "ok", resultado.stdout + resultado.stderr
    assert estado["solicitadaEn"] == SOLICITADA_EN
    assert _enMarcha(proyecto) == "1.3.0"
    assert {p["paso"] for p in _progresos(proyecto)} >= {1, 3, 4, 5}
    assert not any(p["volviendo"] for p in _progresos(proyecto))


def testNoDejaRestosEnElBuzon(proyecto):
    _pasada(proyecto)
    nombres = {r.name for r in (proyecto / "data/actualizacion").iterdir()}
    assert nombres == {"estado.json", "progreso.json", "latido"}


def testSinPeticionSoloDejaElLatido(proyecto):
    _pasada(proyecto, solicitar=False)
    assert [r.name for r in (proyecto / "data/actualizacion").iterdir()] == ["latido"]
    assert not (proyecto / "falso/llamadas").exists()


def testVersionQueNoRespondeVuelveALaAnterior(proyecto, monkeypatch):
    _pasada(proyecto, FALLA_SALUD="1.3.0")
    assert _estado(proyecto)["estado"] == "fallo"
    assert _enMarcha(proyecto) == "1.2.0"
    monkeypatch.setattr(actualizacion.cfg_ini, "UPDATE_DIR", str(proyecto / "data/actualizacion"))
    assert actualizacion.estado()["ultimo"]["progreso"]["volviendo"] is True


def testReintentarTrasUnFalloTambienPuedeVolver(proyecto):
    """Tras el primer fallo version.py ya es la 1.3.0, pero la que funciona es la 1.2.0."""
    _pasada(proyecto, FALLA_SALUD="1.3.0")
    (proyecto / "falso/progresos").unlink()
    _pasada(proyecto, FALLA_SALUD="1.3.0")
    assert _estado(proyecto)["estado"] == "fallo"
    assert _enMarcha(proyecto) == "1.2.0"
    assert _progresos(proyecto)[-1]["volviendo"] is True


def testUpFallidoVuelveAtrasYNoSeDaPorBueno(proyecto):
    """La anterior sigue respondiendo: no puede pasar por la nueva."""
    _pasada(proyecto, FALLA_UP="1.3.0")
    assert _estado(proyecto)["estado"] == "fallo"
    assert _enMarcha(proyecto) == "1.2.0"
    assert _progresos(proyecto)[-1]["volviendo"] is True


@pytest.mark.skipif(shutil.which("timeout") is None, reason="hace falta timeout (coreutils)")
def testDescargaColgadaSeCortaYSePuedeReintentar(proyecto):
    inicio = time.monotonic()
    _pasada(proyecto, CUELGA_PULL="1")
    assert time.monotonic() - inicio < 45
    estado = _estado(proyecto)
    assert estado["estado"] == "fallo"
    assert "La descarga no ha terminado" in estado["detalle"]
    assert _enMarcha(proyecto) == "1.2.0"
    assert "compose" not in (proyecto / "falso/llamadas").read_text(encoding="utf-8")
    _pasada(proyecto)
    assert _estado(proyecto)["estado"] == "ok"
    assert _enMarcha(proyecto) == "1.3.0"


def testDescargaFallidaNoTocaElContenedor(proyecto):
    _pasada(proyecto, FALLA_PULL="1")
    estado = _estado(proyecto)
    assert (estado["estado"], estado["codigo"]) == ("fallo", 1)
    assert "No se pudo descargar" in estado["detalle"]
    assert _enMarcha(proyecto) == "1.2.0"


def testElServicioDePermisosPuedeEntrarEnCarpetasPrivadas():
    """Con cap_drop ALL, chown -R necesita DAC_READ_SEARCH para /data/tls (0700)."""
    compose = (RAIZ / "docker-compose.yml").read_text(encoding="utf-8")
    servicio = compose.split("  dockermanager-permisos:\n", 1)[1].split("\n  dockermanager:\n", 1)[0]
    assert "cap_add: [CHOWN, DAC_READ_SEARCH]" in servicio


def testSiFallaElArranqueSeVeElLogDePermisos(proyecto):
    _pasada(proyecto, FALLA_UP="1.3.0")
    llamadas = (proyecto / "falso/llamadas").read_text(encoding="utf-8")
    assert "compose logs --tail 40 dockermanager dockermanager-permisos" in llamadas


def _crearCerrojo(proyecto: Path, pid: str | None, minutos: int = 0) -> Path:
    cerrojo = proyecto / "data/actualizacion/.cerrojo"
    cerrojo.mkdir()
    momento = time.time() - minutos * 60
    if pid is not None:
        (cerrojo / "pid").write_text(pid, encoding="utf-8")
        os.utime(cerrojo / "pid", (momento, momento))
    os.utime(cerrojo, (momento, momento))
    return cerrojo


@pytest.mark.parametrize("pid, minutos", [
    ("99999999", 0),  # el proceso ya no existe
    ("basura", 0),
    (None, 5),        # lo dejó una versión anterior del vigilante, que no escribía el pid
])
def testCerrojoHuerfanoSeRecupera(proyecto, pid, minutos):
    cerrojo = _crearCerrojo(proyecto, pid, minutos)
    _pasada(proyecto)
    assert _estado(proyecto)["estado"] == "ok"
    assert not cerrojo.exists()


def testCerrojoRecienCreadoSeRespeta(proyecto):
    cerrojo = _crearCerrojo(proyecto, None)
    _pasada(proyecto)
    assert cerrojo.exists()
    assert (proyecto / "data/actualizacion/solicitada.json").exists()


@pytest.mark.parametrize("minutos, seRespeta", [(5, True), (90, False)])
def testCerrojoConProcesoVivo(proyecto, minutos, seRespeta):
    # El pid tiene que ser el que ve el shell: en Git Bash no es el de Windows.
    with subprocess.Popen(["sh", "-c", "echo $$; read x"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          text=True) as proceso:
        try:
            _crearCerrojo(proyecto, proceso.stdout.readline().strip(), minutos)
            _pasada(proyecto)
            assert (proyecto / "data/actualizacion/solicitada.json").exists() is seRespeta
        finally:
            proceso.stdin.close()


@pytest.mark.skipif(sys.platform == "win32", reason="crear enlaces simbólicos exige privilegios en Windows")
def testEnlaceSimbolicoPlantadoNoSeSigue(proyecto):
    victima = proyecto / "victima"
    victima.write_text("intacto", encoding="utf-8")
    for nombre in ("estado.json.tmp", "progreso.json.tmp", "estado.json", "progreso.json"):
        (proyecto / "data/actualizacion" / nombre).symlink_to(victima)
    _pasada(proyecto)
    assert victima.read_text(encoding="utf-8") == "intacto"
    assert _estado(proyecto)["estado"] == "ok"
