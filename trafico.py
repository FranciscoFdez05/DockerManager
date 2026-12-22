"""Conexiones abiertas y tráfico de red del host para la ventana «Actividad».

Complementa a ``conexiones.py``, que guarda el histórico: aquí se lee el
instante actual, con cada conexión por separado, y la velocidad de red.

Límites de lo que puede leer la app sin privilegios:

  - Los bytes se conocen por interfaz y por contenedor (``/proc/<pid>/net/dev``),
    no por IP: eso exigiría permisos de administración de red sobre el host.
    Los rankings por IP cuentan conexiones.
  - Cada conexión se atribuye a un contenedor o al servidor, no a un proceso.
  - Una IPv6 pública de la propia red local se clasifica como Internet: por la
    dirección no se distinguen.
"""

import ipaddress
import logging
import threading
import time
from collections import Counter
from dataclasses import dataclass
from typing import Callable, Iterable, Mapping

import docker.errors
import requests

from conexiones import (EspacioRed, LectorProc, Muestreador, SocketTcp, entrante, estadoEscucha,
                        estadosConexion, etiquetasIp, nombreContenedor, nombreServidor, saliente)
from ritmos import CalculadorRitmo

logger = logging.getLogger(__name__)

ambitoDocker = "docker"
ambitoLan = "lan"
ambitoInternet = "internet"

estadoEstablecida = "01"
nombresEstado = {
    "01": "ESTABLISHED", "03": "SYN_RECV", "04": "FIN_WAIT1", "05": "FIN_WAIT2", "06": "TIME_WAIT",
    "08": "CLOSE_WAIT", "09": "LAST_ACK", "0B": "CLOSING",
}

# Igual que en procesos.py: varios clientes comparten la lectura.
intervaloMinimoSegundos = 1.0
# Saber el PID de cada contenedor cuesta un inspect por contenedor: no se
# repite en cada refresco de la ventana.
caducidadEspaciosSegundos = 10.0
maxPorRanking = 20
# Dónde están las conexiones de un contenedor (LectorTrafico.leerContenedor).
redPropia = "propia"
redServidor = "host"
redCompartida = "compartida"
redNinguna = "ninguna"
# El tráfico de un puente o una VPN vuelve a pasar por la interfaz física.
prefijosVirtuales = ("lo", "veth", "docker", "br-", "virbr", "cni", "flannel", "tun", "tap", "wg", "tailscale")


@dataclass(frozen=True)
class ConexionAbierta:
    """Una conexión TCP concreta en el momento de la lectura.

    Attributes:
        contenedor: Contenedor que la tiene abierta, o ``servidor``.
        direccion: ``entrante`` o ``saliente``.
        ip: IP del otro extremo.
        puerto: Puerto del servicio: el local si es entrante, el remoto si es saliente.
        puertoCliente: Puerto efímero del lado que inició la conexión.
        estado: Código hexadecimal del kernel.
        origen: Contenedor dueño de la IP, si es de Docker.
        ambito: ``docker``, ``lan`` o ``internet``.
    """

    contenedor: str
    direccion: str
    ip: str
    puerto: int
    puertoCliente: int
    estado: str
    origen: str
    ambito: str


@dataclass(frozen=True)
class ContadoresRed:
    """Bytes acumulados de una interfaz."""

    recibidos: int
    enviados: int


def clasificarAmbito(ip: str, etiquetas: Mapping[str, str]) -> str:
    """Dónde está una IP: en Docker, en la red local o en Internet.

    Args:
        ip: Dirección a clasificar.
        etiquetas: IP -> contenedor, de ``conexiones.etiquetasIp``.

    Returns:
        ``docker``, ``lan`` (cualquier dirección no enrutable en Internet,
        incluidas las de Tailscale y otras VPN) o ``internet``.
    """
    if ip in etiquetas:
        return ambitoDocker
    return ambitoInternet if ipaddress.ip_address(ip).is_global else ambitoLan


def conexionesAbiertas(nombre: str, sockets: Iterable[SocketTcp],
                       etiquetas: Mapping[str, str]) -> list[ConexionAbierta]:
    """Conexiones de un espacio de red, sin agrupar.

    A diferencia de ``conexiones.clasificar``, conserva cada socket: aquí
    interesa cuántas conexiones mantiene cada IP y en qué estado.

    Args:
        nombre: Contenedor (o ``servidor``) al que pertenecen los sockets.
        sockets: Sockets de ese espacio de red.
        etiquetas: IP -> contenedor.

    Returns:
        Conexiones con el exterior del espacio de red; las del bucle local no.
    """
    lista = list(sockets)
    puertosEscucha = {s.puertoLocal for s in lista if s.estado == estadoEscucha}
    abiertas = []
    for s in lista:
        if s.estado not in estadosConexion:
            continue
        remota = ipaddress.ip_address(s.ipRemota)
        if remota.is_loopback or remota.is_unspecified:
            continue
        esEntrante = s.puertoLocal in puertosEscucha
        abiertas.append(ConexionAbierta(
            contenedor=nombre, direccion=entrante if esEntrante else saliente, ip=s.ipRemota,
            puerto=s.puertoLocal if esEntrante else s.puertoRemoto,
            puertoCliente=s.puertoRemoto if esEntrante else s.puertoLocal,
            estado=s.estado, origen=etiquetas.get(s.ipRemota, ""),
            ambito=clasificarAmbito(s.ipRemota, etiquetas)))
    return abiertas


