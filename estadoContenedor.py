"""Datos del estado de un contenedor que Docker no da directamente.

Distingue los contenedores de un solo uso que ya hicieron su trabajo
(«finalizados») de los que están caídos o parados, y calcula el tiempo
encendido. Solo interpreta lo que devuelve Docker: no hace llamadas.

Ejemplo:
    >>> salioBien("Exited (0) 3 hours ago")
    True
"""

from datetime import datetime, timezone
from typing import Any

# Políticas con las que Docker no relanza un contenedor que sale con código 0.
politicasSinRelanzar = frozenset({"", "no", "on-failure"})


def salioBien(textoEstado: str) -> bool:
    """Indica si el contenedor terminó con código 0.

    Args:
        textoEstado: Campo ``Status`` del listado de Docker (``"Exited (0) 3 hours ago"``).

    Returns:
        True si el texto es el de una salida con código 0.
    """
    return textoEstado.startswith("Exited (0)")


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
