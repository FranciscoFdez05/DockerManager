"""Menú interactivo de contenedores para el bot de Telegram.

Produce los textos y botones de cada pantalla y ejecuta las acciones, pero no
habla con Telegram: de enviar, editar y comprobar quién pulsa se encarga
``telegrama.Receptor``. Así el menú se prueba sin red.

Decisiones:
  - Los contenedores se agrupan igual que en la web (``groupKeyOf`` de app.js).
  - Cada botón lleva ``"<operación>:<argumento>[.<página>]"``. Telegram limita
    ese dato a 64 bytes: por eso van el ID corto del contenedor y un hash del
    grupo, y no sus nombres.
  - Apagar y reiniciar pasan por una pantalla de confirmación: un toque
    accidental en el móvil no debe tirar un servicio.
  - No hay botón de eliminar: no se puede deshacer.
  - Hay contenedores que no se pueden apagar desde aquí (ver ``noDetenible``).
    Se comprueba al ejecutar y no solo al pintar el botón, porque los mensajes
    antiguos siguen en el chat con sus botones.
"""

import hashlib
import logging
import re
from typing import Any, Callable

import docker.errors

import estadoContenedor
import fallos
from telegrama import Boton, Respuesta, Teclado, bloquePre, escapar, prefijoMensajeNuevo

logger = logging.getLogger(__name__)

botonesPorPagina = 10
etiquetaProyecto = "com.docker.compose.project"
lineasLog = 40
lineasFallosMostradas = 25
horasFallos = 24

_patronDatos = re.compile(r"(?P<operacion>[a-zA-Z]+):(?P<argumento>[0-9a-f]{1,12})(?:\.(?P<pagina>\d{1,3}))?")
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


def _prefijoNombre(nombre: str) -> str:
    return re.split(r"[-_.]", nombre, maxsplit=1)[0]


def _claveGrupo(nombre: str, proyecto: str | None) -> str:
    return (proyecto or _prefijoNombre(nombre)).lower()


def _idGrupo(clave: str) -> str:
    return hashlib.sha256(clave.encode("utf-8")).hexdigest()[:12]


def _agrupar(contenedores: list[dict]) -> dict[str, list[dict]]:
    """Reparte los contenedores por grupo, cada uno ordenado por nombre."""
    grupos: dict[str, list[dict]] = {}
    for c in sorted(contenedores, key=lambda c: c["name"].lower()):
        grupos.setdefault(_claveGrupo(c["name"], c.get("project")), []).append(c)
    return grupos


def _resumenEstado(contenedores: list[dict]) -> str:
    # Los finalizados no cuentan, como en /estado: ya hicieron su trabajo.
    esperados = [c for c in contenedores if not c.get("finalizado")]
    if not esperados:
        return "finalizado"
    enMarcha = sum(1 for c in esperados if c["status"] == "running")
    conFallos = sum(1 for c in esperados if c.get("health") == "unhealthy")
    return f"{enMarcha}/{len(esperados)} en marcha" + (f", {conFallos} con fallos" if conFallos else "")


def _botonContenedor(contenedor: dict) -> Boton:
    estado = estadoLegible(contenedor["status"], contenedor.get("health"), bool(contenedor.get("finalizado")))
    return (f"{contenedor['name']} - {estado}", f"ficha:{contenedor['id']}")


