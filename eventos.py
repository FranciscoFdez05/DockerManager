"""Historial de lo que les pasa a los contenedores: arranques, caídas, salud...

Un hilo sigue ``docker events`` y guarda en el registro de actividad los eventos
que le interesan a una persona. No depende de Telegram: los avisos tienen su
propia escucha (ver avisos.py) y solo funciona si está configurado.

Al conectar se piden a Docker los eventos posteriores al último guardado, así
que un reinicio de la app no deja huecos. Docker solo conserva en memoria los
más recientes y los pierde si se reinicia el propio daemon.
"""

import logging
import threading
from dataclasses import dataclass
from typing import Any, Callable, Iterable

logger = logging.getLogger(__name__)

caida = "caida"
sinMemoria = "sin_memoria"
saludMal = "salud_mal"

# Un «die» con error poco después de una señal es una parada pedida, no una caída.
ventanaParadaNs = 30 * 1_000_000_000

# Los «stop» y «restart» de Docker no se guardan: repiten lo que ya dicen el
# «die» y el «start» que los acompañan.
_accionesDirectas = {
    "create": "creado",
    "start": "arrancado",
    "oom": sinMemoria,
    "pause": "pausado",
    "unpause": "reanudado",
    "destroy": "borrado",
}
_salud = {"healthy": "salud_bien", "unhealthy": saludMal}


@dataclass(frozen=True)
class Evento:
    """Algo que le ha pasado a un contenedor.

    Attributes:
        momentoNs: Epoch en nanosegundos, tal como lo da Docker.
        idContenedor: Id completo.
        contenedor: Nombre del contenedor en ese momento.
        stack: Proyecto de compose, o vacío.
        tipo: ``creado``, ``arrancado``, ``parado``, ``terminado``, ``caida``,
            ``sin_memoria``, ``pausado``, ``reanudado``, ``salud_bien``,
            ``salud_mal`` o ``borrado``.
        codigo: Código de salida, solo al terminar.
    """

    momentoNs: int
    idContenedor: str
    contenedor: str
    stack: str
    tipo: str
    codigo: int | None = None


class TraductorEventos:
    """Convierte los eventos de Docker en ``Evento``, descartando el ruido.

    Guarda las señales recientes para distinguir una parada pedida de una caída.
    """

    def __init__(self) -> None:
        self._senales: dict[str, int] = {}

    def traducir(self, crudo: dict[str, Any]) -> Evento | None:
        """Traduce un evento.

        Args:
            crudo: Evento decodificado de ``client.events(decode=True)``.

        Returns:
            El evento, o ``None`` si no interesa (ejecuciones del healthcheck,
            copias, señales...).
        """
        actor = crudo.get("Actor") or {}
        ident, momento = actor.get("ID"), crudo.get("timeNano")
        if crudo.get("Type") != "container" or not ident or not isinstance(momento, int):
            return None
        accion = str(crudo.get("Action") or "")
        if accion == "kill":
            self._anotarSenal(ident, momento)
            return None
        atributos = actor.get("Attributes") or {}
        codigo = self._codigo(atributos) if accion == "die" else None
        tipo = self._tipo(accion, ident, momento, codigo)
        if tipo is None:
            return None
        return Evento(momento, ident, atributos.get("name") or ident[:12],
                      atributos.get("com.docker.compose.project") or "", tipo, codigo)

    def _tipo(self, accion: str, ident: str, momento: int, codigo: int | None) -> str | None:
        if accion == "die":
            senal = self._senales.pop(ident, None)
            if senal is not None and momento - senal < ventanaParadaNs:
                return "parado"
            return "terminado" if codigo == 0 else caida
        if accion.startswith("health_status"):
            return _salud.get(accion.partition(":")[2].strip())
        return _accionesDirectas.get(accion)

    def _anotarSenal(self, ident: str, momento: int) -> None:
        # Una señal que no mata (SIGHUP para recargar) se quedaría aquí para siempre.
        self._senales = {i: m for i, m in self._senales.items() if momento - m < ventanaParadaNs}
        self._senales[ident] = momento

    @staticmethod
    def _codigo(atributos: dict[str, Any]) -> int | None:
        try:
            return int(atributos.get("exitCode", ""))
        except (TypeError, ValueError):
            return None


class EscuchaEventos:
    """Hilo que sigue los eventos de Docker y los guarda.

    Args:
        abrir: ``abrir(desde)`` devuelve el flujo de eventos posteriores a ese
            momento (``"segundos.nanosegundos"``). Si tiene ``close``, se llama al parar.
        guardar: Guarda un evento. Tiene que ignorar los repetidos: al
            reconectar, Docker vuelve a enviar el último.
        ultimoMomento: Devuelve el momento (ns) del último evento guardado, o ``None``.
        esperaReintento: Segundos antes de reconectar tras un corte.
    """

    def __init__(self, abrir: Callable[[str], Iterable[dict]], guardar: Callable[[Evento], None],
                 ultimoMomento: Callable[[], int | None], esperaReintento: float = 10.0) -> None:
        self._abrir = abrir
        self._guardar = guardar
        self._ultimoMomento = ultimoMomento
        self._esperaReintento = esperaReintento
        self._traductor = TraductorEventos()
        self._parada = threading.Event()
        self._flujo: Any = None
        self._hilo: threading.Thread | None = None

    def iniciar(self) -> None:
        """Arranca el hilo (daemon)."""
        self._hilo = threading.Thread(target=self._bucle, name="eventos-docker", daemon=True)
        self._hilo.start()

    def detener(self, espera: float = 3.0) -> None:
        """Corta el flujo, que puede llevar horas en silencio, y espera al hilo."""
        self._parada.set()
        cerrarFlujo(self._flujo)
        if self._hilo is not None:
            self._hilo.join(espera)

    def _bucle(self) -> None:
        while not self._parada.is_set():
            try:
                self._seguir()
            except Exception as error:
                # Según dónde se corte, la librería lanza errores de docker, requests o
                # socket, y al guardar pueden salir de SQLite. Ninguno debe parar la escucha.
                logger.warning("Se perdió el historial de eventos de Docker (%s); reconectando", error)
            self._parada.wait(self._esperaReintento)

    def _seguir(self) -> None:
        self._flujo = self._abrir(self._desde())
        for crudo in self._flujo:
            if self._parada.is_set():
                return
            evento = self._traductor.traducir(crudo)
            if evento is not None:
                self._guardar(evento)

    def _desde(self) -> str:
        # La primera vez se pide todo lo que Docker recuerde. «0» lo tomaría por «sin filtro».
        segundos, nanos = divmod(self._ultimoMomento() or 1_000_000_000, 1_000_000_000)
        return f"{segundos}.{nanos:09d}"


def cerrarFlujo(flujo: Any) -> None:
    """Cierra un flujo de docker-py desde otro hilo, si se puede.

    Args:
        flujo: Flujo con ``close``, o cualquier otra cosa, que se ignora.
    """
    cerrar = getattr(flujo, "close", None)
    if cerrar is None:
        return
    try:
        cerrar()
    except Exception as error:
        # docker-py busca el socket por dentro de urllib3 y falla de formas
        # distintas si el flujo ya había terminado. En ese caso no hay nada que cerrar.
        logger.debug("El flujo de Docker ya estaba cerrado: %s", error)
