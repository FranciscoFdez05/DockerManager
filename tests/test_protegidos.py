"""Contenedores protegidos ([docker] contenedores_protegidos, el Caddy propio).

La web no debe poder detener, pausar, eliminar ni desconectar de su red el
proxy por el que se entra a ella: desde aquí ya no se podría deshacer.
"""

import os
import sys
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, RAIZ)

import seguridad  # noqa: E402

PROTEGIDO = "dockermanager-caddy"


class ContenedorFalso:
    def __init__(self, nombre: str) -> None:
        self.name = nombre
        self.hecho: list[str] = []

    def __getattr__(self, operacion: str):
        if operacion in ("start", "stop", "restart", "pause", "unpause", "remove"):
            return lambda **kwargs: self.hecho.append(operacion)
        raise AttributeError(operacion)


class DockerFalso:
    def __init__(self) -> None:
        self.porNombre = {n: ContenedorFalso(n) for n in (PROTEGIDO, "dockermanager", "web")}
        self.desconectados: list[str] = []
        self.api = SimpleNamespace(containers=lambda all=False: [
            {"Id": n.ljust(64, "0"), "Names": [f"/{n}"], "Image": "img", "State": "running", "Status": "Up",
             "Labels": {"com.docker.compose.project": "dockermanager"}}
            for n in self.porNombre
        ], inspect_container=lambda ident: {})
        self.containers = SimpleNamespace(
            get=lambda ident: self.porNombre[ident],
            list=lambda all=True, filters=None: [self.porNombre[PROTEGIDO], self.porNombre["dockermanager"]],
        )
        self.networks = SimpleNamespace(get=lambda nombre: SimpleNamespace(
            disconnect=lambda ident: self.desconectados.append(ident)))


@pytest.fixture
def main():
    anterior = os.getcwd()
    os.chdir(RAIZ)
    try:
        import main as modulo
    finally:
        os.chdir(anterior)
    return modulo


@pytest.fixture
def docker(main, monkeypatch):
    falso = DockerFalso()
    monkeypatch.setattr(main, "dockerProveedor", SimpleNamespace(obtener=lambda: falso, cerrar=lambda: None))
    monkeypatch.setattr(main.cfg_ini, "contenedoresProtegidos", frozenset({PROTEGIDO}))
    return falso


@pytest.fixture
def cliente(main, docker, tmp_path, monkeypatch):
    monkeypatch.setattr(main, "_credenciales", seguridad.AlmacenCredenciales(str(tmp_path / "config.json")))
    monkeypatch.setattr(main, "_sesion", seguridad.GestorSesion(str(tmp_path / "session.json"), "clave", 3600))
    monkeypatch.setattr(main, "_proxies_confiables", [])
    monkeypatch.setattr(main.cfg_ini, "BCRYPT_COST", 4)
    main._hash_relleno.cache_clear()
    cliente = TestClient(main.app)
    assert cliente.post("/api/auth/setup", json={"username": "admin", "password": "secreto123",
                                                 "confirm": "secreto123"}).status_code == 200
    return cliente


@pytest.mark.parametrize("metodo, ruta", [
    ("post", "/stop"), ("post", "/pause"), ("delete", ""),
])
def test_acciones_que_cortan_el_acceso_se_rechazan(cliente, docker, metodo, ruta):
    respuesta = getattr(cliente, metodo)(f"/api/containers/{PROTEGIDO}{ruta}")
    assert respuesta.status_code == 409 and "protegido" in respuesta.json()["detail"]
    assert docker.porNombre[PROTEGIDO].hecho == []


def test_desconectar_de_la_red_se_rechaza(cliente, docker):
    respuesta = cliente.post(f"/api/containers/{PROTEGIDO}/networks/disconnect", json={"network": "red"})
    assert respuesta.status_code == 409 and docker.desconectados == []


@pytest.mark.parametrize("operacion", ["restart", "start", "unpause"])
def test_reiniciar_e_iniciar_si_se_permiten(cliente, docker, operacion):
    assert cliente.post(f"/api/containers/{PROTEGIDO}/{operacion}").status_code == 200
    assert docker.porNombre[PROTEGIDO].hecho == [operacion]


def test_los_demas_contenedores_no_cambian(cliente, docker):
    assert cliente.post("/api/containers/web/stop").status_code == 200
    assert cliente.delete("/api/containers/web").status_code == 200
    assert cliente.post("/api/containers/web/networks/disconnect", json={"network": "red"}).status_code == 200
    assert docker.porNombre["web"].hecho == ["stop", "remove"]


def test_detener_el_stack_se_salta_el_protegido(cliente, docker):
    datos = cliente.post("/api/projects/dockermanager/stop").json()
    assert datos == {"status": "stop", "containers": 1, "skipped": [PROTEGIDO]}
    assert docker.porNombre[PROTEGIDO].hecho == [] and docker.porNombre["dockermanager"].hecho == ["stop"]


def test_reiniciar_el_stack_incluye_el_protegido(cliente, docker):
    assert cliente.post("/api/projects/dockermanager/restart").json()["containers"] == 2
    assert docker.porNombre[PROTEGIDO].hecho == ["restart"]


def test_el_listado_marca_solo_los_protegidos(cliente):
    datos = {c["name"]: c for c in cliente.get("/api/containers").json()}
    assert datos[PROTEGIDO]["protegido"] is True
    assert "protegido" not in datos["web"]


def test_lista_de_protegidos_desde_config_ini():
    import config
    assert "dockermanager-caddy" in config.contenedoresProtegidos
