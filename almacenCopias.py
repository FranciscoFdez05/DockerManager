"""Dónde se guardan las copias programadas: una carpeta del servidor o un bucket S3.

La carpeta puede ser un NAS montado en el servidor. El cliente S3 firma las
peticiones a mano (AWS Signature v4) para no añadir boto3, que pesa más que el
resto de la aplicación junta; solo usa cinco operaciones, comunes a AWS, MinIO,
Backblaze B2, Cloudflare R2 y Wasabi.

Los dos almacenes tienen los mismos métodos (Strategy): quien los usa no sabe
cuál es. Cada programación guarda sus copias en su propia ``carpeta``.
"""

import hashlib
import hmac
import logging
import os
import re
import shutil
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Iterator, Protocol
from urllib.parse import quote, urlsplit

import requests

logger = logging.getLogger(__name__)

patronNombre = re.compile(r"[A-Za-z0-9_.-]{1,100}-\d{8}-\d{6}\.tar\.gz")
tamanoTrozo = 1024 * 1024
# S3 exige partes de 5 MB como mínimo y 10.000 como máximo. Cada parte pasa por memoria.
tamanoParte = 16 * 1024 * 1024
maxPartes = 10_000
esperaS3Segundos = (10, 120)
intentosS3 = 3

AlAvanzar = Callable[[int], None]  # recibe bytes; puede lanzar para cortar


class ErrorAlmacen(Exception):
    """Fallo del almacén, con un mensaje pensado para el administrador."""


@dataclass(frozen=True)
class CopiaGuardada:
    """Una copia dentro del almacén."""

    nombre: str
    tamano: int
    momento: float


class Almacen(Protocol):
    """Operaciones que necesita una copia programada."""

    def guardar(self, origen: str, carpeta: str, nombre: str, alAvanzar: AlAvanzar) -> None: ...
    def listar(self, carpeta: str) -> list[CopiaGuardada]: ...
    def borrar(self, carpeta: str, nombre: str) -> None: ...
    def descargar(self, carpeta: str, nombre: str, destino: str, alAvanzar: AlAvanzar) -> None: ...


def conservarUltimas(almacen: Almacen, carpeta: str, cuantas: int) -> list[str]:
    """Borra las copias más antiguas y deja ``cuantas``. Devuelve los nombres borrados."""
    sobran = almacen.listar(carpeta)[max(1, cuantas):]
    for copia in sobran:
        almacen.borrar(carpeta, copia.nombre)
    return [copia.nombre for copia in sobran]


def _ordenadas(copias: list[CopiaGuardada]) -> list[CopiaGuardada]:
    # Por la fecha del nombre (los 22 últimos caracteres) y no la del fichero,
    # que cambia al mover la carpeta de disco.
    return sorted(copias, key=lambda c: c.nombre[-22:], reverse=True)


def _abrirPrivado(ruta: str) -> Any:
    # 0600: la copia puede llevar contraseñas.
    marcas = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_BINARY", 0)
    return os.fdopen(os.open(ruta, marcas, 0o600), "wb")


