"""HTTPS de la red local, con un Caddy propio delante que termina el TLS.

Misma arquitectura que httpWebServer y PorfolioManager: cada proyecto tiene SU
Caddy, con su CA interna y su certificado, y esta aplicación lo gobierna desde
Ajustes > HTTPS.

**Por qué no lo hace uvicorn.** Lee el certificado al arrancar, así que
activar el HTTPS desde la interfaz obligaría a reiniciar el contenedor. Además,
generar los certificados a mano trae detrás renovarlos, reemitirlos cuando
cambia una IP y mantener una CA propia. Caddy hace las tres cosas solo: emite
con su CA interna (`tls internal`) y renueva el certificado antes de que
caduque, sin que nadie toque nada.

**Por qué no se arranca Caddy desde aquí.** Esta app ya tiene el socket de
Docker, pero levantar su propio proxy con él mezclaría la gestión de los
contenedores del usuario con la de la puerta de entrada de la app. Caddy está
**siempre levantado** (docker-compose.yml) y este módulo lo *reconfigura en
caliente* por su API de admin, que vive en la red interna de Compose y no se
publica al host.

**Dos puertos.** El HTTP (3080 de fábrica) sirve SIEMPRE en claro, también con
el HTTPS activo: un certificado que deja de valer no deja a nadie fuera. El
HTTPS (3443) va aparte. Los dos se pueden elegir en el panel; se guardan en
`<DATA_DIR>/tls/estado.json` y los publican docker-up.sh y docker-update.sh,
porque Docker solo abre puertos al crear el contenedor.

**Activar son dos pasos**, y emitir y encender no pueden ser el mismo:

    1. Emitir   POST /load (claro + página de prueba en el puerto HTTPS) -> caddy:2019
                Caddy emite el certificado y crea la CA; se descarga e instala
                en cada aparato, y se comprueba desde él con la página de prueba.
    2. Activar  POST /load -> el puerto HTTPS sirve la aplicación.

Patrones: `ClienteCaddy` es un Adapter de la API de admin (único punto de E/S
con el proxy, sustituible en los tests), `AlmacenEstado` un Repository del
estado en disco, y `ServicioTls` recibe ambos por inyección de dependencias.
"""

from __future__ import annotations

import hashlib
import http.client
import ipaddress
import json
import logging
import os
import re
import socket
import ssl
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

# Corto a propósito: Caddy está a un salto de red y estas llamadas ocurren
# dentro de una petición del navegador. Si no contesta en unos segundos no está
# lento, está roto.
timeoutAdmin = 10
timeoutPrueba = 5

# Identificador fijo que Caddy da a su CA interna.
caInterna = "local"

puertoHttpPorDefecto = 3080
puertoHttpsPorDefecto = 3443
# Por debajo de 1024 el contenedor necesitaría privilegios para escuchar.
puertoMin = 1024
puertoMax = 65535

# Una lista más larga suele ser un error de pegado, no una necesidad: cada
# nombre es una entrada más en el certificado.
maxNombres = 20

# Los dos contenedores arrancan a la vez y depends_on no espera a que Caddy
# escuche. 10 x 2 s cubre de sobra esa ventana sin retrasar nada (va en un hilo).
reintentosArranque = 10
esperaReintento = 2

# Caddy emite durante la carga de la configuración; el margen es para la
# primera vez, que además tiene que generar la raíz y la intermedia.
intentosCa = 8
esperaCa = 1

_estadoPorDefecto: dict[str, Any] = {
    "activado": False,
    "nombres": [],
    "actualizado": None,
    "puertoHttp": None,
    "puertoHttps": None,
}


# ── Excepciones del dominio ───────────────────────────────────────────────────

class ErrorTls(Exception):
    """Fallo de una operación de HTTPS que se puede contar al administrador."""

    def __init__(self, mensaje: str) -> None:
        super().__init__(mensaje)
        self.mensaje = mensaje


class ErrorValidacion(ErrorTls):
    """Datos que el administrador puede corregir (nombres, puertos)."""


class ErrorConflicto(ErrorTls):
    """La operación no tiene sentido en el estado actual (sin Caddy, sin certificado...)."""


class ErrorCaddy(ErrorTls):
    """El proxy no acepta la configuración o no responde."""


# ── Configuración ─────────────────────────────────────────────────────────────

def puertoValido(valor: Any) -> int | None:
    """El puerto como entero si está en rango, o None.

    Args:
        valor: Lo que haya en el JSON, en el entorno o en la petición.

    Returns:
        El puerto, o None si no es un entero entre puertoMin y puertoMax.

    Example:
        >>> puertoValido("3443"), puertoValido(80), puertoValido(True)
        (3443, None, None)
    """
    # bool es subclase de int: True no puede colarse como puerto 1.
    if isinstance(valor, bool):
        return None
    try:
        puerto = int(str(valor).strip())
    except (TypeError, ValueError):
        return None
    return puerto if puertoMin <= puerto <= puertoMax else None


@dataclass(frozen=True)
class ConfigTls:
    """Lo que el módulo necesita saber del despliegue. Se construye una vez.

    Attributes:
        dataDir: Directorio de datos; el estado vive en `<dataDir>/tls`.
        adminUrl: URL de la API de admin de Caddy. Vacía = no hay Caddy
            (ejecución sin Docker) y el panel queda en modo informativo.
        upstreamHost: Nombre de la app en la red de Compose, a donde reenvía Caddy.
        puertoHttp: Puerto HTTP publicado ahora (y en el que escucha la app,
            cada una en su contenedor).
        puertoHttps: Puerto HTTPS publicado ahora.
        lanIps: IPs del servidor en la LAN, calculadas en el host.
        httpsBloqueado: HTTPS_ENABLED=false, la salida de emergencia.
    """

    dataDir: str
    adminUrl: str = ""
    upstreamHost: str = "dockermanager"
    puertoHttp: int = puertoHttpPorDefecto
    puertoHttps: int = puertoHttpsPorDefecto
    lanIps: tuple[str, ...] = ()
    httpsBloqueado: bool = False

    @classmethod
    def desdeConfig(cls, cfg: Any) -> "ConfigTls":
        """Construye la configuración a partir del módulo ``config``.

        Args:
            cfg: Módulo ``config`` (o un objeto con los mismos atributos).

        Returns:
            La configuración del despliegue actual.
        """
        return cls(
            dataDir=cfg.DATA_DIR,
            adminUrl=cfg.caddyAdminUrl,
            upstreamHost=cfg.caddyUpstreamHost,
            puertoHttp=cfg.PORT,
            puertoHttps=cfg.httpsPort,
            lanIps=tuple(cfg.hostLanIps),
            httpsBloqueado=cfg.httpsBloqueado,
        )


