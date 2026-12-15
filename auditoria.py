"""Middleware ASGI que anota cada petición al panel en el registro de actividad.

Es ASGI puro, no ``BaseHTTPMiddleware``, porque tiene que ver también los
WebSockets (logs, stats y terminal de los contenedores), que los middlewares
de Starlette basados en ``Request`` no reciben.

Se coloca por fuera de la autenticación: así también quedan registrados los
intentos sin sesión (401) y los logins fallidos, que es justo lo que interesa
saber de una IP desconocida.
"""

import logging
import time
from typing import Awaitable, Callable, Mapping

from starlette.datastructures import Headers
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from registro import Peticion, RegistroActividad

logger = logging.getLogger(__name__)

metodosLectura = frozenset({"GET", "HEAD", "OPTIONS"})
# La página en sí se registra (alguien abrió el panel); sus JS, CSS e iconos
# no, porque solo repetirían la misma visita.
rutasPagina = frozenset({"/", "/index.html"})
# Rutas genéricas para lo que no llega a una ruta conocida (cortado por la
# autenticación, o 404). La URL la inventa el cliente: guardarla como ruta
# dejaría a cualquiera sin sesión crear una fila nueva por petición.
rutaApiSinRuta = "/api/*"
rutaWsSinRuta = "/ws/*"
# La URL real se guarda recortada: solo sirve de detalle.
maxDetalle = 200

codigoWsSinSesion = 4001
estadoWsAceptado = 101

IpCliente = Callable[[str | None, Mapping[str, str]], str]


def esAuditable(tipo: str, ruta: str) -> bool:
    """Si la petición se registra: API, WebSockets y la carga de la página.

    Args:
        tipo: ``http`` o ``websocket`` (``scope["type"]``).
        ruta: Ruta de la URL.

    Returns:
        ``True`` si hay que anotarla.
    """
    if tipo == "websocket":
        return True
    return ruta.startswith(("/api/", "/ws/")) or ruta in rutasPagina


def contenedorDe(scope: Scope) -> str:
    """Identificador del contenedor al que va la petición, o vacío.

    Solo se toma de los parámetros del router: si la petición se cortó antes
    (sin sesión) no se saca de la URL, porque la escribe el cliente.

    Args:
        scope: Scope ASGI ya pasado por el router (o no, si se cortó antes).

    Returns:
        El ``container_id`` de la URL tal cual (id o nombre).
    """
    parametros = scope.get("path_params") or {}
    return str(parametros.get("container_id") or "")


def plantillaDe(scope: Scope) -> str:
    """Ruta plantilla (``/api/containers/{container_id}/start``) o una genérica.

    Agregar por plantilla y no por URL real evita una fila por contenedor e
    imagen en la tabla de peticiones; el contenedor va en su propia columna.
    Sin ruta conocida se usa ``/api/*`` o ``/ws/*``: el número de valores
    distintos queda acotado aunque alguien pruebe URLs inventadas.
    """
    plantilla = getattr(scope.get("route"), "path", "")
    if plantilla:
        return plantilla
    ruta = scope.get("path", "")
    if ruta in rutasPagina:
        return ruta
    return rutaWsSinRuta if scope.get("type") == "websocket" or ruta.startswith("/ws/") else rutaApiSinRuta


class MiddlewareAuditoria:
    """Anota cada petición HTTP auditable y cada WebSocket al terminar.

    Args:
        app: Siguiente aplicación ASGI.
        obtenerRegistro: Devuelve el registro activo, o ``None`` si la
            auditoría está desactivada. Se consulta en cada petición para que
            los tests y la configuración puedan cambiarlo en caliente.
        ipCliente: ``ipCliente(ipConexion, cabeceras)`` con la IP real (ver
            ``seguridad.ipCliente``).
        reloj: Fuente de tiempo (inyectable en tests).
    """

    def __init__(self, app: ASGIApp, obtenerRegistro: Callable[[], RegistroActividad | None],
                 ipCliente: IpCliente, reloj: Callable[[], float] = time.time) -> None:
        self.app = app
        self._obtenerRegistro = obtenerRegistro
        self._ipCliente = ipCliente
        self._reloj = reloj

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        tipo = scope["type"]
        registro = self._obtenerRegistro() if tipo in ("http", "websocket") else None
        if registro is None or not esAuditable(tipo, scope.get("path", "")):
            await self.app(scope, receive, send)
            return

        inicio = self._reloj()
        # Sin respuesta (excepción no controlada) cuenta como 500; un WebSocket
        # cerrado antes de aceptarlo, como 403 (lo que responde Starlette).
        estado = {"codigo": 500 if tipo == "http" else 403}
        enviar = self._capturarEstado(send, estado)
        try:
            await self.app(scope, receive, enviar)
        finally:
            self._anotar(registro, scope, inicio, estado["codigo"])

    @staticmethod
    def _capturarEstado(send: Send, estado: dict) -> Callable[[Message], Awaitable[None]]:
        async def enviar(mensaje: Message) -> None:
            tipoMensaje = mensaje["type"]
            if tipoMensaje == "http.response.start":
                estado["codigo"] = mensaje["status"]
            elif tipoMensaje == "websocket.accept":
                estado["codigo"] = estadoWsAceptado
            elif tipoMensaje == "websocket.close" and mensaje.get("code") == codigoWsSinSesion:
                estado["codigo"] = 401
            await send(mensaje)
        return enviar

    def _anotar(self, registro: RegistroActividad, scope: Scope, inicio: float, codigo: int) -> None:
        # Registrar nunca debe romper la respuesta que ya se ha enviado.
        try:
            cliente = scope.get("client")
            ip = self._ipCliente(cliente[0] if cliente else None, Headers(scope=scope))
            metodo = "WS" if scope["type"] == "websocket" else scope.get("method", "GET")
            registro.anotarPeticion(Peticion(
                momento=inicio,
                ip=ip,
                metodo=metodo,
                ruta=plantillaDe(scope),
                detalle=scope.get("path", "")[:maxDetalle],
                contenedor=contenedorDe(scope),
                estado=codigo,
                duracionMs=int((self._reloj() - inicio) * 1000),
                individual=metodo not in metodosLectura,
            ))
        except Exception:
            logger.exception("No se pudo anotar la petición %s en el registro de actividad", scope.get("path"))
