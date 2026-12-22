"""Tests de los límites de recursos (limites.py)."""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import limites  # noqa: E402

MB = 1024 ** 2
SERVIDOR = limites.Servidor(memoria=8192 * MB, cpus=4)


def attrs(**host) -> dict:
    return {"HostConfig": host}


def test_leer_sin_limites():
    leido = limites.leer(attrs(Memory=0, NanoCpus=0, RestartPolicy={"Name": ""}), SERVIDOR)
    assert (leido["memoriaMb"], leido["cpus"], leido["politica"]) == (None, None, "no")


def test_leer_un_limite_igual_al_servidor_es_no_tener_limite():
    leido = limites.leer(attrs(Memory=SERVIDOR.memoria, NanoCpus=4 * 10**9), SERVIDOR)
    assert (leido["memoriaMb"], leido["cpus"]) == (None, None)


@pytest.mark.parametrize("host", [{"NanoCpus": 1_500_000_000}, {"CpuQuota": 75_000, "CpuPeriod": 50_000}])
def test_leer_cpus(host):
    assert limites.leer(attrs(**host), SERVIDOR)["cpus"] == 1.5


@pytest.mark.parametrize("host, swap", [
    ({}, 1024), ({"Memory": 256 * MB, "MemorySwap": 256 * MB}, 512), ({"Memory": 256 * MB, "MemorySwap": -1}, None)])
def test_la_swap_acompana_a_la_memoria(host, swap):
    cuerpo = limites.cuerpoActualizacion(attrs(**host), {"memoriaMb": 512}, SERVIDOR)
    assert cuerpo == {"Memory": 512 * MB, "MemorySwap": -1 if swap is None else swap * MB}


def test_no_mezcla_nanocpus_y_cuota():
    assert limites.cuerpoActualizacion(attrs(), {"cpus": 0.5}, SERVIDOR) == {"NanoCpus": 500_000_000}
    assert limites.cuerpoActualizacion(attrs(CpuQuota=1, CpuPeriod=50_000), {"cpus": 0.5}, SERVIDOR) == {
        "CpuPeriod": 50_000, "CpuQuota": 25_000}


def test_quitar_limites_pone_los_del_servidor():
    cuerpo = limites.cuerpoActualizacion(attrs(Memory=MB, NanoCpus=1), {"memoriaMb": None, "cpus": None}, SERVIDOR)
    assert cuerpo["Memory"] == SERVIDOR.memoria and cuerpo["NanoCpus"] == 4 * 10**9


def test_politica():
    cuerpo = limites.cuerpoActualizacion(attrs(), {"politica": "on-failure", "reintentos": 3}, SERVIDOR)
    assert cuerpo == {"RestartPolicy": {"Name": "on-failure", "MaximumRetryCount": 3}}


def test_no_deja_bajar_de_lo_que_ya_usa():
    with pytest.raises(limites.LimiteInvalido, match="200 MB"):
        limites.cuerpoActualizacion(attrs(), {"memoriaMb": 100}, SERVIDOR, memoriaEnUso=200 * MB)


@pytest.mark.parametrize("cambios", [
    {}, {"memoriaMb": 5}, {"memoriaMb": 9000}, {"memoriaMb": True}, {"memoriaMb": "512"}, {"cpus": 0}, {"cpus": 5},
    {"cpus": float("nan")}, {"politica": "siempre"}, {"politica": "on-failure", "reintentos": -1}, {"reintentos": 2},
    {"otro": 1}, {"memoriaMb": None}])
def test_cambios_invalidos(cambios):
    with pytest.raises(limites.LimiteInvalido):
        limites.cuerpoActualizacion(attrs(), cambios, SERVIDOR)
