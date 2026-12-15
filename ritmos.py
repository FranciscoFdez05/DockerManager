"""Velocidades a partir de contadores acumulados del kernel.

``/proc`` publica totales desde el arranque (ticks de CPU, bytes de red): la
velocidad es la diferencia entre dos lecturas dividida por el tiempo entre
ellas. Lo comparten ``procesos.py`` y ``trafico.py``.
"""

import time
from typing import Callable, Hashable, Mapping, TypeVar

Clave = TypeVar("Clave", bound=Hashable)

# La ventana Actividad consulta cada 3 s. Con una referencia mucho más vieja
# (se cerró y se volvió a abrir) saldría la media de todo ese rato como si
# fuera la velocidad actual.
antiguedadMaximaSegundos = 30.0


class CalculadorRitmo:
    """Guarda la lectura anterior de un conjunto de contadores.

    No es seguro entre hilos: quien lo usa ya serializa sus lecturas.

    Args:
        reloj: Fuente de tiempo monotónica (inyectable en tests).
        antiguedadMaxima: Segundos a partir de los que la lectura anterior no sirve.
    """

    def __init__(self, reloj: Callable[[], float] = time.monotonic,
                 antiguedadMaxima: float = antiguedadMaximaSegundos) -> None:
        self._reloj = reloj
        self._antiguedadMaxima = antiguedadMaxima
        self._momento: float | None = None
        self._anteriores: dict = {}

    def calcular(self, contadores: Mapping[Clave, int]) -> dict[Clave, float]:
        """Velocidad de cada contador desde la llamada anterior.

        Args:
            contadores: Valor acumulado de cada contador.

        Returns:
            Unidades por segundo. Faltan las claves sin lectura anterior válida:
            las nuevas, las que han retrocedido (contador reiniciado) y todas
            si la lectura anterior es demasiado vieja.

        Example:
            >>> ritmo = CalculadorRitmo(reloj=iter([0.0, 2.0]).__next__)
            >>> ritmo.calcular({"eth0": 100})
            {}
            >>> ritmo.calcular({"eth0": 300})
            {'eth0': 100.0}
        """
        ahora = self._reloj()
        segundos = None if self._momento is None else ahora - self._momento
        anteriores = self._anteriores
        self._momento = ahora
        self._anteriores = dict(contadores)
        if segundos is None or not 0 < segundos <= self._antiguedadMaxima:
            return {}
        return {clave: (valor - anteriores[clave]) / segundos
                for clave, valor in contadores.items()
                if clave in anteriores and valor >= anteriores[clave]}