# ── Estado en disco (Repository) ──────────────────────────────────────────────

class AlmacenEstado:
    """Lee y escribe `<dataDir>/tls/estado.json`.

    Vive en el volumen de datos y no en config.ini ni en .env: el primero se
    monta en solo lectura y el segundo ni siquiera está dentro del contenedor.
    Lo leen también docker-up.sh y docker-update.sh para saber qué puertos
    publicar, así que el formato (una clave por línea) es parte del contrato.

    Args:
        dataDir: Directorio de datos de la aplicación.
    """

    def __init__(self, dataDir: str) -> None:
        self.directorio = Path(dataDir) / "tls"
        self.fichero = self.directorio / "estado.json"

    def leer(self) -> dict[str, Any]:
        """Estado guardado, o los valores por defecto si no hay fichero.

        Nunca lanza: un JSON corrupto no puede tumbar la aplicación. Uno
        ilegible se trata como «HTTPS desactivado», que es lo que siempre
        funciona.

        Returns:
            Diccionario con activado, nombres, actualizado, puertoHttp y puertoHttps.
        """
        try:
            datos = json.loads(self.fichero.read_text("utf-8"))
        except FileNotFoundError:
            return dict(_estadoPorDefecto)
        except (OSError, ValueError) as error:
            logger.warning("[tls] estado.json ilegible (%s); se asume HTTPS desactivado", error)
            return dict(_estadoPorDefecto)
        if not isinstance(datos, dict):
            return dict(_estadoPorDefecto)
        return {
            "activado": bool(datos.get("activado")),
            "nombres": normalizarNombres(datos.get("nombres") or []),
            "actualizado": datos.get("actualizado"),
            # Un valor raro (editado a mano) se ignora: vale el puerto publicado.
            "puertoHttp": puertoValido(datos.get("puertoHttp")),
            "puertoHttps": puertoValido(datos.get("puertoHttps")),
        }

    def guardar(self, **cambios: Any) -> dict[str, Any]:
        """Mezcla `cambios` con lo guardado y lo escribe de forma atómica.

        Args:
            **cambios: Claves del estado a sustituir.

        Returns:
            El estado tal como ha quedado escrito.

        Raises:
            OSError: Si no se puede escribir en el directorio de datos.
        """
        estado = {
            **self.leer(),
            **cambios,
            "actualizado": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        self._asegurarDirectorio()
        # Temporal + rename en el mismo directorio: quien lea el fichero (otra
        # petición o los scripts del host) nunca ve un JSON a medio escribir.
        descriptor, temporal = tempfile.mkstemp(dir=self.directorio, prefix=".estado-")
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as fichero:
                json.dump(estado, fichero, indent=2)
            os.replace(temporal, self.fichero)
        except OSError:
            try:
                os.remove(temporal)
            except OSError:
                logger.debug("[tls] No se pudo borrar el temporal %s", temporal)
            raise
        return estado

    def _asegurarDirectorio(self) -> None:
        self.directorio.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.directorio, 0o700)
        except OSError:
            # En Windows (tests) chmod no aplica; no impide guardar.
            logger.debug("[tls] No se pudieron fijar los permisos de %s", self.directorio)


# ── Nombres ───────────────────────────────────────────────────────────────────

# Etiquetas de un nombre de host (letras, dígitos, guion; el guion bajo se
# admite porque hay nombres de LAN que lo usan), con un comodín opcional delante.
_reNombreHost = re.compile(
    r"^(\*\.)?(?=.{1,253}$)[a-z0-9_](?:[a-z0-9_-]{0,61}[a-z0-9_])?"
    r"(?:\.[a-z0-9_](?:[a-z0-9_-]{0,61}[a-z0-9_])?)*$"
)


def _esIp(nombre: str) -> bool:
    try:
        ipaddress.ip_address(nombre)
        return True
    except ValueError:
        return False


def _esNombreValido(nombre: str) -> bool:
    return bool(nombre) and (_esIp(nombre) or bool(_reNombreHost.match(nombre)))


def normalizarNombres(nombres: Any) -> list[str]:
    """Limpia una lista de nombres y quita duplicados.

    Se acepta que peguen una URL entera, que es lo que el administrador tiene
    en la barra del navegador. Lo que no es un nombre o una IP válidos se
    descarta: el nombre acaba escrito tal cual en el Caddyfile, y un salto de
    línea, una llave o un «#» cambiarían lo que Caddy interpreta.

    Args:
        nombres: Iterable de cadenas, o una cadena separada por espacios o comas.

    Returns:
        Nombres en minúsculas, sin esquema, ruta ni puerto, únicos y válidos.

    Example:
        >>> normalizarNombres(["https://192.168.1.50:3443/", "Servidor.LAN", "a b"])
        ['192.168.1.50', 'servidor.lan']
    """
    if isinstance(nombres, str):
        nombres = nombres.replace(",", " ").split()
    limpios: list[str] = []
    for bruto in nombres or []:
        nombre = str(bruto).strip().lower()
        for prefijo in ("https://", "http://"):
            if nombre.startswith(prefijo):
                nombre = nombre[len(prefijo):]
        nombre = nombre.split("/")[0]
        if nombre.startswith("["):                       # [IPv6]:puerto
            nombre = nombre[1:].split("]")[0]
        elif nombre.count(":") == 1:                     # con un solo ":" no es IPv6
            nombre = nombre.split(":")[0]
        nombre = nombre.rstrip(".")
        if _esNombreValido(nombre) and nombre not in limpios:
            limpios.append(nombre)
    return limpios


def conLocalhost(nombres: list[str]) -> list[str]:
    """La lista del administrador más localhost y 127.0.0.1, que van SIEMPRE.

    Por localhost entran las comprobaciones del propio servidor; no añaden
    riesgo porque solo valen desde el propio host.

    Args:
        nombres: Nombres ya normalizados.

    Returns:
        Copia de la lista con los dos nombres locales al final si faltaban.
    """
    efectivos = list(nombres)
    for fijo in ("localhost", "127.0.0.1"):
        if fijo not in efectivos:
            efectivos.append(fijo)
    return efectivos


