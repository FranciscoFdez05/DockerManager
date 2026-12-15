"""Hilo que ejecuta una función cada cierto tiempo hasta que se le pide parar.

Lo usan el muestreo de conexiones y el volcado del registro de actividad
(ver main.py). Un fallo en una pasada se registra y no detiene las siguientes.
"""

import logging
import threading
from typing import Callable

logger = logging.getLogger(__name__)


class TareaPeriodica:
    """Ejecuta ``funcion`` cada ``intervalo`` segundos en un hilo daemon.

    Args:
        nombre: Nombre del hilo (aparece en los logs).
        funcion: Lo que se ejecuta en cada pasada.
        intervalo: Segundos entre el final de una pasada y el inicio de la siguiente.

    Raises:
        ValueError: Si ``intervalo`` no es positivo (el hilo giraría sin pausa).
    """

    def __init__(self, nombre: str, funcion: Callable[[], object], intervalo: float) -> None:
        if intervalo <= 0:
            raise ValueError(f"El intervalo de {nombre} debe ser positivo: {intervalo}")
        self._nombre = nombre
        self._funcion = funcion
        self._intervalo = intervalo
        self._parada = threading.Event()
        self._hilo: threading.Thread | None = None

    def iniciar(self) -> None:
        """Arranca el hilo. Llamarlo dos veces no crea un segundo hilo."""
        if self._hilo is not None:
            return
        self._hilo = threading.Thread(target=self._bucle, name=self._nombre, daemon=True)
        self._hilo.start()

    def detener(self, espera: float = 5.0) -> None:
        """Pide al hilo que termine y espera como mucho ``espera`` segundos."""
        self._parada.set()
        if self._hilo is not None:
            self._hilo.join(espera)

    def _bucle(self) -> None:
        while not self._parada.is_set():
            try:
                self._funcion()
            except Exception:
                logger.exception("Fallo en la tarea periódica %s", self._nombre)
            self._parada.wait(self._intervalo)
