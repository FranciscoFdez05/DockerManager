"""Histórico de CPU y memoria de cada contenedor, y avisos por consumo sostenido.

Un hilo lee cada minuto los contadores de los contenedores en marcha. En SQLite
(``DATA_DIR/consumo.db``) no se guarda cada lectura, sino la media y el máximo de
cada tramo de cinco minutos: 30 días de 20 contenedores son unas 170.000 filas.
Las últimas lecturas quedan además en memoria, de donde salen los avisos.

Se guarda por nombre y no por ID, para no perder el histórico al recrear el
contenedor.

La CPU se calcula con dos lecturas propias (``one-shot``). La lectura normal de
Docker espera un segundo por contenedor y solo mide ese segundo; así cada valor
es la media real del último minuto y cuesta milisegundos.
"""

import logging
import os
import sqlite3
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Any, Callable, Iterable

import docker.errors

import avisos
from telegrama import escapar

logger = logging.getLogger(__name__)

nombreFichero = "consumo.db"
tramoSegundos = 300
# Puntos que se envían como mucho a la gráfica: más no caben en la pantalla.
maxPuntos = 360
minutosMaximosAviso = 60
margenConsumo = 10.0

_esquema = """
CREATE TABLE IF NOT EXISTS consumo (
    contenedor TEXT NOT NULL,
    tramo INTEGER NOT NULL,
    muestras INTEGER NOT NULL,
    cpuSuma REAL NOT NULL,
    cpuMaxima REAL NOT NULL,
    memoriaSuma REAL NOT NULL,
    memoriaMaxima INTEGER NOT NULL,
    memoriaLimite INTEGER NOT NULL,
    PRIMARY KEY (contenedor, tramo)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS idxConsumoTramo ON consumo (tramo);
"""


@dataclass(frozen=True)
class Lectura:
    """Consumo de un contenedor en un momento.

    Attributes:
        momento: Epoch en segundos.
        cpuPct: Porcentaje de CPU; 100 es un núcleo entero.
        memoria: Bytes en uso, sin la caché de ficheros.
        memoriaLimite: Límite del contenedor o, sin él, la memoria del servidor.
    """

    momento: float
    cpuPct: float
    memoria: int
    memoriaLimite: int

    @property
    def memoriaPct(self) -> float:
        """Porcentaje del límite de memoria."""
        return self.memoria / self.memoriaLimite * 100 if self.memoriaLimite else 0.0


def memoriaUsada(memoria: dict) -> int | None:
    """Memoria en uso de un ``memory_stats``, como la calcula ``docker stats``.

    Se descuenta la caché de ficheros inactiva, que el sistema libera cuando
    hace falta. Contarla haría parecer lleno a cualquier contenedor que lea
    muchos ficheros.
    """
    if "usage" not in memoria:
        return None
    uso, detalle = memoria["usage"], memoria.get("stats") or {}
    for campo in ("total_inactive_file", "inactive_file", "cache"):  # cgroup v1, v2 y versiones antiguas
        if campo in detalle:
            return uso - detalle[campo] if detalle[campo] < uso else uso
    return uso