def _comodinCubre(patron: str, nombre: str) -> bool:
    # "*.casa.lan" cubre "nas.casa.lan" pero no "casa.lan" ni "a.b.casa.lan":
    # es la regla de los navegadores, un comodín vale para UNA etiqueta.
    if not patron.startswith("*.") or _esIp(nombre):
        return False
    resto = nombre.split(".", 1)
    return len(resto) == 2 and resto[1] == patron[2:]


def cubre(nombres: list[str], nombre: str) -> bool:
    """True si un certificado emitido para `nombres` sirve a quien entra por `nombre`.

    Args:
        nombres: Nombres del certificado.
        nombre: Dirección por la que se entra (con o sin puerto).

    Returns:
        True si está cubierto. Sin nombre que comprobar devuelve True: no hay
        nada que objetar.

    Example:
        >>> cubre(["*.casa.lan"], "nas.casa.lan:3443")
        True
    """
    objetivo = normalizarNombres([nombre])
    if not objetivo:
        return True
    efectivos = conLocalhost(normalizarNombres(nombres))
    return objetivo[0] in efectivos or any(_comodinCubre(p, objetivo[0]) for p in efectivos)


def hostSinPuerto(host: str | None) -> str:
    """Quita el puerto (y los corchetes de IPv6) de una cabecera Host.

    Args:
        host: Valor de la cabecera Host.

    Returns:
        El host sin puerto; cadena vacía si no hay cabecera.

    Example:
        >>> hostSinPuerto("[fe80::1]:3080"), hostSinPuerto("192.168.1.5:3080")
        ('fe80::1', '192.168.1.5')
    """
    host = (host or "").strip()
    if host.startswith("["):
        return host[1:].split("]")[0]
    return host.rsplit(":", 1)[0] if host.count(":") == 1 else host


def origenHttps(host: str, puerto: int) -> str:
    """Origen https://host:puerto, con corchetes si el host es una IPv6.

    Example:
        >>> origenHttps("fe80::1", 3443)
        'https://[fe80::1]:3443'
    """
    return f"https://[{host}]:{puerto}" if ":" in host else f"https://{host}:{puerto}"


def nombrePorDefecto(nombres: list[str], lanIps: tuple[str, ...] = ()) -> str | None:
    """Nombre cuyo certificado se entrega cuando el cliente no dice cuál quiere.

    Quien entra por IP no manda SNI (el estándar lo prohíbe para IPs) y Caddy
    buscaría el certificado por la IP local de la conexión, que dentro de
    Docker es la del contenedor (172.x): cortaría el handshake. Se prefiere la
    IP de la LAN, luego la primera IP y, si no hay ninguna, el primer nombre.

    Args:
        nombres: Nombres ya normalizados.
        lanIps: IPs del servidor en la LAN.

    Returns:
        El nombre elegido, o None si la lista está vacía.

    Example:
        >>> nombrePorDefecto(["nas.casa", "192.168.1.50"])
        '192.168.1.50'
    """
    if not nombres:
        return None
    for ip in lanIps:
        if ip in nombres:
            return ip
    for nombre in nombres:
        if _esIp(nombre):
            return nombre
    return next((n for n in nombres if not n.startswith("*.")), nombres[0])


# ── Configuración de Caddy ────────────────────────────────────────────────────

# Va dentro de un token entrecomillado del Caddyfile: ni comillas dobles ni
# llaves (Caddy las tomaría por placeholders).
paginaPrueba = (
    "<!doctype html><html lang='es'><head><meta charset='utf-8'>"
    "<meta name='viewport' content='width=device-width,initial-scale=1'>"
    "<title>El certificado funciona</title></head>"
    "<body style='font-family:system-ui,sans-serif;max-width:32em;margin:12vh auto;"
    "padding:0 1.5em;line-height:1.6;color:#1a1a1a;background:#fff'>"
    "<h1 style='font-size:1.35em'>El certificado funciona en este aparato</h1>"
    "<p>Est&aacute;s viendo esta p&aacute;gina cifrada y sin ning&uacute;n aviso del "
    "navegador, as&iacute; que la autoridad de DockerManager est&aacute; "
    "instalada y es de confianza aqu&iacute;.</p>"
    "<p>Cierra esta pesta&ntilde;a y activa el HTTPS con tranquilidad: es el mismo "
    "certificado.</p></body></html>"
)


def _bloqueGlobal(nombres: list[str] | None, porDefecto: str | None) -> str:
    """Bloque global del Caddyfile.

    - admin en :2019 dentro de la red de Compose, con orígenes limitados.
    - Con TLS: `disable_redirects` (el redirector escucharía en el 80, que no se
      publica), `skip_install_trust` (la CA se instala en los aparatos, no en el
      contenedor) y `default_sni`/`fallback_sni` para quien entra por IP.
    - Sin TLS: `auto_https off`, o Caddy intentaría gestionar certificados.
    """
    bloque = "{\n\tadmin :2019 {\n\t\torigins caddy:2019 localhost:2019 127.0.0.1:2019\n\t}\n"
    if not nombres:
        return bloque + "\tauto_https off\n}\n\n"
    bloque += "\tauto_https disable_redirects\n\tskip_install_trust\n"
    if porDefecto:
        bloque += f"\tdefault_sni {porDefecto}\n\tfallback_sni {porDefecto}\n"
    return bloque + "}\n\n"


def _proxy(upstream: str, puertoApp: int) -> str:
    # Sin `encode` y sin timeouts en el transporte, a propósito: la app ya
    # comprime con GZipMiddleware, y los WebSockets de logs, estadísticas y
    # terminal viven lo que dure la pestaña abierta. Caddy reenvía tal cual el
    # Host original, que es con lo que se compara el Origin de esos WebSockets.
    return f"\treverse_proxy {upstream}:{puertoApp}\n"