class AlmacenCarpeta:
    """Copias en una carpeta del servidor.

    Args:
        raiz: Carpeta base; se crea si no existe.
        espacioLibreMinimo: Bytes que deben quedar libres después de guardar.
    """

    def __init__(self, raiz: str, espacioLibreMinimo: int = 0) -> None:
        self._raiz = os.path.abspath(raiz)
        self._espacioLibreMinimo = espacioLibreMinimo

    def ruta(self, carpeta: str, nombre: str) -> str:
        """Ruta de una copia.

        Raises:
            ErrorAlmacen: Si el nombre no es el de una copia o no existe.
        """
        ruta = os.path.join(self._raiz, carpeta, nombre)
        if not patronNombre.fullmatch(nombre) or not os.path.isfile(ruta):
            raise ErrorAlmacen(f"La copia {nombre} ya no existe")
        return ruta

    def guardar(self, origen: str, carpeta: str, nombre: str, alAvanzar: AlAvanzar) -> None:
        """Copia el fichero al almacén. Solo aparece con su nombre cuando está completo."""
        parcial = os.path.join(self._raiz, carpeta, nombre + ".parcial")
        try:
            os.makedirs(os.path.dirname(parcial), mode=0o700, exist_ok=True)
            if shutil.disk_usage(os.path.dirname(parcial)).free - os.path.getsize(origen) < self._espacioLibreMinimo:
                raise ErrorAlmacen(f"No queda espacio suficiente en {self._raiz}")
            try:
                with open(origen, "rb") as entrada, _abrirPrivado(parcial) as salida:
                    while trozo := entrada.read(tamanoTrozo):
                        alAvanzar(len(trozo))
                        salida.write(trozo)
                    salida.flush()
                    os.fsync(salida.fileno())
                os.replace(parcial, parcial.removesuffix(".parcial"))
            except BaseException:
                _borrarSiExiste(parcial)
                raise
        except OSError as error:
            raise ErrorAlmacen(f"No se pudo escribir en {self._raiz}: {error.strerror or error}") from None

    def listar(self, carpeta: str) -> list[CopiaGuardada]:
        """Copias de una carpeta, la más reciente primero."""
        try:
            with os.scandir(os.path.join(self._raiz, carpeta)) as entradas:
                return _ordenadas([CopiaGuardada(e.name, e.stat().st_size, e.stat().st_mtime) for e in entradas
                                   if e.is_file() and patronNombre.fullmatch(e.name)])
        except FileNotFoundError:
            return []
        except OSError as error:
            raise ErrorAlmacen(f"No se pudo leer {self._raiz}: {error.strerror or error}") from None

    def borrar(self, carpeta: str, nombre: str) -> None:
        """Borra una copia."""
        try:
            os.remove(self.ruta(carpeta, nombre))
        except OSError as error:
            raise ErrorAlmacen(f"No se pudo borrar {nombre}: {error.strerror or error}") from None

    def descargar(self, carpeta: str, nombre: str, destino: str, alAvanzar: AlAvanzar) -> None:
        """Copia una copia guardada a ``destino``."""
        try:
            with open(self.ruta(carpeta, nombre), "rb") as entrada, _abrirPrivado(destino) as salida:
                while trozo := entrada.read(tamanoTrozo):
                    alAvanzar(len(trozo))
                    salida.write(trozo)
        except OSError as error:
            raise ErrorAlmacen(f"No se pudo leer {nombre}: {error.strerror or error}") from None


def _borrarSiExiste(ruta: str) -> None:
    try:
        os.remove(ruta)
    except FileNotFoundError:
        pass


# ── S3 ────────────────────────────────────────────────────────────────────────
@dataclass(frozen=True)
class ConfigS3:
    """Conexión con un bucket.

    Attributes:
        endpoint: URL del servicio, sin el bucket: ``https://s3.eu-west-1.amazonaws.com``.
        prefijo: Carpeta dentro del bucket, sin barras en los extremos, o vacío.
    """

    endpoint: str
    region: str
    bucket: str
    prefijo: str
    claveAcceso: str
    claveSecreta: str


def firmar(config: ConfigS3, metodo: str, ruta: str, consulta: dict[str, str], cabeceras: dict[str, str],
           huellaCuerpo: str, momento: datetime) -> dict[str, str]:
    """Cabeceras de una petición firmada con AWS Signature v4.

    Args:
        config: Credenciales y región.
        metodo: Método HTTP.
        ruta: Ruta ya codificada.
        consulta: Parámetros de la URL, sin codificar.
        cabeceras: Cabeceras que se firman, además de las de la propia firma. Debe llevar ``host``.
        huellaCuerpo: SHA-256 del cuerpo en hexadecimal.
        momento: Hora de la petición, en UTC.
    """
    marca, dia = momento.strftime("%Y%m%dT%H%M%SZ"), momento.strftime("%Y%m%d")
    todas = {**{k.lower(): v.strip() for k, v in cabeceras.items()},
             "x-amz-content-sha256": huellaCuerpo, "x-amz-date": marca}
    firmadas = ";".join(sorted(todas))
    canonica = "\n".join([metodo, ruta, codificarConsulta(consulta),
                          *(f"{k}:{todas[k]}" for k in sorted(todas)), "", firmadas, huellaCuerpo])
    ambito = f"{dia}/{config.region}/s3/aws4_request"
    texto = "\n".join(["AWS4-HMAC-SHA256", marca, ambito, hashlib.sha256(canonica.encode()).hexdigest()])
    clave = ("AWS4" + config.claveSecreta).encode()
    for parte in (dia, config.region, "s3", "aws4_request"):
        clave = hmac.new(clave, parte.encode(), hashlib.sha256).digest()
    firma = hmac.new(clave, texto.encode(), hashlib.sha256).hexdigest()
    todas["authorization"] = (f"AWS4-HMAC-SHA256 Credential={config.claveAcceso}/{ambito},"
                              f"SignedHeaders={firmadas},Signature={firma}")
    return todas


