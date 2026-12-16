"""Copias de carpetas de los contenedores para descargarlas desde el navegador.

Se eligen carpetas (volúmenes, carpetas del host montadas u otras rutas del
contenedor), un hilo las junta en un ``.tar.gz`` temporal y el panel lo
descarga. El fichero caduca solo: no es un almacén de copias.

Las carpetas se leen con la API de archivos de Docker (la de ``docker cp``), que
funciona también con el contenedor parado y no obliga a montar nada en la app.
La carpeta temporal está en el volumen de datos y no en ``/tmp``, que es tmpfs:
una copia grande agotaría la memoria del servidor.

Dentro del fichero, cada carpeta queda en ``<contenedor>/<ruta en el contenedor>``.
"""

import io
import json
import logging
import os
import posixpath
import secrets
import shutil
import tarfile
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable, Iterable, Iterator

import docker.errors

logger = logging.getLogger(__name__)

nombreCarpeta = "copias-temporales"
nombrePausados = "pausados.json"
maxContenedores = 50
maxRutasPorContenedor = 50
# Con 9 (el valor de Python) comprimir tarda varias veces más para ganar unos
# pocos puntos, y mientras tanto el contenedor sigue en pausa.
nivelCompresion = 4
rutasDelSistema = ("/proc", "/sys", "/dev")


class ErrorCopia(Exception):
    """Error con un mensaje pensado para el administrador."""


class SeleccionInvalida(ErrorCopia):
    """Lo pedido no se puede copiar: ruta no válida, contenedor inexistente..."""


class CopiaEnCurso(ErrorCopia):
    """Ya se está preparando otra copia."""


class CopiaNoDisponible(ErrorCopia):
    """La copia no existe, ha caducado o no está lista."""


class CopiaCancelada(Exception):
    """El administrador ha cancelado la copia en curso."""


@dataclass(frozen=True)
class Origen:
    """Contenedor y carpetas elegidas.

    Attributes:
        idContenedor: Id completo.
        nombre: Nombre del contenedor; es la carpeta raíz dentro del fichero.
        rutas: Rutas absolutas dentro del contenedor, sin solapes.
    """

    idContenedor: str
    nombre: str
    rutas: tuple[str, ...]


@dataclass
class Trabajo:
    """Estado de la copia que se está preparando o que espera su descarga."""

    ident: str
    nombre: str
    ruta: str
    estado: str = "preparando"  # preparando | lista | error | cancelada
    paso: str = ""
    leidos: int = 0
    tamano: int = 0
    caduca: float | None = None
    error: str | None = None
    avisos: list[str] = field(default_factory=list)
    cancelar: threading.Event = field(default_factory=threading.Event)

    def resumen(self) -> dict[str, Any]:
        """Datos que necesita la interfaz. La ruta del servidor no sale de aquí."""
        return {"id": self.ident, "nombre": self.nombre, "estado": self.estado, "paso": self.paso,
                "leidos": self.leidos, "tamano": self.tamano, "caduca": self.caduca, "error": self.error,
                "avisos": list(self.avisos)}


def carpetasDisponibles(contenedores: Iterable[dict]) -> list[dict]:
    """Carpetas montadas de cada contenedor, para ofrecerlas en la interfaz.

    Args:
        contenedores: Listado en bruto de Docker (``GET /containers/json``).

    Returns:
        Una entrada por contenedor con ``id``, ``nombre``, ``proyecto``,
        ``estado`` y ``carpetas`` (``ruta``, ``tipo``, ``origen``, ``escritura``).
    """
    resultado = []
    for contenedor in contenedores:
        nombres = contenedor.get("Names") or []
        if not nombres:
            continue
        carpetas = [
            {"ruta": montaje["Destination"], "tipo": montaje.get("Type") or "",
             "origen": montaje.get("Name") or montaje.get("Source") or "", "escritura": bool(montaje.get("RW", True))}
            for montaje in contenedor.get("Mounts") or []
            # tmpfs es memoria y un socket no tiene contenido que copiar.
            if montaje.get("Type") in ("volume", "bind") and montaje.get("Destination")
            and not montaje["Destination"].endswith(".sock")
        ]
        resultado.append({
            "id": contenedor["Id"][:12], "nombre": nombres[0].lstrip("/"), "estado": contenedor.get("State") or "",
            "proyecto": (contenedor.get("Labels") or {}).get("com.docker.compose.project"),
            "carpetas": sorted(carpetas, key=lambda carpeta: carpeta["ruta"]),
        })
    return sorted(resultado, key=lambda c: ((c["proyecto"] or c["nombre"]).lower(), c["nombre"].lower()))


