"""Restaura en los contenedores una copia programada.

Pasos, en este orden para que un fallo temprano no toque nada:

  1. Traer la copia del almacén y leerla entera (el CRC del .gz detecta si está dañada).
  2. Comprobar que cada ruta se puede escribir.
  3. Parar los contenedores y guardar una copia de cómo están ahora.
  4. Vaciar cada carpeta y escribir la de la copia.
  5. Arrancar los que estaban en marcha.

Si falla a partir del paso 4, los contenedores se quedan parados: arrancar una
base de datos con ficheros mezclados puede estropearla. La copia del paso 3
sirve para volver atrás.

Las carpetas se vacían con un contenedor auxiliar que monta los mismos volúmenes,
porque la app no tiene acceso a ellos y el contenedor, parado, no puede ejecutar
nada. Solo se vacían volúmenes y carpetas montadas; en lo demás se sobrescribe.
"""

import copy
import gzip
import json
import logging
import os
import posixpath
import secrets
import tarfile
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Iterator

import docker.errors

import copias
from almacenCopias import Almacen, ErrorAlmacen
from copias import ErrorCopia, Origen, SeleccionInvalida, ServicioCopias, Trabajo

logger = logging.getLogger(__name__)

tamanoTrozo = 256 * 1024
_ordenVaciar = 'for d in "$@"; do mkdir -p "$d" && find "$d" -mindepth 1 -delete || exit 1; done'


@dataclass(frozen=True)
class Destino:
    """Una ruta de la copia y cómo se escribe en su contenedor.

    Attributes:
        base: Carpeta del contenedor donde se extrae.
        prefijo: Lo que se antepone dentro de ``base``; vacío si ``base`` es la propia ruta.
        vaciar: Si se borra antes lo que haya.
    """

    contenedor: str
    ruta: str
    base: str
    prefijo: str
    vaciar: bool


# ── Lectura de la copia ───────────────────────────────────────────────────────
def recorrer(ruta: str, alLeer: Callable[[int], None] = lambda _: None) -> Iterator[tuple[tarfile.TarFile, tarfile.TarInfo]]:
    """Entradas de una copia, leída de principio a fin sin cargarla en memoria.

    Raises:
        ErrorCopia: Si el fichero está dañado o cortado.
    """
    try:
        with gzip.open(ruta, "rb") as descomprimido, tarfile.open(fileobj=descomprimido, mode="r|") as entrada:
            while (miembro := entrada.next()) is not None:
                alLeer(0)
                yield entrada, miembro
                entrada.members = []  # tarfile las recuerda todas
            while descomprimido.read(tamanoTrozo):  # hasta el final: ahí está el CRC
                pass
    except (tarfile.TarError, EOFError, gzip.BadGzipFile, OSError) as error:
        raise ErrorCopia(f"La copia está dañada y no se ha podido leer entera ({error})") from None


def leerIndice(ruta: str, alLeer: Callable[[int], None] = lambda _: None) -> tuple[dict[str, list[str]], set[str]]:
    """Comprueba una copia entera y devuelve lo que contiene.

    Returns:
        ``{contenedor: rutas}`` y cuáles de ellas (``<contenedor><ruta>``) son
        ficheros sueltos y no carpetas.

    Raises:
        ErrorCopia: Si está dañada o no lleva índice.
    """
    indice: Any = None
    for entrada, miembro in recorrer(ruta, alLeer):
        if miembro.name == copias.nombreIndice and miembro.isreg():
            try:
                indice = json.loads(entrada.extractfile(miembro).read())
            except ValueError:
                raise ErrorCopia("El índice de la copia no es válido") from None
    if not isinstance(indice, dict) or not isinstance(indice.get("contenedores"), list):
        raise ErrorCopia("La copia no lleva índice: solo se pueden restaurar desde aquí las copias programadas")
    try:
        contenido = {c["nombre"]: list(copias.normalizarRutas(c["rutas"])) for c in indice["contenedores"]}
        sueltos = {f"{c['nombre']}{ruta}" for c in indice["contenedores"] for ruta in c["ficheros"]}
    except (KeyError, TypeError):
        raise ErrorCopia("El índice de la copia no es válido") from None
    return contenido, sueltos