def ranking(abiertas: Iterable[ConexionAbierta], direccion: str) -> list[dict]:
    """IPs con más conexiones en una dirección.

    Args:
        abiertas: Conexiones de todos los espacios de red.
        direccion: ``entrante`` o ``saliente``.

    Returns:
        Hasta ``maxPorRanking`` IPs de cada ámbito, de más a menos conexiones.
    """
    grupos: dict[str, list[ConexionAbierta]] = {}
    for conexion in abiertas:
        if conexion.direccion == direccion:
            grupos.setdefault(conexion.ip, []).append(conexion)
    filas = []
    porAmbito: Counter[str] = Counter()
    for ip, lista in sorted(grupos.items(), key=lambda par: (-len(par[1]), par[0])):
        ambito = lista[0].ambito
        # El tope va por ámbito: una red local muy activa no debe dejar fuera a Internet.
        if porAmbito[ambito] >= maxPorRanking:
            continue
        porAmbito[ambito] += 1
        filas.append({"ip": ip, "origen": lista[0].origen, "ambito": ambito, "conexiones": len(lista),
                      "establecidas": sum(c.estado == estadoEstablecida for c in lista),
                      "contenedores": sorted({c.contenedor for c in lista}),
                      "puertos": sorted({c.puerto for c in lista})})
    return filas


def redesContenedores(crudos: Iterable[dict]) -> dict[str, tuple[str, str]]:
    """Qué espacio de red usa cada contenedor.

    Args:
        crudos: Entradas de ``GET /containers/json``.

    Returns:
        Nombre -> (tipo de red, contenedor dueño del espacio). El dueño queda
        vacío si no hay ninguno que leer.
    """
    lista = list(crudos)
    nombres = {c.get("Id", ""): nombreContenedor(c) for c in lista}
    redes = {}
    for crudo in lista:
        nombre = nombreContenedor(crudo)
        modo = (crudo.get("HostConfig") or {}).get("NetworkMode") or ""
        if modo == "host":
            redes[nombre] = (redServidor, "")
        elif modo == "none":
            redes[nombre] = (redNinguna, "")
        elif modo.startswith("container:"):
            # Docker guarda el id aunque se haya creado con el nombre.
            otro = modo.removeprefix("container:")
            redes[nombre] = (redCompartida, nombres.get(otro, otro))
        else:
            redes[nombre] = (redPropia, nombre)
    return redes


def parsearInterfaces(texto: str) -> dict[str, ContadoresRed]:
    """Parsea ``/proc/<pid>/net/dev``.

    Args:
        texto: Contenido completo, con sus dos líneas de cabecera.

    Returns:
        Interfaz -> contadores. Las líneas que no se entienden se ignoran.
    """
    interfaces = {}
    for linea in texto.splitlines()[2:]:
        nombre, _, resto = linea.partition(":")
        campos = resto.split()
        try:
            interfaces[nombre.strip()] = ContadoresRed(int(campos[0]), int(campos[8]))
        except (IndexError, ValueError):
            continue
    return interfaces


def interfacesPrincipales(rutas: str, interfaces: Iterable[str]) -> set[str]:
    """Interfaces cuya suma es el tráfico del servidor sin contarlo dos veces.

    Las de la ruta por defecto. Si no hay (solo IPv6, por ejemplo), las que no
    parecen virtuales por su nombre.

    Args:
        rutas: Contenido de ``/proc/<pid>/net/route``.
        interfaces: Nombres de las interfaces existentes.

    Returns:
        Subconjunto de ``interfaces``.
    """
    existentes = set(interfaces)
    filas = (linea.split() for linea in rutas.splitlines()[1:])
    # Máscara 0: sin comprobarla, la mitad 0.0.0.0/1 que añaden algunas VPN
    # también pasaría por ruta por defecto.
    porDefecto = {campos[0] for campos in filas
                  if len(campos) > 7 and campos[1] == "00000000" and campos[7] == "00000000"}
    return (porDefecto & existentes) or {n for n in existentes if not n.startswith(prefijosVirtuales)}