def normalizarRutas(rutas: Iterable[Any]) -> tuple[str, ...]:
    """Valida las rutas y quita las repetidas y las que ya van dentro de otra.

    Args:
        rutas: Rutas absolutas dentro del contenedor.

    Returns:
        Rutas normalizadas y ordenadas.

    Raises:
        SeleccionInvalida: Si una ruta no es absoluta, sube de nivel o es del sistema.
    """
    limpias = set()
    for ruta in rutas:
        if not isinstance(ruta, str) or not ruta.startswith("/") or "\0" in ruta or ".." in ruta.split("/"):
            raise SeleccionInvalida(f"Ruta no válida: {ruta!r}. Tiene que ser absoluta, como /data")
        limpia = posixpath.normpath("/" + ruta.strip("/"))
        if limpia == "/":
            raise SeleccionInvalida("No se puede copiar la raíz del contenedor: elige carpetas concretas")
        if any(_contiene(sistema, limpia) for sistema in rutasDelSistema):
            raise SeleccionInvalida(f"{limpia} es una carpeta virtual del sistema, no tiene datos que copiar")
        limpias.add(limpia)
    return tuple(sorted(r for r in limpias if not any(o != r and _contiene(o, r) for o in limpias)))


def _contiene(carpeta: str, ruta: str) -> bool:
    return ruta == carpeta or ruta.startswith(carpeta.rstrip("/") + "/")


class _FlujoLectura:
    """Convierte los trozos que da Docker en un fichero de solo lectura para ``tarfile``.

    Args:
        trozos: Iterador de bytes.
        alLeer: Se llama con el tamaño de cada trozo; puede lanzar para cortar.
    """

    def __init__(self, trozos: Iterator[bytes], alLeer: Callable[[int], None]) -> None:
        self._trozos = trozos
        self._alLeer = alLeer
        self._resto = b""

    def read(self, cantidad: int) -> bytes:
        """Devuelve hasta ``cantidad`` bytes; vacío al terminar."""
        while not self._resto:
            trozo = next(self._trozos, None)
            if trozo is None:
                return b""
            self._alLeer(len(trozo))
            self._resto = trozo
        datos, self._resto = self._resto[:cantidad], self._resto[cantidad:]
        return datos


def volcarTar(flujo: Any, salida: tarfile.TarFile, prefijo: str, omitir: Callable[[str], bool]) -> None:
    """Pasa un tar de Docker al fichero de salida, colgando sus entradas de ``prefijo``.

    Args:
        flujo: Objeto con ``read`` que entrega el tar de Docker.
        salida: Tar de destino, abierto para escritura.
        prefijo: Carpeta de destino, sin barra final.
        omitir: Recibe el nombre de cada entrada y decide si se deja fuera.

    Raises:
        tarfile.TarError: Si el tar llega cortado o dañado.
    """
    with tarfile.open(fileobj=flujo, mode="r|") as entrada:
        while (miembro := entrada.next()) is not None:
            if not omitir(miembro.name):
                contenido = entrada.extractfile(miembro) if miembro.isreg() else None
                miembro.name = f"{prefijo}/{miembro.name}"
                if miembro.islnk():  # un enlace duro apunta a otra entrada del propio tar
                    miembro.linkname = f"{prefijo}/{miembro.linkname}"
                # Las cabeceras PAX mandan sobre los atributos: con un nombre
                # largo o con acentos, la entrada volvería a su ruta original.
                miembro.pax_headers = {clave: valor for clave, valor in miembro.pax_headers.items()
                                       if clave not in ("path", "linkpath")}
                salida.addfile(miembro, contenido)
            # tarfile recuerda todas las entradas: con cientos de miles de
            # ficheros serían cientos de MB de memoria.
            entrada.members = []
            salida.members = []


