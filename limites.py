"""Límites de recursos y política de reinicio de un contenedor ya creado.

Traduce lo que se elige en la web al cuerpo de ``POST /containers/{id}/update``.
No se usa ``docker-py`` para esa llamada porque no admite ``NanoCpus``, que es lo
que ponen ``docker run --cpus`` y ``cpus:`` en Compose, y Docker no deja mezclar
ese campo con ``CpuQuota`` en un mismo contenedor.

Docker no permite volver a «sin límite»: un cero significa «no cambiar». Se
consigue lo mismo poniendo como límite todo lo que tiene el servidor, y así se
interpreta también al leerlo.

Ejemplo:
    cuerpo = cuerpoActualizacion(contenedor.attrs, {"memoriaMb": 512}, servidor)
"""

import math
from dataclasses import dataclass
from typing import Any

politicas = ("no", "always", "unless-stopped", "on-failure")
camposEditables = frozenset({"memoriaMb", "cpus", "politica", "reintentos"})
memoriaMinimaMb = 6  # lo que exige Docker
cpusMinimas = 0.01
periodoCpu = 100_000
_mb = 1024 ** 2


class LimiteInvalido(ValueError):
    """Valor no válido, con un mensaje pensado para el administrador."""


@dataclass(frozen=True)
class Servidor:
    """Recursos totales del servidor de Docker."""

    memoria: int
    cpus: int


def leer(attrs: dict, servidor: Servidor) -> dict[str, Any]:
    """Límites en vigor de un contenedor, con ``None`` donde no hay límite.

    Args:
        attrs: ``docker inspect`` del contenedor.
        servidor: Recursos del servidor.
    """
    host = attrs.get("HostConfig") or {}
    memoria = host.get("Memory") or 0
    if host.get("NanoCpus"):
        cpus = host["NanoCpus"] / 1e9
    elif (host.get("CpuQuota") or 0) > 0:
        cpus = host["CpuQuota"] / (host.get("CpuPeriod") or periodoCpu)
    else:
        cpus = 0
    politica = host.get("RestartPolicy") or {}
    return {
        "memoriaMb": round(memoria / _mb) if 0 < memoria < servidor.memoria else None,
        "cpus": round(cpus, 2) if 0 < cpus < servidor.cpus else None,
        "politica": politica.get("Name") or "no",
        "reintentos": politica.get("MaximumRetryCount") or 0,
        "memoriaServidorMb": servidor.memoria // _mb,
        "cpusServidor": servidor.cpus,
    }


def cuerpoActualizacion(attrs: dict, cambios: dict[str, Any], servidor: Servidor,
                        memoriaEnUso: int | None = None) -> dict[str, Any]:
    """Valida los cambios y construye el cuerpo de la petición a Docker.

    Args:
        attrs: ``docker inspect`` del contenedor.
        cambios: ``memoriaMb`` y ``cpus`` (``None`` quita el límite),
            ``politica`` y ``reintentos``. Lo ausente no se toca.
        servidor: Recursos del servidor.
        memoriaEnUso: Bytes que usa ahora el contenedor, si está en marcha.

    Raises:
        LimiteInvalido: Si algún valor no es válido.
    """
    desconocidos = set(cambios) - camposEditables
    if desconocidos:
        raise LimiteInvalido(f"Campos no editables: {', '.join(sorted(desconocidos))}")
    host = attrs.get("HostConfig") or {}
    cuerpo: dict[str, Any] = {}
    if "memoriaMb" in cambios:
        cuerpo.update(_memoria(host, cambios["memoriaMb"], servidor, memoriaEnUso))
    if "cpus" in cambios:
        cuerpo.update(_cpus(host, cambios["cpus"], servidor))
    if "politica" in cambios:
        cuerpo["RestartPolicy"] = _politica(cambios["politica"], cambios.get("reintentos", 0))
    elif "reintentos" in cambios:
        raise LimiteInvalido("'reintentos' solo se puede cambiar junto con 'politica'")
    if not cuerpo:
        raise LimiteInvalido("No hay nada que cambiar")
    return cuerpo


def _esNumero(valor: Any) -> bool:
    return isinstance(valor, (int, float)) and not isinstance(valor, bool) and math.isfinite(valor)


def _memoria(host: dict, valor: Any, servidor: Servidor, enUso: int | None) -> dict[str, int]:
    actual, swap = host.get("Memory") or 0, host.get("MemorySwap") or 0
    if valor is None:
        if not actual:
            return {}  # nunca tuvo límite
        limite = servidor.memoria
    else:
        if not _esNumero(valor) or not memoriaMinimaMb <= valor <= servidor.memoria / _mb:
            raise LimiteInvalido(f"La memoria debe estar entre {memoriaMinimaMb} y {servidor.memoria // _mb} MB")
        limite = int(valor * _mb)
    if enUso is not None and limite < enUso:
        # El kernel mataría procesos del contenedor para bajar hasta el límite.
        raise LimiteInvalido(f"El contenedor está usando {math.ceil(enUso / _mb)} MB: con un límite menor el "
                             "servidor mataría sus procesos. Páralo antes o pon un límite mayor")
    # La swap se manda siempre: Docker rechaza una memoria mayor que la suma
    # anterior. Se conserva lo que hubiera: ilimitada, sin swap o el doble (el
    # valor de fábrica).
    if swap == -1:
        total = -1
    elif actual and swap == actual:
        total = limite
    else:
        total = limite * 2
    return {"Memory": limite, "MemorySwap": total}


def _cpus(host: dict, valor: Any, servidor: Servidor) -> dict[str, int]:
    conCuota = (host.get("CpuQuota") or 0) > 0
    if valor is None:
        if not conCuota and not host.get("NanoCpus"):
            return {}
        valor = servidor.cpus
    elif not _esNumero(valor) or not cpusMinimas <= valor <= servidor.cpus:
        raise LimiteInvalido(f"Las CPU deben estar entre {cpusMinimas} y {servidor.cpus}")
    if conCuota:
        return {"CpuPeriod": host.get("CpuPeriod") or periodoCpu,
                "CpuQuota": int(valor * (host.get("CpuPeriod") or periodoCpu))}
    return {"NanoCpus": int(round(valor * 1e9))}


def _politica(nombre: Any, reintentos: Any) -> dict[str, Any]:
    if nombre not in politicas:
        raise LimiteInvalido(f"Política de reinicio no válida: elige {', '.join(politicas)}")
    if type(reintentos) is not int or not 0 <= reintentos <= 1000:
        raise LimiteInvalido("Los reintentos deben ser un entero entre 0 y 1000 (0 = sin tope)")
    return {"Name": nombre, "MaximumRetryCount": reintentos if nombre == "on-failure" else 0}
