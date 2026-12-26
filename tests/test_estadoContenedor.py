"""Tests de los contenedores finalizados, el tiempo encendido y los reinicios."""

import os
import sys
from datetime import datetime, timezone
from types import SimpleNamespace

import docker.errors
import pytest

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, RAIZ)

import avisos  # noqa: E402
import estadoContenedor  # noqa: E402

AHORA = datetime(2026, 12, 15, 12, 0, 0, tzinfo=timezone.utc)


@pytest.fixture(scope="module")
def main():
    anterior = os.getcwd()
    os.chdir(RAIZ)  # StaticFiles se monta con la ruta relativa "static"
    try:
        import main as modulo
    finally:
        os.chdir(anterior)
    return modulo


class ApiFalsa:
    """Listado e inspect de Docker, anotando a quién se inspecciona."""

    def __init__(self, contenedores: dict[str, tuple[str, str | None]]) -> None:
        self._contenedores = contenedores
        self.inspeccionados: list[str] = []

    def containers(self, all: bool = False) -> list[dict]:
        return [{"Id": nombre, "Names": [f"/{nombre}"], "Status": estado,
                 "State": "exited" if estado.startswith("Exited") else "running"}
                for nombre, (estado, _) in self._contenedores.items()]

    def inspect_container(self, ident: str) -> dict:
        self.inspeccionados.append(ident)
        politica = self._contenedores[ident][1]
        if politica is None:
            raise docker.errors.NotFound("borrado")
        return {"HostConfig": {"RestartPolicy": {"Name": politica}}}


@pytest.mark.parametrize("texto, esperado", [
    ("Exited (0) 3 hours ago", True), ("Exited (1) 3 hours ago", False), ("Exited (137) 1 second ago", False),
    ("Up 2 hours (healthy)", False), ("Created", False), ("", False),
])
def test_salioBien(texto, esperado):
    assert estadoContenedor.salioBien(texto) is esperado


@pytest.mark.parametrize("politica, esperado", [
    ("no", True), ("", True), ("on-failure", True), ("always", False), ("unless-stopped", False),
])
def test_noSeRelanza(politica, esperado):
    assert estadoContenedor.noSeRelanza({"HostConfig": {"RestartPolicy": {"Name": politica}}}) is esperado


def test_actividad_con_nanosegundos():
    attrs = {"State": {"StartedAt": "2026-12-15T11:00:00.123456789Z"}, "RestartCount": 2}
    assert estadoContenedor.actividad(attrs, AHORA) == {"uptime_seconds": 3599, "restart_count": 2}


@pytest.mark.parametrize("inicio, esperado", [
    ("2026-12-15T13:00:00Z", 0),  # reloj atrasado: nunca negativo
    ("", None), (None, None), ("basura", None), ("2026-12-15T11:00:00", None),
])
def test_actividad_con_fechas_raras(inicio, esperado):
    assert estadoContenedor.actividad({"State": {"StartedAt": inicio}}, AHORA)["uptime_seconds"] == esperado


def test_el_listado_solo_inspecciona_los_que_salieron_bien(main):
    api = ApiFalsa({"web": ("Up 2 hours", "always"), "roto": ("Exited (1) 1 hour ago", "no"),
                    "permisos": ("Exited (0) 1 hour ago", "no"),
                    "parado": ("Exited (0) 1 hour ago", "unless-stopped"),
                    "borrado": ("Exited (0) 1 hour ago", None)})
    main._all_container_infos(SimpleNamespace(api=api), marcarFinalizados=True)
    api.inspeccionados.clear()  # la primera vez se leen también los puertos de cada uno
    infos = main._all_container_infos(SimpleNamespace(api=api), marcarFinalizados=True)
    assert len(infos) == 5
    assert [c["name"] for c in infos if c.get("finalizado")] == ["permisos"]
    assert api.inspeccionados == ["permisos", "parado", "borrado", "borrado"]


def test_solo_llevan_error_los_que_fallaron(main):
    estados = {"roto": 1, "sigterm": 143, "ctrlc": 130, "matado": 137, "oom": 137, "bien": 0}
    api = ApiFalsa({n: (f"Exited ({c}) 1 hour ago", "always") for n, c in estados.items()})
    inspeccionar = api.inspect_container
    api.inspect_container = lambda i: {**inspeccionar(i), "State": {"OOMKilled": i == "oom"}}
    infos = main._all_container_infos(SimpleNamespace(api=api), marcarFinalizados=True)
    assert {c["name"]: c["error_salida"] for c in infos if "error_salida" in c} == {"roto": 1, "oom": 137}


def test_sin_pedirlo_no_se_inspecciona_nada(main):
    api = ApiFalsa({"permisos": ("Exited (0) 1 hour ago", "no")})
    assert "finalizado" not in main._all_container_infos(SimpleNamespace(api=api))[0]
    assert api.inspeccionados == []


def test_stats_once_incluye_tiempo_y_reinicios(main, monkeypatch):
    contenedor = SimpleNamespace(status="running", stats=lambda stream: {},
                                 attrs={"State": {"StartedAt": "2020-01-01T00:00:00Z"}, "RestartCount": 3})
    monkeypatch.setattr(main, "get_docker", lambda: None)
    monkeypatch.setattr(main, "get_container", lambda cliente, ident: contenedor)
    datos = main.container_stats_once("abc")
    assert datos["restart_count"] == 3 and datos["uptime_seconds"] > 0 and datos["cpu_pct"] is None


def test_telegram_no_cuenta_los_finalizados_como_parados():
    contenedores = [{"name": "permisos", "status": "exited", "finalizado": True},
                    {"name": "web", "status": "running"}, {"name": "parado", "status": "exited"}]
    assert "1/2 en marcha" in avisos.textoEstado("1.0", contenedores, {})
    lineas = avisos.textoContenedores(contenedores).splitlines()
    assert "parado" in lineas[1] and "web" in lineas[2]
    assert lineas[3] == "<code>permisos</code> - finalizado"


@pytest.mark.parametrize("fichero", ["Dockerfile", "install.sh"])
def test_el_modulo_se_copia_al_desplegar(fichero):
    with open(os.path.join(RAIZ, fichero), encoding="utf-8") as contenido:
        assert "estadoContenedor.py" in contenido.read()
