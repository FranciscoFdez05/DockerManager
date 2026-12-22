"""Verificación en dos pasos (TOTP, RFC 6238) para el login.

Compatible con Google Authenticator, Aegis, 1Password, Bitwarden...: SHA-1, 6
dígitos y 30 segundos, que es lo único que aceptan todas las aplicaciones.

El secreto se guarda en ``config.json`` junto al hash de la contraseña (0600):
hace falta en claro para calcular los códigos. De los códigos de recuperación
solo se guarda el hash; son aleatorios de 50 bits, así que SHA-256 basta.

Si se pierden el móvil y los códigos de recuperación, se desactiva desde el
servidor, que es donde ya se tiene el control:

    docker exec dockermanager python totp.py desactivar
"""

import base64
import hashlib
import hmac
import secrets
import struct
import sys
import threading
import time
from typing import Any, Callable
from urllib.parse import quote

import seguridad

emisor = "DockerManager"
digitos = 6
pasoSegundos = 30
# Un paso de margen a cada lado: el reloj del móvil y el del servidor no coinciden siempre.
margenPasos = 1
totalRecuperacion = 8
caducidadAltaSegundos = 600.0
clave = "totp"
# Sin caracteres que se confundan al copiarlos a mano (0/O, 1/I/L).
_alfabeto = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"


class ErrorSegundoFactor(Exception):
    """Error con un mensaje pensado para el administrador."""


def calcularCodigo(secreto: str, contador: int) -> str:
    """Código de un intervalo concreto (HOTP, RFC 4226).

    Args:
        secreto: Secreto en base32.
        contador: Número de intervalo de 30 segundos desde el epoch.
    """
    firma = hmac.new(base64.b32decode(secreto), struct.pack(">Q", contador), hashlib.sha1).digest()
    inicio = firma[-1] & 0x0F
    numero = struct.unpack(">I", firma[inicio:inicio + 4])[0] & 0x7FFFFFFF
    return str(numero % 10 ** digitos).zfill(digitos)