def construirCaddyfile(
    nombres: list[str],
    puertoHttp: int,
    puertoHttps: int,
    upstream: str,
    modo: str = "claro",
    lanIps: tuple[str, ...] = (),
) -> str:
    """Configuración completa de Caddy para el modo pedido.

    Se genera Caddyfile y no el JSON nativo porque la API de admin sabe
    adaptarlo y esto se puede leer. El puerto HTTP sigue SIEMPRE en claro, con
    `http://` explícito para que el HTTPS automático no lo toque. La app
    escucha en el mismo puerto que el HTTP, cada uno en su contenedor.

    Args:
        nombres: Nombres del certificado, ya normalizados.
        puertoHttp: Puerto en claro.
        puertoHttps: Puerto cifrado.
        upstream: Host de la app en la red de Compose.
        modo: "claro" (solo HTTP), "prueba" (HTTPS sirve solo la página de
            prueba, para emitir el certificado y comprobarlo antes de activar)
            o "activo" (HTTPS sirve la aplicación).
        lanIps: IPs de la LAN, para elegir el nombre por defecto.

    Returns:
        El Caddyfile como texto.

    Raises:
        ValueError: Si el modo no es uno de los tres.
    """
    if modo not in ("claro", "prueba", "activo"):
        raise ValueError(f"Modo de Caddy desconocido: {modo}")
    proxy = _proxy(upstream, puertoHttp)
    if modo == "claro" or not nombres:
        # Sin nombres no hay certificado posible: mejor accesible en claro que
        # un proxy que rechaza todo y deja al administrador fuera.
        return _bloqueGlobal(None, None) + f":{puertoHttp} {{\n{proxy}}}\n"

    sitios = ", ".join(f"https://{nombre}:{puertoHttps}" for nombre in conLocalhost(nombres))
    claro = f"http://:{puertoHttp} {{\n{proxy}}}\n\n"
    if modo == "activo":
        cifrado = f"{sitios} {{\n\ttls internal\n{proxy}}}\n"
    else:
        # El Access-Control-Allow-Origin deja al panel leer la respuesta con
        # fetch y distinguir «este aparato no se fía» de «no llega»; lo que
        # expone es una frase fija. No hace reverse_proxy a nada.
        cifrado = (
            f"{sitios} {{\n"
            "\ttls internal\n"
            '\theader Content-Type "text/html; charset=utf-8"\n'
            '\theader Access-Control-Allow-Origin "*"\n'
            '\theader Cache-Control "no-store"\n'
            f'\trespond "{paginaPrueba}" 200\n'
            "}\n"
        )
    return _bloqueGlobal(nombres, nombrePorDefecto(nombres, lanIps)) + claro + cifrado


# ── API de admin de Caddy (Adapter) ───────────────────────────────────────────

class ClienteCaddy:
    """Habla con la API de admin de Caddy. Único punto de E/S con el proxy.

    Args:
        adminUrl: URL base de la API de admin (http://caddy:2019).
        timeout: Segundos como mucho por petición.
    """

    def __init__(self, adminUrl: str, timeout: float = timeoutAdmin) -> None:
        self.adminUrl = adminUrl.rstrip("/")
        self.timeout = timeout

    def _pedir(self, ruta: str, datos: bytes | None = None, tipo: str | None = None) -> bytes:
        peticion = urllib.request.Request(f"{self.adminUrl}{ruta}", data=datos)
        if tipo:
            peticion.add_header("Content-Type", tipo)
        with urllib.request.urlopen(peticion, timeout=self.timeout) as respuesta:
            return respuesta.read()

    def cargar(self, caddyfile: str) -> None:
        """Sustituye la configuración en marcha.

        Caddy valida antes de aplicar: si no es válida responde 400 y no toca la
        configuración en marcha, así que nadie se queda sin conexión.

        Args:
            caddyfile: Configuración completa en formato Caddyfile.

        Raises:
            ErrorCaddy: Si el proxy la rechaza o no responde.
        """
        try:
            self._pedir("/load", caddyfile.encode("utf-8"), "text/caddyfile")
        except urllib.error.HTTPError as error:
            detalle = error.read().decode("utf-8", "replace").strip()[:400]
            raise ErrorCaddy(f"Caddy rechazó la configuración ({error.code}): {detalle}") from error
        except OSError as error:
            raise ErrorCaddy(
                f"No se puede hablar con el proxy en {self.adminUrl}: {error}. "
                "Comprueba que el contenedor dockermanager-caddy está en marcha."
            ) from error

    def raizCa(self) -> str:
        """Certificado raíz de la CA interna, en PEM.

        Se pide por la API y no leyendo el volumen de Caddy, que es de otro
        contenedor y no hace falta montar aquí.

        Returns:
            El certificado raíz en PEM.

        Raises:
            ErrorCaddy: Si el proxy no responde o aún no ha generado la CA.
        """
        try:
            datos = json.loads(self._pedir(f"/pki/ca/{caInterna}"))
        except urllib.error.HTTPError as error:
            raise ErrorCaddy(
                f"El proxy no ha devuelto la CA ({error.code}): se genera al emitir el primer certificado."
            ) from error
        except (OSError, ValueError) as error:
            raise ErrorCaddy(f"No se puede hablar con el proxy en {self.adminUrl}: {error}") from error
        raiz = datos.get("root_certificate", "") if isinstance(datos, dict) else ""
        if not raiz.strip():
            raise ErrorCaddy("El proxy responde pero aún no ha generado su CA: emite el certificado primero.")
        return raiz

    def configuracion(self) -> bytes:
        """La configuración cargada, en el JSON nativo de Caddy.

        Returns:
            El JSON tal como lo devuelve Caddy.

        Raises:
            ErrorCaddy: Si el proxy no responde.
        """
        try:
            return self._pedir("/config/")
        except OSError as error:
            raise ErrorCaddy(f"No se puede hablar con el proxy en {self.adminUrl}: {error}") from error

    def disponible(self) -> bool:
        """True si la API de admin contesta."""
        try:
            self.configuracion()
            return True
        except ErrorCaddy:
            return False


# ── Comprobaciones TLS de bajo nivel ──────────────────────────────────────────

def huellaSha256(pem: str) -> str:
    """Huella SHA-256 de un certificado PEM, en el formato que enseñan los sistemas.

    Sirve para comprobar en el móvil que el certificado instalado es este y no
    otro: iOS, Android y Windows la muestran igual, en hexadecimal.

    Args:
        pem: Certificado en PEM.

    Returns:
        La huella en hexadecimal y mayúsculas.
    """
    der = ssl.PEM_cert_to_DER_cert(pem)
    return hashlib.sha256(der).hexdigest().upper()


