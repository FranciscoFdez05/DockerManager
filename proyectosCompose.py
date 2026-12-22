"""Ver, editar y desplegar los proyectos de Docker Compose del servidor.

Los proyectos son las carpetas con un fichero de Compose que hay dentro de una
carpeta raíz (``PROYECTOS_DIR``). Esa carpeta se monta en el contenedor de la app
**en la misma ruta que en el servidor**: Compose convierte los volúmenes
relativos (``./datos``) en rutas absolutas y se las pasa a Docker, que las busca
en el servidor. Con otra ruta, crearía carpetas vacías en el sitio equivocado.

Compose se ejecuta como un proceso aparte y con el entorno limpio: el de la app
lleva el token de Telegram y un ``PORT`` que se colarían en los ficheros del
usuario al sustituir ``${PORT}``.

El propio DockerManager se ve, pero no se toca: al recrear su contenedor, Compose
moriría a mitad del despliegue.
"""

import hashlib
import logging
import os
import re
import shutil
import stat
import subprocess
import tempfile
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable

logger = logging.getLogger(__name__)

ficherosCompose = ("compose.yaml", "compose.yml", "docker-compose.yaml", "docker-compose.yml")
ficheroEntorno = ".env"
etiquetaProyecto = "com.docker.compose.project"
etiquetaCarpeta = "com.docker.compose.project.working_dir"
carpetasIgnoradas = frozenset({"node_modules", "venv", "__pycache__", "vendor"})
maxProfundidad = 3
maxProyectos = 200
maxCarpetasRevisadas = 5_000
maxTamanoFichero = 512 * 1024
maxLineasSalida = 400
versionesAnteriores = 10
esperaValidacionSegundos = 30
esperaOperacionSegundos = 1800
_nombreValido = re.compile(r"[a-z0-9][a-z0-9_-]{0,62}")

operaciones: dict[str, tuple[tuple[str, ...], ...]] = {
    "desplegar": (("up", "-d"),),
    "actualizar": (("pull", "--ignore-buildable"), ("up", "-d")),
    "detener": (("stop",),),
    # Sin --volumes: los datos no se borran nunca desde aquí.
    "retirar": (("down",),),
}


class ErrorProyecto(Exception):
    """Error con un mensaje pensado para el administrador."""


class ProyectoInexistente(ErrorProyecto):
    """No hay ningún proyecto en esa ruta."""


class ConflictoProyecto(ErrorProyecto):
    """No se puede hacer ahora: otra operación en curso, fichero cambiado, proyecto protegido..."""


@dataclass
class Operacion:
    """Despliegue en curso o último terminado."""

    proyecto: str
    accion: str
    inicio: float
    estado: str = "en_curso"  # en_curso | ok | error
    fin: float | None = None
    salida: deque[str] = field(default_factory=lambda: deque(maxlen=maxLineasSalida))

    def resumen(self) -> dict[str, Any]:
        """Datos para la interfaz."""
        return {"proyecto": self.proyecto, "accion": self.accion, "estado": self.estado, "inicio": self.inicio,
                "fin": self.fin, "salida": "\n".join(self.salida)}


def buscarCompose() -> list[str] | None:
    """Orden con la que se ejecuta Compose en este equipo, o ``None`` si no está."""
    if shutil.which("docker-compose"):
        return ["docker-compose"]
    if shutil.which("docker"):
        return ["docker", "compose"]
    return None


def entornoLimpio() -> dict[str, str]:
    """Variables que necesita Compose, sin las de la app."""
    necesarias = ("PATH", "HOME", "DOCKER_HOST", "SYSTEMROOT", "TEMP", "USERPROFILE")
    return {nombre: os.environ[nombre] for nombre in necesarias if nombre in os.environ}


def _huella(contenido: str) -> str:
    return hashlib.sha256(contenido.encode("utf-8")).hexdigest()