def tarDeRuta(ruta: str, raiz: str, prefijo: str, alLeer: Callable[[int], None] = lambda _: None) -> Iterator[bytes]:
    """Tar con lo que cuelga de ``raiz`` en la copia, para dárselo a Docker sobre la marcha.

    Args:
        ruta: Fichero de la copia.
        raiz: ``<contenedor>/<ruta>`` dentro de la copia.
        prefijo: Nombre que toma la raíz en el resultado; vacío la convierte en ``.``.
        alLeer: Recibe los bytes de cada trozo.
    """
    def renombrar(nombre: str) -> str:
        return posixpath.join(prefijo, nombre[len(raiz):].lstrip("/")).rstrip("/") or "."

    for entrada, miembro in recorrer(ruta):
        if miembro.name != raiz and not miembro.name.startswith(raiz + "/"):
            continue
        nuevo = copy.copy(miembro)
        nuevo.name = renombrar(miembro.name)
        if miembro.islnk():
            nuevo.linkname = renombrar(miembro.linkname)
        # Mandarían sobre los atributos y devolverían la entrada a su ruta original.
        nuevo.pax_headers = {k: v for k, v in miembro.pax_headers.items() if k not in ("path", "linkpath")}
        yield nuevo.tobuf(tarfile.PAX_FORMAT)
        if not miembro.isreg():
            continue
        contenido = entrada.extractfile(miembro)
        while trozo := contenido.read(tamanoTrozo):
            alLeer(len(trozo))
            yield trozo
        if miembro.size % tarfile.BLOCKSIZE:
            yield b"\0" * (tarfile.BLOCKSIZE - miembro.size % tarfile.BLOCKSIZE)
    yield b"\0" * (tarfile.BLOCKSIZE * 2)


def planificar(attrs: dict, nombre: str, ruta: str, esFichero: bool) -> tuple[Destino, str | None]:
    """Decide cómo escribir una ruta en un contenedor.

    Args:
        attrs: ``docker inspect`` del contenedor.
        nombre: Nombre del contenedor.
        ruta: Ruta dentro del contenedor.
        esFichero: Si en la copia es un fichero suelto.

    Returns:
        El destino y, si no se puede vaciar antes, un aviso que lo explica.

    Raises:
        ErrorCopia: Si Docker no va a dejar escribir ahí.
    """
    montajes = {m["Destination"].rstrip("/") or "/": m for m in attrs.get("Mounts") or [] if m.get("Destination")}
    encima = [d for d in montajes if copias.contiene(d, ruta)]
    montaje = montajes[max(encima, key=len)] if encima else None
    if montaje is not None and not montaje.get("RW", True):
        raise ErrorCopia(f"{nombre} tiene {ruta} montada en solo lectura: restáurala a mano en el servidor")
    if montaje is None and (attrs.get("HostConfig") or {}).get("ReadonlyRootfs"):
        raise ErrorCopia(f"{nombre} es de solo lectura y {ruta} no está en ningún volumen: no se puede escribir")
    if esFichero and ruta in montajes:
        raise ErrorCopia(f"{nombre}:{ruta} es un fichero montado y Docker no deja sustituirlo: restáuralo a mano")
    if montaje is None:
        # Ruta de la capa del contenedor: desde la raíz, Docker crea lo que falte.
        aviso = None if esFichero else (f"{nombre}:{ruta} no está en un volumen: se ha sobrescrito sin borrar lo que "
                                        "no estuviera en la copia, y se perderá al recrear el contenedor")
        return Destino(nombre, ruta, "/", ruta.lstrip("/"), False), aviso
    if esFichero:
        return Destino(nombre, ruta, posixpath.dirname(ruta), posixpath.basename(ruta), False), None
    if any(d != ruta and copias.contiene(ruta, d) for d in montajes):
        return Destino(nombre, ruta, ruta, "", False), (
            f"{nombre}:{ruta} tiene otros montajes dentro: se ha sobrescrito sin vaciarla antes")
    return Destino(nombre, ruta, ruta, "", True), None


