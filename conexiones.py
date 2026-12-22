"""Conexiones TCP de cada contenedor y del propio servidor, leídas de /proc.

Cada contenedor tiene su propio espacio de nombres de red; el kernel publica
sus sockets en ``/proc/<pid>/net/tcp`` y ``tcp6`` de cualquiera de sus
procesos, legibles sin privilegios. Para ver los PID de otros contenedores
DockerManager necesita compartir el espacio de PID del host (``pid: host`` en
docker-compose.yml); el PID principal de cada uno sale de ``docker inspect``.
``/proc/1/net/tcp`` es la red del propio host: SSH y el resto de servicios que
no van en contenedores.

Qué se ve y qué no:

  - Es un muestreo: una conexión que empieza y acaba entre dos lecturas no
    aparece. Se cuentan también los estados de cierre (TIME_WAIT...), que el
    kernel mantiene un rato, para cazar las peticiones cortas.
  - Detrás de un proxy inverso se ve la IP del proxy, no la del cliente.
  - Los contenedores con ``network_mode: host`` comparten la red del servidor
    y sus conexiones aparecen en él; los de ``network_mode: container:X``
    aparecen en X.
  - Solo TCP. UDP no tiene conexiones que observar.
"""

import ipaddress
import logging
import os
import re
import threading
import time
from dataclasses import dataclass
from typing import Callable, Iterable, Mapping

import docker.errors
import requests

logger = logging.getLogger(__name__)

nombreServidor = "servidor"
entrante = "entrante"
saliente = "saliente"

estadoEscucha = "0A"
# ESTABLISHED, SYN_RECV, FIN_WAIT1, FIN_WAIT2, TIME_WAIT, CLOSE_WAIT, LAST_ACK,
# CLOSING: hubo (o está habiendo) una conexión con el otro extremo. SYN_RECV
# incluye intentos a medias, que también interesa ver (escaneos de puertos).
estadosConexion = frozenset({"01", "03", "04", "05", "06", "08", "09", "0B"})
ficherosTcp = ("tcp", "tcp6")
# Un prefijo de id más corto que el que muestra Docker (12) podría coincidir
# con cualquier contenedor: «a» no identifica a nadie.
_patronIdCorto = re.compile(r"^[0-9a-f]{12,64}$")


class ProcNoDisponible(RuntimeError):
    """No se pueden leer los sockets del host: falta ``pid: host`` o no es Linux."""


@dataclass(frozen=True)
class SocketTcp:
    """Una línea de ``/proc/net/tcp``."""

    ipLocal: str
    puertoLocal: int
    ipRemota: str
    puertoRemoto: int
    estado: str


@dataclass(frozen=True)
class Conexion:
    """Conexión observada en un espacio de red.

    Attributes:
        direccion: ``entrante`` (alguien se conecta a un puerto en escucha) o
            ``saliente`` (el contenedor se conecta a otro sitio).
        ipRemota: IP del otro extremo.
        puerto: Puerto local en escucha si es entrante; puerto remoto si es saliente.
        origen: Nombre del contenedor dueño de ``ipRemota`` (o ``servidor`` si
            es una pasarela de Docker); vacío si es una IP externa.
    """

    direccion: str
    ipRemota: str
    puerto: int
    origen: str = ""


@dataclass(frozen=True)
class EspacioRed:
    """Espacio de red que se va a leer: un contenedor o el servidor."""

    nombre: str
    pid: int


def _ipDesdeHex(texto: str) -> str:
    """Convierte la IP de ``/proc/net/tcp`` a texto.

    El kernel la escribe como palabras de 32 bits en el orden de bytes de la
    máquina (little endian en x86 y ARM): hay que invertir cada palabra.
    """
    crudo = bytes.fromhex(texto)
    ordenado = b"".join(crudo[i:i + 4][::-1] for i in range(0, len(crudo), 4))
    ip = ipaddress.ip_address(ordenado)
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return str(ip.ipv4_mapped)  # ::ffff:1.2.3.4 de un socket dual
    return str(ip)


def _direccionDesdeHex(texto: str) -> tuple[str, int]:
    ip, puerto = texto.split(":")
    return _ipDesdeHex(ip), int(puerto, 16)


