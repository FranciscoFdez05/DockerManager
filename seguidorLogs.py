"""Logs en vivo de varios contenedores a la vez, para la sección «Registros».

Cada contenedor se sigue en un hilo y todos escriben en un búfer común, que el
WebSocket vacía varias veces por segundo. El búfer tiene tope: si un contenedor
escribe más rápido de lo que se puede enviar, se pierden las líneas más antiguas
y se dice cuántas, en vez de agotar la memoria.

Antes de seguir cada log se rescatan sus errores recientes: en un contenedor que
escribe mucho (el propio DockerManager anota cada petición) las últimas líneas
cubren pocos minutos y un error de hace una hora no se vería.
"""

import logging
import threading
import time
from collections import deque
from typing import Any, Callable, Iterable, Iterator

import docker.errors

import fallos
from eventos import cerrarFlujo

logger = logging.getLogger(__name__)

maxContenedores = 20
lineasIniciales = 200
# Errores anteriores a esas líneas que se enseñan al conectar.
horasErroresPrevios = 24
lineasRevisadasPrevias = 50_000
maxErroresPrevios = 200
maxLineasPendientes = 5_000
# Una línea sin fin (un binario volcado a la salida) no debe acumularse entera.
maxCaracteresLinea = 8_000


class SeleccionInvalida(ValueError):
    """La lista de contenedores está vacía o es demasiado larga."""


def parsearContenedores(texto: str) -> list[str]:
    """Separa la lista de contenedores de la URL, sin repetidos.

    Args:
        texto: Nombres o ids separados por comas.

    Returns:
        Referencias en el orden pedido.

    Raises:
        SeleccionInvalida: Si no hay ninguna o pasan de ``maxContenedores``.
    """
    referencias = list(dict.fromkeys(parte.strip() for parte in texto.split(",") if parte.strip()))
    if not 1 <= len(referencias) <= maxContenedores:
        raise SeleccionInvalida(f"Elige entre 1 y {maxContenedores} contenedores")
    return referencias


def separarLineas(trozos: Iterable[bytes | str]) -> Iterator[str]:
    """Reconstruye líneas completas: Docker corta el flujo por cualquier sitio.

    Args:
        trozos: Flujo de ``container.logs(stream=True)``.

    Yields:
        Líneas sin el salto final, recortadas a ``maxCaracteresLinea``.
    """
    resto = b""
    for trozo in trozos:
        resto += trozo.encode("utf-8") if isinstance(trozo, str) else trozo
        if b"\n" not in resto and len(resto) < maxCaracteresLinea:
            continue
        *completas, resto = resto.split(b"\n")
        if len(resto) >= maxCaracteresLinea:
            completas.append(resto)
            resto = b""
        for linea in completas:
            yield linea.decode("utf-8", errors="replace")[:maxCaracteresLinea].rstrip("\r")
    if resto:
        yield resto.decode("utf-8", errors="replace")


