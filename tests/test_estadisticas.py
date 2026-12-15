"""Tests del resumen de `docker stats`: distinguir un 0 % real de la falta de medición."""

import copy
import os
import sys
from types import SimpleNamespace

import pytest

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, RAIZ)

MUESTRA = {
    "cpu_stats": {"cpu_usage": {"total_usage": 300}, "system_cpu_usage": 2000, "online_cpus": 4},
    "precpu_stats": {"cpu_usage": {"total_usage": 200}, "system_cpu_usage": 1000},
    "memory_stats": {"usage": 600, "limit": 1000, "stats": {"cache": 100}},
    "networks": {"eth0": {"rx_bytes": 7, "tx_bytes": 9}},
}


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
def muestra() -> dict:
    return copy.deepcopy(MUESTRA)


def test_muestra_completa(main, muestra):
    assert main._parse_stats(muestra) == {
        "cpu_pct": 40.0, "mem_usage": 500, "mem_limit": 1000, "mem_pct": 50.0, "net_rx": 7, "net_tx": 9,
    }


def test_contenedor_en_reposo_es_un_cero_real(main, muestra):
    muestra["cpu_stats"]["cpu_usage"]["total_usage"] = 200
    assert main._parse_stats(muestra)["cpu_pct"] == 0.0


def test_primera_muestra_sin_lectura_anterior(main, muestra):
    muestra["precpu_stats"] = {"cpu_usage": {"total_usage": 0}}
    resumen = main._parse_stats(muestra)
    assert resumen["cpu_pct"] is None
    assert resumen["mem_usage"] == 500


@pytest.mark.parametrize("total, sistema", [(300, 1000), (50, 2000)])
def test_contadores_que_no_avanzan_o_retroceden(main, muestra, total, sistema):
    muestra["cpu_stats"]["cpu_usage"]["total_usage"] = total
    muestra["cpu_stats"]["system_cpu_usage"] = sistema
    assert main._parse_stats(muestra)["cpu_pct"] is None


def test_sin_datos_de_memoria(main, muestra):
    muestra["memory_stats"] = {}
    resumen = main._parse_stats(muestra)
    assert (resumen["mem_usage"], resumen["mem_limit"], resumen["mem_pct"]) == (None, None, None)
    assert resumen["cpu_pct"] == 40.0


def test_stats_once_de_un_contenedor_parado(main, monkeypatch):
    monkeypatch.setattr(main, "get_docker", lambda: None)
    monkeypatch.setattr(main, "get_container", lambda cliente, ident: SimpleNamespace(status="restarting"))
    resumen = main.container_stats_once("abc")
    assert resumen["cpu_pct"] is None
    assert resumen["mem_usage"] is None


def test_stats_once_si_docker_falla(main, monkeypatch):
    def fallar(stream):
        raise RuntimeError("sin respuesta")

    monkeypatch.setattr(main, "get_docker", lambda: None)
    monkeypatch.setattr(main, "get_container", lambda cliente, ident: SimpleNamespace(status="running", stats=fallar))
    with pytest.raises(main.HTTPException) as error:
        main.container_stats_once("abc")
    assert error.value.status_code == 500
    assert "sin respuesta" in error.value.detail
