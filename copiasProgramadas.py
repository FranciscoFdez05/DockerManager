"""Copias que se hacen solas a una hora, se guardan en un almacén y se pueden restaurar.

Cada programación dice qué carpetas se copian, qué días y a qué hora, dónde se
guardan y cuántas se conservan. Todo está en ``copias-programadas.json`` (0600:
lleva la clave de S3, que nunca se devuelve al navegador).

Una copia que no se pudo hacer a su hora porque el servidor estaba apagado se
hace al arrancar. Si coincide con otra copia en marcha, espera a que termine.

La hora se guarda con la zona horaria del navegador que la eligió: el contenedor
de la app va en UTC.
"""

import logging
import os
import re
import secrets
import threading
import time
from datetime import datetime, timedelta
from typing import Any, Callable
from zoneinfo import ZoneInfo

import seguridad
from almacenCopias import Almacen, AlmacenCarpeta, AlmacenS3, ConfigS3, ErrorAlmacen, conservarUltimas
from copias import (CopiaEnCurso, CopiaNoDisponible, ErrorCopia, SeleccionInvalida, ServicioCopias, Trabajo,
                    maxContenedores, maxRutasPorContenedor, normalizarRutas)
from restauracion import Restaurador
from telegrama import escapar

logger = logging.getLogger(__name__)

nombreFichero = "copias-programadas.json"
carpetaPrevias = "antes-de-restaurar"
previasConservadas = 3
maxProgramas = 50
maxConservar = 365
destinos = ("carpeta", "s3")
_hora = re.compile(r"([01]\d|2[0-3]):[0-5]\d")
_bucket = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{1,61}[A-Za-z0-9]")
_prefijo = re.compile(r"[A-Za-z0-9._/-]{0,200}")


def ultimaCita(programa: dict, ahora: float) -> float | None:
    """Momento (epoch) de la última vez que tocaba, igual o anterior a ``ahora``."""
    return _cita(programa, ahora, -1)


def proximaCita(programa: dict, ahora: float) -> float | None:
    """Momento (epoch) de la próxima vez que toca, posterior a ``ahora``."""
    return _cita(programa, ahora, 1)


def _cita(programa: dict, ahora: float, sentido: int) -> float | None:
    zona = ZoneInfo(programa["zona"])
    hoy = datetime.fromtimestamp(ahora, zona).date()
    horas, minutos = map(int, programa["hora"].split(":"))
    for dias in range(9):
        dia = hoy + timedelta(days=dias * sentido)
        momento = datetime(dia.year, dia.month, dia.day, horas, minutos, tzinfo=zona).timestamp()
        if dia.weekday() in programa["dias"] and (momento <= ahora if sentido < 0 else momento > ahora):
            return momento
    return None