def parsearTablaTcp(texto: str) -> list[SocketTcp]:
    """Parsea el contenido de ``/proc/<pid>/net/tcp`` o ``tcp6``.

    Las líneas que no se entienden se ignoran: el formato es estable, pero un
    fichero truncado no debe tumbar el muestreo.

    Args:
        texto: Contenido completo del fichero, cabecera incluida.

    Returns:
        Sockets encontrados.

    Example:
        >>> parsearTablaTcp("  sl  local_address rem_address   st\\n"
        ...                 "   0: 0100007F:1F90 00000000:0000 0A 0:0 0 0")[0].puertoLocal
        8080
    """
    sockets = []
    for linea in texto.splitlines()[1:]:
        campos = linea.split()
        if len(campos) < 4:
            continue
        try:
            ipLocal, puertoLocal = _direccionDesdeHex(campos[1])
            ipRemota, puertoRemoto = _direccionDesdeHex(campos[2])
        except ValueError:
            continue
        sockets.append(SocketTcp(ipLocal, puertoLocal, ipRemota, puertoRemoto, campos[3].upper()))
    return sockets


def _esIgnorable(ip: str) -> bool:
    """Bucle local o dirección vacía: tráfico del propio contenedor consigo mismo."""
    direccion = ipaddress.ip_address(ip)
    return direccion.is_loopback or direccion.is_unspecified


def clasificar(sockets: Iterable[SocketTcp], etiquetas: Mapping[str, str] | None = None) -> list[Conexion]:
    """Separa las conexiones entrantes de las salientes.

    Una conexión es entrante si su puerto local es uno en el que el espacio de
    red está escuchando; si no, la ha abierto el propio contenedor.

    Args:
        sockets: Sockets de un mismo espacio de red.
        etiquetas: IP -> nombre del contenedor (o del servidor) que la tiene.

    Returns:
        Conexiones, sin duplicar las que comparten IP, puerto y dirección.
    """
    etiquetas = etiquetas or {}
    lista = list(sockets)
    puertosEscucha = {s.puertoLocal for s in lista if s.estado == estadoEscucha}
    vistas: dict[tuple[str, str, int], Conexion] = {}
    for s in lista:
        if s.estado not in estadosConexion or _esIgnorable(s.ipRemota):
            continue
        if s.puertoLocal in puertosEscucha:
            direccion, puerto = entrante, s.puertoLocal
        else:
            direccion, puerto = saliente, s.puertoRemoto
        clave = (direccion, s.ipRemota, puerto)
        if clave not in vistas:
            vistas[clave] = Conexion(direccion, s.ipRemota, puerto, etiquetas.get(s.ipRemota, ""))
    return list(vistas.values())


class LectorProc:
    """Lee los sockets de un PID en ``/proc``.

    Args:
        raiz: Punto de montaje de proc (inyectable en tests).
        obtenerPid: PID del propio proceso (inyectable en tests).
    """

    def __init__(self, raiz: str = "/proc", obtenerPid: Callable[[], int] = os.getpid) -> None:
        self._raiz = raiz
        self._obtenerPid = obtenerPid

    def _leer(self, *partes: str) -> str | None:
        try:
            with open(os.path.join(self._raiz, *partes), encoding="ascii", errors="replace") as fichero:
                return fichero.read()
        except OSError:
            return None

    def texto(self, *partes: str) -> str | None:
        """Contenido de un fichero de ``/proc``, o ``None`` si no se puede leer.

        Args:
            partes: Ruta relativa a la raíz, por componentes (``"1", "stat"``).
        """
        return self._leer(*partes)

    def pids(self) -> list[int]:
        """PID de todos los procesos visibles."""
        return [int(nombre) for nombre in os.listdir(self._raiz) if nombre.isdecimal()]

    def comprobar(self) -> None:
        """Comprueba que se ve el espacio de PID del host.

        Sin ``pid: host``, ``/proc/1`` es un proceso del propio contenedor (la
        app, o el init que la lanza) y los PID que da ``docker inspect`` no
        existirían o serían de otro proceso: se registraría basura.

        Se detecta comparando el cgroup de ``/proc/1`` con el propio, que
        cualquiera puede leer: dentro de un contenedor sin ``pid: host`` el PID 1
        está en el mismo cgroup que la app; el init del host, nunca. Así se
        cubre también un ``init: true`` en el compose, con el que la app ya no
        es el PID 1.

        Raises:
            ProcNoDisponible: Si no se puede muestrear de forma fiable.
        """
        if not os.path.isdir(os.path.join(self._raiz, "1", "net")):
            raise ProcNoDisponible(f"No existe {self._raiz}/1/net: el registro de conexiones solo funciona en Linux")
        sinHost = "La app no ve los procesos del host: añade 'pid: host' al servicio en docker-compose.yml"
        if self._obtenerPid() == 1:
            raise ProcNoDisponible(sinHost)
        cgroupInit = self._leer("1", "cgroup")
        if cgroupInit is None or cgroupInit == self._leer("self", "cgroup"):
            raise ProcNoDisponible(sinHost)

    def sockets(self, pid: int) -> list[SocketTcp]:
        """Sockets TCP (IPv4 e IPv6) del espacio de red del proceso ``pid``.

        Raises:
            OSError: Si el proceso ya no existe.
        """
        resultado = []
        for nombre in ficherosTcp:
            ruta = os.path.join(self._raiz, str(pid), "net", nombre)
            try:
                with open(ruta, encoding="ascii", errors="replace") as fichero:
                    resultado.extend(parsearTablaTcp(fichero.read()))
            except FileNotFoundError:
                if nombre == "tcp":
                    raise
                # Sin IPv6 en el kernel no existe tcp6.
        return resultado


