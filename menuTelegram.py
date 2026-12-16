"""Menú interactivo de contenedores para el bot de Telegram.

Produce los textos y botones de cada pantalla y ejecuta las acciones, pero no
habla con Telegram: de enviar, editar y comprobar quién pulsa se encarga
``telegrama.Receptor``. Así el menú se prueba sin red.

Decisiones:
  - Cada botón lleva ``"<operación>:<argumento>"``. Telegram limita ese dato a
    64 bytes, por eso se usa el ID corto y no el nombre del contenedor.
  - Apagar y reiniciar pasan por una pantalla de confirmación: un toque
    accidental en el móvil no debe tirar un servicio.
  - No hay botón de eliminar: no se puede deshacer.
  - Hay contenedores que no se pueden apagar desde aquí (ver ``noDetenible``).
    Se comprueba al ejecutar y no solo al pintar el botón, porque los mensajes
    antiguos siguen en el chat con sus botones.
"""

import logging
import re
from typing import Any, Callable

import docker.errors

import estadoContenedor
import fallos
from telegrama import Boton, Respuesta, Teclado, bloquePre, escapar, prefijoMensajeNuevo

logger = logging.getLogger(__name__)

contenedoresPorPagina = 10
lineasLog = 40
lineasFallosMostradas = 25

_patronDatos = re.compile(r"(?P<operacion>[a-zA-Z]+):(?P<argumento>[0-9a-f]{1,12})")
_volverALista: Teclado = [[("« Contenedores", "lista:0")]]

_estadosLegibles = {
    "running": "en marcha",
    "exited": "parado",
    "paused": "pausado",
    "restarting": "reiniciándose",
    "created": "creado",
    "dead": "muerto",
    "removing": "eliminándose",
}
# operación: (texto mientras se ejecuta, texto al terminar)
_textosAccion = {
    "encender": ("Encendiendo", "encendido"),
    "apagarSi": ("Apagando", "apagado"),
    "reiniciarSi": ("Reiniciando", "reiniciado"),
}


def estadoLegible(estado: str, salud: str | None = None, finalizado: bool = False) -> str:
    """Traduce el estado de Docker a un texto corto para botones y fichas.

    Args:
        estado: ``State.Status`` de Docker.
        salud: Resultado del healthcheck, si lo hay.
        finalizado: Si es un contenedor de un solo uso que ya terminó bien.

    Returns:
        El texto en español, o el estado original si no se conoce.
    """
    if finalizado:
        return "finalizado"
    if estado == "running" and salud == "unhealthy":
        return "con fallos"
    return _estadosLegibles.get(estado, estado or "desconocido")


def duracionLegible(segundos: int) -> str:
    """Formatea una duración con sus dos unidades mayores.

    Args:
        segundos: Duración, no negativa.

    Returns:
        Texto como ``"1 d 2 h"``, ``"3 h 5 min"``, ``"7 min"`` o ``"12 s"``.

    Example:
        >>> duracionLegible(93784)
        '1 d 2 h'
    """
    dias, resto = divmod(segundos, 86400)
    horas, resto = divmod(resto, 3600)
    minutos, segundosSueltos = divmod(resto, 60)
    if dias:
        return f"{dias} d {horas} h"
    if horas:
        return f"{horas} h {minutos} min"
    if minutos:
        return f"{minutos} min"
    return f"{segundosSueltos} s"


def tecladoAviso(idContenedor: str) -> Teclado:
    """Botones que acompañan a los avisos sobre un contenedor.

    Abren un mensaje nuevo en vez de editar el suyo: el aviso es el registro
    de lo que pasó y no debe desaparecer al pulsar.

    Args:
        idContenedor: ID del contenedor, corto o completo.

    Returns:
        Las filas de botones.
    """
    sufijo = f":{idContenedor[:12]}"
    return [
        [("Logs", f"{prefijoMensajeNuevo}logs{sufijo}"), ("Fallos", f"{prefijoMensajeNuevo}fallos{sufijo}")],
        [("Reiniciar", f"{prefijoMensajeNuevo}reiniciar{sufijo}"), ("Ver", f"{prefijoMensajeNuevo}ficha{sufijo}")],
    ]