class RepositorioConsumo:
    """Acceso a ``consumo.db``. Seguro entre hilos.

    Args:
        ruta: Fichero de la base de datos; se crea al primer uso.
    """

    def __init__(self, ruta: str) -> None:
        self._ruta = ruta
        self._cerrojo = threading.Lock()
        self._conexion: sqlite3.Connection | None = None

    def _bd(self) -> sqlite3.Connection:
        if self._conexion is None:
            os.makedirs(os.path.dirname(os.path.abspath(self._ruta)), exist_ok=True)
            conexion = sqlite3.connect(self._ruta, timeout=5, check_same_thread=False)
            conexion.execute("PRAGMA journal_mode=WAL")
            conexion.execute("PRAGMA synchronous=NORMAL")
            conexion.executescript(_esquema)
            self._conexion = conexion
        return self._conexion

    def cerrar(self) -> None:
        """Cierra la base de datos."""
        with self._cerrojo:
            if self._conexion is not None:
                self._conexion.close()
                self._conexion = None

    def guardar(self, lecturas: dict[str, Lectura]) -> None:
        """Suma cada lectura a su tramo de cinco minutos.

        Raises:
            sqlite3.Error: Si falla la escritura.
        """
        filas = [(nombre, int(l.momento // tramoSegundos), l.cpuPct, l.cpuPct, l.memoria, l.memoria, l.memoriaLimite)
                 for nombre, l in lecturas.items()]
        with self._cerrojo:
            bd = self._bd()
            with bd:
                bd.executemany(
                    "INSERT INTO consumo VALUES (?, ?, 1, ?, ?, ?, ?, ?) "
                    "ON CONFLICT (contenedor, tramo) DO UPDATE SET muestras = muestras + 1, "
                    "cpuSuma = cpuSuma + excluded.cpuSuma, cpuMaxima = MAX(cpuMaxima, excluded.cpuMaxima), "
                    "memoriaSuma = memoriaSuma + excluded.memoriaSuma, "
                    "memoriaMaxima = MAX(memoriaMaxima, excluded.memoriaMaxima), "
                    "memoriaLimite = excluded.memoriaLimite", filas)

    def purgar(self, antesDe: float) -> int:
        """Borra lo anterior a ``antesDe`` (epoch) y devuelve las filas borradas."""
        with self._cerrojo:
            bd = self._bd()
            with bd:
                return bd.execute("DELETE FROM consumo WHERE tramo < ?", (int(antesDe // tramoSegundos),)).rowcount

    def consultar(self, contenedor: str, desde: float, hasta: float) -> dict[str, Any]:
        """Serie de un contenedor, agrupada para que quepa en una gráfica.

        Returns:
            ``pasoSegundos`` y ``puntos``: listas ``[momento, cpuMedia,
            cpuMaxima, memoriaMedia, memoriaMaxima, memoriaLimite]``. Los huecos
            (contenedor parado) no aparecen.
        """
        primero, ultimo = int(desde // tramoSegundos), int(hasta // tramoSegundos)
        agrupar = max(1, -(-(ultimo - primero + 1) // maxPuntos))
        with self._cerrojo:
            filas = self._bd().execute(
                "SELECT tramo / ? AS grupo, SUM(cpuSuma) / SUM(muestras), MAX(cpuMaxima), "
                "SUM(memoriaSuma) / SUM(muestras), MAX(memoriaMaxima), MAX(memoriaLimite) "
                "FROM consumo WHERE contenedor = ? AND tramo BETWEEN ? AND ? GROUP BY grupo ORDER BY grupo",
                (agrupar, contenedor, primero, ultimo)).fetchall()
        paso = agrupar * tramoSegundos
        return {"pasoSegundos": paso, "puntos": [
            [grupo * paso, round(cpu, 2), round(cpuMaxima, 2), int(memoria), memoriaMaxima, limite]
            for grupo, cpu, cpuMaxima, memoria, memoriaMaxima, limite in filas]}


class MuestreadorConsumo:
    """Lee el consumo de los contenedores en marcha y lo guarda.

    Args:
        obtenerCliente: Devuelve el cliente de Docker compartido.
        repositorio: Dónde se guarda.
        retencionDias: Días que se conservan; 0 = siempre.
        ahora: Reloj (inyectable en tests).
    """

    def __init__(self, obtenerCliente: Callable[[], Any], repositorio: RepositorioConsumo, retencionDias: int,
                 ahora: Callable[[], float] = time.time) -> None:
        self._obtenerCliente = obtenerCliente
        self._repositorio = repositorio
        self._retencionDias = retencionDias
        self._ahora = ahora
        self._cerrojo = threading.Lock()
        # id -> (CPU del contenedor, CPU del sistema) de la lectura anterior
        self._contadores: dict[str, tuple[int, int]] = {}
        self._recientes: dict[str, deque[Lectura]] = {}
        self._ultimaPurga: float | None = None

    def muestrear(self) -> None:
        """Una pasada: lee, guarda y, una vez por hora, borra lo caducado."""
        api = self._obtenerCliente().api
        enMarcha = {c["Id"]: c["Names"][0].lstrip("/") for c in api.containers()
                    if c.get("State") == "running" and c.get("Names")}
        lecturas: dict[str, Lectura] = {}
        contadores: dict[str, tuple[int, int]] = {}
        for ident, nombre in enMarcha.items():
            try:
                muestra = api.stats(ident, stream=False, one_shot=True)
            except (docker.errors.DockerException, OSError) as error:
                logger.debug("Sin consumo de %s: %s", nombre, error)  # se paró mientras tanto
                continue
            lectura = self._leer(ident, muestra, contadores)
            if lectura is not None:
                lecturas[nombre] = lectura
        self._contadores = contadores
        self._recordar(set(enMarcha.values()), lecturas)
        if lecturas:
            self._repositorio.guardar(lecturas)
        self._purgar()

    def _leer(self, ident: str, muestra: dict, contadores: dict[str, tuple[int, int]]) -> Lectura | None:
        cpu, memoria = muestra.get("cpu_stats") or {}, muestra.get("memory_stats") or {}
        usada, sistema = memoriaUsada(memoria), cpu.get("system_cpu_usage")
        total = (cpu.get("cpu_usage") or {}).get("total_usage")
        if usada is None or not sistema or total is None:
            return None
        contadores[ident] = (total, sistema)
        anterior = self._contadores.get(ident)
        # Sin lectura anterior, o tras un reinicio (el contador vuelve a cero), no hay con qué comparar.
        if anterior is None or total < anterior[0] or sistema <= anterior[1]:
            return None
        nucleos = cpu.get("online_cpus") or len((cpu.get("cpu_usage") or {}).get("percpu_usage") or [1])
        pct = (total - anterior[0]) / (sistema - anterior[1]) * nucleos * 100
        return Lectura(self._ahora(), round(pct, 2), usada, memoria.get("limit") or 0)

    def _recordar(self, enMarcha: set[str], lecturas: dict[str, Lectura]) -> None:
        limite = self._ahora() - minutosMaximosAviso * 60 - 120
        with self._cerrojo:
            # Lo que ya no está en marcha se olvida: al volver, empieza de cero.
            self._recientes = {n: r for n, r in self._recientes.items() if n in enMarcha}
            for nombre, lectura in lecturas.items():
                recientes = self._recientes.setdefault(nombre, deque())
                recientes.append(lectura)
                while recientes[0].momento < limite:
                    recientes.popleft()

    def _purgar(self) -> None:
        ahora = self._ahora()
        if self._retencionDias > 0 and (self._ultimaPurga is None or ahora - self._ultimaPurga >= 3600):
            self._ultimaPurga = ahora
            self._repositorio.purgar(ahora - self._retencionDias * 86400)

    def recientes(self) -> dict[str, list[Lectura]]:
        """Lecturas de la última hora de cada contenedor en marcha."""
        with self._cerrojo:
            return {nombre: list(lecturas) for nombre, lecturas in self._recientes.items()}


class VigilanteConsumo:
    """Avisa cuando un contenedor pasa un umbral durante varios minutos seguidos.

    Args:
        recientes: ``MuestreadorConsumo.recientes``.
        memoriaPct: Porcentaje del límite de memoria; 0 = no avisar.
        cpuPct: Porcentaje de CPU, donde 100 es un núcleo; 0 = no avisar.
        minutos: Tiempo seguido por encima antes de avisar.
        ahora: Reloj (inyectable en tests).
    """

    def __init__(self, recientes: Callable[[], dict[str, list[Lectura]]], memoriaPct: float, cpuPct: float,
                 minutos: int, ahora: Callable[[], float] = time.time) -> None:
        self._recientes = recientes
        self._reglas = [regla for regla in (
            ("memoria", "Memoria alta", "Memoria", memoriaPct, lambda l: l.memoriaPct),
            ("cpu", "CPU alta", "CPU", cpuPct, lambda l: l.cpuPct),
        ) if regla[3] > 0]
        self._minutos = minutos
        self._ahora = ahora
        self._umbrales: dict[tuple[str, str], avisos.Umbral] = {}

    def comprobar(self) -> list[avisos.Aviso]:
        """Devuelve los avisos de contenedores que cruzan un umbral o se recuperan."""
        recientes = self._recientes()
        self._umbrales = {c: u for c, u in self._umbrales.items() if c[0] in recientes}
        nuevos: list[avisos.Aviso] = []
        for contenedor, lecturas in sorted(recientes.items()):
            for tipo, titulo, etiqueta, limite, medir in self._reglas:
                umbral = self._umbrales.setdefault((contenedor, tipo), avisos.Umbral(limite, min(margenConsumo, limite / 2)))
                valor = self._sostenido([(l.momento, medir(l)) for l in lecturas], umbral.activo)
                cambio = umbral.evaluar(valor)
                nombre = f"<code>{escapar(contenedor)}</code>"
                if cambio == "alerta":
                    nuevos.append((f"consumo:{tipo}:{contenedor}",
                                   f"<b>{titulo}</b>\n{nombre} lleva {self._minutos} min por encima del "
                                   f"{limite:.0f} %. Ahora: {medir(lecturas[-1]):.0f} %."))
                elif cambio == "recuperado":
                    nuevos.append((f"consumo:{tipo}:ok:{contenedor}",
                                   f"<b>{etiqueta} normal</b>\n{nombre} ha bajado al {medir(lecturas[-1]):.0f} %."))
        return nuevos

    def _sostenido(self, valores: Iterable[tuple[float, float]], activo: bool) -> float | None:
        """Valor que se ha mantenido durante toda la ventana, o ``None`` si aún no la cubre.

        Para avisar cuenta el mínimo de la ventana (nunca bajó de ahí); para
        darlo por recuperado, el máximo (nunca volvió a subir).
        """
        valores = list(valores)
        inicio = self._ahora() - self._minutos * 60
        if not valores or valores[0][0] > inicio:
            return None
        ventana = [valor for momento, valor in valores if momento >= inicio]
        if not ventana:
            return None
        return max(ventana) if activo else min(ventana)
