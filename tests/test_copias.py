"""Tests de las copias de carpetas (copias.py y /api/copias) con un Docker falso y tar de verdad."""

import io
import json
import os
import sys
import tarfile
import threading
import time
from types import SimpleNamespace

import docker.errors
import pytest
from fastapi.testclient import TestClient

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, RAIZ)

import copias  # noqa: E402

# Nombre largo y no ASCII: obliga a usar cabeceras PAX.
LARGO = "ñ" * 120 + ".txt"


def tarDocker(entradas: dict[str, bytes | None], enlaces: dict[str, tuple[bytes, str]] | None = None) -> bytes:
    """Tar como el de ``docker cp``: None es una carpeta; ``enlaces`` son (tipo, destino)."""
    memoria = io.BytesIO()
    with tarfile.open(fileobj=memoria, mode="w", format=tarfile.PAX_FORMAT) as salida:
        for nombre, datos in entradas.items():
            info = tarfile.TarInfo(nombre)
            info.uid, info.gid = 999, 998
            if datos is None:
                info.type, info.mode = tarfile.DIRTYPE, 0o700
                salida.addfile(info)
            else:
                info.size = len(datos)
                salida.addfile(info, io.BytesIO(datos))
        for nombre, (tipo, destino) in (enlaces or {}).items():
            info = tarfile.TarInfo(nombre)
            info.type, info.linkname = tipo, destino
            salida.addfile(info)
    return memoria.getvalue()


class ContenedorFalso:
    def __init__(self, nombre: str, carpetas: dict[str, bytes], estado: str = "running",
                 enlaces: dict[str, str] | None = None) -> None:
        self.name, self.id, self.status = nombre, (nombre.encode().hex() * 64)[:64], estado
        self.attrs = {"Id": self.id, "Config": {"Env": ["CLAVE=secreta"]}}
        self.hecho: list[str] = []
        self.antesDeLeer = lambda: None
        self._carpetas, self._enlaces = carpetas, enlaces or {}

    def get_archive(self, ruta: str):
        self.hecho.append(f"leer {ruta}")
        self.antesDeLeer()
        if ruta in self._enlaces:
            return iter([b""]), {"linkTarget": self._enlaces[ruta]}
        if ruta not in self._carpetas:
            raise docker.errors.NotFound("no existe")
        datos = self._carpetas[ruta]
        return (datos[i:i + 700] for i in range(0, len(datos), 700)), {"linkTarget": ""}

    def pause(self) -> None:
        self.hecho.append("pause")
        self.status = "paused"

    def unpause(self) -> None:
        self.hecho.append("unpause")
        self.status = "running"

    def reload(self) -> None:
        pass


class DockerFalso:
    def __init__(self, *contenedores: ContenedorFalso) -> None:
        self._todos = contenedores
        self.containers = SimpleNamespace(get=self._get)

    def _get(self, referencia: str) -> ContenedorFalso:
        for contenedor in self._todos:
            if referencia in (contenedor.name, contenedor.id):
                return contenedor
        raise docker.errors.NotFound("no existe")

    def close(self) -> None:
        pass


@pytest.fixture
def web() -> ContenedorFalso:
    return ContenedorFalso("web", {
        "/var/datos": tarDocker({"datos": None, "datos/a.txt": b"hola", f"datos/{LARGO}": b"largo"},
                                {"datos/duro": (tarfile.LNKTYPE, "datos/a.txt"),
                                 "datos/simbolico": (tarfile.SYMTYPE, "a.txt")}),
        "/app/config.ini": tarDocker({"config.ini": b"x=1"}),
    }, enlaces={"/alias": "/var/datos"})


@pytest.fixture
def crear(tmp_path):
    def _crear(*contenedores: ContenedorFalso, **opciones) -> copias.ServicioCopias:
        argumentos = {"caducidadSegundos": 60, "espacioLibreMinimo": 0, **opciones}
        return copias.ServicioCopias(lambda: DockerFalso(*contenedores), str(tmp_path / "temporal"), **argumentos)
    return _crear


def esperar(servicio: copias.ServicioCopias) -> dict:
    """Espera a que termine la copia en curso y devuelve su estado."""
    servicio._hilo.join(10)
    return servicio.estado()


def pedir(nombre: str, *rutas: str) -> list[dict]:
    return [{"contenedor": nombre, "rutas": list(rutas)}]


