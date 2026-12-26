"""Registro de actividad en SQLite: quién se conecta a cada contenedor y quién usa el panel.

Cinco tablas en ``DATA_DIR/registro.db``:

  - ``conexiones``: conexiones TCP vistas en cada contenedor (y en el propio
    servidor), agregadas por (contenedor, IP, puerto, dirección). Guarda la
    primera y la última vez que se vio y en cuántos muestreos apareció.
  - ``peticiones``: todas las peticiones al panel, agregadas por (IP, método,
    ruta, contenedor, código HTTP). Agregar evita que el sondeo de la interfaz
    (una petición cada pocos segundos) genere millones de filas.
  - ``acciones``: una fila por cada petición que cambia algo (POST, PUT,
    DELETE...) y por cada WebSocket (logs, stats, terminal). Es el histórico
    exacto de quién hizo qué y cuándo.
  - ``eventos``: lo que les pasa a los contenedores (ver eventos.py).
  - ``avisos``: los avisos enviados por Telegram y si llegaron.

Las peticiones no se escriben en disco en el momento: se acumulan en memoria y
un hilo las vuelca cada pocos segundos (``volcar``), así el middleware nunca
espera a SQLite. Las IPs son datos personales: ``purgar`` borra lo que lleva
más de N días sin verse.

Patrón Repository: el resto de la app no conoce SQL, solo estos métodos.
"""

import logging
import os
import sqlite3
import threading
import time
from dataclasses import dataclass
from typing import Callable, Iterable

from conexiones import Conexion
from eventos import Evento
from telegrama import AvisoEnviado

logger = logging.getLogger(__name__)

nombreFichero = "registro.db"

# Tope de lo que se guarda en memoria entre volcados. Si el disco falla
# durante mucho tiempo se descartan las acciones más nuevas en vez de crecer
# sin límite; las peticiones agregadas apenas crecen (una clave por ruta e IP).
maxAccionesPendientes = 10_000
maxPeticionesPendientes = 10_000
limiteConsultaMaximo = 5_000

_esquema = """
CREATE TABLE IF NOT EXISTS conexiones (
    contenedor TEXT NOT NULL,
    ip TEXT NOT NULL,
    puerto INTEGER NOT NULL,
    direccion TEXT NOT NULL,
    origen TEXT NOT NULL DEFAULT '',
    primeraVez REAL NOT NULL,
    ultimaVez REAL NOT NULL,
    muestras INTEGER NOT NULL,
    PRIMARY KEY (contenedor, ip, puerto, direccion)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS idxConexionesIp ON conexiones (ip);
CREATE INDEX IF NOT EXISTS idxConexionesUltima ON conexiones (ultimaVez);

CREATE TABLE IF NOT EXISTS peticiones (
    ip TEXT NOT NULL,
    metodo TEXT NOT NULL,
    ruta TEXT NOT NULL,
    contenedor TEXT NOT NULL,
    estado INTEGER NOT NULL,
    primeraVez REAL NOT NULL,
    ultimaVez REAL NOT NULL,
    total INTEGER NOT NULL,
    PRIMARY KEY (ip, metodo, ruta, contenedor, estado)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS idxPeticionesUltima ON peticiones (ultimaVez);
CREATE INDEX IF NOT EXISTS idxPeticionesContenedor ON peticiones (contenedor);

CREATE TABLE IF NOT EXISTS acciones (
    id INTEGER PRIMARY KEY,
    momento REAL NOT NULL,
    ip TEXT NOT NULL,
    metodo TEXT NOT NULL,
    ruta TEXT NOT NULL,
    detalle TEXT NOT NULL,
    contenedor TEXT NOT NULL,
    estado INTEGER NOT NULL,
    duracionMs INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idxAccionesMomento ON acciones (momento);
CREATE INDEX IF NOT EXISTS idxAccionesIp ON acciones (ip);
CREATE INDEX IF NOT EXISTS idxAccionesContenedor ON acciones (contenedor);

CREATE TABLE IF NOT EXISTS eventos (
    momentoNs INTEGER NOT NULL,
    idContenedor TEXT NOT NULL,
    tipo TEXT NOT NULL,
    contenedor TEXT NOT NULL,
    stack TEXT NOT NULL,
    codigo INTEGER,
    PRIMARY KEY (momentoNs, idContenedor, tipo)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS avisos (
    id INTEGER PRIMARY KEY,
    momento REAL NOT NULL,
    categoria TEXT NOT NULL,
    texto TEXT NOT NULL,
    entregados INTEGER NOT NULL,
    destinatarios INTEGER NOT NULL,
    criticidad TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idxAvisosMomento ON avisos (momento);
"""