def _resumenCertificado(cert: dict[str, Any]) -> dict[str, Any]:
    """Qué cubre y hasta cuándo, de un certificado ya validado (formato de getpeercert)."""
    nombres = [v for clave, v in cert.get("subjectAltName", ()) if clave in ("DNS", "IP Address")]
    caduca, horas = None, None
    bruto = cert.get("notAfter")
    if bruto:
        try:
            fin = ssl.cert_time_to_seconds(bruto)
        except ValueError:
            fin = None
        if fin is not None:
            caduca = datetime.fromtimestamp(fin, timezone.utc).isoformat(timespec="minutes")
            # En horas y no en días: los certificados de la CA interna de Caddy
            # duran 12 h y se renuevan solos. En días saldría siempre «0» y
            # parecería que está a punto de caducar.
            horas = int((fin - time.time()) // 3600)
    return {"cubre": nombres, "caduca": caduca, "horas": horas}


def probarNombre(host: str, puerto: int, raizPem: str, nombre: str,
                 timeout: float = timeoutPrueba) -> dict[str, Any]:
    """Handshake real contra el proxy pidiendo `nombre`, como lo haría el navegador.

    Se conecta al proxy por su nombre en la red de Compose: los nombres del
    certificado valen desde fuera y dentro del contenedor no tienen por qué
    resolver. Se valida contra `raizPem`, la misma CA que se descarga.

    Args:
        host: Dónde escucha Caddy, visto desde la app.
        puerto: Puerto HTTPS.
        raizPem: CA raíz en PEM.
        nombre: Nombre que se presenta (SNI y comprobación del certificado).
        timeout: Segundos como mucho para conectar y negociar.

    Returns:
        nombre, ok, error, cubre, caduca y horas.
    """
    salida: dict[str, Any] = {"nombre": nombre, "ok": False, "error": None,
                              "cubre": [], "caduca": None, "horas": None}
    try:
        contexto = ssl.create_default_context(cadata=raizPem)
    except ssl.SSLError as error:
        salida["error"] = f"La CA del proxy no es un certificado legible: {error}"
        return salida
    try:
        with socket.create_connection((host, puerto), timeout=timeout) as bruto:
            with contexto.wrap_socket(bruto, server_hostname=nombre) as seguro:
                salida.update(_resumenCertificado(seguro.getpeercert() or {}))
                salida["ok"] = True
    except ssl.SSLCertVerificationError as error:
        salida["error"] = f"El certificado no vale para este nombre: {error.verify_message or error.reason}"
    except ssl.SSLError as error:
        salida["error"] = f"El proxy no ha levantado el TLS: {error.reason or error}"
    except OSError as error:
        salida["error"] = f"No se puede conectar con el proxy: {error}"
    return salida


def probarAplicacionPorHttps(host: str, puerto: int, raizPem: str,
                             timeout: float = timeoutPrueba) -> dict[str, Any]:
    """Pide /api/health por el puerto HTTPS y comprueba que contesta ESTA aplicación.

    Se presenta como localhost, que va siempre en el certificado.

    Args:
        host: Dónde escucha Caddy, visto desde la app.
        puerto: Puerto HTTPS.
        raizPem: CA raíz en PEM.
        timeout: Segundos como mucho para conectar y para la respuesta.

    Returns:
        escucha, llegaALaApp, version y error.
    """
    salida: dict[str, Any] = {"escucha": False, "llegaALaApp": False, "version": None, "error": None}
    try:
        contexto = ssl.create_default_context(cadata=raizPem)
        bruto = socket.create_connection((host, puerto), timeout=timeout)
    except (OSError, ssl.SSLError) as error:
        salida["error"] = str(error) or error.__class__.__name__
        return salida

    salida["escucha"] = True
    conexion = http.client.HTTPConnection("localhost", puerto, timeout=timeout)
    try:
        conexion.sock = contexto.wrap_socket(bruto, server_hostname="localhost")
        conexion.request("GET", "/api/health", headers={"Host": f"localhost:{puerto}"})
        cuerpo = conexion.getresponse().read(4096)
        try:
            datos = json.loads(cuerpo)
        except ValueError:
            datos = None
        # "version" solo la manda /api/health de esta app: un 200 de la página
        # de prueba (o de cualquier otra cosa) no cuenta.
        if isinstance(datos, dict) and "version" in datos:
            salida["llegaALaApp"] = True
            salida["version"] = datos["version"]
    except ssl.SSLError as error:
        salida["error"] = f"Escucha, pero el TLS no levanta: {error.reason or error}"
    except (OSError, http.client.HTTPException) as error:
        salida["error"] = f"Escucha, pero no responde como la aplicación: {error.__class__.__name__}"
    finally:
        conexion.close()
        bruto.close()
    return salida


# ── Servicio ──────────────────────────────────────────────────────────────────

class ServicioTls:
    """Operaciones del panel de HTTPS. Sin FastAPI: lo que llega son datos planos.

    Args:
        config: Despliegue actual.
        cliente: Adaptador de la API de Caddy; por defecto uno real con config.adminUrl.
        almacen: Repositorio del estado; por defecto el de config.dataDir.
    """

    def __init__(self, config: ConfigTls, cliente: ClienteCaddy | None = None,
                 almacen: AlmacenEstado | None = None) -> None:
        self.config = config
        self.cliente = cliente or ClienteCaddy(config.adminUrl)
        self.almacen = almacen or AlmacenEstado(config.dataDir)
        # Emitir, activar y converger hacen POST /load con la configuración
        # entera: dos a la vez (dos pestañas, o el arranque) se pisarían.
        self._cerrojo = threading.Lock()

    # ── Consultas ────────────────────────────────────────────────────────────

    def gestionado(self) -> bool:
        """True si hay un Caddy delante al que reconfigurar (despliegue con Docker)."""
        return bool(self.config.adminUrl)

    def httpsActivo(self) -> bool:
        """True si el HTTPS está encendido, tiene nombres y no está bloqueado por .env."""
        if self.config.httpsBloqueado:
            return False
        estado = self.almacen.leer()
        return estado["activado"] and bool(estado["nombres"])

    def puertoHttpPedido(self) -> int:
        """Puerto HTTP que se publicará en el próximo arranque."""
        return self.almacen.leer()["puertoHttp"] or self.config.puertoHttp

    def puertoHttpsPedido(self) -> int:
        """Puerto HTTPS que se publicará en el próximo arranque."""
        return self.almacen.leer()["puertoHttps"] or self.config.puertoHttps

    def puertosPendientes(self) -> bool:
        """True si hay un puerto elegido que Docker todavía no publica."""
        return (self.puertoHttpPedido() != self.config.puertoHttp
                or self.puertoHttpsPedido() != self.config.puertoHttps)

    def nombresSugeridos(self, hostActual: str) -> list[str]:
        """Direcciones con las que el panel emite el certificado.

        La dirección por la que ha llegado el administrador (por definición
        funciona), las IPs de la LAN, que son las que se olvidan y las que
        hacen falta para entrar desde el móvil, y las que ya estaban guardadas,
        para que reemitir no deje fuera un nombre que ya se usaba.

        Si se pasan de maxNombres se recortan por el final: lo guardado es lo
        único que puede haberse quedado viejo.

        Args:
            hostActual: Dirección por la que ha llegado la petición, sin puerto.

        Returns:
            Nombres normalizados, como mucho maxNombres.
        """
        guardados = self.almacen.leer()["nombres"]
        return normalizarNombres([hostActual, *self.config.lanIps, *guardados])[:maxNombres]

    def raizCa(self) -> str:
        """La CA para descargar.

        Returns:
            El certificado raíz en PEM.

        Raises:
            ErrorConflicto: Sin Caddy.
            ErrorCaddy: El proxy no responde o aún no hay CA.
        """
        self._exigirCaddy()
        return self.cliente.raizCa()

    def estadoPublico(self, hostActual: str) -> dict[str, Any]:
        """Todo lo que necesita el panel para pintarse.

        Args:
            hostActual: Dirección por la que ha llegado la petición, sin puerto.

        Returns:
            Diccionario serializable a JSON, sin secretos.
        """
        estado = self.almacen.leer()
        proxy = self.gestionado() and self.cliente.disponible()
        raiz = None
        if proxy:
            try:
                raiz = self.cliente.raizCa()
            except ErrorCaddy:
                raiz = None
        return {
            "gestionado": self.gestionado(),
            "proxyDisponible": proxy,
            "activado": self.httpsActivo(),
            "bloqueadoPorEnv": self.config.httpsBloqueado,
            "nombres": estado["nombres"],
            "hayCertificado": bool(estado["nombres"]) and raiz is not None,
            "actualizado": estado["actualizado"],
            "caDisponible": raiz is not None,
            "huellaCa": huellaSha256(raiz) if raiz else None,
            "hostActual": hostActual,
            "cubreHostActual": cubre(estado["nombres"], hostActual) if estado["nombres"] else None,
            "nombresSugeridos": estado["nombres"] or self.nombresSugeridos(hostActual),
            "puertoHttp": self.config.puertoHttp,
            "puertoHttps": self.config.puertoHttps,
            "puertoHttpPedido": self.puertoHttpPedido(),
            "puertoHttpsPedido": self.puertoHttpsPedido(),
            "puertosPendientes": self.puertosPendientes(),
        }

    # ── Operaciones ──────────────────────────────────────────────────────────

    def _exigirCaddy(self) -> None:
        if not self.gestionado():
            raise ErrorConflicto(
                "El HTTPS solo se gestiona desde aquí en el despliegue con Docker, que trae "
                "su propio contenedor de Caddy. Sin Docker, pon delante tu propio proxy con "
                "TLS y añádelo a [security] trusted_proxies en config.ini."
            )

    def _exigirNoBloqueado(self) -> None:
        if self.config.httpsBloqueado:
            raise ErrorConflicto(
                "HTTPS_ENABLED=false en .env fuerza el servidor a HTTP. Quítalo y vuelve "
                "a levantar con ./docker-up.sh para poder gestionar el HTTPS."
            )

    def _aplicar(self, modo: str, nombres: list[str]) -> None:
        self.cliente.cargar(construirCaddyfile(
            nombres, self.config.puertoHttp, self.config.puertoHttps,
            self.config.upstreamHost, modo, self.config.lanIps,
        ))

    def _esperarCa(self) -> str:
        ultimo: ErrorCaddy | None = None
        for intento in range(intentosCa):
            try:
                return self.cliente.raizCa()
            except ErrorCaddy as error:
                ultimo = error
                if intento < intentosCa - 1:
                    time.sleep(esperaCa)
        raise ErrorCaddy(f"El proxy aceptó la configuración pero no llegó a emitir el certificado. {ultimo}")

    @staticmethod
    def validarNombres(nombres: Any) -> list[str]:
        """Normaliza la lista y comprueba que se puede emitir con ella.

        Args:
            nombres: Lista o cadena con los nombres.

        Returns:
            Los nombres normalizados.

        Raises:
            ErrorValidacion: Lista vacía o demasiado larga.
        """
        limpios = normalizarNombres(nombres)
        if not limpios:
            raise ErrorValidacion(
                "Hace falta al menos un nombre o dirección IP válidos: el certificado solo "
                "vale para los nombres que se declaren."
            )
        if len(limpios) > maxNombres:
            raise ErrorValidacion(f"Demasiados nombres (máximo {maxNombres}).")
        return limpios

    def emitirCertificado(self, nombres: Any, hostActual: str) -> list[str]:
        """Emite (o reemite) el certificado para `nombres`.

        Con el HTTPS apagado, el puerto HTTPS pasa a servir solo la página de
        prueba: desde este momento la CA existe y se puede instalar y comprobar
        en cada aparato con calma. Con el HTTPS ya activo, se reemite en
        caliente con la MISMA CA (los aparatos no hay que tocarlos); es lo que
        se usa al cambiar la IP del servidor.

        Args:
            nombres: Nombres pedidos.
            hostActual: Dirección por la que ha llegado la petición.

        Returns:
            Los nombres normalizados con los que se ha emitido.

        Raises:
            ErrorConflicto: Sin Caddy o con el HTTPS bloqueado por .env.
            ErrorValidacion: Nombres no válidos, o con el HTTPS activo una lista
                que deja fuera la dirección por la que se está entrando.
            ErrorCaddy: El proxy no acepta la configuración o no llega a emitir.
        """
        self._exigirCaddy()
        self._exigirNoBloqueado()
        limpios = self.validarNombres(nombres)
        with self._cerrojo:
            activo = self.httpsActivo()
            if activo and not cubre(limpios, hostActual):
                raise ErrorValidacion(
                    f"Con el HTTPS activo la lista tiene que incluir {hostActual}, que es por "
                    "donde estás entrando: si no, el certificado dejaría de valer para ti."
                )
            self._aplicar("activo" if activo else "prueba", limpios)
            self._esperarCa()
            # Se guardan los nombres aunque no se encienda nada: el panel los
            # recuerda si se recarga la página entre instalar la CA (que lleva
            # a los ajustes del móvil y de vuelta) y pulsar Activar.
            self.almacen.guardar(activado=activo, nombres=limpios)
        logger.info("[tls] Certificado emitido para %s (HTTPS %s)",
                    ", ".join(limpios), "activo" if activo else "aún sin activar")
        return limpios

    def activar(self, hostActual: str) -> dict[str, Any]:
        """Enciende el HTTPS con los nombres ya emitidos.

        Se rechaza si el certificado no cubre la dirección por la que se está
        entrando: al saltar a https:// por esa misma dirección el navegador
        cortaría.

        Args:
            hostActual: Dirección por la que ha llegado la petición.

        Returns:
            El estado guardado.

        Raises:
            ErrorConflicto: Sin Caddy, bloqueado por .env o sin certificado emitido.
            ErrorValidacion: El certificado no cubre la dirección actual.
            ErrorCaddy: El proxy no acepta la configuración.
        """
        self._exigirCaddy()
        self._exigirNoBloqueado()
        with self._cerrojo:
            nombres = self.almacen.leer()["nombres"]
            if not nombres:
                raise ErrorConflicto("Antes de activar hay que emitir el certificado.")
            if not cubre(nombres, hostActual):
                raise ErrorValidacion(
                    f"Estás entrando por {hostActual} y el certificado no cubre esa dirección. "
                    "Vuelve a emitir el certificado desde esta dirección para incluirla."
                )
            self._aplicar("activo", nombres)
            estado = self.almacen.guardar(activado=True)
        logger.info("[tls] HTTPS activado en el %d para %s", self.config.puertoHttps, ", ".join(nombres))
        return estado

    def desactivar(self) -> dict[str, Any]:
        """Apaga el HTTPS. El puerto HTTP sigue igual, y la CA se conserva en Caddy.

        Returns:
            El estado guardado.

        Raises:
            ErrorConflicto: Sin Caddy.
            ErrorCaddy: El proxy no acepta la configuración.
        """
        self._exigirCaddy()
        with self._cerrojo:
            self._aplicar("claro", [])
            estado = self.almacen.guardar(activado=False)
        logger.info("[tls] HTTPS desactivado desde el panel")
        return estado

    def levantarComprobacion(self) -> int:
        """Deja en pie el puerto HTTPS para abrirlo desde el aparato.

        La página de prueba no sobrevive a un reinicio (al arrancar se reaplica
        el estado, y con el HTTPS apagado no hay TLS): sin esto «Comprobar en
        este aparato» daría conexión rechazada y parecería un problema del
        certificado.

        Returns:
            El puerto HTTPS publicado.

        Raises:
            ErrorConflicto: Sin Caddy o sin certificado emitido.
            ErrorCaddy: El proxy no acepta la configuración.
        """
        self._exigirCaddy()
        if self.httpsActivo():
            return self.config.puertoHttps
        nombres = self.almacen.leer()["nombres"]
        if not nombres:
            raise ErrorConflicto("Todavía no hay ningún certificado que comprobar: emítelo primero.")
        with self._cerrojo:
            if not self._paginaDePruebaCargada():
                self._aplicar("prueba", nombres)
        return self.config.puertoHttps

    def _paginaDePruebaCargada(self) -> bool:
        try:
            cargada = self.cliente.configuracion()
        except ErrorCaddy:
            return False
        return f":{self.config.puertoHttps}".encode() in cargada

    def elegirPuertos(self, puertoHttp: Any, puertoHttps: Any) -> dict[str, Any]:
        """Valida y guarda los puertos. Se publican al recrear los contenedores.

        Args:
            puertoHttp: Puerto HTTP pedido.
            puertoHttps: Puerto HTTPS pedido.

        Returns:
            El estado guardado.

        Raises:
            ErrorValidacion: Fuera de rango o iguales.
            ErrorConflicto: Cambiar el HTTPS con el HTTPS activo (los aparatos
                ya apuntan ahí).
        """
        http = puertoValido(puertoHttp)
        https = puertoValido(puertoHttps)
        if http is None or https is None:
            raise ErrorValidacion(f"Los puertos tienen que ser números entre {puertoMin} y {puertoMax}.")
        if http == https:
            raise ErrorValidacion("El puerto HTTP y el HTTPS tienen que ser distintos.")
        if self.httpsActivo() and https != self.puertoHttpsPedido():
            raise ErrorConflicto(
                "Con el HTTPS activo su puerto no se cambia: los aparatos ya apuntan a él. "
                "Desactívalo antes."
            )
        estado = self.almacen.guardar(puertoHttp=http, puertoHttps=https)
        logger.info("[tls] Puertos elegidos: HTTP %d, HTTPS %d (publicados ahora: %d y %d)",
                    http, https, self.config.puertoHttp, self.config.puertoHttps)
        return estado

    # ── Diagnóstico ──────────────────────────────────────────────────────────

    def diagnosticar(self, hostActual: str) -> dict[str, Any]:
        """Batería de comprobaciones del HTTPS, de la más básica a la más completa.

        Cada paso depende del anterior, y el primero que falla dice qué
        arreglar; los siguientes se marcan como omitidos en vez de acumular
        errores que son consecuencia del primero. Nunca lanza.

        Args:
            hostActual: Dirección por la que ha llegado la petición.

        Returns:
            `pasos` (lista de {titulo, estado: ok/aviso/error/omitido, detalle}),
            `nombres` (resultado del handshake nombre a nombre) y `ok` (sin errores).
        """
        pasos: list[dict[str, str]] = []

        def anotar(titulo: str, estado: str, detalle: str = "") -> None:
            pasos.append({"titulo": titulo, "estado": estado, "detalle": detalle})

        def omitirResto(*titulos: str) -> None:
            for titulo in titulos:
                anotar(titulo, "omitido", "Depende de un paso anterior que ha fallado.")

        titulos = (
            "Proxy Caddy", "Certificado emitido", "CA interna",
            "Certificado por nombre", "Puerto HTTPS lleva a la aplicación",
        )
        estado = self.almacen.leer()

        if not self.gestionado():
            anotar(titulos[0], "error", "Sin Caddy delante (ejecución sin Docker): no hay HTTPS que comprobar.")
            omitirResto(*titulos[1:])
            return {"pasos": pasos, "nombres": [], "ok": False}
        if not self.cliente.disponible():
            anotar(titulos[0], "error",
                   f"La API de admin no contesta en {self.config.adminUrl}. Mira «docker compose ps» "
                   "y «docker compose logs caddy».")
            omitirResto(*titulos[1:])
            return {"pasos": pasos, "nombres": [], "ok": False}
        anotar(titulos[0], "ok", f"La API de admin contesta en {self.config.adminUrl}.")

        if not estado["nombres"]:
            anotar(titulos[1], "error", "Todavía no se ha emitido ningún certificado.")
            omitirResto(*titulos[2:])
            return {"pasos": pasos, "nombres": [], "ok": False}
        anotar(titulos[1], "ok", "Para " + ", ".join(estado["nombres"]) + " (más localhost).")

        try:
            # Sin el HTTPS activo, la página de prueba tiene que estar cargada
            # para que haya algo que contestar en el puerto HTTPS.
            if not self.httpsActivo():
                with self._cerrojo:
                    if not self._paginaDePruebaCargada():
                        self._aplicar("prueba", estado["nombres"])
            raiz = self._esperarCa()
        except ErrorCaddy as error:
            anotar(titulos[2], "error", error.mensaje)
            omitirResto(*titulos[3:])
            return {"pasos": pasos, "nombres": [], "ok": False}
        anotar(titulos[2], "ok", f"Huella SHA-256 {huellaSha256(raiz)}")

        host = urllib.parse.urlsplit(self.config.adminUrl).hostname or "caddy"
        puerto = self.config.puertoHttps
        resultadoNombres = [probarNombre(host, puerto, raiz, n) for n in conLocalhost(estado["nombres"])]
        fallidos = [r["nombre"] for r in resultadoNombres if not r["ok"]]
        if fallidos:
            anotar(titulos[3], "error", "No validan contra la CA: " + ", ".join(fallidos))
        else:
            anotar(titulos[3], "ok",
                   f"Los {len(resultadoNombres)} nombres validan contra la CA en el puerto {puerto}. "
                   "Caddy renueva el certificado solo antes de que caduque.")

        if self.httpsActivo():
            app = probarAplicacionPorHttps(host, puerto, raiz)
            if app["llegaALaApp"]:
                anotar(titulos[4], "ok", f"/api/health responde por HTTPS (versión {app['version']}).")
            else:
                anotar(titulos[4], "error", app["error"] or "Responde algo que no es esta aplicación.")
        else:
            anotar(titulos[4], "omitido",
                   "El HTTPS aún no está activo: el puerto sirve la página de prueba.")

        if not cubre(estado["nombres"], hostActual):
            anotar("Dirección actual", "aviso",
                   f"Estás entrando por {hostActual} y el certificado no la cubre: el navegador "
                   "avisará por esa dirección aunque la CA esté instalada.")
        if self.puertosPendientes():
            anotar("Puertos", "aviso",
                   f"Hay puertos elegidos ({self.puertoHttpPedido()}/{self.puertoHttpsPedido()}) que "
                   "Docker aún no publica: ejecuta ./docker-up.sh en el servidor.")

        ok = all(p["estado"] != "error" for p in pasos)
        return {"pasos": pasos, "nombres": resultadoNombres, "ok": ok}

    # ── Arranque ─────────────────────────────────────────────────────────────

    def converger(self) -> bool:
        """Reaplica en Caddy el estado guardado. No lanza.

        Caddy arranca con el Caddyfile mínimo y recupera con --resume la última
        configuración, pero las dos se pueden separar (volumen de configuración
        borrado, puerto cambiado: lo recuperado apuntaría al viejo). La app
        tiene que poder levantar aunque el proxy esté caído, o no habría
        interfaz desde la que arreglarlo.

        Returns:
            True si la configuración quedó aplicada.
        """
        if not self.gestionado():
            return False
        estado = self.almacen.leer()
        modo = "activo" if self.httpsActivo() else "claro"
        ultimo: ErrorCaddy | None = None
        for intento in range(reintentosArranque):
            try:
                with self._cerrojo:
                    self._aplicar(modo, estado["nombres"])
                break
            except ErrorCaddy as error:
                ultimo = error
                if intento < reintentosArranque - 1:
                    time.sleep(esperaReintento)
        else:
            logger.warning("[tls] No se ha podido aplicar la configuración del proxy: %s", ultimo)
            return False

        if modo == "activo":
            logger.info("[tls] HTTPS activo en el %d para %s; el %d sigue en claro",
                        self.config.puertoHttps, ", ".join(estado["nombres"]), self.config.puertoHttp)
        elif self.config.httpsBloqueado:
            logger.warning("[tls] HTTPS_ENABLED=false: el proxy sirve solo en claro en el %d",
                           self.config.puertoHttp)
        else:
            logger.info("[tls] HTTPS desactivado: el proxy sirve en claro en el %d", self.config.puertoHttp)
        if self.puertosPendientes():
            logger.warning("[tls] Hay puertos elegidos en Ajustes que Docker aún no publica: "
                           "ejecuta ./docker-up.sh")
        return True

    def convergerEnSegundoPlano(self) -> threading.Thread | None:
        """Lanza converger() en un hilo para no retrasar el arranque.

        Returns:
            El hilo lanzado, o None si no hay Caddy con el que converger.
        """
        if not self.gestionado():
            return None
        hilo = threading.Thread(target=self.converger, name="tls-converger", daemon=True)
        hilo.start()
        return hilo