# ── Contenido ─────────────────────────────────────────────────────────────────
def test_copia_completa(crear, web):
    servicio = crear(web)
    servicio.iniciar(pedir("web", "/var/datos", "/app/config.ini"))
    estado = esperar(servicio)
    assert estado["estado"] == "lista" and estado["tamano"] > 0 and estado["leidos"] > 0
    ruta, nombre = servicio.descarga(estado["id"])
    assert nombre.startswith("copia-web-") and nombre.endswith(".tar.gz")
    with tarfile.open(ruta) as fichero:
        assert set(fichero.getnames()) == {
            "web/var/datos", "web/var/datos/a.txt", f"web/var/datos/{LARGO}", "web/var/datos/duro",
            "web/var/datos/simbolico", "web/app/config.ini"}
        assert fichero.extractfile("web/var/datos/a.txt").read() == b"hola"
        assert fichero.extractfile("web/var/datos/duro").read() == b"hola"
        assert fichero.getmember("web/var/datos/simbolico").linkname == "a.txt"
        assert fichero.getmember("web/var/datos/a.txt").uid == 999
        assert fichero.getmember("web/var/datos").mode == 0o700


def test_ruta_que_es_un_enlace_se_sigue(crear, web):
    servicio = crear(web)
    servicio.iniciar(pedir("web", "/alias"))
    with tarfile.open(servicio.descarga(esperar(servicio)["id"])[0]) as fichero:
        assert "web/var/datos/a.txt" in fichero.getnames()


@pytest.mark.parametrize("incluir", [True, False])
def test_la_configuracion_solo_va_si_se_pide(crear, web, incluir):
    servicio = crear(web)
    servicio.iniciar(pedir("web", "/app/config.ini"), incluirConfiguracion=incluir)
    with tarfile.open(servicio.descarga(esperar(servicio)["id"])[0]) as fichero:
        assert ("web/docker-inspect.json" in fichero.getnames()) is incluir
        if incluir:
            datos = json.load(fichero.extractfile("web/docker-inspect.json"))
            assert datos["Config"]["Env"] == ["CLAVE=secreta"]


def test_el_panel_no_se_copia_la_propia_copia(crear, monkeypatch):
    panel = ContenedorFalso("panel", {"/data": tarDocker({
        "data": None, "data/config.json": b"{}", "data/copias-temporales/x.tar.gz": b"0" * 50})})
    servicio = crear(panel, idPropio=panel.id[:12])
    # La carpeta real del test no es /data: se comprueba la regla con la ruta de producción.
    original = copias._contiene
    monkeypatch.setattr(copias, "_contiene", lambda carpeta, ruta: original(
        "/data/copias-temporales" if carpeta == servicio._carpeta else carpeta, ruta))
    servicio.iniciar(pedir("panel", "/data"))
    estado = esperar(servicio)
    with tarfile.open(servicio.descarga(estado["id"])[0]) as fichero:
        assert fichero.getnames() == ["panel/data", "panel/data/config.json"]
    assert "pause" not in panel.hecho and "en marcha" in estado["avisos"][0]


# ── Pausa ─────────────────────────────────────────────────────────────────────
def test_pausa_y_reanuda(crear, web):
    servicio = crear(web)
    servicio.iniciar(pedir("web", "/app/config.ini"))
    esperar(servicio)
    assert web.hecho == ["pause", "leer /app/config.ini", "unpause"]


@pytest.mark.parametrize("estado, opciones, pausar", [
    ("running", {}, False), ("exited", {}, True), ("paused", {}, True), ("running", {"noPausables": ["web"]}, True),
])
def test_casos_en_los_que_no_se_pausa(crear, web, estado, opciones, pausar):
    web.status = estado
    servicio = crear(web, **opciones)
    servicio.iniciar(pedir("web", "/app/config.ini"), pausar=pausar)
    assert esperar(servicio)["estado"] == "lista"
    assert web.hecho == ["leer /app/config.ini"] and web.status == estado


def test_si_falla_se_reanuda_y_no_queda_fichero(crear, web, tmp_path):
    servicio = crear(web)
    servicio.iniciar(pedir("web", "/app/config.ini", "/no/existe"))
    estado = esperar(servicio)
    assert estado["estado"] == "error" and "/no/existe no existe en web" in estado["error"]
    assert web.status == "running" and not list((tmp_path / "temporal").glob("*.tar.gz"))


