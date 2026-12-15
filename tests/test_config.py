"""Tests de la lectura validada de config.ini (booleanos e intervalos mínimos)."""

import configparser
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config  # noqa: E402


@pytest.fixture
def ini(monkeypatch):
    parser = configparser.ConfigParser()
    parser.add_section("registro")
    monkeypatch.setattr(config, "_parser", parser)
    return parser


@pytest.mark.parametrize("texto, esperado", [("true", True), ("SI", True), ("1", True),
                                             ("false", False), ("off", False), ("0", False)])
def test_booleanos_validos(ini, texto, esperado):
    ini.set("registro", "auditoria", texto)
    assert config._getBool("registro", "auditoria", not esperado) is esperado


def test_booleano_con_errata_usa_el_valor_por_defecto_y_avisa(ini, caplog):
    ini.set("registro", "auditoria", "ture")
    assert config._getBool("registro", "auditoria", True) is True
    assert "no es un booleano" in caplog.text


def test_intervalo_por_debajo_del_minimo(ini, caplog):
    ini.set("registro", "intervalo_conexiones_segundos", "0")
    assert config._getIntMinimo("registro", "intervalo_conexiones_segundos", 15, 1) == 1
    assert "menor que 1" in caplog.text


def test_intervalo_valido(ini):
    ini.set("registro", "intervalo_conexiones_segundos", "30")
    assert config._getIntMinimo("registro", "intervalo_conexiones_segundos", 15, 1) == 30
