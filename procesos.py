"""Procesos del host para la ventana «Actividad», leídos de /proc.

Necesita ``pid: host`` en docker-compose.yml, igual que ``conexiones.py``. Solo
usa ficheros que cualquier usuario puede leer (``stat``, ``status``, ``cgroup``
y ``cmdline``): la app corre sin root ni capabilities, así que no puede ver los
ficheros abiertos ni la E/S de disco de los procesos de otros.

El contenedor de cada proceso sale de su cgroup, donde Docker escribe el id.

Los argumentos no se devuelven salvo que se pida: a menudo llevan contraseñas o
tokens, y la respuesta viaja al navegador.
"""

import logging
import os
import re
import socket
import threading
import time
from dataclasses import dataclass
from typing import Callable, Iterable, Iterator

import docker.errors
import requests

from conexiones import LectorProc, nombreServidor
from ritmos import CalculadorRitmo

logger = logging.getLogger(__name__)

# Dos clientes a la vez no deben acortar el intervalo del otro: por debajo de
# este tiempo se devuelve la lectura anterior.
intervaloMinimoSegundos = 1.0
longitudMaximaArgumentos = 500

_patronIdContenedor = re.compile(r"(?<![0-9a-f])[0-9a-f]{64}(?![0-9a-f])")


@dataclass(frozen=True)
class Proceso:
    """Lectura de un proceso.

    Attributes:
        pid: PID en el host.
        padre: PID del proceso padre.
        nombre: Nombre corto que publica el kernel (15 caracteres como mucho).
        estado: Letra de estado del kernel (``R``, ``S``, ``D``, ``Z``...).
        uid: UID efectivo, numérico: el ``/etc/passwd`` del host no se ve.
        hilos: Número de hilos.
        memoria: Memoria residente en bytes (0 en los hilos del kernel).
        ticksCpu: CPU consumida desde que arrancó, en ticks.
        ticksInicio: Arranque del proceso, en ticks desde el del host.
    """

    pid: int
    padre: int
    nombre: str
    estado: str
    uid: int
    hilos: int
    memoria: int
    ticksCpu: int
    ticksInicio: int


def _camposEstado(texto: str) -> dict[str, str]:
    """Pares ``Clave: valor`` de ``/proc/<pid>/status`` o ``/proc/meminfo``."""
    pares = (linea.split(":", 1) for linea in texto.splitlines() if ":" in linea)
    return {clave.strip(): valor.strip() for clave, valor in pares}


def _bytesDesdeKb(valor: str | None) -> int:
    return int(valor.split()[0]) * 1024 if valor else 0


def parsearProceso(pid: int, stat: str, status: str) -> Proceso:
    """Compone un proceso con sus ficheros ``stat`` y ``status``.

    Args:
        pid: PID del proceso.
        stat: Contenido de ``/proc/<pid>/stat``.
        status: Contenido de ``/proc/<pid>/status``.

    Returns:
        El proceso.

    Raises:
        ValueError: Si los ficheros no tienen el formato esperado.
    """
    # El nombre va entre paréntesis y puede contener espacios y paréntesis:
    # solo el último cierra.
    inicio, fin = stat.find("("), stat.rfind(")")
    campos = stat[fin + 1:].split()
    if inicio < 0 or fin < inicio or len(campos) < 20:
        raise ValueError(f"stat del proceso {pid} con formato inesperado")
    estado = _camposEstado(status)
    uids = estado.get("Uid", "").split()
    if len(uids) < 2:
        raise ValueError(f"status del proceso {pid} sin Uid")
    return Proceso(pid=pid, padre=int(campos[1]), nombre=stat[inicio + 1:fin], estado=campos[0],
                   uid=int(uids[1]), hilos=int(campos[17]), memoria=_bytesDesdeKb(estado.get("VmRSS")),
                   ticksCpu=int(campos[11]) + int(campos[12]), ticksInicio=int(campos[19]))