def _pantallaPaginada(texto: str, botones: list[Boton], pagina: int, prefijoPagina: str,
                      extra: list[Boton]) -> Respuesta:
    """Monta una lista de botones, uno por fila, con su navegación.

    Args:
        texto: Cabecera HTML.
        botones: Todos los botones, al menos uno.
        pagina: Página pedida; si ya no existe se usa la última.
        prefijoPagina: Dato de los botones de página, a falta del número.
        extra: Botones que acompañan a «Actualizar».
    """
    ultima = (len(botones) - 1) // botonesPorPagina
    pagina = min(pagina, ultima)
    inicio = pagina * botonesPorPagina
    teclado: Teclado = [[boton] for boton in botones[inicio:inicio + botonesPorPagina]]
    navegacion: list[Boton] = []
    if pagina > 0:
        navegacion.append(("« Anterior", f"{prefijoPagina}{pagina - 1}"))
    if pagina < ultima:
        navegacion.append(("Siguiente »", f"{prefijoPagina}{pagina + 1}"))
    if navegacion:
        teclado.append(navegacion)
    teclado.append([("Actualizar", f"{prefijoPagina}{pagina}"), *extra])
    if ultima:
        texto += f"\nPágina {pagina + 1} de {ultima + 1}"
    return Respuesta(texto, teclado)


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
            "fallos": self._fallosRecientes,
            "fallosTodos": self._fallosTodos,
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
        """Pantalla principal: un botón por grupo, por orden alfabético.

        Los grupos de un solo contenedor llevan directamente a su ficha.

        Args:
            pagina: Página pedida; si ya no existe se muestra la última.

        Returns:
            La pantalla con los grupos de esa página.
        """
        contenedores = self._listar()
        if not contenedores:
            return Respuesta("No hay contenedores.", [[("Actualizar", "lista:0")]])
        botones = []
        for clave, miembros in sorted(_agrupar(contenedores).items()):
            if len(miembros) == 1:
                botones.append(_botonContenedor(miembros[0]))
            else:
                titulo = miembros[0].get("project") or _prefijoNombre(miembros[0]["name"])
                botones.append((f"{titulo} - {_resumenEstado(miembros)}", f"grupo:{_idGrupo(clave)}"))
        return _pantallaPaginada(f"<b>Contenedores</b>\n{_resumenEstado(contenedores)}. Elige uno:",
                                 botones, pagina, "lista:", [])

    def grupo(self, idGrupo: str, pagina: int = 0) -> Respuesta:
        """Pantalla de un grupo: un botón por contenedor.

        Args:
            idGrupo: Identificador que lleva el botón (ver ``_idGrupo``).
            pagina: Página pedida; si ya no existe se muestra la última.

        Returns:
            La pantalla del grupo, o la principal si ya no existe o solo le
            queda un contenedor, que allí tiene su propio botón.
        """
        for clave, miembros in _agrupar(self._listar()).items():
            if _idGrupo(clave) == idGrupo and len(miembros) > 1:
                titulo = miembros[0].get("project") or _prefijoNombre(miembros[0]["name"])
                return _pantallaPaginada(f"<b>{escapar(titulo)}</b>\n{_resumenEstado(miembros)}. Elige uno:",
                                         [_botonContenedor(c) for c in miembros], pagina,
                                         f"grupo:{idGrupo}.", _volverALista[0])
        return self.lista()

    def atender(self, datos: str) -> Respuesta:
        """Resuelve la pulsación de un botón, ejecutando la acción si lo es.

        Args:
            datos: Dato del botón (``"ficha:0123456789ab"``).

        Returns:
            La pantalla que hay que mostrar. Los errores de Docker también se
            devuelven como pantalla: quien pulsa tiene que ver que ha fallado.
        """
        operacion, argumento, pagina = self._separar(datos)
        try:
            if operacion == "lista" and argumento.isdigit():
                return self.lista(int(argumento))
            if operacion == "grupo":
                return self.grupo(argumento, pagina)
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
    def _separar(datos: str) -> tuple[str, str, int]:
        coincidencia = _patronDatos.fullmatch(datos)
        if not coincidencia:
            return ("", "", 0)
        return (coincidencia["operacion"], coincidencia["argumento"], int(coincidencia["pagina"] or 0))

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
        proyecto = ((attrs.get("Config") or {}).get("Labels") or {}).get(etiquetaProyecto)
        idGrupo = _idGrupo(_claveGrupo(contenedor.name, proyecto))
        return Respuesta("\n".join(lineas), [
            self._botonesAccion(contenedor, corto),
            [("Logs", f"logs:{corto}"), ("Fallos", f"fallos:{corto}")],
            [("Actualizar", f"ficha:{corto}"), ("« Volver", f"grupo:{idGrupo}")],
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

    def _fallosRecientes(self, contenedor: Any) -> Respuesta:
        return self._fallos(contenedor, horasFallos)

    def _fallosTodos(self, contenedor: Any) -> Respuesta:
        return self._fallos(contenedor, None)

    def _fallos(self, contenedor: Any, horas: int | None) -> Respuesta:
        partes = [f"<b>Fallos de {escapar(contenedor.name)}</b>"]
        salud = fallos.leerSalud(contenedor.attrs)
        if salud and salud["comprobaciones"]:
            ultima = salud["comprobaciones"][-1]
            partes.append(f"Healthcheck: {escapar(salud['estado'])}, {escapar(salud['seguidos'])} fallos seguidos. "
                          "Última salida fallida:")
            partes.append(bloquePre(ultima["salida"].splitlines() or ["(sin salida)"], limite=800))
        logs = fallos.leerLogs(contenedor, horas)
        periodo = f" de las últimas {horas} horas" if horas else ""
        if logs["lineas"]:
            total = len(logs["lineas"]) + logs["omitidas"]
            partes.append(f"Líneas de error en las últimas {logs['revisadas']} de log{periodo}: {total}. Las más recientes:")
            partes.append(bloquePre(logs["lineas"][-lineasFallosMostradas:], limite=2500))
        else:
            partes.append(f"Sin errores en las últimas {logs['revisadas']} líneas de log{periodo}.")
        corto = contenedor.id[:12]
        if horas:
            operacion, cambio = "fallos", ("Ver todos", f"fallosTodos:{corto}")
        else:
            operacion, cambio = "fallosTodos", (f"Últimas {horasFallos} horas", f"fallos:{corto}")
        return Respuesta("\n".join(partes), [[cambio], *self._tecladoTexto(operacion, contenedor)])