def buscarContador(secreto: str, codigo: str, ahora: float, ultimoContador: int = -1) -> int | None:
    """Intervalo al que corresponde un código válido, o ``None``.

    Args:
        secreto: Secreto en base32.
        codigo: Lo que ha escrito el usuario.
        ahora: Epoch en segundos.
        ultimoContador: Último intervalo ya usado. Ese código y los anteriores
            no valen: quien lo haya visto teclear no puede repetirlo.
    """
    actual = int(ahora // pasoSegundos)
    encontrado = None
    for contador in range(actual - margenPasos, actual + margenPasos + 1):
        coincide = hmac.compare_digest(calcularCodigo(secreto, contador).encode(), codigo.encode("utf-8"))
        if coincide and contador > ultimoContador:
            encontrado = contador
    return encontrado


def uriAlta(secreto: str, usuario: str) -> str:
    """URI ``otpauth://`` que va dentro del código QR."""
    etiqueta = quote(f"{emisor}:{usuario}")
    return f"otpauth://totp/{etiqueta}?secret={secreto}&issuer={quote(emisor)}&digits={digitos}&period={pasoSegundos}"


def _normalizar(codigo: Any) -> str:
    return "".join(str(codigo or "").split()).replace("-", "").upper()


def _hashRecuperacion(codigo: str) -> str:
    return hashlib.sha256(codigo.encode("utf-8")).hexdigest()


def _nuevoCodigoRecuperacion() -> str:
    letras = "".join(secrets.choice(_alfabeto) for _ in range(10))
    return f"{letras[:5]}-{letras[5:]}"


class SegundoFactor:
    """Alta, baja y comprobación del segundo factor.

    Args:
        cargar: Devuelve la configuración guardada (``config.json``) o ``None``.
        guardar: Guarda la configuración completa.
        ahora: Reloj (inyectable en tests).
    """

    def __init__(self, cargar: Callable[[], dict | None], guardar: Callable[[dict], None],
                 ahora: Callable[[], float] = time.time) -> None:
        self._cargar = cargar
        self._guardar = guardar
        self._ahora = ahora
        # Comprobar y gastar un código tiene que ser una sola operación.
        self._cerrojo = threading.Lock()
        self._pendiente: tuple[str, float] | None = None

    def _datos(self) -> dict | None:
        return (self._cargar() or {}).get(clave)

    def activo(self) -> bool:
        """Si el login pide el código."""
        return bool(self._datos())

    def recuperacionRestantes(self) -> int:
        """Códigos de recuperación sin usar."""
        return len((self._datos() or {}).get("recuperacion") or [])

    def iniciarAlta(self) -> str:
        """Genera un secreto nuevo, que no vale hasta confirmarlo con un código.

        Raises:
            ErrorSegundoFactor: Si ya está activado.
        """
        with self._cerrojo:
            if self.activo():
                raise ErrorSegundoFactor("La verificación en dos pasos ya está activada")
            secreto = base64.b32encode(secrets.token_bytes(20)).decode("ascii")
            self._pendiente = (secreto, self._ahora() + caducidadAltaSegundos)
            return secreto

    def confirmarAlta(self, codigo: Any) -> list[str]:
        """Activa el segundo factor si el código es correcto.

        Returns:
            Los códigos de recuperación. Es la única vez que se pueden ver.

        Raises:
            ErrorSegundoFactor: Si el alta ha caducado o el código no es correcto.
        """
        with self._cerrojo:
            if self._pendiente is None or self._ahora() >= self._pendiente[1]:
                self._pendiente = None
                raise ErrorSegundoFactor("El alta ha caducado: empieza otra vez")
            secreto = self._pendiente[0]
            contador = buscarContador(secreto, _normalizar(codigo), self._ahora())
            if contador is None:
                raise ErrorSegundoFactor("Código incorrecto. Si lo es siempre, comprueba que la hora del servidor "
                                         "y la del móvil coinciden")
            recuperacion = [_nuevoCodigoRecuperacion() for _ in range(totalRecuperacion)]
            self._guardarDatos({"secreto": secreto, "ultimoContador": contador,
                                "recuperacion": [_hashRecuperacion(_normalizar(c)) for c in recuperacion]})
            self._pendiente = None
            return recuperacion

    def comprobar(self, codigo: Any) -> bool:
        """Comprueba un código de la aplicación o de recuperación y lo gasta."""
        limpio = _normalizar(codigo)
        with self._cerrojo:
            datos = self._datos()
            if not datos or not limpio:
                return False
            contador = buscarContador(datos["secreto"], limpio, self._ahora(), datos.get("ultimoContador", -1))
            if contador is not None:
                self._guardarDatos({**datos, "ultimoContador": contador})
                return True
            huella = _hashRecuperacion(limpio)
            restantes = [h for h in datos.get("recuperacion") or [] if not hmac.compare_digest(h, huella)]
            if len(restantes) == len(datos.get("recuperacion") or []):
                return False
            self._guardarDatos({**datos, "recuperacion": restantes})
            return True

    def desactivar(self) -> None:
        """Quita el segundo factor. Quien llama ya ha comprobado la identidad."""
        with self._cerrojo:
            self._guardarDatos(None)

    def _guardarDatos(self, datos: dict | None) -> None:
        config = dict(self._cargar() or {})
        config.pop(clave, None)
        if datos is not None:
            config[clave] = datos
        self._guardar(config)


def _desactivarDesdeConsola() -> int:
    import os

    import config

    almacen = seguridad.AlmacenCredenciales(os.path.join(config.DATA_DIR, "config.json"))
    factor = SegundoFactor(almacen.cargar, almacen.guardar)
    if not factor.activo():
        print("La verificación en dos pasos no está activada.")
        return 1
    factor.desactivar()
    print("Verificación en dos pasos desactivada: ya puedes entrar solo con la contraseña.")
    return 0


if __name__ == "__main__":
    if sys.argv[1:] != ["desactivar"]:
        print("Uso: python totp.py desactivar")
        sys.exit(2)
    sys.exit(_desactivarDesdeConsola())