class ServicioCopias:
    """Prepara una copia cada vez y la guarda hasta que caduca.

    Args:
        crearCliente: Construye un cliente de Docker propio: la lectura es larga
            y no debe ocupar conexiones del compartido.
        carpeta: Carpeta temporal, de uso exclusivo de este servicio.
        caducidadSegundos: Tiempo que se conserva una copia lista.
        espacioLibreMinimo: Bytes que deben quedar libres en el disco.
        noPausables: Nombres de contenedores que no se pueden pausar.
        idPropio: Principio del id del contenedor de la app, o vacío sin Docker.
        ahora: Reloj (inyectable en tests).
    """

    def __init__(self, crearCliente: Callable[[], Any], carpeta: str, caducidadSegundos: float,
                 espacioLibreMinimo: int, noPausables: Iterable[str] = (), idPropio: str = "",
                 ahora: Callable[[], float] = time.time) -> None:
        self._crearCliente = crearCliente
        self._carpeta = os.path.abspath(carpeta)
        self._caducidadSegundos = caducidadSegundos
        self._espacioLibreMinimo = espacioLibreMinimo
        self._noPausables = frozenset(noPausables)
        self._idPropio = idPropio
        self._ahora = ahora
        self._cerrojo = threading.Lock()
        self._trabajo: Trabajo | None = None
        self._hilo: threading.Thread | None = None

    # ── Ciclo de vida ─────────────────────────────────────────────────────────
    def recuperar(self) -> None:
        """Arregla lo que dejara un cierre a medias: reanuda contenedores y vacía la carpeta."""
        pendientes = self._leerPausados()
        if pendientes:
            try:
                self._reanudarPendientes(pendientes)
            except (docker.errors.DockerException, OSError) as error:
                # Sin borrar la lista: se reintentará en el próximo arranque.
                logger.error("No se pudieron reanudar los contenedores en pausa por una copia: %s", error)
                return
        shutil.rmtree(self._carpeta, ignore_errors=True)

    def _reanudarPendientes(self, idents: list[str]) -> None:
        cliente = self._crearCliente()
        try:
            for ident in idents:
                try:
                    contenedor = cliente.containers.get(ident)
                    if contenedor.status == "paused":
                        contenedor.unpause()
                        logger.warning("Reanudado %s, que quedó en pausa por una copia interrumpida", contenedor.name)
                except docker.errors.NotFound:
                    continue  # lo borraron mientras tanto
        finally:
            cliente.close()

    def detener(self, espera: float = 8.0) -> None:
        """Cancela la copia en curso y espera a que reanude el contenedor."""
        with self._cerrojo:
            trabajo, hilo = self._trabajo, self._hilo
        if trabajo is not None:
            trabajo.cancelar.set()
        if hilo is not None:
            hilo.join(espera)

    def borrarCaducada(self) -> None:
        """Borra la copia lista si ha pasado su plazo."""
        with self._cerrojo:
            trabajo = self._trabajo
            if trabajo is None or trabajo.caduca is None or self._ahora() < trabajo.caduca:
                return
            self._trabajo = None
        self._borrarFichero(trabajo)

    # ── Operaciones ───────────────────────────────────────────────────────────
    def iniciar(self, seleccion: Any, pausar: bool = True, incluirConfiguracion: bool = False) -> dict[str, Any]:
        """Empieza a preparar una copia en segundo plano. Sustituye a la anterior si la hay.

        Args:
            seleccion: Lista de ``{"contenedor": id o nombre, "rutas": [...]}``.
            pausar: Pausa cada contenedor en marcha mientras se lee.
            incluirConfiguracion: Añade ``docker inspect``, que lleva las
                variables de entorno y, con ellas, posibles contraseñas.

        Returns:
            Resumen del trabajo (ver ``Trabajo.resumen``).

        Raises:
            SeleccionInvalida: Si la selección no es válida.
            CopiaEnCurso: Si ya se está preparando otra.
        """
        self._exigirLibre()
        origenes = self._resolver(seleccion, incluirConfiguracion)
        ident = secrets.token_hex(8)
        base = origenes[0].nombre if len(origenes) == 1 else f"{len(origenes)}-contenedores"
        fecha = datetime.fromtimestamp(self._ahora()).strftime("%Y%m%d-%H%M%S")
        trabajo = Trabajo(ident, f"copia-{base}-{fecha}.tar.gz", os.path.join(self._carpeta, f"{ident}.tar.gz"))
        with self._cerrojo:
            self._exigirLibreConCerrojo()
            anterior, self._trabajo = self._trabajo, trabajo
            self._hilo = threading.Thread(target=self._ejecutar, args=(trabajo, origenes, pausar, incluirConfiguracion),
                                          name="copia", daemon=True)
            self._hilo.start()
        if anterior is not None:
            self._borrarFichero(anterior)
        return trabajo.resumen()

    def estado(self) -> dict[str, Any] | None:
        """Resumen de la última copia, o ``None`` si no hay ninguna."""
        self.borrarCaducada()
        with self._cerrojo:
            return self._trabajo.resumen() if self._trabajo else None

    def descarga(self, ident: str) -> tuple[str, str]:
        """Ruta en el servidor y nombre de descarga de una copia lista.

        Raises:
            CopiaNoDisponible: Si no existe, ha caducado o no está lista.
        """
        self.borrarCaducada()
        with self._cerrojo:
            trabajo = self._trabajo
            if trabajo is None or trabajo.ident != ident or trabajo.estado != "lista":
                raise CopiaNoDisponible("La copia ya no está disponible: prepárala otra vez")
            return trabajo.ruta, trabajo.nombre

    def descartar(self, ident: str) -> None:
        """Cancela la copia si se está preparando o la borra si ya está lista.

        Raises:
            CopiaNoDisponible: Si no existe.
        """
        with self._cerrojo:
            trabajo = self._trabajo
            if trabajo is None or trabajo.ident != ident:
                raise CopiaNoDisponible("La copia ya no existe")
            if trabajo.estado == "preparando":
                trabajo.cancelar.set()  # el hilo borra lo que lleve escrito
                return
            self._trabajo = None
        self._borrarFichero(trabajo)

    # ── Preparación ───────────────────────────────────────────────────────────
    def _exigirLibre(self) -> None:
        with self._cerrojo:
            self._exigirLibreConCerrojo()

    def _exigirLibreConCerrojo(self) -> None:
        if self._trabajo is not None and self._trabajo.estado == "preparando":
            raise CopiaEnCurso("Ya se está preparando una copia: espera a que termine o cancélala")

    def _resolver(self, seleccion: Any, incluirConfiguracion: bool) -> list[Origen]:
        if not isinstance(seleccion, list) or not 1 <= len(seleccion) <= maxContenedores:
            raise SeleccionInvalida(f"Elige entre 1 y {maxContenedores} contenedores")
        cliente = self._crearCliente()
        try:
            origenes: dict[str, Origen] = {}
            for elemento in seleccion:
                origen = self._resolverUno(cliente, elemento, incluirConfiguracion)
                if origen.idContenedor in origenes:
                    raise SeleccionInvalida(f"{origen.nombre} está repetido en la selección")
                origenes[origen.idContenedor] = origen
            return list(origenes.values())
        finally:
            cliente.close()

    @staticmethod
    def _resolverUno(cliente: Any, elemento: Any, incluirConfiguracion: bool) -> Origen:
        referencia = elemento.get("contenedor") if isinstance(elemento, dict) else None
        rutas = elemento.get("rutas") if isinstance(elemento, dict) else None
        if not isinstance(referencia, str) or not referencia or not isinstance(rutas, list):
            raise SeleccionInvalida("Cada elemento necesita 'contenedor' y una lista 'rutas'")
        if len(rutas) > maxRutasPorContenedor or not (rutas or incluirConfiguracion):
            raise SeleccionInvalida(f"Elige entre 1 y {maxRutasPorContenedor} carpetas por contenedor")
        try:
            contenedor = cliente.containers.get(referencia)
        except docker.errors.NotFound:
            raise SeleccionInvalida(f"El contenedor {referencia} no existe") from None
        return Origen(contenedor.id, contenedor.name, normalizarRutas(rutas))

    def _ejecutar(self, trabajo: Trabajo, origenes: list[Origen], pausar: bool, incluirConfiguracion: bool) -> None:
        try:
            self._escribir(trabajo, origenes, pausar, incluirConfiguracion)
            tamano = os.path.getsize(trabajo.ruta)
            with self._cerrojo:
                trabajo.tamano = tamano
                trabajo.caduca = self._ahora() + self._caducidadSegundos
                trabajo.paso = ""
                trabajo.estado = "lista"
            return
        except CopiaCancelada:
            estado, mensaje = "cancelada", None
        except ErrorCopia as error:
            estado, mensaje = "error", str(error)
        except tarfile.TarError as error:
            logger.warning("Copia cortada: %s", error)
            estado, mensaje = "error", (f"La lectura de {trabajo.paso} se cortó. Si sus ficheros cambian mientras se "
                                        "leen, activa la pausa durante la copia")
        except Exception as error:
            logger.exception("Fallo al preparar la copia")
            estado, mensaje = "error", f"No se pudo copiar {trabajo.paso}: {error}"
        self._borrarFichero(trabajo)
        with self._cerrojo:
            trabajo.error = mensaje
            trabajo.estado = estado

    def _escribir(self, trabajo: Trabajo, origenes: list[Origen], pausar: bool, incluirConfiguracion: bool) -> None:
        os.makedirs(self._carpeta, mode=0o700, exist_ok=True)
        self._comprobar(trabajo, 0)
        cliente = self._crearCliente()
        try:
            # 0600: la copia puede llevar contraseñas.
            descriptor = os.open(trabajo.ruta, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
            with os.fdopen(descriptor, "wb") as fichero, \
                    tarfile.open(fileobj=fichero, mode="w:gz", compresslevel=nivelCompresion) as salida:
                for origen in origenes:
                    self._copiarContenedor(trabajo, cliente, origen, salida, pausar, incluirConfiguracion)
        finally:
            cliente.close()

    def _copiarContenedor(self, trabajo: Trabajo, cliente: Any, origen: Origen, salida: tarfile.TarFile,
                          pausar: bool, incluirConfiguracion: bool) -> None:
        trabajo.paso = origen.nombre
        contenedor = cliente.containers.get(origen.idContenedor)
        if incluirConfiguracion:
            self._anadirConfiguracion(salida, origen.nombre, contenedor.attrs)
        enPausa = pausar and bool(origen.rutas) and self._pausar(trabajo, contenedor)
        try:
            for ruta in origen.rutas:
                trabajo.paso = f"{origen.nombre}:{ruta}"
                self._copiarRuta(trabajo, contenedor, ruta, salida)
        finally:
            if enPausa:
                self._reanudar(trabajo, contenedor)

    def _anadirConfiguracion(self, salida: tarfile.TarFile, nombre: str, attrs: dict) -> None:
        datos = json.dumps(attrs, indent=2, ensure_ascii=False).encode("utf-8")
        entrada = tarfile.TarInfo(f"{nombre}/docker-inspect.json")
        entrada.size, entrada.mode, entrada.mtime = len(datos), 0o600, int(self._ahora())
        salida.addfile(entrada, io.BytesIO(datos))

    def _copiarRuta(self, trabajo: Trabajo, contenedor: Any, ruta: str, salida: tarfile.TarFile) -> None:
        try:
            trozos, datos = contenedor.get_archive(ruta)
            destino = (datos or {}).get("linkTarget")
            if destino:  # Docker devuelve el enlace en sí, no la carpeta a la que apunta
                ruta = normalizarRutas([posixpath.normpath(posixpath.join(posixpath.dirname(ruta), destino))])[0]
                trozos, datos = contenedor.get_archive(ruta)
        except docker.errors.NotFound:
            raise ErrorCopia(f"{ruta} no existe en {contenedor.name}") from None
        padre = posixpath.dirname(ruta).rstrip("/")

        def esLaPropiaCopia(nombre: str) -> bool:
            # Copiando los datos del propio panel, el fichero se incluiría a sí mismo.
            return self._esPropio(contenedor) and _contiene(self._carpeta, f"{padre}/{nombre}")

        flujo = _FlujoLectura(iter(trozos), lambda cantidad: self._comprobar(trabajo, cantidad))
        volcarTar(flujo, salida, f"{contenedor.name}{padre}", esLaPropiaCopia)

    def _comprobar(self, trabajo: Trabajo, leidos: int) -> None:
        """Anota el avance y corta si se ha cancelado o el disco se está llenando."""
        if trabajo.cancelar.is_set():
            raise CopiaCancelada
        trabajo.leidos += leidos
        if shutil.disk_usage(self._carpeta).free < self._espacioLibreMinimo:
            raise ErrorCopia("No queda espacio suficiente en el servidor para preparar la copia: "
                             "elige menos carpetas o libera disco")

    # ── Pausa ─────────────────────────────────────────────────────────────────
    def _esPropio(self, contenedor: Any) -> bool:
        return bool(self._idPropio) and contenedor.id.startswith(self._idPropio)

    def _pausar(self, trabajo: Trabajo, contenedor: Any) -> bool:
        if contenedor.status != "running":
            return False
        if contenedor.name in self._noPausables or self._esPropio(contenedor):
            trabajo.avisos.append(f"{contenedor.name} se ha copiado en marcha: pausarlo cortaría el acceso al panel")
            return False
        # Antes de pausar: si la app muere a mitad, el próximo arranque lo reanuda.
        self._guardarPausados([contenedor.id])
        contenedor.pause()
        return True

    def _reanudar(self, trabajo: Trabajo, contenedor: Any) -> None:
        try:
            contenedor.unpause()
        except (docker.errors.DockerException, OSError) as error:
            # Si lo reanudó otro o lo borraron, no hay nada que arreglar.
            if self._siguePausado(contenedor):
                logger.error("No se pudo reanudar %s tras la copia: %s", contenedor.name, error)
                raise ErrorCopia(f"{contenedor.name} puede haber quedado en pausa: reanúdalo desde Contenedores. "
                                 f"Docker dice: {error}") from None
        self._guardarPausados([])

    @staticmethod
    def _siguePausado(contenedor: Any) -> bool:
        try:
            contenedor.reload()
        except docker.errors.NotFound:
            return False
        except (docker.errors.DockerException, OSError):
            return True  # sin poder comprobarlo, mejor avisar
        return contenedor.status == "paused"

    def _leerPausados(self) -> list[str]:
        try:
            with open(os.path.join(self._carpeta, nombrePausados), encoding="utf-8") as fichero:
                datos = json.load(fichero)
        except FileNotFoundError:
            return []
        except (OSError, ValueError) as error:
            logger.error("No se pudo leer la lista de contenedores en pausa: %s", error)
            return []
        return [ident for ident in datos if isinstance(ident, str)] if isinstance(datos, list) else []

    def _guardarPausados(self, idents: list[str]) -> None:
        with open(os.path.join(self._carpeta, nombrePausados), "w", encoding="utf-8") as fichero:
            json.dump(idents, fichero)

    @staticmethod
    def _borrarFichero(trabajo: Trabajo) -> None:
        try:
            os.remove(trabajo.ruta)
        except FileNotFoundError:
            pass
        except OSError as error:
            logger.error("No se pudo borrar la copia temporal %s: %s", trabajo.ruta, error)
