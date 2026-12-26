"""Datos del estado de un contenedor que Docker no da directamente.

Distingue los contenedores de un solo uso que ya hicieron su trabajo
(«finalizados») de los que están caídos o parados, y calcula el tiempo
encendido. Solo interpreta lo que devuelve Docker: no hace llamadas.

Ejemplo:
    >>> salioBien("Exited (0) 3 hours ago")
    True
"""

import re
from datetime import datetime, timezone
from typing import Any

# Políticas con las que Docker no relanza un contenedor que sale con código 0.
politicasSinRelanzar = frozenset({"", "no", "on-failure"})
codigoMatado = 137
# Salida correcta y las que deja una parada pedida: Ctrl+C, SIGKILL y SIGTERM.
codigosDeParada = frozenset({0, 130, codigoMatado, 143})
_patronSalida = re.compile(r"Exited \((\d+)\)")


def salioBien(textoEstado: str) -> bool:
    """Indica si el contenedor terminó con código 0.

    Args:
        textoEstado: Campo ``Status`` del listado de Docker (``"Exited (0) 3 hours ago"``).

    Returns:
        True si el texto es el de una salida con código 0.
    """
    return textoEstado.startswith("Exited (0)")


def codigoSalida(textoEstado: str) -> int | None:
    """Código con el que terminó un contenedor parado.

    Args:
        textoEstado: Campo ``Status`` del listado de Docker (``"Exited (1) 3 hours ago"``).

    Returns:
        El código, o None si el contenedor no ha terminado.
    """
    coincidencia = _patronSalida.match(textoEstado)
    return int(coincidencia.group(1)) if coincidencia else None


def sinMemoria(attrs: dict[str, Any]) -> bool:
    """Indica si al contenedor lo mató el kernel por falta de memoria.

    ``docker stop`` también puede acabar en 137, así que el código no basta.

    Args:
        attrs: Resultado de ``docker inspect``.
    """
    return bool((attrs.get("State") or {}).get("OOMKilled"))


def noSeRelanza(attrs: dict[str, Any]) -> bool:
    """Indica si el contenedor es de un solo uso según su política de reinicio.

    El código 0 no basta: un servicio ``unless-stopped`` parado a mano también
    suele salir con 0, y ese sí falta.

    Args:
        attrs: Resultado de ``docker inspect``.

    Returns:
        True si la política no lo relanzaría tras una salida correcta.
    """
    politica = (attrs.get("HostConfig") or {}).get("RestartPolicy") or {}
    return (politica.get("Name") or "") in politicasSinRelanzar


def puertosConfigurados(attrs: dict[str, Any]) -> dict[str, list[str]]:
    """Puertos con los que se creó un contenedor, esté o no en marcha.

    Args:
        attrs: Resultado de ``docker inspect``.

    Returns:
        Puertos del host por cada puerto interno (``{"80/tcp": ["8080"]}``);
        la lista va vacía si el puerto está declarado pero no publicado.
    """
    puertos: dict[str, list[str]] = {p: [] for p in (attrs.get("Config") or {}).get("ExposedPorts") or {}}
    for interno, enlaces in ((attrs.get("HostConfig") or {}).get("PortBindings") or {}).items():
        puertos[interno] = sorted({e["HostPort"] for e in enlaces or [] if e.get("HostPort")})
    return puertos


def actividad(attrs: dict[str, Any], ahora: datetime | None = None) -> dict[str, int | None]:
    """Tiempo encendido y reinicios automáticos de un contenedor en marcha.

    Args:
        attrs: Resultado de ``docker inspect``.
        ahora: Momento de referencia, con zona horaria (inyectable en tests).

    Returns:
        ``uptime_seconds`` (None si Docker no da una fecha válida) y
        ``restart_count``, los reinicios hechos por la política de reinicio.
    """
    inicio = (attrs.get("State") or {}).get("StartedAt") or ""
    try:
        transcurrido = (ahora or datetime.now(timezone.utc)) - datetime.fromisoformat(inicio)
        # Un ajuste del reloj del host puede dejar el arranque en el futuro.
        segundos = max(0, int(transcurrido.total_seconds()))
    except (TypeError, ValueError):
        segundos = None
    return {"uptime_seconds": segundos, "restart_count": attrs.get("RestartCount") or 0}
