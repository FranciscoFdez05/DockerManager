"""Tests del histórico de consumo y de sus avisos (consumo.py)."""

import os
import sys
from types import SimpleNamespace

import docker.errors
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import consumo  # noqa: E402
from consumo import Lectura  # noqa: E402

MB = 1024 ** 2


class ApiFalsa:
    """Docker con contadores que el test hace avanzar."""

    def __init__(self) -> None:
        self.muestras: dict[str, dict] = {}
        self.fallan: set[str] = set()

    def poner(self, nombre: str, cpu: int, sistema: int, memoria: int = 100 * MB) -> None:
        self.muestras[nombre] = {
            "cpu_stats": {"cpu_usage": {"total_usage": cpu}, "system_cpu_usage": sistema, "online_cpus": 2},
            "memory_stats": {"usage": memoria, "limit": 200 * MB, "stats": {"inactive_file": 0}}}

    def containers(self) -> list[dict]:
        return [{"Id": n * 8, "Names": [f"/{n}"], "State": "running"} for n in self.muestras]

    def stats(self, ident: str, stream: bool, one_shot: bool) -> dict:
        nombre = ident[:len(ident) // 8]
        if nombre in self.fallan:
            raise docker.errors.NotFound("parado")
        return self.muestras[nombre]


@pytest.fixture
def entorno(tmp_path):
    reloj = SimpleNamespace(ahora=1_800_000_000.0)
    api, repositorio = ApiFalsa(), consumo.RepositorioConsumo(str(tmp_path / "c.db"))
    muestreador = consumo.MuestreadorConsumo(lambda: SimpleNamespace(api=api), repositorio, 30, lambda: reloj.ahora)
    yield SimpleNamespace(api=api, repositorio=repositorio, muestreador=muestreador, reloj=reloj)
    repositorio.cerrar()


@pytest.mark.parametrize("detalle, esperado", [
    ({"inactive_file": 30}, 70), ({"total_inactive_file": 20, "inactive_file": 5}, 80), ({"cache": 10}, 90),
    ({}, 100), ({"inactive_file": 500}, 100)])
def test_memoria_como_docker_stats(detalle, esperado):
    assert consumo.memoriaUsada({"usage": 100, "stats": detalle}) == esperado


def test_la_cpu_sale_de_dos_lecturas(entorno):
    entorno.api.poner("web", 100, 1000)
    entorno.muestreador.muestrear()
    assert entorno.muestreador.recientes() == {}
    entorno.api.poner("web", 200, 2000)
    entorno.muestreador.muestrear()
    [lectura] = entorno.muestreador.recientes()["web"]
    assert lectura.cpuPct == 20.0 and lectura.memoriaPct == 50.0


def test_un_reinicio_no_da_valores_absurdos(entorno):
    for cpu, sistema in ((500, 1000), (10, 2000), (110, 3000)):
        entorno.api.poner("web", cpu, sistema)
        entorno.muestreador.muestrear()
    assert [l.cpuPct for l in entorno.muestreador.recientes()["web"]] == [20.0]


def test_un_contenedor_que_falla_no_afecta_a_los_demas(entorno):
    entorno.api.fallan = {"malo"}
    for paso in (1, 2):
        entorno.api.poner("malo", paso, paso * 1000)
        entorno.api.poner("web", paso * 100, paso * 1000)
        entorno.muestreador.muestrear()
    assert set(entorno.muestreador.recientes()) == {"web"}


def test_media_y_maximo_por_tramo(entorno):
    base = 1_800_000_000
    for desfase, cpu in ((0, 10.0), (60, 30.0), (300, 50.0)):
        entorno.repositorio.guardar({"web": Lectura(base + desfase, cpu, 100, 1000)})
    serie = entorno.repositorio.consultar("web", base - 600, base + 600)
    assert serie["pasoSegundos"] == 300
    assert [p[:3] for p in serie["puntos"]] == [[base, 20.0, 30.0], [base + 300, 50.0, 50.0]]


def test_una_serie_larga_se_agrupa(entorno):
    base = 1_800_000_000
    for i in range(0, 30 * 288, 7):
        entorno.repositorio.guardar({"web": Lectura(base + i * 300, 5.0, 100, 1000)})
    serie = entorno.repositorio.consultar("web", base, base + 30 * 86400)
    assert 100 < len(serie["puntos"]) <= consumo.maxPuntos + 1


def test_purga(entorno):
    entorno.repositorio.guardar({"web": Lectura(1000.0, 1, 1, 1)})
    entorno.repositorio.guardar({"web": Lectura(1_800_000_000.0, 1, 1, 1)})
    assert entorno.repositorio.purgar(1_700_000_000) == 1


def vigilante(lecturas: dict, ahora: SimpleNamespace, memoria: float = 90, cpu: float = 0) -> consumo.VigilanteConsumo:
    return consumo.VigilanteConsumo(lambda: lecturas, memoria, cpu, 5, lambda: ahora.t)


def serie(*pcts: float) -> list[Lectura]:
    return [Lectura(i * 60.0, pct, int(pct * 10), 1000) for i, pct in enumerate(pcts)]


def test_avisa_solo_si_se_mantiene_y_una_vez():
    reloj, lecturas = SimpleNamespace(t=240.0), {"web": serie(95, 95, 95, 95, 95)}
    v = vigilante(lecturas, reloj)
    assert v.comprobar() == []  # aún no han pasado los 5 minutos
    lecturas["web"], reloj.t = serie(95, 95, 95, 95, 95, 96, 97), 360.0
    [(clave, texto)] = v.comprobar()
    assert "memoria" in clave and "5 min" in texto and "97 %" in texto
    assert v.comprobar() == []


def test_un_pico_no_avisa():
    assert vigilante({"web": serie(95, 95, 20, 95, 95, 95, 95)}, SimpleNamespace(t=360.0)).comprobar() == []


def test_se_recupera_cuando_baja_de_verdad():
    reloj, lecturas = SimpleNamespace(t=360.0), {"web": serie(*[95] * 7)}
    v = vigilante(lecturas, reloj)
    assert len(v.comprobar()) == 1
    lecturas["web"], reloj.t = serie(*[95] * 7, 50, 95, 50, 50, 50, 50), 720.0
    assert v.comprobar() == []
    lecturas["web"], reloj.t = serie(*[95] * 7, *[50] * 7), 780.0
    assert "normal" in v.comprobar()[0][1]


def test_cero_desactiva_y_la_cpu_tiene_su_umbral():
    lecturas = {"web": serie(*[95] * 7)}
    assert vigilante(lecturas, SimpleNamespace(t=360.0), memoria=0).comprobar() == []
    assert "CPU" in vigilante(lecturas, SimpleNamespace(t=360.0), memoria=0, cpu=90).comprobar()[0][1]