def test_si_no_se_puede_reanudar_se_avisa(crear, web):
    def fallar() -> None:
        raise docker.errors.APIError("imposible")
    web.unpause = fallar
    servicio = crear(web)
    servicio.iniciar(pedir("web", "/app/config.ini"))
    estado = esperar(servicio)
    assert estado["estado"] == "error" and "en pausa" in estado["error"]


def test_al_arrancar_se_reanuda_lo_que_quedo_en_pausa(crear, web, tmp_path):
    web.status = "paused"
    carpeta = tmp_path / "temporal"
    carpeta.mkdir()
    (carpeta / copias.nombrePausados).write_text(json.dumps([web.id, "borrado"]), encoding="utf-8")
    (carpeta / "vieja.tar.gz").write_bytes(b"x")
    crear(web).recuperar()
    assert web.status == "running" and not carpeta.exists()


@pytest.mark.parametrize("error", [docker.errors.DockerException("sin daemon"), ConnectionError("cortado")])
def test_si_docker_no_responde_al_arrancar_no_se_olvida_la_pausa(tmp_path, error):
    (tmp_path / copias.nombrePausados).write_text('["abc"]', encoding="utf-8")

    def fallar() -> None:
        raise error
    copias.ServicioCopias(fallar, str(tmp_path), 60, 0).recuperar()
    assert (tmp_path / copias.nombrePausados).exists()


# ── Errores y cancelación ─────────────────────────────────────────────────────
def test_lectura_cortada_no_se_da_por_buena(crear):
    cortado = ContenedorFalso("web", {"/d": tarDocker({"d/a": b"1" * 5000})[:3000]})
    servicio = crear(cortado)
    servicio.iniciar(pedir("web", "/d"))
    estado = esperar(servicio)
    assert estado["estado"] == "error" and "se cortó" in estado["error"]


def test_sin_espacio_se_corta(crear, web):
    servicio = crear(web, espacioLibreMinimo=10**18)
    servicio.iniciar(pedir("web", "/app/config.ini"))
    assert "espacio" in esperar(servicio)["error"]


def test_una_sola_copia_a_la_vez_y_se_puede_cancelar(crear, web, tmp_path):
    leyendo, seguir = threading.Event(), threading.Event()
    web.antesDeLeer = lambda: (leyendo.set(), seguir.wait(10))
    servicio = crear(web)
    trabajo = servicio.iniciar(pedir("web", "/var/datos"))
    assert leyendo.wait(10)
    with pytest.raises(copias.CopiaEnCurso):
        servicio.iniciar(pedir("web", "/app/config.ini"))
    with pytest.raises(copias.CopiaNoDisponible):
        servicio.descarga(trabajo["id"])
    servicio.descartar(trabajo["id"])
    seguir.set()
    assert esperar(servicio)["estado"] == "cancelada"
    assert web.status == "running" and not list((tmp_path / "temporal").glob("*.tar.gz"))


def test_caduca_y_se_borra(crear, web, tmp_path):
    reloj = [1_000_000.0]
    servicio = crear(web, ahora=lambda: reloj[0])
    servicio.iniciar(pedir("web", "/app/config.ini"))
    ident = esperar(servicio)["id"]
    reloj[0] += 61
    with pytest.raises(copias.CopiaNoDisponible):
        servicio.descarga(ident)
    assert servicio.estado() is None and not list((tmp_path / "temporal").glob("*.tar.gz"))


def test_una_copia_nueva_sustituye_a_la_anterior(crear, web, tmp_path):
    servicio = crear(web)
    for _ in range(2):
        servicio.iniciar(pedir("web", "/app/config.ini"))
        esperar(servicio)
    assert len(list((tmp_path / "temporal").glob("*.tar.gz"))) == 1


@pytest.mark.parametrize("ruta", ["relativa", "", "/", "//", "/a/../etc", "/proc", "/sys/kernel", "/dev/sda", "/a\0b", None, 3])
def test_rutas_rechazadas(ruta):
    with pytest.raises(copias.SeleccionInvalida):
        copias.normalizarRutas([ruta])