class ServicioProyectos:
    """Proyectos de Compose de una carpeta del servidor.

    Args:
        raiz: Carpeta con los proyectos; vacía desactiva la función.
        listarContenedores: Listado en bruto de Docker, con los parados.
        esIntocable: Recibe un contenedor del listado y dice si es de la propia app.
        carpetaAnteriores: Dónde se guardan las versiones anteriores de lo que se edita.
        compose: Orden de Compose, o ``None`` si no está instalado.
        ahora: Reloj (inyectable en tests).
    """

    def __init__(self, raiz: str, listarContenedores: Callable[[], list[dict]], esIntocable: Callable[[dict], bool],
                 carpetaAnteriores: str, compose: list[str] | None, ahora: Callable[[], float] = time.time) -> None:
        self._raiz = os.path.realpath(raiz) if raiz else ""
        self._listarContenedores = listarContenedores
        self._esIntocable = esIntocable
        self._carpetaAnteriores = carpetaAnteriores
        self._compose = compose
        self._ahora = ahora
        self._cerrojo = threading.Lock()
        self._operacion: Operacion | None = None
        self._hilo: threading.Thread | None = None

    # ── Consulta ──────────────────────────────────────────────────────────────
    def motivoInactivo(self) -> str | None:
        """Por qué no se puede usar, o ``None`` si está listo."""
        if not self._raiz:
            return ("Falta decir en qué carpeta del servidor están tus proyectos: pon PROYECTOS_DIR=/ruta/absoluta "
                    "en el .env y ejecuta ./docker-up.sh")
        if not os.path.isdir(self._raiz):
            return f"La carpeta {self._raiz} no existe en el servidor"
        if self._compose is None:
            return "Docker Compose no está instalado"
        return None

    def listar(self) -> dict[str, Any]:
        """Proyectos de la carpeta y los que hay desplegados desde otros sitios."""
        motivo = self.motivoInactivo()
        porCarpeta: dict[str, list[dict]] = {}
        for contenedor in self._listarContenedores():
            carpeta = (contenedor.get("Labels") or {}).get(etiquetaCarpeta)
            if carpeta:
                porCarpeta.setdefault(os.path.realpath(carpeta), []).append(contenedor)
        proyectos = []
        for ident, fichero in ([] if motivo else self._buscar()):
            carpeta = os.path.realpath(os.path.join(self._raiz, ident))
            contenedores = porCarpeta.pop(carpeta, [])
            proyectos.append({**self._resumen(contenedores), "id": ident, "nombre": self._nombre(carpeta, contenedores),
                              "carpeta": carpeta, "fichero": fichero})
        externos = [{**self._resumen(contenedores), "nombre": self._nombre(carpeta, contenedores), "carpeta": carpeta}
                    for carpeta, contenedores in sorted(porCarpeta.items())]
        with self._cerrojo:
            operacion = self._operacion.resumen() if self._operacion else None
        return {"activo": motivo is None, "motivo": motivo, "raiz": self._raiz, "proyectos": proyectos,
                "externos": externos, "operacion": operacion}

    def _resumen(self, contenedores: list[dict]) -> dict[str, Any]:
        return {"total": len(contenedores), "enMarcha": sum(c.get("State") == "running" for c in contenedores),
                "intocable": any(self._esIntocable(c) for c in contenedores)}

    @staticmethod
    def _nombre(carpeta: str, contenedores: list[dict]) -> str:
        etiquetas = (contenedores[0].get("Labels") or {}) if contenedores else {}
        return etiquetas.get(etiquetaProyecto) or os.path.basename(carpeta)

    def _buscar(self) -> list[tuple[str, str]]:
        """``(ruta relativa, fichero de Compose)`` de cada proyecto. No sigue enlaces simbólicos."""
        encontrados: list[tuple[str, str]] = []
        pendientes, revisadas = deque([("", 0)]), 0
        while pendientes and len(encontrados) < maxProyectos and revisadas < maxCarpetasRevisadas:
            relativa, nivel = pendientes.popleft()
            revisadas += 1
            try:
                with os.scandir(os.path.join(self._raiz, relativa)) as entradas:
                    nombres = {e.name: e.is_dir(follow_symlinks=False) for e in entradas}
            except OSError:
                continue  # carpeta de datos de otro usuario: ahí no hay proyectos
            fichero = next((f for f in ficherosCompose if nombres.get(f) is False), None)
            if fichero:
                encontrados.append((relativa or ".", fichero))
            if nivel < maxProfundidad:
                pendientes.extend((f"{relativa}/{n}".lstrip("/"), nivel + 1) for n, esCarpeta in sorted(nombres.items())
                                  if esCarpeta and not n.startswith(".") and n not in carpetasIgnoradas)
        return sorted(encontrados)

    def _carpeta(self, ident: Any) -> tuple[str, str]:
        """Carpeta y fichero de Compose de un proyecto.

        Raises:
            ErrorProyecto: Si la función está inactiva, o la ruta no es un proyecto de la carpeta raíz.
        """
        motivo = self.motivoInactivo()
        if motivo:
            raise ConflictoProyecto(motivo)
        if not isinstance(ident, str) or not ident or "\0" in ident:
            raise ProyectoInexistente("Falta el proyecto")
        carpeta = os.path.realpath(os.path.join(self._raiz, ident))
        if os.path.commonpath([self._raiz, carpeta]) != self._raiz:
            raise ProyectoInexistente("Ese proyecto no está en la carpeta de proyectos")
        for fichero in ficherosCompose:
            if os.path.isfile(os.path.join(carpeta, fichero)):
                return carpeta, fichero
        raise ProyectoInexistente(f"No hay ningún fichero de Compose en {ident}")

    def _exigirTocable(self, carpeta: str) -> list[dict]:
        contenedores = [c for c in self._listarContenedores()
                        if os.path.realpath((c.get("Labels") or {}).get(etiquetaCarpeta) or os.sep) == carpeta]
        if any(self._esIntocable(c) for c in contenedores):
            raise ConflictoProyecto("Es el propio DockerManager: se actualiza desde el menú de la versión o con "
                                    "./docker-update.sh en el servidor")
        return contenedores

    # ── Ficheros ──────────────────────────────────────────────────────────────
    def leer(self, ident: Any) -> dict[str, Any]:
        """Contenido del fichero de Compose y del ``.env`` del proyecto."""
        carpeta, fichero = self._carpeta(ident)
        return {"id": ident, "carpeta": carpeta,
                "ficheros": [self._leerFichero(carpeta, nombre) for nombre in (fichero, ficheroEntorno)]}

    @staticmethod
    def _leerFichero(carpeta: str, nombre: str) -> dict[str, Any]:
        ruta = os.path.join(carpeta, nombre)
        try:
            # Un enlace podría apuntar a cualquier fichero del contenedor de la app.
            if os.path.islink(ruta):
                raise ErrorProyecto(f"{nombre} es un enlace simbólico: edítalo en el servidor")
            if os.path.getsize(ruta) > maxTamanoFichero:
                raise ErrorProyecto(f"{nombre} es demasiado grande para editarlo aquí")
            with open(ruta, encoding="utf-8", newline="") as f:
                contenido = f.read()
        except FileNotFoundError:
            return {"nombre": nombre, "existe": False, "contenido": "", "huella": ""}
        except UnicodeDecodeError:
            raise ErrorProyecto(f"{nombre} no es un fichero de texto en UTF-8") from None
        except OSError as error:
            raise ErrorProyecto(f"No se pudo leer {nombre}: {error.strerror}") from None
        return {"nombre": nombre, "existe": True, "contenido": contenido, "huella": _huella(contenido)}

    def guardar(self, ident: Any, nombre: Any, contenido: Any, huella: Any) -> dict[str, Any]:
        """Valida y guarda un fichero del proyecto. No despliega nada.

        Args:
            ident: Ruta relativa del proyecto.
            nombre: El fichero de Compose o ``.env``.
            contenido: Texto nuevo.
            huella: La que dio ``leer``: si el fichero ha cambiado desde
                entonces, no se pisa.

        Returns:
            El fichero guardado, como en ``leer``.

        Raises:
            ErrorProyecto: Si no es válido o no se puede escribir.
        """
        carpeta, fichero = self._carpeta(ident)
        if nombre not in (fichero, ficheroEntorno):
            raise ErrorProyecto("Solo se pueden editar el fichero de Compose y el .env")
        self._exigirContenido(contenido)
        self._exigirTocable(carpeta)
        with self._cerrojo:
            self._exigirLibre()
            actual = self._leerFichero(carpeta, nombre)
            if actual["huella"] != huella:
                raise ConflictoProyecto(f"{nombre} ha cambiado en el servidor mientras lo editabas: vuelve a abrirlo")
            self._validar(carpeta, nombre, contenido)
            if actual["existe"]:
                self._guardarAnterior(ident, nombre, actual["contenido"])
            self._escribir(os.path.join(carpeta, nombre), contenido)
        return self._leerFichero(carpeta, nombre)

    def crear(self, nombre: Any, contenido: Any) -> str:
        """Crea un proyecto nuevo con su ``compose.yaml`` y devuelve su identificador."""
        motivo = self.motivoInactivo()
        if motivo:
            raise ConflictoProyecto(motivo)
        if not isinstance(nombre, str) or not _nombreValido.fullmatch(nombre):
            raise ErrorProyecto("El nombre solo puede llevar minúsculas, números, - y _, y empezar por letra o número")
        self._exigirContenido(contenido)
        carpeta = os.path.join(self._raiz, nombre)
        try:
            os.mkdir(carpeta)
        except FileExistsError:
            raise ConflictoProyecto(f"Ya existe la carpeta {nombre}") from None
        except OSError as error:
            raise ErrorProyecto(f"No se pudo crear la carpeta en {self._raiz}: {error.strerror}") from None
        try:
            self._validar(carpeta, ficherosCompose[0], contenido)
            self._escribir(os.path.join(carpeta, ficherosCompose[0]), contenido)
        except ErrorProyecto:
            os.rmdir(carpeta)  # recién creada y vacía
            raise
        return nombre

    @staticmethod
    def _exigirContenido(contenido: Any) -> None:
        if not isinstance(contenido, str) or len(contenido.encode("utf-8")) > maxTamanoFichero:
            raise ErrorProyecto("El contenido no es válido o es demasiado grande")

    def _validar(self, carpeta: str, nombre: str, contenido: str) -> None:
        """Pasa el contenido por ``docker compose config`` antes de tocar el disco."""
        if nombre == ficheroEntorno:
            descriptor, temporal = tempfile.mkstemp(prefix="dm-env-")  # nace con 0600
            try:
                with os.fdopen(descriptor, "w", encoding="utf-8", newline="") as f:
                    f.write(contenido)
                resultado = self._ejecutarCompose(carpeta, ["--env-file", temporal, "config", "--quiet"])
            finally:
                os.remove(temporal)
        else:
            resultado = self._ejecutarCompose(
                carpeta, ["--project-directory", carpeta, "-f", "-", "config", "--quiet"], contenido)
        if resultado.returncode != 0:
            detalle = (resultado.stderr or resultado.stdout or "").strip()[-1500:]
            raise ErrorProyecto(f"Compose no lo acepta y no se ha guardado: {detalle}")

    def _ejecutarCompose(self, carpeta: str, argumentos: list[str], entrada: str = "") -> subprocess.CompletedProcess:
        try:
            return subprocess.run([*self._compose, *argumentos], cwd=carpeta, input=entrada, capture_output=True,
                                  encoding="utf-8", errors="replace", env=entornoLimpio(),
                                  timeout=esperaValidacionSegundos)
        except subprocess.TimeoutExpired:
            raise ErrorProyecto("Compose no ha respondido al validar el fichero") from None
        except OSError as error:
            raise ErrorProyecto(f"No se pudo ejecutar Compose: {error}") from None

    def _guardarAnterior(self, ident: str, nombre: str, contenido: str) -> None:
        """Guarda la versión que se va a sustituir y deja solo las últimas."""
        carpeta = os.path.join(self._carpetaAnteriores, re.sub(r"[^\w.-]+", "_", ident).strip(".") or "raiz")
        marca = time.strftime("%Y%m%d-%H%M%S", time.gmtime(self._ahora()))
        try:
            os.makedirs(carpeta, mode=0o700, exist_ok=True)
            self._escribir(os.path.join(carpeta, f"{marca}-{nombre}"), contenido, 0o600)
            viejas = sorted(n for n in os.listdir(carpeta) if n.endswith(f"-{nombre}"))[:-versionesAnteriores]
            for vieja in viejas:
                os.remove(os.path.join(carpeta, vieja))
        except OSError as error:
            raise ErrorProyecto(f"No se pudo guardar la versión anterior, así que no se ha cambiado nada: "
                                f"{error.strerror}") from None

    @staticmethod
    def _escribir(ruta: str, contenido: str, permisos: int | None = None) -> None:
        """Escritura atómica que conserva los permisos del fichero."""
        temporal = f"{ruta}.dm-tmp"
        try:
            if permisos is None:
                try:
                    permisos = stat.S_IMODE(os.stat(ruta).st_mode)
                except FileNotFoundError:
                    # Un .env nuevo llevará contraseñas.
                    permisos = 0o600 if os.path.basename(ruta) == ficheroEntorno else 0o644
            descriptor = os.open(temporal, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, permisos)
            with os.fdopen(descriptor, "w", encoding="utf-8", newline="") as f:
                f.write(contenido)
            os.chmod(temporal, permisos)
            os.replace(temporal, ruta)
        except OSError as error:
            try:
                os.remove(temporal)
            except OSError:
                pass
            raise ErrorProyecto(f"No se pudo escribir {os.path.basename(ruta)}: {error.strerror}. La carpeta tiene "
                                "que ser del usuario que ejecuta ./docker-up.sh") from None

    # ── Operaciones ───────────────────────────────────────────────────────────
    def _exigirLibre(self) -> None:
        if self._operacion is not None and self._operacion.estado == "en_curso":
            raise ConflictoProyecto(f"Espera a que termine la operación en {self._operacion.proyecto}")

    def operar(self, ident: Any, accion: Any) -> dict[str, Any]:
        """Lanza una operación en segundo plano (ver ``operaciones``).

        Raises:
            ErrorProyecto: Si no es válida, el proyecto es intocable o hay otra en curso.
        """
        if accion not in operaciones:
            raise ErrorProyecto("Operación no válida")
        carpeta, _ = self._carpeta(ident)
        contenedores = self._exigirTocable(carpeta)
        # Desplegado antes con -p u otro nombre: sin respetarlo se crearía un proyecto duplicado.
        nombre = ["-p", self._nombre(carpeta, contenedores)] if contenedores else []
        with self._cerrojo:
            self._exigirLibre()
            operacion = self._operacion = Operacion(ident, accion, self._ahora())
            self._hilo = threading.Thread(target=self._ejecutar, args=(operacion, carpeta, nombre), name="compose",
                                          daemon=True)
            self._hilo.start()
        return operacion.resumen()

    def _ejecutar(self, operacion: Operacion, carpeta: str, nombre: list[str]) -> None:
        estado = "error"
        try:
            for paso in operaciones[operacion.accion]:
                operacion.salida.append(f"$ docker compose {' '.join(paso)}")
                codigo = self._seguir(operacion, [*self._compose, "--ansi", "never", *nombre, *paso], carpeta)
                if codigo != 0:
                    operacion.salida.append(f"Terminó con código {codigo}")
                    break
            else:
                estado = "ok"
        except Exception as error:
            logger.exception("Fallo al ejecutar Compose en %s", carpeta)
            operacion.salida.append(f"No se pudo ejecutar Compose: {error}")
        operacion.fin = self._ahora()
        operacion.estado = estado

    @staticmethod
    def _seguir(operacion: Operacion, orden: list[str], carpeta: str) -> int:
        proceso = subprocess.Popen(orden, cwd=carpeta, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                   stderr=subprocess.STDOUT, encoding="utf-8", errors="replace", env=entornoLimpio())
        # Sin esto, un registro que no responde bloquearía los despliegues para siempre.
        limite = threading.Timer(esperaOperacionSegundos, proceso.kill)
        limite.start()
        try:
            for linea in proceso.stdout or ():
                operacion.salida.append(linea.rstrip())
            return proceso.wait()
        finally:
            limite.cancel()
            if proceso.stdout:
                proceso.stdout.close()

    def esperar(self, segundos: float) -> None:
        """Espera a que termine la operación en curso (al apagar y en los tests)."""
        if self._hilo is not None:
            self._hilo.join(segundos)