@dataclass(frozen=True)
class Peticion:
    """Una petición al panel tal como la ve el middleware de auditoría.

    Attributes:
        momento: Epoch en segundos del inicio de la petición.
        ip: IP del cliente (ya resuelta con los proxies de confianza).
        metodo: ``GET``, ``POST``... o ``WS`` para un WebSocket.
        ruta: Ruta plantilla (``/api/containers/{container_id}/start``).
        detalle: Ruta real, con los identificadores.
        contenedor: Identificador del contenedor tal como venía en la URL
            (nombre o id); se traduce a nombre al volcar. Vacío si no hay.
        estado: Código HTTP (o de cierre del WebSocket).
        duracionMs: Lo que tardó la petición o lo que duró el WebSocket.
        individual: Si además se guarda como fila propia en ``acciones``.
    """

    momento: float
    ip: str
    metodo: str
    ruta: str
    detalle: str
    contenedor: str
    estado: int
    duracionMs: int
    individual: bool


def _limite(limite: int) -> int:
    return max(1, min(int(limite), limiteConsultaMaximo))


def _filtros(campos: dict[str, str | None]) -> tuple[str, list[str]]:
    """``WHERE`` con los filtros que vengan informados (igualdad exacta)."""
    condiciones = [f"{campo} = ?" for campo, valor in campos.items() if valor]
    valores = [valor for valor in campos.values() if valor]
    return (" WHERE " + " AND ".join(condiciones)) if condiciones else "", valores


