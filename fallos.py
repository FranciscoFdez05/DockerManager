"""Fallos de un contenedor: comprobaciones de salud fallidas y errores de sus logs.

Se leen las dos cosas porque ninguna basta por sí sola: el motivo de un
``unhealthy`` está en la salida del healthcheck, que Docker guarda aparte y no
aparece en los logs, y la causa de fondo suele estar en los logs.

El formato de los logs depende de cada aplicación, así que el filtro es una
heurística: manda el nivel que declara la propia línea y solo si no declara
ninguno se buscan palabras de error.
"""

import json
import re
import time
from collections import deque
from typing import Any, Iterable, Iterator, Mapping

# Los logs pueden ocupar gigas: solo se revisa el final.
lineasRevisadas = 5000
maxLineasFallo = 500

nivelesFallo = frozenset({"error", "err", "critical", "crit", "fatal", "panic", "alert", "emerg", "emergency",
                          "severe"})
nivelesNormales = frozenset({"trace", "debug", "info", "notice", "warn", "warning"})
# Pino y Bunyan escriben el nivel como número: 50 es error y 60 fatal.
nivelNumericoFallo = 50

_alternativas = "|".join(sorted(nivelesFallo | nivelesNormales, key=len, reverse=True))
_patronAnsi = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
# Suelto, el nivel solo cuenta en mayúsculas: «error» o «info» en minúsculas
# pueden ser parte de la frase. Con «level=» o entre corchetes no hay duda.
_patronNivel = re.compile(
    rf"\blevel=\"?(?P<clave>(?i:{_alternativas}))\b"
    rf"|\[(?P<corchetes>(?i:{_alternativas}))\]"
    rf"|(?<![\w/.-])(?P<suelto>{_alternativas.upper()})(?![\w/.-])")
_patronAcceso = re.compile(r"\bHTTP/\d(?:\.\d)?\"?\s+(?P<codigo>\d{3})\b")
_patronPalabras = re.compile(
    r"\b(?:error|exception|fatal|panic|failed|failure|traceback|segmentation fault|out of memory"
    r"|connection refused|permission denied)\b|\b\w+(?:Error|Exception)\b", re.IGNORECASE)
_patronTraza = re.compile(r"^\s*(?:\w[\w ]*\+ )?(?:Exception Group )?Traceback \(most recent call last\)")


def quitarAnsi(texto: str) -> str:
    """Quita los códigos de color y cursor de la salida de un contenedor."""
    return _patronAnsi.sub("", texto)


def _nivelJson(mensaje: str) -> str | int | None:
    """Nivel de una línea de log en JSON (Caddy, Pino, Docker...), o ``None`` si no lo hay."""
    if not mensaje.startswith("{"):
        return None
    try:
        datos = json.loads(mensaje)
    except (ValueError, RecursionError):
        # RecursionError: JSON demasiado anidado. Una línea así no debe ocultar las demás.
        return None
    nivel = datos.get("level", datos.get("severity"))
    if isinstance(nivel, str):
        return nivel.lower()
    return nivel if isinstance(nivel, int) else None


def esFallo(mensaje: str) -> bool:
    """Indica si una línea de log, sin la marca de tiempo de Docker, es un fallo.

    Args:
        mensaje: Texto de la línea, sin códigos ANSI.

    Returns:
        ``True`` si la línea declara un nivel de error, es una petición HTTP
        contestada con 5xx o, a falta de nivel, contiene una palabra de error.

    Example:
        >>> esFallo("ERROR: no se pudo conectar")
        True
        >>> esFallo("INFO: 0 error en la última hora")
        False
    """
    nivel = _nivelJson(mensaje)
    if isinstance(nivel, int):
        return nivel >= nivelNumericoFallo
    if nivel in nivelesFallo or nivel in nivelesNormales:
        return nivel in nivelesFallo
    # Antes que el nivel: uvicorn registra como INFO también los 500.
    acceso = _patronAcceso.search(mensaje)
    if acceso:
        return acceso["codigo"].startswith("5")
    declarado = _patronNivel.search(mensaje)
    if declarado:
        return declarado[declarado.lastgroup].lower() in nivelesFallo
    return _patronPalabras.search(mensaje) is not None


def marcarFallos(lineas: Iterable[str]) -> Iterator[tuple[str, bool]]:
    """Indica de cada línea si es parte de un fallo. Sirve también con logs en vivo.

    Args:
        lineas: Líneas de ``docker logs --timestamps``.

    Yields:
        ``(línea sin códigos ANSI, es fallo)``, sin las líneas vacías. Cuentan
        como fallo las que lo continúan: las sangradas y, en una traza de
        Python, la última, que es la que dice la excepción.
    """
    enFallo = False
    enTraza = False
    for linea in lineas:
        limpia = _patronAnsi.sub("", linea).rstrip()
        mensaje = limpia.partition(" ")[2]
        if not mensaje.strip():
            continue
        if _patronTraza.match(mensaje):
            enFallo = enTraza = True
        elif mensaje[0].isspace():
            pass  # continúa la anterior, sea fallo o no
        elif enTraza:
            enTraza = False
        else:
            enFallo = esFallo(mensaje)
        yield limpia, enFallo


def filtrarFallos(lineas: Iterable[str]) -> Iterator[str]:
    """Deja solo las líneas con fallos, con sus trazas completas (ver ``marcarFallos``).

    Args:
        lineas: Líneas de ``docker logs --timestamps``.

    Yields:
        Las líneas de fallo y las que las continúan.
    """
    return (linea for linea, fallo in marcarFallos(lineas) if fallo)


def leerLogs(contenedor: Any, horas: int | None = None) -> dict:
    """Busca los fallos en el final de los logs de un contenedor.

    Args:
        contenedor: Contenedor de docker-py.
        horas: Solo mira los logs de las últimas ``horas``; ``None``, sin límite de tiempo.

    Returns:
        ``lineas`` con los últimos fallos, del más antiguo al más reciente;
        ``omitidas``, cuántos anteriores no caben, y ``revisadas``, el máximo de
        líneas de log que se miran.

    Raises:
        docker.errors.APIError: Si Docker no puede leer los logs.
    """
    desde = {"since": int(time.time()) - horas * 3600} if horas else {}
    crudo = contenedor.logs(stream=False, timestamps=True, tail=lineasRevisadas, **desde)
    texto = crudo.decode("utf-8", errors="replace")
    ultimas: deque[str] = deque(maxlen=maxLineasFallo)
    total = 0
    for linea in filtrarFallos(texto.split("\n")):
        ultimas.append(linea)
        total += 1
    return {"lineas": list(ultimas), "omitidas": total - len(ultimas), "revisadas": lineasRevisadas}


def leerSalud(atributos: Mapping[str, Any]) -> dict | None:
    """Extrae del ``inspect`` las comprobaciones de salud fallidas.

    Args:
        atributos: Respuesta de ``docker inspect``.

    Returns:
        ``estado``, ``seguidos`` (fallos consecutivos) y ``comprobaciones``
        fallidas con ``fecha``, ``codigo`` y ``salida``; ``None`` si el
        contenedor no tiene healthcheck. Docker solo guarda las 5 últimas.
    """
    salud = (atributos.get("State") or {}).get("Health")
    if not salud:
        return None
    return {
        "estado": salud.get("Status", ""),
        "seguidos": salud.get("FailingStreak", 0),
        "comprobaciones": [
            {"fecha": c.get("Start", ""), "codigo": c.get("ExitCode"),
             "salida": _patronAnsi.sub("", c.get("Output") or "").strip()}
            for c in salud.get("Log") or [] if c.get("ExitCode") != 0
        ],
    }
