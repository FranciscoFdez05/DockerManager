"""Copias de carpetas de los contenedores para descargarlas desde el navegador.

Se eligen carpetas (volúmenes, carpetas del host montadas u otras rutas del
contenedor), un hilo las junta en un ``.tar.gz`` temporal y el panel lo
descarga. El fichero caduca solo: no es un almacén de copias.

Las carpetas se leen con la API de archivos de Docker (la de ``docker cp``), que
funciona también con el contenedor parado y no obliga a montar nada en la app.
La carpeta temporal está en el volumen de datos y no en ``/tmp``, que es tmpfs:
una copia grande agotaría la memoria del servidor.

Dentro del fichero, cada carpeta queda en ``<contenedor>/<ruta en el contenedor>``.

Las copias programadas (copiasProgramadas.py) y la restauración (restauracion.py)
usan este mismo servicio: así nunca hay dos trabajos leyendo o pausando
contenedores a la vez.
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
nombreRestaurando = "restaurando.json"
# Índice que llevan las copias que se pueden restaurar desde la web.
nombreIndice = "dockermanager-copia.json"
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
    """Estado de la copia que se está preparando o que espera su descarga.

    Attributes:
        tipo: ``descarga`` (la pide el navegador), ``programada`` o ``restauracion``.
        cancelable: ``False`` mientras se escriben datos en los contenedores:
            cortar ahí los dejaría a medias.
        indice: Rutas copiadas de cada contenedor.
    """

    ident: str
    nombre: str
    ruta: str
    estado: str = "preparando"  # preparando | lista | restaurada | error | cancelada
    paso: str = ""
    leidos: int = 0
    tamano: int = 0
    caduca: float | None = None
    error: str | None = None
    avisos: list[str] = field(default_factory=list)
    cancelar: threading.Event = field(default_factory=threading.Event)
    tipo: str = "descarga"
    cancelable: bool = True
    indice: list[dict[str, Any]] = field(default_factory=list)

    def resumen(self) -> dict[str, Any]:
        """Datos que necesita la interfaz. La ruta del servidor no sale de aquí."""
        return {"id": self.ident, "nombre": self.nombre, "estado": self.estado, "paso": self.paso,
                "leidos": self.leidos, "tamano": self.tamano, "caduca": self.caduca, "error": self.error,
                "avisos": list(self.avisos), "tipo": self.tipo, "cancelable": self.cancelable}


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
        if any(contiene(sistema, limpia) for sistema in rutasDelSistema):
            raise SeleccionInvalida(f"{limpia} es una carpeta virtual del sistema, no tiene datos que copiar")
        limpias.add(limpia)
    return tuple(sorted(r for r in limpias if not any(o != r and contiene(o, r) for o in limpias)))


def contiene(carpeta: str, ruta: str) -> bool:
    """Si ``ruta`` es ``carpeta`` o cuelga de ella."""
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


def volcarTar(flujo: Any, salida: tarfile.TarFile, prefijo: str, omitir: Callable[[str], bool]) -> bool:
    """Pasa un tar de Docker al fichero de salida, colgando sus entradas de ``prefijo``.

    Args:
        flujo: Objeto con ``read`` que entrega el tar de Docker.
        salida: Tar de destino, abierto para escritura.
        prefijo: Carpeta de destino, sin barra final.
        omitir: Recibe el nombre de cada entrada y decide si se deja fuera.

    Returns:
        Si lo copiado es una carpeta (la primera entrada es siempre la raíz).

    Raises:
        tarfile.TarError: Si el tar llega cortado o dañado.
    """
    esCarpeta: bool | None = None
    with tarfile.open(fileobj=flujo, mode="r|") as entrada:
        while (miembro := entrada.next()) is not None:
            esCarpeta = miembro.isdir() if esCarpeta is None else esCarpeta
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
    return esCarpeta is not False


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
        carpetasExcluidas: Otras carpetas de la app que no entran en la copia
            de sus propios datos: cada copia incluiría las anteriores.
    """

    def __init__(self, crearCliente: Callable[[], Any], carpeta: str, caducidadSegundos: float,
                 espacioLibreMinimo: int, noPausables: Iterable[str] = (), idPropio: str = "",
                 ahora: Callable[[], float] = time.time, carpetasExcluidas: Iterable[str] = ()) -> None:
        self._crearCliente = crearCliente
        self._carpeta = os.path.abspath(carpeta)
        self._caducidadSegundos = caducidadSegundos
        self._espacioLibreMinimo = espacioLibreMinimo
        self._noPausables = frozenset(noPausables)
        self._idPropio = idPropio
        self._ahora = ahora
        self._excluidas = (self._carpeta, *(os.path.abspath(c) for c in carpetasExcluidas))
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
        try:
            interrumpida = self._recuperarRestauracion()
        except (docker.errors.DockerException, OSError) as error:
            logger.error("No se pudieron arrancar los contenedores parados por una restauración: %s", error)
            return
        shutil.rmtree(self._carpeta, ignore_errors=True)
        if interrumpida is not None:
            # Se vuelve a anotar: el aviso tiene que seguir ahí hasta que se descarte.
            self._trabajo = interrumpida
            self.anotarRestauracion(interrumpida.indice[0])

    def _recuperarRestauracion(self) -> Trabajo | None:
        """Mira si el cierre pilló una restauración a medias.

        Si aún no había tocado los datos, arranca los contenedores que paró. Si
        ya estaba escribiendo los deja parados: arrancar una base de datos con
        ficheros a medias puede estropearla del todo.
        """
        datos = self._leerJson(nombreRestaurando)
        if not isinstance(datos, dict) or not isinstance(datos.get("contenedores"), list):
            return None
        nombres = [n for n in datos["contenedores"] if isinstance(n, str)]
        if not datos.get("escribiendo"):
            cliente = self._crearCliente()
            try:
                for nombre in nombres:
                    try:
                        cliente.containers.get(nombre).start()
                    except docker.errors.DockerException as error:
                        logger.error("No se pudo arrancar %s, parado por una restauración: %s", nombre, error)
            finally:
                cliente.close()
            return None
        return Trabajo(secrets.token_hex(8), "", "", estado="error", tipo="restauracion", indice=[datos], error=(
            f"La restauración se interrumpió mientras escribía los datos de {', '.join(nombres)}, que se han quedado "
            f"parados. Restaura la copia otra vez. {datos.get('previa') or ''}").strip())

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
        origenes = self.resolver(seleccion, incluirConfiguracion)
        base = origenes[0].nombre if len(origenes) == 1 else f"{len(origenes)}-contenedores"
        fecha = datetime.fromtimestamp(self._ahora()).strftime("%Y%m%d-%H%M%S")
        trabajo = self.nuevoTrabajo("descarga", f"copia-{base}-{fecha}.tar.gz")

        def preparar() -> None:
            self.escribir(trabajo, origenes, pausar, incluirConfiguracion)
            tamano = os.path.getsize(trabajo.ruta)
            with self._cerrojo:
                trabajo.tamano = tamano
                trabajo.caduca = self._ahora() + self._caducidadSegundos
                trabajo.paso = ""
                trabajo.estado = "lista"

        self._lanzar(trabajo, preparar)
        return trabajo.resumen()

    def guardar(self, seleccion: Any, pausar: bool, incluirConfiguracion: bool, nombre: str,
                entregar: Callable[[Trabajo], None], alAcabar: Callable[[Trabajo], None]) -> None:
        """Prepara una copia restaurable y la entrega a un almacén en vez de dejarla para descargar.

        Args:
            seleccion: Como en ``iniciar``.
            pausar: Como en ``iniciar``.
            incluirConfiguracion: Como en ``iniciar``.
            nombre: Nombre del fichero.
            entregar: Recibe el trabajo con la copia ya escrita en ``ruta``.
            alAcabar: Se llama siempre al terminar, bien (``lista``) o mal.

        Raises:
            SeleccionInvalida: Si la selección no es válida.
            CopiaEnCurso: Si hay otro trabajo en curso o una copia sin descargar.
        """
        self._exigirSinPendiente()
        origenes = self.resolver(seleccion, incluirConfiguracion)
        trabajo = self.nuevoTrabajo("programada", nombre)

        def preparar() -> None:
            self.escribir(trabajo, origenes, pausar, incluirConfiguracion, conIndice=True)
            trabajo.tamano = os.path.getsize(trabajo.ruta)
            trabajo.paso = "Guardando la copia en su destino"
            entregar(trabajo)
            trabajo.estado = "lista"

        def terminar() -> None:
            self._borrarFichero(trabajo)
            with self._cerrojo:
                # El resultado lo enseña la programación: aquí no queda nada que descargar.
                if self._trabajo is trabajo:
                    self._trabajo = None
            alAcabar(trabajo)

        self._lanzar(trabajo, preparar, terminar, respetarPendiente=True)

    def nuevoTrabajo(self, tipo: str, nombre: str) -> Trabajo:
        """Trabajo con su fichero temporal, aún sin lanzar."""
        ident = secrets.token_hex(8)
        return Trabajo(ident, nombre, os.path.join(self._carpeta, f"{ident}.tar.gz"), tipo=tipo)

    def lanzarRestauracion(self, trabajo: Trabajo, tarea: Callable[[], None]) -> dict[str, Any]:
        """Ejecuta una restauración en segundo plano (ver restauracion.py).

        Raises:
            CopiaEnCurso: Si hay otro trabajo en curso.
        """
        def restaurar() -> None:
            tarea()
            self._borrarFichero(trabajo)
            with self._cerrojo:
                trabajo.paso = ""
                trabajo.estado = "restaurada"

        self._lanzar(trabajo, restaurar)
        return trabajo.resumen()

    def _lanzar(self, trabajo: Trabajo, tarea: Callable[[], None], alTerminar: Callable[[], None] | None = None,
                respetarPendiente: bool = False) -> None:
        with self._cerrojo:
            self._exigirLibreConCerrojo()
            if respetarPendiente:
                self._exigirSinPendienteConCerrojo()
            anterior, self._trabajo = self._trabajo, trabajo
            self._hilo = threading.Thread(target=self._ejecutar, args=(trabajo, tarea, alTerminar), name="copia",
                                          daemon=True)
            self._hilo.start()
        if anterior is not None:
            self._borrarFichero(anterior)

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
            if trabajo.estado == "preparando" and not trabajo.cancelable:
                raise CopiaEnCurso("Ya se están escribiendo los datos: cortar ahora dejaría los contenedores a medias")
            if trabajo.estado == "preparando":
                trabajo.cancelar.set()  # el hilo borra lo que lleve escrito
                return
            self._trabajo = None
        if trabajo.tipo == "restauracion":
            self.anotarRestauracion(None)
        self._borrarFichero(trabajo)

    # ── Preparación ───────────────────────────────────────────────────────────
    def _exigirLibre(self) -> None:
        with self._cerrojo:
            self._exigirLibreConCerrojo()

    def _exigirLibreConCerrojo(self) -> None:
        if self._trabajo is not None and self._trabajo.estado == "preparando":
            raise CopiaEnCurso("Ya se está preparando una copia: espera a que termine o cancélala")

    def _exigirSinPendiente(self) -> None:
        self.borrarCaducada()
        with self._cerrojo:
            self._exigirLibreConCerrojo()
            self._exigirSinPendienteConCerrojo()

    def _exigirSinPendienteConCerrojo(self) -> None:
        if self._trabajo is not None and self._trabajo.estado == "lista":
            raise CopiaEnCurso("Hay una copia lista sin descargar: descárgala o bórrala antes")

    def resolver(self, seleccion: Any, incluirConfiguracion: bool) -> list[Origen]:
        """Valida una selección y la convierte en contenedores y rutas.

        Raises:
            SeleccionInvalida: Si no es válida o algún contenedor no existe.
        """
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

    def _ejecutar(self, trabajo: Trabajo, tarea: Callable[[], None], alTerminar: Callable[[], None] | None) -> None:
        try:
            self._intentar(trabajo, tarea)
        finally:
            if alTerminar is not None:
                alTerminar()

    def _intentar(self, trabajo: Trabajo, tarea: Callable[[], None]) -> None:
        try:
            tarea()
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
            verbo = "restaurar" if trabajo.tipo == "restauracion" else "copiar"
            estado, mensaje = "error", f"No se pudo {verbo} {trabajo.paso}: {error}"
        self._borrarFichero(trabajo)
        with self._cerrojo:
            trabajo.error = mensaje
            trabajo.estado = estado
            trabajo.cancelable = True

    def escribir(self, trabajo: Trabajo, origenes: list[Origen], pausar: bool, incluirConfiguracion: bool,
                 conIndice: bool = False, omitirInexistentes: bool = False) -> None:
        """Escribe la copia en ``trabajo.ruta``.

        Args:
            trabajo: Trabajo en curso.
            origenes: Contenedores y rutas.
            pausar: Pausa cada contenedor en marcha mientras se lee.
            incluirConfiguracion: Añade ``docker inspect``.
            conIndice: Añade al final el índice que hace falta para restaurar.
            omitirInexistentes: No falla si una ruta no existe.

        Raises:
            ErrorCopia: Si no se puede completar.
            CopiaCancelada: Si se cancela.
        """
        os.makedirs(self._carpeta, mode=0o700, exist_ok=True)
        self.comprobar(trabajo, 0)
        cliente = self._crearCliente()
        try:
            # 0600: la copia puede llevar contraseñas.
            descriptor = os.open(trabajo.ruta, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
            with os.fdopen(descriptor, "wb") as fichero, \
                    tarfile.open(fileobj=fichero, mode="w:gz", compresslevel=nivelCompresion) as salida:
                for origen in origenes:
                    self._copiarContenedor(trabajo, cliente, origen, salida, pausar, incluirConfiguracion,
                                           omitirInexistentes)
                if conIndice:
                    self._anadirJson(salida, nombreIndice, {"version": 1, "creada": self._ahora(),
                                                            "contenedores": trabajo.indice})
        finally:
            cliente.close()

    def _copiarContenedor(self, trabajo: Trabajo, cliente: Any, origen: Origen, salida: tarfile.TarFile,
                          pausar: bool, incluirConfiguracion: bool, omitirInexistentes: bool) -> None:
        trabajo.paso = origen.nombre
        copiadas: list[str] = []
        ficheros: list[str] = []
        contenedor = cliente.containers.get(origen.idContenedor)
        if incluirConfiguracion:
            self._anadirJson(salida, f"{origen.nombre}/docker-inspect.json", contenedor.attrs)
        enPausa = pausar and bool(origen.rutas) and self._pausar(trabajo, contenedor)
        try:
            for ruta in origen.rutas:
                trabajo.paso = f"{origen.nombre}:{ruta}"
                copiada = self._copiarRuta(trabajo, contenedor, ruta, salida, omitirInexistentes)
                if copiada is not None:
                    real, esCarpeta = copiada
                    copiadas.append(real)
                    ficheros += [] if esCarpeta else [real]
        finally:
            if enPausa:
                self._reanudar(trabajo, contenedor)
        trabajo.indice.append({"nombre": origen.nombre, "rutas": copiadas, "ficheros": ficheros})

    def _anadirJson(self, salida: tarfile.TarFile, nombre: str, contenido: dict) -> None:
        datos = json.dumps(contenido, indent=2, ensure_ascii=False).encode("utf-8")
        entrada = tarfile.TarInfo(nombre)
        entrada.size, entrada.mode, entrada.mtime = len(datos), 0o600, int(self._ahora())
        salida.addfile(entrada, io.BytesIO(datos))

    def _copiarRuta(self, trabajo: Trabajo, contenedor: Any, ruta: str, salida: tarfile.TarFile,
                    omitirInexistente: bool) -> tuple[str, bool] | None:
        """Copia una ruta. Devuelve la real (si era un enlace, su destino) y si es una carpeta."""
        try:
            trozos, datos = contenedor.get_archive(ruta)
            destino = (datos or {}).get("linkTarget")
            if destino:  # Docker devuelve el enlace en sí, no la carpeta a la que apunta
                ruta = normalizarRutas([posixpath.normpath(posixpath.join(posixpath.dirname(ruta), destino))])[0]
                trozos, datos = contenedor.get_archive(ruta)
        except docker.errors.NotFound:
            if omitirInexistente:
                return None
            raise ErrorCopia(f"{ruta} no existe en {contenedor.name}") from None
        padre = posixpath.dirname(ruta).rstrip("/")

        def esLaPropiaCopia(nombre: str) -> bool:
            # Copiando los datos del propio panel, el fichero se incluiría a sí mismo.
            return self.esPropio(contenedor) and any(contiene(c, f"{padre}/{nombre}") for c in self._excluidas)

        flujo = _FlujoLectura(iter(trozos), lambda cantidad: self.comprobar(trabajo, cantidad))
        return ruta, volcarTar(flujo, salida, f"{contenedor.name}{padre}", esLaPropiaCopia)

    def comprobar(self, trabajo: Trabajo, leidos: int) -> None:
        """Anota el avance y corta si se ha cancelado o el disco se está llenando."""
        if trabajo.cancelar.is_set():
            raise CopiaCancelada
        trabajo.leidos += leidos
        if shutil.disk_usage(self._carpeta).free < self._espacioLibreMinimo:
            raise ErrorCopia("No queda espacio suficiente en el servidor para preparar la copia: "
                             "elige menos carpetas o libera disco")

    # ── Pausa ─────────────────────────────────────────────────────────────────
    def esPropio(self, contenedor: Any) -> bool:
        """Si es el contenedor de la propia app."""
        return bool(self._idPropio) and contenedor.id.startswith(self._idPropio)

    def imagenPropia(self, cliente: Any) -> str | None:
        """ID de la imagen de la app, o ``None`` si no corre en Docker."""
        return cliente.containers.get(self._idPropio).attrs["Image"] if self._idPropio else None

    def _pausar(self, trabajo: Trabajo, contenedor: Any) -> bool:
        if contenedor.status != "running":
            return False
        if contenedor.name in self._noPausables or self.esPropio(contenedor):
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
        datos = self._leerJson(nombrePausados)
        return [ident for ident in datos if isinstance(ident, str)] if isinstance(datos, list) else []

    def _leerJson(self, nombre: str) -> Any:
        try:
            with open(os.path.join(self._carpeta, nombre), encoding="utf-8") as fichero:
                return json.load(fichero)
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as error:
            logger.error("No se pudo leer %s: %s", nombre, error)
            return None

    def _guardarPausados(self, idents: list[str]) -> None:
        with open(os.path.join(self._carpeta, nombrePausados), "w", encoding="utf-8") as fichero:
            json.dump(idents, fichero)

    def anotarRestauracion(self, datos: dict[str, Any] | None) -> None:
        """Apunta en disco cómo va una restauración, por si la app se cierra a mitad. ``None`` borra la nota."""
        ruta = os.path.join(self._carpeta, nombreRestaurando)
        if datos is None:
            try:
                os.remove(ruta)
            except FileNotFoundError:
                pass
            return
        os.makedirs(self._carpeta, mode=0o700, exist_ok=True)
        with open(ruta, "w", encoding="utf-8") as fichero:
            json.dump(datos, fichero)
            fichero.flush()
            os.fsync(fichero.fileno())

    @staticmethod
    def _borrarFichero(trabajo: Trabajo) -> None:
        if not trabajo.ruta:
            return
        try:
            os.remove(trabajo.ruta)
        except FileNotFoundError:
            pass
        except OSError as error:
            logger.error("No se pudo borrar la copia temporal %s: %s", trabajo.ruta, error)