class RegistroActividad:
    """Repositorio SQLite del registro de conexiones y de actividad del panel.

    Seguro entre hilos: una única conexión protegida por un cerrojo (SQLite
    serializa las escrituras de todas formas y el volumen es pequeño).

    Args:
        ruta: Fichero de la base de datos. Se crea (con su carpeta) al primer uso.
        resolverContenedor: Traduce el identificador de la URL (id corto,
            id completo o nombre) al nombre del contenedor. Se llama al volcar,
            fuera de la petición, porque puede consultar a Docker.
        reloj: Fuente de tiempo (inyectable en tests).
    """

    def __init__(self, ruta: str, resolverContenedor: Callable[[str], str] | None = None,
                 reloj: Callable[[], float] = time.time) -> None:
        self._ruta = ruta
        self._resolver = resolverContenedor or (lambda referencia: referencia)
        self._reloj = reloj
        self._cerrojoBd = threading.Lock()
        self._cerrojoPendientes = threading.Lock()
        self._conexion: sqlite3.Connection | None = None
        self._peticionesPendientes: dict[tuple[str, str, str, str, int], list[float]] = {}
        self._accionesPendientes: list[Peticion] = []
        self._descartadas = 0

    # ── Conexión ──────────────────────────────────────────────────────────────
    def _bd(self) -> sqlite3.Connection:
        """Conexión abierta perezosamente. Llamar con ``_cerrojoBd`` adquirido."""
        if self._conexion is None:
            carpeta = os.path.dirname(os.path.abspath(self._ruta))
            os.makedirs(carpeta, exist_ok=True)
            conexion = sqlite3.connect(self._ruta, timeout=5, check_same_thread=False)
            conexion.row_factory = sqlite3.Row
            # WAL: las lecturas de la ventana no bloquean el volcado y viceversa.
            conexion.execute("PRAGMA journal_mode=WAL")
            conexion.execute("PRAGMA synchronous=NORMAL")
            conexion.executescript(_esquema)
            # La 1.9.0 creó la tabla sin criticidad.
            if "criticidad" not in {columna["name"] for columna in conexion.execute("PRAGMA table_info(avisos)")}:
                conexion.execute("ALTER TABLE avisos ADD COLUMN criticidad TEXT NOT NULL DEFAULT ''")
            self._conexion = conexion
        return self._conexion

    def cerrar(self) -> None:
        """Vuelca lo pendiente y cierra la base de datos."""
        self.volcar()
        with self._cerrojoBd:
            if self._conexion is not None:
                self._conexion.close()
                self._conexion = None

    # ── Escritura ─────────────────────────────────────────────────────────────
    def anotarPeticion(self, peticion: Peticion) -> None:
        """Acumula una petición en memoria. No toca el disco ni lanza.

        Args:
            peticion: Datos de la petición.
        """
        clave = (peticion.ip, peticion.metodo, peticion.ruta, peticion.contenedor, peticion.estado)
        with self._cerrojoPendientes:
            agregada = self._peticionesPendientes.get(clave)
            if agregada is not None:
                agregada[0] = min(agregada[0], peticion.momento)
                agregada[1] = max(agregada[1], peticion.momento)
                agregada[2] += 1
            elif len(self._peticionesPendientes) < maxPeticionesPendientes:
                self._peticionesPendientes[clave] = [peticion.momento, peticion.momento, 1]
            else:
                self._descartadas += 1
            if peticion.individual:
                if len(self._accionesPendientes) < maxAccionesPendientes:
                    self._accionesPendientes.append(peticion)
                else:
                    self._descartadas += 1

    def _resolverSeguro(self, referencia: str, cache: dict[str, str]) -> str:
        if not referencia:
            return ""
        if referencia not in cache:
            try:
                cache[referencia] = self._resolver(referencia) or referencia
            except Exception as error:  # Docker caído: se guarda el id tal cual
                logger.debug("No se pudo resolver el contenedor %s: %s", referencia, error)
                cache[referencia] = referencia
        return cache[referencia]

    def _tomarPendientes(self) -> tuple[dict, list[Peticion], int]:
        with self._cerrojoPendientes:
            peticiones, self._peticionesPendientes = self._peticionesPendientes, {}
            acciones, self._accionesPendientes = self._accionesPendientes, []
            descartadas, self._descartadas = self._descartadas, 0
        return peticiones, acciones, descartadas

    def volcar(self) -> None:
        """Escribe en SQLite las peticiones acumuladas, en una sola transacción.

        Raises:
            sqlite3.Error: Si falla la escritura. Lo pendiente se pierde en ese
                caso: reintentarlo podría repetir el fallo indefinidamente.
        """
        peticiones, acciones, descartadas = self._tomarPendientes()
        if descartadas:
            logger.warning("Registro de actividad: %d peticiones descartadas por búfer lleno", descartadas)
        if not peticiones and not acciones:
            return
        nombres: dict[str, str] = {}
        filasPeticiones = [
            (ip, metodo, ruta, self._resolverSeguro(contenedor, nombres), estado, primera, ultima, total)
            for (ip, metodo, ruta, contenedor, estado), (primera, ultima, total) in peticiones.items()
        ]
        filasAcciones = [
            (a.momento, a.ip, a.metodo, a.ruta, a.detalle, self._resolverSeguro(a.contenedor, nombres),
             a.estado, a.duracionMs)
            for a in acciones
        ]
        with self._cerrojoBd:
            bd = self._bd()
            with bd:
                bd.executemany(
                    "INSERT INTO peticiones (ip, metodo, ruta, contenedor, estado, primeraVez, ultimaVez, total) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT (ip, metodo, ruta, contenedor, estado) DO UPDATE SET "
                    "primeraVez = MIN(primeraVez, excluded.primeraVez), "
                    "ultimaVez = MAX(ultimaVez, excluded.ultimaVez), "
                    "total = total + excluded.total",
                    filasPeticiones,
                )
                bd.executemany(
                    "INSERT INTO acciones (momento, ip, metodo, ruta, detalle, contenedor, estado, duracionMs) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    filasAcciones,
                )

    def registrarConexiones(self, contenedor: str, conexiones: Iterable[Conexion],
                            momento: float | None = None) -> int:
        """Guarda las conexiones vistas en un muestreo de un contenedor.

        Una misma conexión repetida en el muestreo (varios sockets del mismo
        cliente al mismo puerto) cuenta una sola vez.

        Args:
            contenedor: Nombre del contenedor (o del servidor).
            conexiones: Conexiones observadas.
            momento: Epoch del muestreo; por defecto, ahora.

        Returns:
            Número de filas (contenedor, IP, puerto, dirección) distintas registradas.
        """
        momento = self._reloj() if momento is None else momento
        unicas = {(c.ipRemota, c.puerto, c.direccion): c.origen for c in conexiones}
        if not unicas:
            return 0
        filas = [(contenedor, ip, puerto, direccion, origen, momento, momento)
                 for (ip, puerto, direccion), origen in unicas.items()]
        with self._cerrojoBd:
            bd = self._bd()
            with bd:
                bd.executemany(
                    "INSERT INTO conexiones (contenedor, ip, puerto, direccion, origen, primeraVez, ultimaVez, muestras) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, 1) "
                    "ON CONFLICT (contenedor, ip, puerto, direccion) DO UPDATE SET "
                    "ultimaVez = excluded.ultimaVez, muestras = muestras + 1, "
                    # Si el otro extremo ya no es un contenedor conocido, se
                    # conserva el último nombre visto en vez de borrarlo.
                    "origen = CASE WHEN excluded.origen <> '' THEN excluded.origen ELSE origen END",
                    filas,
                )
        return len(filas)

    def registrarEvento(self, evento: Evento) -> None:
        """Guarda un evento de Docker. Si ya estaba, no hace nada.

        Args:
            evento: Evento ya traducido.
        """
        with self._cerrojoBd:
            bd = self._bd()
            with bd:
                bd.execute(
                    "INSERT OR IGNORE INTO eventos (momentoNs, idContenedor, tipo, contenedor, stack, codigo) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (evento.momentoNs, evento.idContenedor, evento.tipo, evento.contenedor, evento.stack, evento.codigo))

    def registrarAviso(self, aviso: AvisoEnviado) -> None:
        """Guarda un aviso de Telegram con la hora actual.

        Args:
            aviso: Aviso cuyo envío ya se ha intentado.
        """
        with self._cerrojoBd:
            bd = self._bd()
            with bd:
                bd.execute(
                    "INSERT INTO avisos (momento, categoria, texto, entregados, destinatarios, criticidad) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (self._reloj(), aviso.categoria, aviso.texto, aviso.entregados, aviso.destinatarios,
                     aviso.criticidad))

    def purgar(self, dias: int) -> int:
        """Borra lo que lleva más de ``dias`` sin verse. ``dias <= 0`` no borra nada.

        Args:
            dias: Días de retención.

        Returns:
            Filas borradas entre todas las tablas.
        """
        if dias <= 0:
            return 0
        limite = self._reloj() - dias * 86400
        with self._cerrojoBd:
            bd = self._bd()
            with bd:
                borradas = bd.execute("DELETE FROM conexiones WHERE ultimaVez < ?", (limite,)).rowcount
                borradas += bd.execute("DELETE FROM peticiones WHERE ultimaVez < ?", (limite,)).rowcount
                borradas += bd.execute("DELETE FROM acciones WHERE momento < ?", (limite,)).rowcount
                borradas += bd.execute("DELETE FROM eventos WHERE momentoNs < ?", (int(limite * 1e9),)).rowcount
                borradas += bd.execute("DELETE FROM avisos WHERE momento < ?", (limite,)).rowcount
        if borradas:
            logger.info("Registro de actividad: %d filas de más de %d días borradas", borradas, dias)
        return borradas

    def limitarFilas(self, maxFilas: int) -> int:
        """Deja como mucho ``maxFilas`` filas por tabla, borrando las más antiguas.

        La retención por días no basta: alguien que inunde el panel o escanee
        los puertos del servidor podría llenar el disco antes de que caduquen.
        Cada consulta recorre ``maxFilas`` entradas del índice: barato aunque
        se llame en cada volcado. ``maxFilas <= 0`` no limita.

        Args:
            maxFilas: Tope por tabla.

        Returns:
            Filas borradas entre todas las tablas.
        """
        if maxFilas <= 0:
            return 0
        with self._cerrojoBd:
            bd = self._bd()
            with bd:
                borradas = 0
                for tabla in ("acciones", "avisos"):
                    borradas += bd.execute(
                        f"DELETE FROM {tabla} WHERE id <= "
                        f"(SELECT id FROM {tabla} ORDER BY id DESC LIMIT 1 OFFSET ?)", (maxFilas,)).rowcount
                borradas += bd.execute(
                    "DELETE FROM eventos WHERE momentoNs < "
                    "(SELECT momentoNs FROM eventos ORDER BY momentoNs DESC LIMIT 1 OFFSET ?)",
                    (maxFilas - 1,)).rowcount
                for tabla in ("conexiones", "peticiones"):
                    # Nombres de tabla fijos, no vienen de fuera.
                    borradas += bd.execute(
                        f"DELETE FROM {tabla} WHERE ultimaVez < "
                        f"(SELECT ultimaVez FROM {tabla} ORDER BY ultimaVez DESC LIMIT 1 OFFSET ?)",
                        (maxFilas - 1,)).rowcount
        if borradas:
            logger.warning("Registro de actividad: %d filas borradas por superar el tope de %d por tabla",
                           borradas, maxFilas)
        return borradas

    # ── Lectura ───────────────────────────────────────────────────────────────
    def _consultar(self, sql: str, valores: list) -> list[dict]:
        with self._cerrojoBd:
            return [dict(fila) for fila in self._bd().execute(sql, valores).fetchall()]

    def ultimoEvento(self) -> int | None:
        """Momento (epoch en ns) del último evento guardado, o ``None`` si no hay."""
        return self._consultar("SELECT MAX(momentoNs) AS ultimo FROM eventos", [])[0]["ultimo"]

    def consultarEventos(self, contenedor: str | None = None, limite: int = 500) -> list[dict]:
        """Eventos de los contenedores, los más recientes primero.

        Args:
            contenedor: Solo los de este contenedor.
            limite: Máximo de filas (se acota a ``limiteConsultaMaximo``).

        Returns:
            Filas con ``momento`` (epoch en segundos), ``contenedor``, ``stack``, ``tipo`` y ``codigo``.
        """
        where, valores = _filtros({"contenedor": contenedor})
        return self._consultar(
            "SELECT momentoNs / 1e9 AS momento, contenedor, stack, tipo, codigo "
            f"FROM eventos{where} ORDER BY momentoNs DESC LIMIT ?", valores + [_limite(limite)])

    def consultarAvisos(self, limite: int = 500) -> list[dict]:
        """Avisos de Telegram, los más recientes primero.

        Args:
            limite: Máximo de filas (se acota a ``limiteConsultaMaximo``).

        Returns:
            Filas con ``id``, ``momento``, ``categoria``, ``texto``, ``entregados``, ``destinatarios`` y
            ``criticidad`` (vacía si no se guardó).
        """
        return self._consultar(
            "SELECT id, momento, categoria, texto, entregados, destinatarios, criticidad "
            "FROM avisos ORDER BY id DESC LIMIT ?", [_limite(limite)])

    def consultarConexiones(self, contenedor: str | None = None, ip: str | None = None,
                            direccion: str | None = None, limite: int = 500) -> list[dict]:
        """Conexiones registradas, las más recientes primero.

        Args:
            contenedor: Solo las de este contenedor.
            ip: Solo las de esta IP remota.
            direccion: ``entrante`` o ``saliente``.
            limite: Máximo de filas (se acota a ``limiteConsultaMaximo``).

        Returns:
            Filas como diccionarios.
        """
        where, valores = _filtros({"contenedor": contenedor, "ip": ip, "direccion": direccion})
        return self._consultar(
            "SELECT contenedor, ip, puerto, direccion, origen, primeraVez, ultimaVez, muestras "
            f"FROM conexiones{where} ORDER BY ultimaVez DESC LIMIT ?", valores + [_limite(limite)])

    def consultarPeticiones(self, ip: str | None = None, contenedor: str | None = None,
                            limite: int = 500) -> list[dict]:
        """Peticiones al panel agregadas, las más recientes primero.

        Vuelca antes lo pendiente para que la ventana muestre lo último.
        """
        self.volcar()
        where, valores = _filtros({"ip": ip, "contenedor": contenedor})
        return self._consultar(
            "SELECT ip, metodo, ruta, contenedor, estado, primeraVez, ultimaVez, total "
            f"FROM peticiones{where} ORDER BY ultimaVez DESC LIMIT ?", valores + [_limite(limite)])

    def consultarAcciones(self, ip: str | None = None, contenedor: str | None = None,
                          limite: int = 500) -> list[dict]:
        """Acciones individuales (cambios y WebSockets), las más recientes primero."""
        self.volcar()
        where, valores = _filtros({"ip": ip, "contenedor": contenedor})
        return self._consultar(
            "SELECT momento, ip, metodo, ruta, detalle, contenedor, estado, duracionMs "
            f"FROM acciones{where} ORDER BY momento DESC LIMIT ?", valores + [_limite(limite)])