class MenuContenedores:
    """Pantallas del menú «Dockers» y acciones sobre los contenedores.

    Args:
        listarContenedores: Devuelve los contenedores (formato de ``/api/containers``).
        obtenerCliente: Devuelve el cliente de Docker compartido.
        noDetenible: ``noDetenible(id, nombre)``: si apagarlo dejaría sin
            acceso a DockerManager o al propio bot.
    """

    def __init__(self, listarContenedores: Callable[[], list[dict]], obtenerCliente: Callable[[], Any],
                 noDetenible: Callable[[str, str], bool]) -> None:
        self._listar = listarContenedores
        self._obtenerCliente = obtenerCliente
        self._noDetenible = noDetenible
        self._pantallas: dict[str, Callable[[Any], Respuesta]] = {
            "ficha": self._ficha,
            "logs": self._logs,
            "fallos": self._fallos,
            "apagar": self._confirmarApagado,
            "reiniciar": self._confirmarReinicio,
        }

    def esAccion(self, datos: str) -> bool:
        """Indica si el botón cambia el estado de un contenedor."""
        return self._separar(datos)[0] in _textosAccion

    def textoEnCurso(self, datos: str) -> str:
        """Texto que se muestra mientras se ejecuta una acción."""
        return f"{_textosAccion[self._separar(datos)[0]][0]} el contenedor..."

    def lista(self, pagina: int = 0) -> Respuesta:
        """Pantalla principal: un botón por contenedor, por orden alfabético.

        Args:
            pagina: Página pedida; si ya no existe se muestra la última.

        Returns:
            La pantalla con los contenedores de esa página.
        """
        contenedores = sorted(self._listar(), key=lambda c: c["name"].lower())
        if not contenedores:
            return Respuesta("No hay contenedores.", [[("Actualizar", "lista:0")]])
        ultima = (len(contenedores) - 1) // contenedoresPorPagina
        pagina = min(pagina, ultima)
        inicio = pagina * contenedoresPorPagina
        teclado: Teclado = [
            [(f"{c['name']} - {estadoLegible(c['status'], c.get('health'), bool(c.get('finalizado')))}",
              f"ficha:{c['id']}")]
            for c in contenedores[inicio:inicio + contenedoresPorPagina]
        ]
        navegacion: list[Boton] = []
        if pagina > 0:
            navegacion.append(("« Anterior", f"lista:{pagina - 1}"))
        if pagina < ultima:
            navegacion.append(("Siguiente »", f"lista:{pagina + 1}"))
        if navegacion:
            teclado.append(navegacion)
        teclado.append([("Actualizar", f"lista:{pagina}")])
        enMarcha = sum(1 for c in contenedores if c["status"] == "running")
        texto = f"<b>Contenedores</b>\n{enMarcha} de {len(contenedores)} en marcha. Elige uno:"
        if ultima:
            texto += f"\nPágina {pagina + 1} de {ultima + 1}"
        return Respuesta(texto, teclado)

    def atender(self, datos: str) -> Respuesta:
        """Resuelve la pulsación de un botón, ejecutando la acción si lo es.

        Args:
            datos: Dato del botón (``"ficha:0123456789ab"``).

        Returns:
            La pantalla que hay que mostrar. Los errores de Docker también se
            devuelven como pantalla: quien pulsa tiene que ver que ha fallado.
        """
        operacion, argumento = self._separar(datos)
        try:
            if operacion == "lista" and argumento.isdigit():
                return self.lista(int(argumento))
            if operacion not in self._pantallas and operacion not in _textosAccion:
                return Respuesta("Ese botón ya no es válido.", _volverALista)
            contenedor = self._obtenerCliente().containers.get(argumento)
            if operacion in _textosAccion:
                return self._ejecutar(operacion, contenedor)
            return self._pantallas[operacion](contenedor)
        except docker.errors.NotFound:
            return Respuesta("Ese contenedor ya no existe. Si se ha recreado, búscalo en la lista.", _volverALista)
        except (docker.errors.DockerException, OSError) as error:
            # OSError incluye los cortes y timeouts de requests.
            logger.warning("Telegram: fallo al atender %s: %s", datos, error)
            return Respuesta(f"<b>Docker ha devuelto un error</b>\n{bloquePre([str(error)])}", _volverALista)

    @staticmethod
    def _separar(datos: str) -> tuple[str, str]:
        coincidencia = _patronDatos.fullmatch(datos)
        return (coincidencia["operacion"], coincidencia["argumento"]) if coincidencia else ("", "")

    def _ejecutar(self, operacion: str, contenedor: Any) -> Respuesta:
        if operacion == "apagarSi":
            if self._noDetenible(contenedor.id, contenedor.name):
                return self._avisoNoDetenible(contenedor)
            contenedor.stop()
        elif operacion == "reiniciarSi":
            contenedor.restart()
        elif contenedor.status == "paused":
            # Docker rechaza «start» sobre un contenedor pausado.
            contenedor.unpause()
        else:
            contenedor.start()
        contenedor.reload()
        return self._ficha(contenedor, f"Contenedor {_textosAccion[operacion][1]}.")

    def _ficha(self, contenedor: Any, resultado: str = "") -> Respuesta:
        attrs = contenedor.attrs
        estado = contenedor.status
        salud = fallos.leerSalud(attrs)
        lineas = [f"<b>{escapar(contenedor.name)}</b>"]
        if resultado:
            lineas.append(f"<i>{escapar(resultado)}</i>")
        lineas.append(f"Estado: {escapar(estadoLegible(estado, salud['estado'] if salud else None))}")
        if estado == "running":
            if salud:
                lineas.append(f"Salud: {escapar(salud['estado'])}")
            actividad = estadoContenedor.actividad(attrs)
            if actividad["uptime_seconds"] is not None:
                lineas.append(f"Encendido desde hace: {duracionLegible(actividad['uptime_seconds'])}")
            lineas.append(f"Reinicios automáticos: {actividad['restart_count']}")
        elif estado in ("exited", "dead"):
            lineas.append(f"Código de salida: {escapar((attrs.get('State') or {}).get('ExitCode', '?'))}")
        lineas.append(f"Imagen: <code>{escapar((attrs.get('Config') or {}).get('Image', ''))}</code>")

        corto = contenedor.id[:12]
        return Respuesta("\n".join(lineas), [
            self._botonesAccion(contenedor, corto),
            [("Logs", f"logs:{corto}"), ("Fallos", f"fallos:{corto}")],
            [("Actualizar", f"ficha:{corto}"), *_volverALista[0]],
        ])

    def _botonesAccion(self, contenedor: Any, corto: str) -> list[Boton]:
        if contenedor.status == "paused":
            return [("Reanudar", f"encender:{corto}")]
        if contenedor.status not in ("running", "restarting"):
            return [("Encender", f"encender:{corto}")]
        reiniciar: Boton = ("Reiniciar", f"reiniciar:{corto}")
        if self._noDetenible(contenedor.id, contenedor.name):
            return [reiniciar]
        return [("Apagar", f"apagar:{corto}"), reiniciar]

    def _confirmarApagado(self, contenedor: Any) -> Respuesta:
        if self._noDetenible(contenedor.id, contenedor.name):
            return self._avisoNoDetenible(contenedor)
        return self._confirmar(contenedor, "apagar", "apagarSi")

    def _confirmarReinicio(self, contenedor: Any) -> Respuesta:
        return self._confirmar(contenedor, "reiniciar", "reiniciarSi")

    @staticmethod
    def _confirmar(contenedor: Any, verbo: str, operacion: str) -> Respuesta:
        corto = contenedor.id[:12]
        return Respuesta(f"¿Seguro que quieres {verbo} <b>{escapar(contenedor.name)}</b>?",
                         [[(f"Sí, {verbo}", f"{operacion}:{corto}"), ("No", f"ficha:{corto}")]])

    @staticmethod
    def _avisoNoDetenible(contenedor: Any) -> Respuesta:
        return Respuesta(f"<b>{escapar(contenedor.name)}</b> está protegido: apagarlo te dejaría sin acceso a "
                         "DockerManager. Si hace falta, hazlo en el servidor con docker compose.",
                         [[("« Volver", f"ficha:{contenedor.id[:12]}")]])

    @staticmethod
    def _tecladoTexto(operacion: str, contenedor: Any) -> Teclado:
        corto = contenedor.id[:12]
        return [[("Actualizar", f"{operacion}:{corto}"), ("« Volver", f"ficha:{corto}")]]

    def _logs(self, contenedor: Any) -> Respuesta:
        texto = contenedor.logs(stream=False, tail=lineasLog).decode("utf-8", errors="replace")
        lineas = [linea for linea in fallos.quitarAnsi(texto).splitlines() if linea.strip()]
        cuerpo = bloquePre(lineas) if lineas else "No hay logs."
        return Respuesta(f"<b>Últimos logs de {escapar(contenedor.name)}</b>\n{cuerpo}",
                         self._tecladoTexto("logs", contenedor))

    def _fallos(self, contenedor: Any) -> Respuesta:
        partes = [f"<b>Fallos de {escapar(contenedor.name)}</b>"]
        salud = fallos.leerSalud(contenedor.attrs)
        if salud and salud["comprobaciones"]:
            ultima = salud["comprobaciones"][-1]
            partes.append(f"Healthcheck: {escapar(salud['estado'])}, {escapar(salud['seguidos'])} fallos seguidos. "
                          "Última salida fallida:")
            partes.append(bloquePre(ultima["salida"].splitlines() or ["(sin salida)"], limite=800))
        logs = fallos.leerLogs(contenedor)
        if logs["lineas"]:
            total = len(logs["lineas"]) + logs["omitidas"]
            partes.append(f"Líneas de error en las últimas {logs['revisadas']} de log: {total}. Las más recientes:")
            partes.append(bloquePre(logs["lineas"][-lineasFallosMostradas:], limite=2500))
        else:
            partes.append(f"Sin errores en las últimas {logs['revisadas']} líneas de log.")
        return Respuesta("\n".join(partes), self._tecladoTexto("fallos", contenedor))