def _nombreFichero(texto: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", texto.lower()).strip("-")[:40] or "copia"


class ServicioProgramadas:
    """Programaciones, su ejecución y la restauración de sus copias.

    Args:
        servicio: Servicio de copias compartido con las manuales.
        restaurador: Restaura una copia.
        ruta: Fichero JSON con las programaciones.
        carpeta: Almacén de la carpeta del servidor.
        avisar: ``avisar(texto, clave)`` cuando una copia falla.
        crearS3: Construye el almacén S3 (inyectable en tests).
        ahora: Reloj (inyectable en tests).
    """

    def __init__(self, servicio: ServicioCopias, restaurador: Restaurador, ruta: str, carpeta: AlmacenCarpeta,
                 avisar: Callable[[str, str], object], crearS3: Callable[[ConfigS3], AlmacenS3] = AlmacenS3,
                 ahora: Callable[[], float] = time.time) -> None:
        self._servicio = servicio
        self._restaurador = restaurador
        self._ruta = ruta
        self._carpeta = carpeta
        self._avisar = avisar
        self._crearS3 = crearS3
        self._ahora = ahora
        self._cerrojo = threading.RLock()
        datos = seguridad.leerJson(ruta)
        if datos is None and os.path.exists(ruta):
            # Se aparta: si no, el primer cambio lo escribiría encima.
            logger.error("%s está dañado: se guarda como .danado y se empieza sin copias programadas", ruta)
            os.replace(ruta, ruta + ".danado")
        datos = datos if isinstance(datos, dict) else {}
        self._programas: dict[str, dict] = {p["id"]: p for p in datos.get("programas") or []}
        self._s3: dict[str, str] = datos.get("s3") or {}

    # ── Consulta ──────────────────────────────────────────────────────────────
    def estado(self) -> dict[str, Any]:
        """Programaciones y destinos, sin la clave secreta de S3."""
        with self._cerrojo:
            programas = [{**p, "proxima": proximaCita(p, self._ahora()) if p["activa"] else None}
                         for p in sorted(self._programas.values(), key=lambda p: p["nombre"].lower())]
            s3 = {k: v for k, v in self._s3.items() if k != "claveSecreta"}
        return {"programas": programas, "s3": s3 or None}

    def _programa(self, ident: str) -> dict:
        with self._cerrojo:
            if ident not in self._programas:
                raise CopiaNoDisponible("Esa copia programada ya no existe")
            return dict(self._programas[ident])

    def _destinoDe(self, ident: str) -> str:
        """Destino de una programación o de las copias previas a una restauración."""
        return "carpeta" if ident == carpetaPrevias else self._programa(ident)["destino"]

    def _almacen(self, destino: str) -> Almacen:
        if destino == "carpeta":
            return self._carpeta
        with self._cerrojo:
            if not self._s3:
                raise ErrorAlmacen("S3 no está configurado")
            return self._crearS3(ConfigS3(**self._s3))

    # ── Cambios ───────────────────────────────────────────────────────────────
    def guardar(self, datos: Any, ident: str | None = None) -> dict:
        """Crea una programación o cambia una que existe.

        Args:
            datos: ``nombre``, ``activa``, ``hora`` (HH:MM), ``zona``, ``dias``
                (0 = lunes), ``destino``, ``conservar``, ``pausar``,
                ``configuracion`` y ``seleccion`` (ver ``ServicioCopias.iniciar``).
            ident: La que se cambia; ``None`` crea una nueva.

        Raises:
            SeleccionInvalida: Si algún dato no es válido.
        """
        limpio = self._validar(datos)
        with self._cerrojo:
            if ident is None:
                if len(self._programas) >= maxProgramas:
                    raise SeleccionInvalida(f"No se pueden crear más de {maxProgramas}")
                ident = f"{_nombreFichero(limpio['nombre'])}-{secrets.token_hex(3)}"
                anterior: dict = {}
            else:
                anterior = self._programa(ident)
            # «desde» evita que al crearla o cambiarle la hora se haga la de hoy, si ya pasó.
            programa = {"ultimo": anterior.get("ultimo"), **limpio, "id": ident, "desde": self._ahora()}
            self._escribir({**self._programas, ident: programa}, self._s3)
            return programa

    def borrar(self, ident: str) -> None:
        """Borra la programación. Las copias que ya hizo se conservan en su destino."""
        with self._cerrojo:
            self._programa(ident)
            self._escribir({k: v for k, v in self._programas.items() if k != ident}, self._s3)

    def _validar(self, datos: Any) -> dict:
        if not isinstance(datos, dict):
            raise SeleccionInvalida("Datos no válidos")
        nombre, hora, zona, dias = (datos.get(c) for c in ("nombre", "hora", "zona", "dias"))
        if not isinstance(nombre, str) or not 1 <= len(nombre.strip()) <= 60:
            raise SeleccionInvalida("Ponle un nombre de hasta 60 caracteres")
        if not isinstance(hora, str) or not _hora.fullmatch(hora):
            raise SeleccionInvalida("La hora no es válida")
        try:
            ZoneInfo(zona)
        except Exception:  # según el valor lanza KeyError, ValueError, TypeError u OSError
            raise SeleccionInvalida("La zona horaria no es válida") from None
        if not isinstance(dias, list) or not dias or any(type(d) is not int or not 0 <= d <= 6 for d in dias):
            raise SeleccionInvalida("Elige al menos un día de la semana")
        if datos.get("destino") not in destinos:
            raise SeleccionInvalida("El destino no es válido")
        if datos["destino"] == "s3" and not self._s3:
            raise SeleccionInvalida("Configura antes S3")
        if type(datos.get("conservar")) is not int or not 1 <= datos["conservar"] <= maxConservar:
            raise SeleccionInvalida(f"Se pueden conservar entre 1 y {maxConservar} copias")
        interruptores = {c: datos.get(c) for c in ("activa", "pausar", "configuracion")}
        if any(not isinstance(v, bool) for v in interruptores.values()):
            raise SeleccionInvalida("'activa', 'pausar' y 'configuracion' deben ser true o false")
        return {"nombre": nombre.strip(), "hora": hora, "zona": zona, "dias": sorted(set(dias)),
                "destino": datos["destino"], "conservar": datos["conservar"], **interruptores,
                "seleccion": self._validarSeleccion(datos.get("seleccion"))}

    @staticmethod
    def _validarSeleccion(seleccion: Any) -> list[dict]:
        # Aquí solo la forma: si un contenedor no existe se sabrá, y se avisará, al hacer la copia.
        if not isinstance(seleccion, list) or not 1 <= len(seleccion) <= maxContenedores:
            raise SeleccionInvalida(f"Elige entre 1 y {maxContenedores} contenedores")
        limpia: dict[str, dict] = {}
        for elemento in seleccion:
            nombre = elemento.get("contenedor") if isinstance(elemento, dict) else None
            rutas = elemento.get("rutas") if isinstance(elemento, dict) else None
            if not isinstance(nombre, str) or not nombre or not isinstance(rutas, list) \
                    or not 1 <= len(rutas) <= maxRutasPorContenedor:
                raise SeleccionInvalida("Cada contenedor necesita su nombre y al menos una carpeta")
            limpia[nombre] = {"contenedor": nombre, "rutas": list(normalizarRutas(rutas))}
        return list(limpia.values())

    def guardarS3(self, datos: Any) -> None:
        """Guarda la conexión S3 después de probarla.

        Args:
            datos: Campos de ``ConfigS3``. Sin ``claveSecreta`` se conserva la guardada.

        Raises:
            SeleccionInvalida: Si algún campo no es válido.
            ErrorAlmacen: Si la prueba falla.
        """
        if not isinstance(datos, dict) or any(not isinstance(v, str) for v in datos.values()):
            raise SeleccionInvalida("Datos no válidos")
        limpio = {c: (datos.get(c) or "").strip() for c in ConfigS3.__dataclass_fields__}
        limpio["claveSecreta"] = limpio["claveSecreta"] or self._s3.get("claveSecreta", "")
        limpio["endpoint"] = limpio["endpoint"].rstrip("/")
        limpio["prefijo"] = limpio["prefijo"].strip("/")
        limpio["region"] = limpio["region"] or "us-east-1"
        if not re.fullmatch(r"https?://[A-Za-z0-9.-]+(:\d{1,5})?", limpio["endpoint"]):
            raise SeleccionInvalida("El endpoint debe ser una URL sin ruta, como https://s3.eu-west-1.amazonaws.com")
        if not _bucket.fullmatch(limpio["bucket"]):
            raise SeleccionInvalida("El nombre del bucket no es válido")
        if not re.fullmatch(r"[A-Za-z0-9-]{1,40}", limpio["region"]):
            raise SeleccionInvalida("La región no es válida")
        if not _prefijo.fullmatch(limpio["prefijo"]) or ".." in limpio["prefijo"]:
            raise SeleccionInvalida("La carpeta dentro del bucket no es válida")
        if not limpio["claveAcceso"] or not limpio["claveSecreta"]:
            raise SeleccionInvalida("Faltan las claves de acceso")
        self._crearS3(ConfigS3(**limpio)).comprobar()
        with self._cerrojo:
            self._escribir(self._programas, limpio)

    def borrarS3(self) -> None:
        """Olvida la conexión S3.

        Raises:
            CopiaEnCurso: Si alguna programación la usa.
        """
        with self._cerrojo:
            if any(p["destino"] == "s3" for p in self._programas.values()):
                raise CopiaEnCurso("Hay copias programadas que guardan en S3: cambia antes su destino")
            self._escribir(self._programas, {})

    def _escribir(self, programas: dict[str, dict], s3: dict[str, str]) -> None:
        """Guarda en disco y, solo si ha ido bien, en memoria. Llamar con ``_cerrojo`` adquirido."""
        try:
            seguridad.escribirJsonPrivado(self._ruta, {"programas": list(programas.values()), "s3": s3})
        except OSError as error:
            raise ErrorCopia(f"No se pudo guardar: {error.strerror}") from None
        self._programas, self._s3 = programas, s3

    # ── Ejecución ─────────────────────────────────────────────────────────────
    def revisar(self) -> None:
        """Lanza la primera programación a la que le toque. Se llama cada poco desde un hilo."""
        ahora = self._ahora()
        with self._cerrojo:
            tocan = []
            for programa in self._programas.values():
                cita = ultimaCita(programa, ahora) if programa["activa"] else None
                if cita is not None and cita > programa["desde"]:
                    tocan.append((cita, programa["id"]))
        for _, ident in sorted(tocan):
            try:
                self.ejecutar(ident)
            except CopiaEnCurso:
                return  # las demás tampoco podrían: se reintenta en la próxima pasada
            except ErrorCopia as error:
                self._anotarFallo(ident, str(error))
            except Exception as error:  # Docker caído, por ejemplo
                logger.exception("No se pudo empezar la copia programada %s", ident)
                self._anotarFallo(ident, f"No se pudo empezar: {error}")

    def ejecutar(self, ident: str) -> None:
        """Hace ahora la copia de una programación, en segundo plano.

        Raises:
            CopiaEnCurso: Si hay otro trabajo en curso.
            ErrorCopia: Si no se puede empezar.
        """
        programa = self._programa(ident)
        inicio = self._ahora()
        nombre = f"{_nombreFichero(programa['nombre'])}-{time.strftime('%Y%m%d-%H%M%S', time.gmtime(inicio))}.tar.gz"

        def entregar(trabajo: Trabajo) -> None:
            try:
                almacen = self._almacen(programa["destino"])
                almacen.guardar(trabajo.ruta, ident, trabajo.nombre, lambda _: self._servicio.comprobar(trabajo, 0))
            except ErrorAlmacen as error:
                raise ErrorCopia(str(error)) from None
            try:
                conservarUltimas(almacen, ident, programa["conservar"])
            except ErrorAlmacen as error:
                # La copia nueva está a salvo; lo que sobra se reintenta la próxima vez.
                trabajo.avisos.append(f"No se pudieron borrar las copias antiguas: {error}")

        def alAcabar(trabajo: Trabajo) -> None:
            if trabajo.estado == "lista":
                self._anotar(ident, {"estado": "ok", "momento": self._ahora(), "fichero": trabajo.nombre,
                                     "tamano": trabajo.tamano, "avisos": trabajo.avisos})
            else:
                self._anotarFallo(ident, trabajo.error or "Se canceló")

        self._servicio.guardar(programa["seleccion"], programa["pausar"], programa["configuracion"], nombre,
                               entregar, alAcabar)
        # Después de lanzarla: si estaba ocupado, la cita sigue pendiente.
        self._cambiar(ident, {"desde": inicio})

    def _cambiar(self, ident: str, cambios: dict) -> None:
        with self._cerrojo:
            if ident not in self._programas:
                return  # la borraron mientras se hacía
            nuevos = {**self._programas, ident: {**self._programas[ident], **cambios}}
            try:
                self._escribir(nuevos, self._s3)
            except ErrorCopia as error:
                # Con el disco lleno no se puede apuntar, pero hay que recordarlo
                # en memoria: si no, la copia se repetiría cada medio minuto.
                logger.error("Copias programadas: %s", error)
                self._programas = nuevos

    def _anotar(self, ident: str, resultado: dict) -> None:
        self._cambiar(ident, {"ultimo": resultado})

    def _anotarFallo(self, ident: str, mensaje: str) -> None:
        ahora = self._ahora()
        with self._cerrojo:
            nombre = self._programas.get(ident, {}).get("nombre", ident)
        self._cambiar(ident, {"ultimo": {"estado": "error", "momento": ahora, "error": mensaje}, "desde": ahora})
        self._avisar(f"<b>Ha fallado una copia programada</b>\n{escapar(nombre)}: {escapar(mensaje[:500])}",
                     f"copia:{ident}:{int(ahora)}")

    # ── Copias guardadas ──────────────────────────────────────────────────────
    def ficheros(self, ident: str) -> list[dict]:
        """Copias guardadas de una programación (o ``carpetaPrevias``), la más reciente primero."""
        destino = self._destinoDe(ident)
        return [{"nombre": c.nombre, "tamano": c.tamano, "momento": _momentoDe(c.nombre)}
                for c in self._almacen(destino).listar(ident)]

    def rutaDescarga(self, ident: str, nombre: str) -> str:
        """Ruta en el servidor de una copia guardada en la carpeta.

        Raises:
            CopiaNoDisponible: Si no existe o está en S3.
        """
        if self._destinoDe(ident) != "carpeta":
            raise CopiaNoDisponible("Las copias de S3 se descargan desde el propio S3")
        try:
            return self._carpeta.ruta(ident, nombre)
        except ErrorAlmacen as error:
            raise CopiaNoDisponible(str(error)) from None

    def restaurar(self, ident: str, nombre: Any, contenedores: Any = None) -> dict[str, Any]:
        """Empieza a restaurar una copia guardada (ver restauracion.py).

        Args:
            ident: Programación.
            nombre: Fichero de la copia.
            contenedores: Solo estos contenedores; ``None`` = todos.
        """
        destino = self._destinoDe(ident)
        if contenedores is not None and (not isinstance(contenedores, list) or not contenedores
                                         or any(not isinstance(c, str) for c in contenedores)):
            raise SeleccionInvalida("'contenedores' debe ser una lista de nombres")
        if nombre not in {f["nombre"] for f in self.ficheros(ident)}:
            raise CopiaNoDisponible("Esa copia ya no existe")
        return self._restaurador.iniciar(self._almacen(destino), ident, nombre, contenedores)


def _momentoDe(nombre: str) -> float:
    """Epoch a partir de la fecha en UTC que lleva el nombre."""
    return datetime.strptime(nombre[-22:-7] + "+0000", "%Y%m%d-%H%M%S%z").timestamp()


def guardarPrevia(carpeta: AlmacenCarpeta, raizVisible: str,
                  ahora: Callable[[], float] = time.time) -> Callable[[Trabajo], str]:
    """Función que guarda la copia previa a una restauración en la carpeta del servidor.

    Args:
        carpeta: Almacén.
        raizVisible: Ruta de la carpeta tal y como la conoce el administrador.
        ahora: Reloj (inyectable en tests).
    """
    def guardar(trabajo: Trabajo) -> str:
        nombre = f"previa-{time.strftime('%Y%m%d-%H%M%S', time.gmtime(ahora()))}.tar.gz"
        try:
            carpeta.guardar(trabajo.ruta, carpetaPrevias, nombre, lambda _: None)
            conservarUltimas(carpeta, carpetaPrevias, previasConservadas)
        except ErrorAlmacen as error:
            raise ErrorCopia(f"No se pudo guardar el estado actual, así que no se ha tocado nada. {error}") from None
        return f"Lo que había antes está en {raizVisible}/{carpetaPrevias}/{nombre}"
    return guardar