def codificarConsulta(consulta: dict[str, str]) -> str:
    """Parámetros ordenados y codificados como exige la firma."""
    return "&".join(f"{quote(k, safe='-_.~')}={quote(v, safe='-_.~')}" for k, v in sorted(consulta.items()))


class AlmacenS3:
    """Copias en un bucket compatible con S3.

    Args:
        config: Conexión.
        sesion: Sesión HTTP (inyectable en tests).
        dormir: Espera entre reintentos (inyectable en tests).
    """

    def __init__(self, config: ConfigS3, sesion: requests.Session | None = None,
                 dormir: Callable[[float], None] = time.sleep) -> None:
        self._config = config
        self._sesion = sesion or requests.Session()
        # Sin proxies ni .netrc del entorno: una cabecera Authorization ajena rompería la firma.
        self._sesion.trust_env = False
        self._dormir = dormir

    def _clave(self, carpeta: str, nombre: str) -> str:
        return "/".join(p for p in (self._config.prefijo, carpeta, nombre) if p)

    def _pedir(self, metodo: str, clave: str = "", consulta: dict[str, str] | None = None, cuerpo: bytes = b"",
               enFlujo: bool = False) -> requests.Response:
        consulta = consulta or {}
        ruta = quote(f"/{self._config.bucket}/{clave}" if clave else f"/{self._config.bucket}", safe="/-_.~")
        base = urlsplit(self._config.endpoint)
        url = f"{base.scheme}://{base.netloc}{ruta}" + (f"?{codificarConsulta(consulta)}" if consulta else "")
        ultimo = ""
        for intento in range(intentosS3):
            if intento:
                self._dormir(2 ** intento)
            cabeceras = firmar(self._config, metodo, ruta, consulta, {"host": base.netloc},
                               hashlib.sha256(cuerpo).hexdigest(), datetime.now(timezone.utc))
            try:
                respuesta = self._sesion.request(metodo, url, data=cuerpo or None, headers=cabeceras, stream=enFlujo,
                                                 timeout=esperaS3Segundos, allow_redirects=False)
            except requests.RequestException as error:
                ultimo = f"no se pudo conectar con {base.netloc} ({type(error).__name__})"
                continue
            if respuesta.status_code < 300:
                return respuesta
            ultimo = _errorS3(respuesta)
            respuesta.close()
            if respuesta.status_code < 500 and respuesta.status_code != 429:
                break
        raise ErrorAlmacen(f"S3: {ultimo}")

    def guardar(self, origen: str, carpeta: str, nombre: str, alAvanzar: AlAvanzar) -> None:
        """Sube el fichero. S3 no lo enseña hasta que está completo."""
        clave, tamano = self._clave(carpeta, nombre), os.path.getsize(origen)
        with open(origen, "rb") as entrada:
            if tamano <= tamanoParte:
                alAvanzar(tamano)
                self._pedir("PUT", clave, cuerpo=entrada.read()).close()
                return
            self._subirPorPartes(clave, entrada, max(tamanoParte, -(-tamano // maxPartes)), alAvanzar)

    def _subirPorPartes(self, clave: str, entrada: Any, porParte: int, alAvanzar: AlAvanzar) -> None:
        subida = _texto(self._pedir("POST", clave, {"uploads": ""}).content, "UploadId")
        try:
            etiquetas = []
            while trozo := entrada.read(porParte):
                alAvanzar(len(trozo))
                numero = len(etiquetas) + 1
                with self._pedir("PUT", clave, {"partNumber": str(numero), "uploadId": subida}, trozo) as respuesta:
                    etiquetas.append((numero, respuesta.headers.get("ETag", "")))
            raiz = ET.Element("CompleteMultipartUpload")
            for numero, etiqueta in etiquetas:
                parte = ET.SubElement(raiz, "Part")
                ET.SubElement(parte, "PartNumber").text = str(numero)
                ET.SubElement(parte, "ETag").text = etiqueta
            final = self._pedir("POST", clave, {"uploadId": subida}, ET.tostring(raiz)).content
            # S3 puede responder 200 y meter el error en el cuerpo.
            if b"<Error" in final:
                raise ErrorAlmacen(f"S3: no se pudo cerrar la subida ({_texto(final, 'Code')})")
        except BaseException:
            # Las partes sueltas ocupan (y se cobran) hasta que se cancela la subida.
            try:
                self._pedir("DELETE", clave, {"uploadId": subida}).close()
            except ErrorAlmacen as error:
                logger.warning("No se pudo cancelar la subida a medias de %s: %s", clave, error)
            raise

    def listar(self, carpeta: str) -> list[CopiaGuardada]:
        """Copias de una carpeta, la más reciente primero."""
        prefijo, copias = self._clave(carpeta, "") + "/", []
        consulta = {"list-type": "2", "prefix": prefijo}
        while True:
            raiz = _xml(self._pedir("GET", consulta=consulta).content)
            for objeto in _hijos(raiz, "Contents"):
                nombre = _campo(objeto, "Key").removeprefix(prefijo)
                if patronNombre.fullmatch(nombre):
                    fecha = datetime.fromisoformat(_campo(objeto, "LastModified").replace("Z", "+00:00"))
                    copias.append(CopiaGuardada(nombre, int(_campo(objeto, "Size") or 0), fecha.timestamp()))
            siguiente = _campo(raiz, "NextContinuationToken")
            if _campo(raiz, "IsTruncated") != "true" or not siguiente:
                return _ordenadas(copias)
            consulta["continuation-token"] = siguiente

    def borrar(self, carpeta: str, nombre: str) -> None:
        """Borra una copia."""
        self._pedir("DELETE", self._clave(carpeta, nombre)).close()

    def descargar(self, carpeta: str, nombre: str, destino: str, alAvanzar: AlAvanzar) -> None:
        """Descarga una copia a ``destino``."""
        try:
            with self._pedir("GET", self._clave(carpeta, nombre), enFlujo=True) as respuesta, \
                    _abrirPrivado(destino) as salida:
                for trozo in _trozos(respuesta):
                    alAvanzar(len(trozo))
                    salida.write(trozo)
                esperado = respuesta.headers.get("Content-Length")
                if esperado and salida.tell() != int(esperado):
                    raise ErrorAlmacen("S3: la descarga se cortó antes de terminar")
        except (requests.RequestException, OSError) as error:
            raise ErrorAlmacen(f"S3: la descarga se cortó ({type(error).__name__})") from None

    def comprobar(self) -> None:
        """Escribe, lista y borra un objeto de prueba.

        Raises:
            ErrorAlmacen: Si falta algún permiso o la conexión no es válida.
        """
        clave = self._clave("", "dockermanager-prueba.txt")
        self._pedir("PUT", clave, cuerpo=b"prueba").close()
        self._pedir("GET", consulta={"list-type": "2", "prefix": clave, "max-keys": "1"}).close()
        self._pedir("DELETE", clave).close()


def _trozos(respuesta: requests.Response) -> Iterator[bytes]:
    # raw y no iter_content: con Content-Encoding, requests descomprimiría el .gz.
    while trozo := respuesta.raw.read(tamanoTrozo, decode_content=False):
        yield trozo


def _errorS3(respuesta: requests.Response) -> str:
    codigo = _texto(respuesta.content[:65536], "Code")
    explicaciones = {
        "AccessDenied": "las credenciales no tienen permiso en el bucket",
        "InvalidAccessKeyId": "la clave de acceso no existe",
        "SignatureDoesNotMatch": "la clave secreta no es correcta (o la región no es la del bucket)",
        "NoSuchBucket": "el bucket no existe",
        "NoSuchKey": "la copia ya no existe",
        "RequestTimeTooSkewed": "la hora del servidor no es correcta",
    }
    return explicaciones.get(codigo, f"respondió {respuesta.status_code} {codigo}".strip())


def _xml(contenido: bytes) -> ET.Element:
    try:
        return ET.fromstring(contenido)
    except ET.ParseError:
        raise ErrorAlmacen("S3: la respuesta no es la de un servicio S3. Revisa el endpoint") from None


def _hijos(raiz: ET.Element, nombre: str) -> list[ET.Element]:
    # Cada proveedor pone (o no) su espacio de nombres: se mira solo el nombre local.
    return [hijo for hijo in raiz if hijo.tag.rpartition("}")[2] == nombre]


def _campo(raiz: ET.Element, nombre: str) -> str:
    hijos = _hijos(raiz, nombre)
    return (hijos[0].text or "") if hijos else ""


def _texto(contenido: bytes, nombre: str) -> str:
    """Un campo de primer nivel de una respuesta XML, o vacío si no es XML."""
    try:
        return _campo(ET.fromstring(contenido), nombre)
    except ET.ParseError:
        return ""