def nombreContenedor(crudo: dict) -> str:
    """Nombre de una entrada de ``GET /containers/json`` (el id corto si no tiene)."""
    nombres = crudo.get("Names") or []
    return nombres[0].lstrip("/") if nombres else crudo.get("Id", "")[:12]


def etiquetasIp(crudos: Iterable[dict]) -> dict[str, str]:
    """IP -> nombre de contenedor, a partir de ``GET /containers/json``.

    Las pasarelas de las redes de Docker son el host: el tráfico que entra por
    un puerto publicado con docker-proxy llega desde ellas.

    Args:
        crudos: Entradas del listado de contenedores.

    Returns:
        Diccionario de etiquetas.
    """
    etiquetas: dict[str, str] = {}
    for crudo in crudos:
        redes = ((crudo.get("NetworkSettings") or {}).get("Networks") or {}).values()
        for red in redes:
            for clave in ("Gateway", "IPv6Gateway"):
                if red.get(clave):
                    etiquetas[red[clave]] = nombreServidor
        for red in redes:
            for clave in ("IPAddress", "GlobalIPv6Address"):
                if red.get(clave):
                    etiquetas[red[clave]] = nombreContenedor(crudo)
    return etiquetas


def _redPropia(crudo: dict) -> bool:
    """Si el contenedor tiene su propio espacio de red que merezca leer."""
    modo = (crudo.get("HostConfig") or {}).get("NetworkMode") or ""
    return not (modo in ("host", "none") or modo.startswith("container:"))


class NombresContenedores:
    """Traduce el identificador de una URL (id corto, id completo o nombre) a nombre.

    Mantiene una caché que refresca el muestreo en cada pasada; si una
    referencia no está y la caché es vieja, la recarga de Docker.

    Args:
        obtenerCrudos: Devuelve ``GET /containers/json?all=1``.
        caducidad: Segundos tras los que se permite recargar ante un fallo de caché.
        reloj: Fuente de tiempo monotónica (inyectable en tests).
    """

    def __init__(self, obtenerCrudos: Callable[[], list[dict]], caducidad: float = 30.0,
                 reloj: Callable[[], float] = time.monotonic) -> None:
        self._obtenerCrudos = obtenerCrudos
        self._caducidad = caducidad
        self._reloj = reloj
        self._cerrojo = threading.Lock()
        self._porId: dict[str, str] = {}
        self._nombres: set[str] = set()
        self._cargado: float | None = None

    def actualizar(self, crudos: Iterable[dict]) -> None:
        """Sustituye la caché por estos contenedores."""
        porId = {c["Id"]: nombreContenedor(c) for c in crudos if c.get("Id")}
        with self._cerrojo:
            self._porId = porId
            self._nombres = set(porId.values())
            self._cargado = self._reloj()

    def _buscar(self, referencia: str) -> str | None:
        with self._cerrojo:
            if referencia in self._nombres:
                return referencia
            if not _patronIdCorto.match(referencia):
                return None
            for idCompleto, nombre in self._porId.items():
                if idCompleto.startswith(referencia):
                    return nombre
            return None

    def resolver(self, referencia: str) -> str:
        """Nombre del contenedor, o la propia referencia si no existe (ya borrado).

        Raises:
            docker.errors.DockerException: Si hay que recargar y Docker no responde.
        """
        nombre = self._buscar(referencia)
        if nombre is not None:
            return nombre
        if self._cargado is None or self._reloj() - self._cargado >= self._caducidad:
            self.actualizar(self._obtenerCrudos())
            nombre = self._buscar(referencia)
        return nombre or referencia