def test_rutas_solapadas_se_copian_una_vez():
    assert copias.normalizarRutas(["/data/x", "/data/", "/data", "/database", "//otra"]) == ("/data", "/database", "/otra")


@pytest.mark.parametrize("seleccion", [None, [], "web", [{}], [{"contenedor": "web"}], pedir("web"), pedir("nadie", "/d"),
                                       pedir("web", "/d") * 2])
def test_selecciones_rechazadas(crear, web, seleccion):
    with pytest.raises(copias.SeleccionInvalida):
        crear(web).iniciar(seleccion)


def test_carpetas_disponibles():
    listado = [{"Id": "a" * 64, "Names": ["/web"], "State": "running", "Labels": {"com.docker.compose.project": "tienda"},
                "Mounts": [{"Type": "volume", "Name": "datos", "Destination": "/data", "RW": True},
                           {"Type": "bind", "Source": "/srv/c.ini", "Destination": "/c.ini", "RW": False},
                           {"Type": "bind", "Source": "/var/run/docker.sock", "Destination": "/var/run/docker.sock"},
                           {"Type": "tmpfs", "Destination": "/tmp"}]},
               {"Id": "b" * 64, "Names": ["/api"], "Mounts": None, "Labels": None}]
    api, web = copias.carpetasDisponibles(listado)
    assert api["nombre"] == "api" and api["carpetas"] == []
    assert web["carpetas"] == [{"ruta": "/c.ini", "tipo": "bind", "origen": "/srv/c.ini", "escritura": False},
                               {"ruta": "/data", "tipo": "volume", "origen": "datos", "escritura": True}]


# ── API ───────────────────────────────────────────────────────────────────────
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
def cliente(main, crear, web, monkeypatch):
    monkeypatch.setattr(main, "_servicioCopias", crear(web))
    monkeypatch.setattr(main, "load_config", lambda: {"username": "admin"})
    monkeypatch.setattr(main, "_sesion_valida", lambda token: token == "buena")
    cliente = TestClient(main.app)
    cliente.cookies.set("dm_session", "buena")
    return cliente


def test_api_de_principio_a_fin(cliente):
    assert cliente.get("/api/copias").json()["copia"] is None
    respuesta = cliente.post("/api/copias", json={"seleccion": pedir("web", "/var/datos")})
    assert respuesta.status_code == 202
    ident = respuesta.json()["copia"]["id"]
    limite = time.monotonic() + 10
    while (copia := cliente.get("/api/copias").json()["copia"])["estado"] == "preparando":
        assert time.monotonic() < limite
        time.sleep(0.02)
    assert "ruta" not in copia
    descarga = cliente.get(f"/api/copias/{ident}/descarga", headers={"Accept-Encoding": "gzip"})
    assert descarga.status_code == 200 and "attachment" in descarga.headers["content-disposition"]
    # Ni recomprimida ni sin tamaño por GZipMiddleware.
    assert int(descarga.headers["content-length"]) == copia["tamano"] == len(descarga.content)
    with tarfile.open(fileobj=io.BytesIO(descarga.content)) as fichero:
        assert fichero.extractfile("web/var/datos/a.txt").read() == b"hola"
    assert cliente.delete(f"/api/copias/{ident}").status_code == 200
    assert cliente.get(f"/api/copias/{ident}/descarga").status_code == 404


@pytest.mark.parametrize("cuerpo", [{}, {"seleccion": pedir("web", "/proc")},
                                    {"seleccion": pedir("web", "/var/datos"), "pausar": "no"}])
def test_api_rechaza_lo_invalido(cliente, cuerpo):
    assert cliente.post("/api/copias", json=cuerpo).status_code == 400


@pytest.mark.parametrize("metodo, ruta", [("get", "/api/copias"), ("get", "/api/copias/carpetas"), ("post", "/api/copias"),
                                          ("get", "/api/copias/x/descarga"), ("delete", "/api/copias/x")])
def test_api_exige_sesion(cliente, metodo, ruta):
    cliente.cookies.clear()
    assert getattr(cliente, metodo)(ruta).status_code == 401


@pytest.mark.parametrize("fichero", ["Dockerfile", "install.sh"])
def test_el_modulo_se_copia_al_desplegar(fichero):
    with open(os.path.join(RAIZ, fichero), encoding="utf-8") as contenido:
        assert " copias.py" in contenido.read()