def idContenedor(cgroup: str, cgroupPropio: str, idPropio: str) -> str:
    """Id del contenedor al que pertenece un proceso según su cgroup.

    Con cgroup v2 cada contenedor ve los cgroups relativos al suyo: los demás
    aparecen como ``/../docker-<id>.scope``, pero los procesos del propio
    DockerManager como ``/``, sin id.

    Args:
        cgroup: Contenido de ``/proc/<pid>/cgroup``.
        cgroupPropio: El de la app (``/proc/self/cgroup``).
        idPropio: Id del contenedor de la app.

    Returns:
        Id del contenedor, o cadena vacía si es un proceso del servidor.
    """
    encontrado = _patronIdContenedor.search(cgroup)
    if encontrado:
        # El primero: con Docker dentro de Docker, el contenedor exterior es el
        # que conoce este daemon.
        return encontrado.group()
    if cgroup == cgroupPropio and cgroup.strip() == "0::/":
        return idPropio
    return ""


def _ticksPorSegundo() -> int:
    # os.sysconf no existe en Windows, donde solo se ejecutan los tests.
    return os.sysconf("SC_CLK_TCK") if hasattr(os, "sysconf") else 100


class LectorProcesos:
    """Lee los procesos del host y su consumo.

    Args:
        lector: Acceso a ``/proc``.
        resolverNombre: Traduce el id de un contenedor a su nombre. Puede
            consultar a Docker.
        mostrarArgumentos: Si se incluye la línea de órdenes completa.
        reloj: Fuente de tiempo monotónica (inyectable en tests).
        ticksSegundo: Ticks de CPU por segundo del kernel.
        idPropio: Id del contenedor de la app; Docker lo pone como hostname.
    """

    def __init__(self, lector: LectorProc, resolverNombre: Callable[[str], str],
                 mostrarArgumentos: bool = False, reloj: Callable[[], float] = time.monotonic,
                 ticksSegundo: int | None = None, idPropio: str | None = None) -> None:
        self._lector = lector
        self._resolverNombre = resolverNombre
        self._mostrarArgumentos = mostrarArgumentos
        self._reloj = reloj
        self._ticksSegundo = ticksSegundo or _ticksPorSegundo()
        self._idPropio = socket.gethostname() if idPropio is None else idPropio
        self._ritmoCpu = CalculadorRitmo(reloj)
        self._cerrojo = threading.Lock()
        self._momento: float | None = None
        self._ultimo: dict = {}

    def leer(self) -> dict:
        """Procesos del host con su CPU, memoria y contenedor.

        Returns:
            Diccionario serializable a JSON con ``total``, ``hilos``,
            ``argumentos`` (si se incluyen), ``procesos`` y ``grupos`` (consumo
            sumado de cada contenedor y del servidor). ``cpu`` es un porcentaje
            de un núcleo, como en ``top``, y ``None`` hasta la segunda lectura.

        Raises:
            conexiones.ProcNoDisponible: Si no se ven los procesos del host.
        """
        with self._cerrojo:
            ahora = self._reloj()
            if self._momento is None or ahora - self._momento >= intervaloMinimoSegundos:
                self._ultimo = self._leer()
                self._momento = ahora
            return self._ultimo

    def leerContenedor(self, nombre: str, idCompleto: str) -> dict:
        """Procesos de un solo contenedor.

        Args:
            nombre: Nombre del contenedor.
            idCompleto: Su id: un contenedor recién creado aparece con el id
                corto hasta que se recarga la caché de nombres.

        Returns:
            Diccionario con ``argumentos``, ``procesos`` y ``consumo`` (la suma,
            como en ``grupos``; ``None`` si no tiene procesos).

        Raises:
            conexiones.ProcNoDisponible: Si no se ven los procesos del host.
        """
        datos = self.leer()
        filas = [p for p in datos["procesos"] if p["contenedor"] in (nombre, idCompleto[:12])]
        # Se unifica el nombre para que la suma salga en un único grupo.
        filas = [{**p, "contenedor": nombre} for p in filas]
        return {"argumentos": datos["argumentos"], "procesos": filas, "consumo": next(iter(agrupar(filas)), None)}

    def _leer(self) -> dict:
        self._lector.comprobar()
        procesos = list(self._procesos())
        # El PID se reutiliza: con el arranque identifica a un proceso concreto.
        ritmos = self._ritmoCpu.calcular({(p.pid, p.ticksInicio): p.ticksCpu for p in procesos})
        contenedores = self._contenedores(procesos)
        memoriaTotal = _bytesDesdeKb(_camposEstado(self._lector.texto("meminfo") or "").get("MemTotal"))
        segundosHost = float((self._lector.texto("uptime") or "0").split()[0])
        filas = [self._fila(p, ritmos.get((p.pid, p.ticksInicio)), contenedores[p.pid], memoriaTotal, segundosHost)
                 for p in procesos]
        return {"total": len(filas), "hilos": sum(p.hilos for p in procesos),
                "argumentos": self._mostrarArgumentos, "procesos": filas, "grupos": agrupar(filas)}

    def _procesos(self) -> Iterator[Proceso]:
        for pid in self._lector.pids():
            stat = self._lector.texto(str(pid), "stat")
            status = self._lector.texto(str(pid), "status")
            if not stat or not status:
                continue  # terminó entre el listado y la lectura
            try:
                yield parsearProceso(pid, stat, status)
            except ValueError as error:
                logger.debug("Proceso ignorado: %s", error)

    def _contenedores(self, procesos: Iterable[Proceso]) -> dict[int, str]:
        """PID -> nombre del contenedor (vacío si es del servidor)."""
        propio = self._lector.texto("self", "cgroup") or ""
        ids = {p.pid: idContenedor(self._lector.texto(str(p.pid), "cgroup") or "", propio, self._idPropio)
               for p in procesos}
        nombres = self._nombres(set(ids.values()) - {""})
        return {pid: nombres.get(idCompleto, "") for pid, idCompleto in ids.items()}

    def _nombres(self, ids: set[str]) -> dict[str, str]:
        nombres = {idCompleto: idCompleto[:12] for idCompleto in ids}
        try:
            for idCompleto in ids:
                nombre = self._resolverNombre(idCompleto)
                # Si no lo conoce devuelve el propio id: se deja el corto.
                if nombre != idCompleto:
                    nombres[idCompleto] = nombre
        except (docker.errors.DockerException, requests.RequestException) as error:
            # Se abandona al primer fallo: reintentar con cada contenedor
            # multiplicaría la espera con Docker colgado.
            logger.debug("Contenedores sin nombre, Docker no responde: %s", error)
        return nombres

    def _fila(self, proceso: Proceso, ticksPorSegundo: float | None, contenedor: str,
              memoriaTotal: int, segundosHost: float) -> dict:
        fila = {
            "pid": proceso.pid, "padre": proceso.padre, "nombre": proceso.nombre, "estado": proceso.estado,
            "uid": proceso.uid, "hilos": proceso.hilos, "contenedor": contenedor,
            "cpu": None if ticksPorSegundo is None else round(ticksPorSegundo / self._ticksSegundo * 100, 1),
            "memoria": proceso.memoria,
            "memoriaPct": round(proceso.memoria / memoriaTotal * 100, 1) if memoriaTotal else None,
            "segundos": max(0, int(segundosHost - proceso.ticksInicio / self._ticksSegundo)),
        }
        if self._mostrarArgumentos:
            crudo = self._lector.texto(str(proceso.pid), "cmdline") or ""
            fila["argumentos"] = crudo.replace("\0", " ").strip()[:longitudMaximaArgumentos]
        return fila


def agrupar(filas: Iterable[dict]) -> list[dict]:
    """Suma el consumo de los procesos de cada contenedor y del servidor.

    La memoria es orientativa: la que comparten varios procesos (bibliotecas)
    se cuenta en cada uno.

    Args:
        filas: Procesos tal como los devuelve ``LectorProcesos.leer``.

    Returns:
        Un grupo por contenedor, de mayor a menor CPU y memoria.
    """
    grupos: dict[str, dict] = {}
    for fila in filas:
        # La clave vacía distingue el servidor de un contenedor que se llame igual.
        grupo = grupos.setdefault(fila["contenedor"], {"nombre": fila["contenedor"] or nombreServidor,
                                                       "procesos": 0, "cpu": None, "memoria": 0})
        grupo["procesos"] += 1
        grupo["memoria"] += fila["memoria"]
        if fila["cpu"] is not None:
            grupo["cpu"] = round((grupo["cpu"] or 0.0) + fila["cpu"], 1)
    return sorted(grupos.values(), key=lambda g: (g["cpu"] or 0.0, g["memoria"]), reverse=True)