class Muestreador:
    """Una pasada de muestreo: lee las conexiones de cada contenedor y del servidor.

    Args:
        obtenerCliente: Devuelve el cliente de Docker compartido.
        registrar: ``registrar(nombre, conexiones)``; normalmente
            ``RegistroActividad.registrarConexiones``.
        lector: Lector de ``/proc``.
        nombres: Caché de nombres que se aprovecha para refrescar.
    """

    def __init__(self, obtenerCliente: Callable[[], object],
                 registrar: Callable[[str, list[Conexion]], int],
                 lector: LectorProc, nombres: NombresContenedores | None = None) -> None:
        self._obtenerCliente = obtenerCliente
        self._registrar = registrar
        self._lector = lector
        self._nombres = nombres
        self._ultimoFallo: str | None = None

    @staticmethod
    def espacios(cliente, crudos: list[dict]) -> list[EspacioRed]:
        """Espacios de red a leer: el servidor y cada contenedor en marcha con red propia.

        Necesita un ``inspect`` por contenedor: el listado no trae el PID.
        """
        espacios = [EspacioRed(nombreServidor, 1)]
        for crudo in crudos:
            if crudo.get("State") != "running" or not _redPropia(crudo):
                continue
            try:
                pid = cliente.api.inspect_container(crudo["Id"])["State"]["Pid"]
            except Exception as error:  # parado entre el listado y el inspect
                logger.debug("No se pudo inspeccionar %s: %s", nombreContenedor(crudo), error)
                continue
            if pid:
                espacios.append(EspacioRed(nombreContenedor(crudo), pid))
        return espacios

    def muestrear(self) -> int:
        """Lee y registra las conexiones; si no se puede, lo avisa una vez.

        Con Docker caído esto falla en cada pasada: se registra un aviso al
        empezar a fallar (o si cambia el motivo) y otro al recuperarse, en vez
        de una traza completa cada pocos segundos.

        Returns:
            Filas registradas en total (0 si la pasada falló).
        """
        try:
            total = self._muestrear()
        except (ProcNoDisponible, docker.errors.DockerException, requests.RequestException) as error:
            if str(error) != self._ultimoFallo:
                logger.warning("No se pudieron muestrear las conexiones: %s", error)
                self._ultimoFallo = str(error)
            return 0
        if self._ultimoFallo is not None:
            logger.info("Muestreo de conexiones recuperado")
            self._ultimoFallo = None
        return total

    def _muestrear(self) -> int:
        """Una pasada de muestreo.

        Raises:
            ProcNoDisponible: Si no se ve el espacio de PID del host.
            docker.errors.DockerException: Si Docker no responde.
            requests.RequestException: Si se corta la conexión con el socket.
        """
        self._lector.comprobar()
        cliente = self._obtenerCliente()
        crudos = cliente.api.containers(all=True)
        if self._nombres is not None:
            self._nombres.actualizar(crudos)
        etiquetas = etiquetasIp(crudos)
        total = 0
        for espacio in self.espacios(cliente, crudos):
            try:
                sockets = self._lector.sockets(espacio.pid)
            except OSError as error:  # el contenedor acaba de parar
                logger.debug("No se pudieron leer los sockets de %s: %s", espacio.nombre, error)
                continue
            total += self._registrar(espacio.nombre, clasificar(sockets, etiquetas))
        return total
