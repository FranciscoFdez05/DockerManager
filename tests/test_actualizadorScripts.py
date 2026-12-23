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
import tarfile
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
    inspect*) echo "${IMAGEN_FALSA:-dockermanager}:$enMarcha" ;;
    "image inspect"*) exit 0 ;;
    pull*) [ -n "$FALLA_IMAGEN" ] && exit 1 ;;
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

# SIN_RELEASES: releases/latest no redirige a ninguna. FALLA_RELEASE: sin respuesta.
CURL_FALSO = r"""#!/bin/sh
for url; do :; done
echo "$url" >> falso/llamadasCurl
[ -z "$FALLA_RELEASE" ] || exit 22
case "$url" in
    */releases/latest) [ -n "$SIN_RELEASES" ] && printf '%s' "${url%/latest}" || printf '%s' "${url%latest}tag/v1.3.0" ;;
    *.tar.gz)
        while [ $# -gt 0 ]; do [ "$1" = -o ] && cp falso/paquete.tar.gz "$2"; shift; done ;;
esac
"""

# CUELGA_FETCH: la descarga no termina, como con la red cortada a mitad.
# FALLA_FETCH: la descarga sale con error.
# CODIGO_CAMBIADO: el código no es el de la etiqueta.
GIT_FALSO = r"""#!/bin/sh
echo "$*" >> falso/llamadasGit
[ "$1" = fetch ] && [ -n "$CUELGA_FETCH" ] && exec sleep 60
[ "$1" = fetch ] && [ -n "$FALLA_FETCH" ] && exit 1
case "$1" in merge|pull) echo '__version__ = "1.3.0"' > version.py ;; esac
case "$*" in *" diff "*) [ -z "$CODIGO_CAMBIADO" ] || exit 1 ;; esac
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
    for fichero in ("docker-puertos.sh", "docker-imagen.sh", VIGILANTE):
        (tmp_path / fichero).write_text((RAIZ / fichero).read_text(encoding="utf-8"), encoding="utf-8", newline="\n")
    _escribirScript(tmp_path / "falso/docker", DOCKER_FALSO)
    _escribirScript(tmp_path / "falso/git", GIT_FALSO)
    _escribirScript(tmp_path / "falso/curl", CURL_FALSO)
    (tmp_path / ".git").mkdir()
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
    _pasada(proyecto, CUELGA_FETCH="1")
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
    _pasada(proyecto, FALLA_FETCH="1")
    estado = _estado(proyecto)
    assert (estado["estado"], estado["codigo"]) == ("fallo", 1)
    assert "No se pudo descargar" in estado["detalle"]
    assert _enMarcha(proyecto) == "1.2.0"


def _llamadas(proyecto: Path, nombre: str = "llamadas") -> list[str]:
    return (proyecto / "falso" / nombre).read_text(encoding="utf-8").splitlines()


def testPasaALaUltimaReleaseYDescargaSuImagen(proyecto):
    _pasada(proyecto)
    assert "merge --ff-only refs/tags/v1.3.0" in _llamadas(proyecto, "llamadasGit")
    llamadas = _llamadas(proyecto)
    assert "pull ghcr.io/franciscofdez05/dockermanager:1.3.0" in llamadas
    assert "tag ghcr.io/franciscofdez05/dockermanager:1.3.0 dockermanager:1.3.0" in llamadas
    assert "compose build" not in llamadas


def testLaImagenSaleDelRepositorioDeConfigIni(proyecto):
    with (proyecto / "config.ini").open("a", encoding="utf-8") as f:
        f.write("[actualizacion]\nrepositorio = Otro/MiFork\n")
    _pasada(proyecto)
    assert "pull ghcr.io/otro/mifork:1.3.0" in _llamadas(proyecto)


@pytest.mark.parametrize("fallo", ["FALLA_IMAGEN", "CODIGO_CAMBIADO"])
def testSinImagenPublicadaSeConstruye(proyecto, fallo):
    _pasada(proyecto, **{fallo: "1"})
    assert _estado(proyecto)["estado"] == "ok"
    assert _enMarcha(proyecto) == "1.3.0"
    llamadas = _llamadas(proyecto)
    assert "compose build" in llamadas
    assert any(ll.startswith("pull ") for ll in llamadas) is (fallo == "FALLA_IMAGEN")


def testSinSaberLaUltimaReleaseNoSeTocaNada(proyecto):
    _pasada(proyecto, FALLA_RELEASE="1")
    assert _estado(proyecto)["estado"] == "fallo"
    assert _enMarcha(proyecto) == "1.2.0"
    assert "compose" not in (proyecto / "falso/llamadas").read_text(encoding="utf-8")


IMAGEN_PUBLICADA = "ghcr.io/franciscofdez05/dockermanager"


def _empaquetar(destino: Path, version: str) -> Path:
    # Rutas relativas: en Git Bash, tar toma «C:» por el nombre de otro equipo.
    subprocess.run(["sh", str(RAIZ / "tools/release/empaquetar.sh").replace(os.sep, "/"), version, IMAGEN_PUBLICADA, "dist"],
                   cwd=destino, check=True, capture_output=True, timeout=60)
    return destino / f"dist/dockermanager-docker-{version}.tar.gz"


def testElPaqueteLlevaLoNecesarioYNadaMas(tmp_path):
    with tarfile.open(_empaquetar(tmp_path, "9.9.9")) as paquete:
        nombres = {m.name.removeprefix("dockermanager/") for m in paquete.getmembers() if m.isfile()}
        compose = paquete.extractfile("dockermanager/docker-compose.yml").read().decode("utf-8")
        ejemplo = paquete.extractfile("dockermanager/.env.example").read().decode("utf-8")
    assert nombres == {
        ".env.example", "config.ini", "Caddyfile", "CHANGELOG.md", "LICENSE", "LEEME.md", "version.py",
        "docker-compose.yml", "docker-up.sh", "docker-update.sh", "docker-puertos.sh", "docker-imagen.sh",
        "tools/actualizador/dockermanager-actualizador.sh", "tools/actualizador/instalar-vigilante.sh"}
    assert compose.count(IMAGEN_PUBLICADA + ":${DOCKERMANAGER_VERSION:-9.9.9}") == 2
    assert "build:" not in compose
    assert all(not linea.split("=", 1)[1] for linea in ejemplo.splitlines() if linea and not linea.startswith("#"))


@pytest.fixture
def instaladoDelPaquete(proyecto) -> Path:
    """Instalación sin clon, con el .tar.gz de la 1.3.0 publicado."""
    (proyecto / ".git").rmdir()
    compose = "    image: " + IMAGEN_PUBLICADA + ":${DOCKERMANAGER_VERSION:-1.2.0}\n"
    (proyecto / "docker-compose.yml").write_text(compose, encoding="utf-8")
    nuevo = proyecto / "falso/dockermanager"
    nuevo.mkdir()
    (nuevo / "docker-compose.yml").write_text(compose.replace("1.2.0", "1.3.0"), encoding="utf-8")
    (nuevo / "version.py").write_text('__version__ = "1.3.0"\n', encoding="utf-8", newline="\n")
    (nuevo / "config.ini").write_text("[server]\nport = 9999\n", encoding="utf-8")
    with tarfile.open(proyecto / "falso/paquete.tar.gz", "w:gz") as paquete:
        paquete.add(nuevo, "dockermanager")
    return proyecto


def testSinClonSeActualizaConElPaquete(instaladoDelPaquete):
    _pasada(instaladoDelPaquete, IMAGEN_FALSA=IMAGEN_PUBLICADA)
    estado = _estado(instaladoDelPaquete)
    assert estado["estado"] == "ok", estado["detalle"]
    assert _enMarcha(instaladoDelPaquete) == "1.3.0"
    assert "port = 3080" in (instaladoDelPaquete / "config.ini").read_text(encoding="utf-8")
    assert "1.2.0" in (instaladoDelPaquete / "docker-compose.yml.anterior").read_text(encoding="utf-8")
    llamadas = _llamadas(instaladoDelPaquete)
    assert f"pull {IMAGEN_PUBLICADA}:1.3.0" in llamadas and "compose build" not in llamadas
    assert not list(instaladoDelPaquete.glob(".paquete.*"))


def testSinClonTambienVuelveALaAnterior(instaladoDelPaquete):
    _pasada(instaladoDelPaquete, IMAGEN_FALSA=IMAGEN_PUBLICADA, FALLA_SALUD="1.3.0")
    assert _estado(instaladoDelPaquete)["estado"] == "fallo"
    assert _enMarcha(instaladoDelPaquete) == "1.2.0"
    assert f"image inspect {IMAGEN_PUBLICADA}:1.2.0" in _llamadas(instaladoDelPaquete)


def testPaqueteDeOtraVersionNoSeInstala(instaladoDelPaquete):
    (instaladoDelPaquete / "falso/paquete.tar.gz").write_bytes(b"no es un tar")
    _pasada(instaladoDelPaquete, IMAGEN_FALSA=IMAGEN_PUBLICADA)
    assert _estado(instaladoDelPaquete)["estado"] == "fallo"
    assert "1.2.0" in (instaladoDelPaquete / "version.py").read_text(encoding="utf-8")
    assert not list(instaladoDelPaquete.glob(".paquete.*"))


def testSinReleasesSeSigueLaRama(proyecto):
    _pasada(proyecto, SIN_RELEASES="1")
    assert "pull --ff-only" in _llamadas(proyecto, "llamadasGit")
    assert _enMarcha(proyecto) == "1.3.0"


@pytest.mark.skipif(shutil.which("git") is None, reason="hace falta git")
def testSoloSeDescargaLaImagenSiElCodigoEsElDeLaRelease(tmp_path):
    """Con git de verdad: qué cambios obligan a construir y cuáles no."""
    def git(*args: str) -> None:
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "core.autocrlf=false",
                        "-c", "commit.gpgsign=false", "-c", "tag.gpgsign=false", *args],
                       cwd=tmp_path, check=True, capture_output=True)

    def esLaRelease(version: str = "1.0.0") -> bool:
        orden = f". ./docker-imagen.sh; codigo_de_la_release {version}"
        return subprocess.run(["sh", "-c", orden], cwd=tmp_path, timeout=30).returncode == 0

    (tmp_path / "docker-imagen.sh").write_text((RAIZ / "docker-imagen.sh").read_text(encoding="utf-8"),
                                               encoding="utf-8", newline="\n")
    assert not esLaRelease()  # sin repositorio: un .zip descargado
    (tmp_path / "static").mkdir()
    for nombre in ("Dockerfile", ".dockerignore", "requirements.txt", "main.py", "config.ini", "static/app.js"):
        (tmp_path / nombre).write_text("a\n", encoding="utf-8", newline="\n")
    git("init", "-q")
    git("add", ".")
    git("commit", "-qm", "x")
    git("tag", "-a", "v1.0.0", "-m", "x")
    assert esLaRelease() and not esLaRelease("2.0.0")

    (tmp_path / "config.ini").write_text("otro puerto\n", encoding="utf-8")
    assert esLaRelease()
    for nombre in ("main.py", "static/app.js"):
        (tmp_path / nombre).write_text("cambiado\n", encoding="utf-8", newline="\n")
        assert not esLaRelease(), nombre
        git("checkout", "--", nombre)
    (tmp_path / "static/nuevo.js").write_text("b\n", encoding="utf-8")
    assert not esLaRelease()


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