# ── Restauración ──────────────────────────────────────────────────────────────
class Restaurador:
    """Restaura copias usando el servicio de copias (un solo trabajo a la vez).

    Args:
        servicio: Servicio de copias.
        crearCliente: Construye un cliente de Docker propio.
        guardarPrevia: Guarda la copia previa de un trabajo y devuelve una frase con su ubicación.
        intocables: Nombres de contenedores que no se pueden parar.
    """

    def __init__(self, servicio: ServicioCopias, crearCliente: Callable[[], Any],
                 guardarPrevia: Callable[[Trabajo], str], intocables: Iterable[str] = ()) -> None:
        self._servicio = servicio
        self._crearCliente = crearCliente
        self._guardarPrevia = guardarPrevia
        self._intocables = frozenset(intocables)

    def iniciar(self, almacen: Almacen, carpeta: str, nombre: str, contenedores: list[str] | None) -> dict[str, Any]:
        """Empieza a restaurar una copia en segundo plano.

        Args:
            almacen: Dónde está la copia.
            carpeta: Carpeta de la programación.
            nombre: Fichero de la copia.
            contenedores: Solo estos contenedores; ``None`` = todos los de la copia.

        Returns:
            Resumen del trabajo.

        Raises:
            CopiaEnCurso: Si hay otro trabajo en curso.
        """
        trabajo = self._servicio.nuevoTrabajo("restauracion", nombre)
        return self._servicio.lanzarRestauracion(
            trabajo, lambda: self._restaurar(trabajo, almacen, carpeta, contenedores))

    def _restaurar(self, trabajo: Trabajo, almacen: Almacen, carpeta: str, elegidos: list[str] | None) -> None:
        def avanzar(leidos: int) -> None:
            self._servicio.comprobar(trabajo, leidos)

        os.makedirs(os.path.dirname(trabajo.ruta), mode=0o700, exist_ok=True)
        trabajo.paso = "Trayendo la copia"
        try:
            almacen.descargar(carpeta, trabajo.nombre, trabajo.ruta, avanzar)
        except ErrorAlmacen as error:
            raise ErrorCopia(str(error)) from None
        trabajo.paso = "Comprobando la copia"
        contenido, sueltos = leerIndice(trabajo.ruta, avanzar)
        faltan = set(elegidos or []) - set(contenido)
        if faltan:
            raise SeleccionInvalida(f"La copia no tiene datos de {', '.join(sorted(faltan))}")
        contenido = {n: r for n, r in contenido.items() if r and (elegidos is None or n in elegidos)}
        if not contenido:
            raise SeleccionInvalida("La copia no tiene carpetas que restaurar")
        cliente = self._crearCliente()
        try:
            self._aplicar(trabajo, cliente, contenido, sueltos, avanzar)
        finally:
            cliente.close()

    def _aplicar(self, trabajo: Trabajo, cliente: Any, contenido: dict[str, list[str]], sueltos: set[str],
                 avanzar: Callable[[int], None]) -> None:
        contenedores = {nombre: self._contenedor(cliente, nombre) for nombre in contenido}
        destinos, avisos = [], []
        for nombre, rutas in contenido.items():
            for ruta in rutas:
                destino, aviso = planificar(contenedores[nombre].attrs, nombre, ruta, f"{nombre}{ruta}" in sueltos)
                destinos.append(destino)
                avisos += [aviso] if aviso else []
        # Los que están en pausa también se paran y vuelven en marcha.
        activos = [n for n, c in contenedores.items() if c.status in ("running", "paused", "restarting")]
        previa = Trabajo(trabajo.ident, "", trabajo.ruta + ".previa", cancelar=trabajo.cancelar)
        escribiendo = False
        self._servicio.anotarRestauracion({"contenedores": activos})
        try:
            for nombre in activos:
                trabajo.paso = f"Parando {nombre}"
                contenedores[nombre].stop()
            avanzar(0)
            trabajo.paso = "Guardando cómo están ahora"
            self._servicio.escribir(previa, [Origen(contenedores[n].id, n, tuple(r)) for n, r in contenido.items()],
                                    pausar=False, incluirConfiguracion=False, conIndice=True, omitirInexistentes=True)
            frase = self._guardarPrevia(previa)
            trabajo.avisos.append(frase)
            trabajo.cancelable = False
            self._servicio.anotarRestauracion({"contenedores": activos, "escribiendo": True, "previa": frase})
            escribiendo = True
            # Una cancelación que llegara justo antes ya no se atiende.
            trabajo.cancelar.clear()
            for nombre in contenido:
                propios = [d for d in destinos if d.contenedor == nombre]
                self._vaciar(trabajo, cliente, contenedores[nombre], [d.ruta for d in propios if d.vaciar])
                for destino in propios:
                    self._escribirRuta(trabajo, contenedores[nombre], destino)
        except Exception as error:
            if escribiendo:
                logger.exception("Restauración interrumpida mientras escribía")
                raise ErrorCopia(f"Falló al escribir {trabajo.paso}: {error}. Se han quedado parados "
                                 f"{', '.join(activos) or 'los contenedores'}, con los datos a medias. {frase}") from None
            self._arrancar(trabajo, contenedores, activos)
            self._servicio.anotarRestauracion(None)
            raise
        finally:
            _borrar(previa.ruta)
        trabajo.avisos += avisos
        self._servicio.anotarRestauracion(None)
        self._arrancar(trabajo, contenedores, activos)

    def _contenedor(self, cliente: Any, nombre: str) -> Any:
        try:
            contenedor = cliente.containers.get(nombre)
        except docker.errors.NotFound:
            raise ErrorCopia(f"El contenedor {nombre} no existe: créalo antes de restaurar sus datos") from None
        if self._servicio.esPropio(contenedor) or nombre in self._intocables:
            raise ErrorCopia(f"{nombre} no se puede restaurar desde aquí: hay que pararlo, y dejaría el panel sin "
                             "acceso. El README explica cómo hacerlo a mano")
        if (contenedor.attrs.get("HostConfig") or {}).get("AutoRemove"):
            raise ErrorCopia(f"{nombre} se creó con --rm: al pararlo para restaurar, Docker lo borraría")
        return contenedor

    def _vaciar(self, trabajo: Trabajo, cliente: Any, contenedor: Any, rutas: list[str]) -> None:
        if not rutas:
            return
        trabajo.paso = f"{contenedor.name} (vaciando {', '.join(rutas)})"
        # La imagen de la app tiene sh y find; la del contenedor puede no tenerlos.
        cliente.containers.run(
            self._servicio.imagenPropia(cliente) or contenedor.attrs["Image"], command=rutas,
            entrypoint=["/bin/sh", "-c", _ordenVaciar, "sh"], volumes_from=[contenedor.id], user="0:0",
            network_mode="none", remove=True, name=f"dockermanager-restaurar-{secrets.token_hex(4)}")

    def _escribirRuta(self, trabajo: Trabajo, contenedor: Any, destino: Destino) -> None:
        trabajo.paso = f"{destino.contenedor}:{destino.ruta}"

        def avanzar(leidos: int) -> None:
            trabajo.leidos += leidos

        datos = tarDeRuta(trabajo.ruta, f"{destino.contenedor}{destino.ruta}", destino.prefijo, avanzar)
        if not contenedor.put_archive(destino.base, datos):
            raise ErrorCopia("Docker no ha aceptado los datos")

    @staticmethod
    def _arrancar(trabajo: Trabajo, contenedores: dict[str, Any], nombres: list[str]) -> None:
        for nombre in nombres:
            trabajo.paso = f"Arrancando {nombre}"
            try:
                contenedores[nombre].start()
            except (docker.errors.DockerException, OSError) as error:
                logger.error("No se pudo arrancar %s tras la restauración: %s", nombre, error)
                trabajo.avisos.append(f"{nombre} no ha arrancado: {error}")


def _borrar(ruta: str) -> None:
    try:
        os.remove(ruta)
    except FileNotFoundError:
        pass
    except OSError as error:
        logger.error("No se pudo borrar %s: %s", ruta, error)