class SeguidorLogs:
    """Sigue los logs de varios contenedores hasta que se le pide parar.

    Args:
        crearCliente: Construye un cliente de Docker. Cada hilo usa el suyo,
            porque el seguimiento retiene la conexión.
        contenedores: Nombres o ids.
        esperaReconexion: Segundos entre intentos con un contenedor parado.
        reloj: Fuente de tiempo Unix, la misma que usa Docker (inyectable en tests).
    """

    def __init__(self, crearCliente: Callable[[], Any], contenedores: Iterable[str],
                 esperaReconexion: float = 3.0, reloj: Callable[[], float] = time.time) -> None:
        self._crearCliente = crearCliente
        self._contenedores = list(contenedores)
        self._esperaReconexion = esperaReconexion
        self._reloj = reloj
        self._parada = threading.Event()
        self._cerrojo = threading.Lock()
        self._pendientes: deque[dict[str, Any]] = deque()
        self._omitidas = 0
        self._flujos: dict[str, Any] = {}

    def iniciar(self) -> None:
        """Arranca un hilo daemon por contenedor."""
        for referencia in self._contenedores:
            threading.Thread(target=self._seguir, args=(referencia,), name=f"logs-{referencia}", daemon=True).start()

    def detener(self) -> None:
        """Corta los flujos: sin esto, el hilo de un contenedor en silencio no terminaría nunca."""
        self._parada.set()
        with self._cerrojo:
            flujos = list(self._flujos.values())
        for flujo in flujos:
            cerrarFlujo(flujo)

    def tomar(self) -> dict[str, Any] | None:
        """Entrega y vacía lo pendiente.

        Returns:
            ``lineas`` (``contenedor``, ``texto`` con la marca de tiempo de
            Docker, y ``fallo``) y ``omitidas``, o ``None`` si no hay nada.
        """
        with self._cerrojo:
            if not self._pendientes and not self._omitidas:
                return None
            lote = {"lineas": list(self._pendientes), "omitidas": self._omitidas}
            self._pendientes.clear()
            self._omitidas = 0
        return lote

    def _anotar(self, contenedor: str, texto: str, fallo: bool) -> None:
        with self._cerrojo:
            if len(self._pendientes) >= maxLineasPendientes:
                self._pendientes.popleft()
                self._omitidas += 1
            self._pendientes.append({"contenedor": contenedor, "texto": texto, "fallo": fallo})

    def _seguir(self, referencia: str) -> None:
        cliente = None
        try:
            cliente = self._crearCliente()
            contenedor = cliente.containers.get(referencia)
            previos = self._anotarErroresPrevios(contenedor)
            opciones: dict[str, Any] = {"tail": lineasIniciales}
            while not self._parada.is_set():
                self._leer(contenedor, opciones, previos)
                previos = frozenset()
                # El flujo acaba al pararse el contenedor: se sigue si vuelve a arrancar.
                opciones = {"since": float(self._reloj())}
                if not self._esperarArranque(contenedor):
                    return
        except docker.errors.NotFound:
            self._anotarError(referencia, "el contenedor ya no existe")
        except (docker.errors.DockerException, OSError) as error:
            # Lo normal es un driver de logs que Docker no puede leer.
            self._anotarError(referencia, f"no se pueden leer sus logs: {error}")
        finally:
            if cliente is not None:
                cliente.close()

    def _anotarErroresPrevios(self, contenedor: Any) -> frozenset[str]:
        """Anota los errores recientes del contenedor y los devuelve, para no repetirlos."""
        desde = int(self._reloj()) - horasErroresPrevios * 3600
        lineas = self._abrir(contenedor, follow=False, since=desde, tail=lineasRevisadasPrevias)
        previos = deque((linea for linea, fallo in lineas if fallo), maxlen=maxErroresPrevios)
        for linea in previos:
            self._anotar(contenedor.name, linea, True)
        return frozenset(previos)

    def _leer(self, contenedor: Any, opciones: dict[str, Any], previos: frozenset[str]) -> None:
        for linea, fallo in self._abrir(contenedor, follow=True, **opciones):
            # La marca de tiempo de Docker, en nanosegundos, distingue dos errores iguales.
            if linea not in previos:
                self._anotar(contenedor.name, linea, fallo)

    def _abrir(self, contenedor: Any, **opciones: Any) -> Iterator[tuple[str, bool]]:
        """Líneas del log con su marca de fallo, hasta que acabe o se pida parar."""
        flujo = contenedor.logs(stream=True, timestamps=True, **opciones)
        with self._cerrojo:
            self._flujos[contenedor.id] = flujo
        if self._parada.is_set():  # se paró mientras se abría: detener() no lo vio
            cerrarFlujo(flujo)
            return
        for marcada in fallos.marcarFallos(separarLineas(flujo)):
            if self._parada.is_set():
                return
            yield marcada

    def _esperarArranque(self, contenedor: Any) -> bool:
        while not self._parada.wait(self._esperaReconexion):
            contenedor.reload()
            if contenedor.status == "running":
                return True
        return False

    def _anotarError(self, contenedor: str, mensaje: str) -> None:
        if not self._parada.is_set():
            momento = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(self._reloj()))
            self._anotar(contenedor, f"{momento}.000000000Z [DockerManager] {mensaje}", True)