class LectorTrafico:
    """Lee las conexiones abiertas y la velocidad de red del host.

    Args:
        lector: Acceso a ``/proc``.
        obtenerCliente: Devuelve el cliente de Docker compartido.
        maxConexiones: Tope de conexiones en la respuesta; los totales y los
            rankings las cuentan todas.
        reloj: Fuente de tiempo monotónica (inyectable en tests).
    """

    def __init__(self, lector: LectorProc, obtenerCliente: Callable[[], object], maxConexiones: int = 1000,
                 reloj: Callable[[], float] = time.monotonic) -> None:
        self._lector = lector
        self._obtenerCliente = obtenerCliente
        self._maxConexiones = maxConexiones
        self._reloj = reloj
        self._ritmoRed = CalculadorRitmo(reloj)
        self._cerrojo = threading.Lock()
        self._momento: float | None = None
        self._ultimo: dict = {}
        self._momentoEspacios: float | None = None
        self._espacios: list[EspacioRed] = []
        self._etiquetas: dict[str, str] = {}
        self._redes: dict[str, tuple[str, str]] = {}
        self._abiertas: list[ConexionAbierta] = []

    def leer(self) -> dict:
        """Conexiones abiertas, rankings por IP y velocidad de red.

        Si Docker no responde se devuelve solo lo del servidor, con ``aviso``.

        Returns:
            Diccionario serializable a JSON con ``aviso``, ``totales``,
            ``servidor``, ``interfaces``, ``contenedores``, ``entrantes``,
            ``salientes``, ``conexiones`` y ``omitidas``. Las velocidades son
            ``None`` hasta la segunda lectura.

        Raises:
            conexiones.ProcNoDisponible: Si no se ven los procesos del host.
        """
        with self._cerrojo:
            return self._leerSiToca()

    def leerContenedor(self, nombre: str, enMarcha: bool = True) -> dict:
        """Conexiones abiertas y velocidad de red de un solo contenedor.

        El tope de conexiones se aplica a las suyas: las de otros contenedores
        no le quitan sitio.

        Args:
            nombre: Nombre del contenedor.
            enMarcha: Si se sabe que está en marcha. Con ``True`` se vuelve a
                preguntar a Docker cuando falta en la caché (acaba de arrancar).

        Returns:
            Diccionario con ``aviso``, ``tipo`` (``propia``, ``host``,
            ``compartida`` o ``ninguna``; ``None`` si no se conoce), ``dueno``
            (contenedor cuya red se lee), ``total``, ``conexiones``,
            ``omitidas`` y ``velocidad`` (``None`` si no se lee su red).

        Raises:
            conexiones.ProcNoDisponible: Si no se ven los procesos del host.
        """
        with self._cerrojo:
            if enMarcha and self._faltaEspacio(nombre):
                self._momentoEspacios = None
            datos = self._leerSiToca()
            tipo, dueno = self._redes.get(nombre, (None, ""))
            propias = [c for c in self._abiertas if dueno and c.contenedor == dueno]
            visibles = propias[:self._maxConexiones]
            velocidad = next((c for c in datos["contenedores"] if dueno and c["nombre"] == dueno), None)
            return {"aviso": datos["aviso"], "tipo": tipo, "dueno": dueno, "total": len(propias),
                    "conexiones": [self._fila(c) for c in visibles],
                    "omitidas": len(propias) - len(visibles), "velocidad": velocidad}

    def _faltaEspacio(self, nombre: str) -> bool:
        if nombre not in self._redes:
            return True
        dueno = self._redes[nombre][1]
        return bool(dueno) and all(e.nombre != dueno for e in self._espacios[1:])

    def _leerSiToca(self) -> dict:
        """Lectura nueva, o la anterior si es muy reciente. Con el cerrojo tomado."""
        if self._momento is None or self._reloj() - self._momento >= intervaloMinimoSegundos:
            self._ultimo = self._leer()
            # Después de leer: con Docker lento, los que esperaban el
            # cerrojo aprovechan esta lectura en vez de repetirla.
            self._momento = self._reloj()
        return self._ultimo

    def _leer(self) -> dict:
        self._lector.comprobar()
        aviso = self._actualizarEspacios()
        # Las establecidas primero: si hay que recortar, que caigan las que se cierran.
        abiertas = sorted(self._conexiones(), key=lambda c: (c.estado != estadoEstablecida, c.contenedor,
                                                             c.direccion, c.ip, c.puerto))
        self._abiertas = abiertas
        visibles = abiertas[:self._maxConexiones]
        return {"aviso": aviso, "totales": self._totales(abiertas), **self._velocidades(),
                "entrantes": ranking(abiertas, entrante), "salientes": ranking(abiertas, saliente),
                "conexiones": [self._fila(c) for c in visibles], "omitidas": len(abiertas) - len(visibles)}

    def _actualizarEspacios(self) -> str | None:
        """Relee qué contenedores hay. Devuelve el motivo si Docker no responde."""
        ahora = self._reloj()
        if self._momentoEspacios is not None and ahora - self._momentoEspacios < caducidadEspaciosSegundos:
            return None
        try:
            cliente = self._obtenerCliente()
            crudos = cliente.api.containers(all=True)
            self._espacios = Muestreador.espacios(cliente, crudos)
        except (docker.errors.DockerException, requests.RequestException) as error:
            logger.debug("Tráfico sin contenedores: %s", error)
            self._espacios = [EspacioRed(nombreServidor, 1)]
            self._etiquetas = {}
            self._redes = {}
            self._momentoEspacios = None
            return "Docker no responde: solo se muestran los datos del propio servidor"
        self._etiquetas = etiquetasIp(crudos)
        self._redes = redesContenedores(crudos)
        self._momentoEspacios = ahora
        return None

    def _conexiones(self) -> list[ConexionAbierta]:
        abiertas: list[ConexionAbierta] = []
        for espacio in self._espacios:
            try:
                sockets = self._lector.sockets(espacio.pid)
            except OSError as error:  # el contenedor acaba de parar
                logger.debug("No se pudieron leer los sockets de %s: %s", espacio.nombre, error)
                # Puede haberse reiniciado con otro PID: se relee en la próxima pasada.
                self._momentoEspacios = None
                continue
            abiertas.extend(conexionesAbiertas(espacio.nombre, sockets, self._etiquetas))
        return abiertas

    @staticmethod
    def _totales(abiertas: list[ConexionAbierta]) -> dict:
        direcciones = Counter(c.direccion for c in abiertas)
        ambitos = Counter(c.ambito for c in abiertas)
        return {"conexiones": len(abiertas), "entrantes": direcciones[entrante], "salientes": direcciones[saliente],
                "establecidas": sum(c.estado == estadoEstablecida for c in abiertas),
                **{ambito: ambitos[ambito] for ambito in (ambitoLan, ambitoInternet, ambitoDocker)}}

    @staticmethod
    def _fila(conexion: ConexionAbierta) -> dict:
        return {"contenedor": conexion.contenedor, "direccion": conexion.direccion, "ip": conexion.ip,
                "puerto": conexion.puerto, "puertoCliente": conexion.puertoCliente, "origen": conexion.origen,
                "ambito": conexion.ambito, "estado": nombresEstado.get(conexion.estado, conexion.estado)}

    def _contadores(self) -> dict[EspacioRed, dict[str, ContadoresRed]]:
        """Bytes acumulados de cada interfaz de cada espacio de red, sin el bucle local."""
        resultado = {}
        for espacio in self._espacios:
            interfaces = parsearInterfaces(self._lector.texto(str(espacio.pid), "net", "dev") or "")
            interfaces.pop("lo", None)
            resultado[espacio] = interfaces
        return resultado

    def _velocidades(self) -> dict:
        contadores = self._contadores()
        ritmos = self._ritmoRed.calcular({
            (espacio, interfaz, sentido): getattr(valor, sentido)
            for espacio, interfaces in contadores.items()
            for interfaz, valor in interfaces.items()
            for sentido in ("recibidos", "enviados")
        })

        def sumar(espacio: EspacioRed, interfaces: Iterable[str]) -> dict:
            elegidas = list(interfaces)
            fila = {}
            for sentido in ("recibidos", "enviados"):
                velocidades = [ritmos[(espacio, i, sentido)] for i in elegidas if (espacio, i, sentido) in ritmos]
                fila[sentido] = sum(getattr(contadores[espacio][i], sentido) for i in elegidas)
                fila[f"{sentido}Bps"] = round(sum(velocidades)) if velocidades else None
            return fila

        # El servidor es siempre el primer espacio (Muestreador.espacios).
        servidor, *contenedores = self._espacios
        delServidor = contadores[servidor]
        principales = interfacesPrincipales(self._lector.texto(str(servidor.pid), "net", "route") or "", delServidor)
        return {
            "servidor": sumar(servidor, principales),
            # Los veth son el otro extremo de cada contenedor: ya salen en su fila.
            "interfaces": [{"nombre": nombre, "principal": nombre in principales, **sumar(servidor, [nombre])}
                           for nombre in delServidor if not nombre.startswith("veth")],
            "contenedores": [{"nombre": espacio.nombre, **sumar(espacio, contadores[espacio])}
                             for espacio in contenedores],
        }
