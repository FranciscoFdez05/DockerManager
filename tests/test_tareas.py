"""Tests de tareas.py."""

import os
import sys
import threading

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tareas import TareaPeriodica  # noqa: E402


def test_un_fallo_no_para_la_tarea():
    pasadas = []
    segunda = threading.Event()

    def funcion():
        pasadas.append(1)
        if len(pasadas) == 1:
            raise RuntimeError("fallo puntual")
        segunda.set()

    tarea = TareaPeriodica("prueba", funcion, 0.01)
    tarea.iniciar()
    tarea.iniciar()  # no crea un segundo hilo
    assert segunda.wait(2)
    tarea.detener()
    assert len(pasadas) >= 2
    assert [h for h in threading.enumerate() if h.name == "prueba"] == []


@pytest.mark.parametrize("intervalo", [0, -1])
def test_intervalo_no_positivo_se_rechaza(intervalo):
    with pytest.raises(ValueError):
        TareaPeriodica("prueba", lambda: None, intervalo)


def test_detener_sin_iniciar_no_falla():
    TareaPeriodica("prueba", lambda: None, 1).detener()
