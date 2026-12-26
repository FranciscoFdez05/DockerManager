"""Tests del filtro de fallos (fallos.py) y de su endpoint."""

import os
import sys
from types import SimpleNamespace

import pytest
from docker.errors import APIError, NotFound

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import fallos  # noqa: E402
from test_main import cliente, configurar, docker, main  # noqa: E402,F401

MARCA = "2026-12-15T10:00:00.000000000Z "


def conMarca(*mensajes: str) -> list[str]:
    return [MARCA + mensaje for mensaje in mensajes]


class ContenedorFalso:
    def __init__(self, lineas: list[str], salud: dict | None = None) -> None:
        self.attrs = {"State": {"Health": salud} if salud else {}}
        self._lineas = lineas
        self.tail = None
        self.since = None

    def logs(self, stream: bool, timestamps: bool, tail: int, since: int | None = None) -> bytes:
        self.tail = tail
        self.since = since
        return "\n".join(self._lineas).encode()


@pytest.mark.parametrize("mensaje, esperado", [
    ('{"level":"error","msg":"dial tcp: connection refused"}', True),
    ('{"level":"info","msg":"error page served"}', False),
    ('{"level":"warn","msg":"failed to sync"}', False),
    ('{"level":50,"msg":"x"}', True),
    ('{"level":30,"msg":"error"}', False),
    ('{"msg":"database error"}', True),
    ('{roto error', True),
    ('{"level":null,"msg":"error"}', True),
    ('{"level":["error"],"msg":"x"}', True),
    ('{"a":' * 100_000 + "error", True),  # más anidado de lo que admite el lector de JSON
    ("ERROR: no se pudo conectar", True),
    ("2026-12-15 10:00:00,123 - app - CRITICAL - sin disco", True),
    ("INFO: reintento tras error", False),
    ("WARNING: failed once", False),
    ("2026/12/15 10:00:00 [emerg] 1#1: bind() failed", True),
    ("time=x level=error msg=boom", True),
    ('INFO: 10.0.0.1:1 - "GET / HTTP/1.1" 500 Internal Server Error', True),
    ('10.0.0.1 - - "GET /error HTTP/1.1" 200 12', False),
    ("ValueError: dato no válido", True),
    ("panic: runtime error", True),
    ("Servidor escuchando en 8080", False),
])
def test_es_fallo(mensaje, esperado):
    assert fallos.esFallo(mensaje) is esperado


def test_la_traza_sale_entera_y_lo_de_alrededor_no():
    traza = conMarca("Traceback (most recent call last):", '  File "a.py", line 1, in f', "    f()",
                     "apsw.Busy: ocupado")
    lineas = conMarca("INFO: antes", "  detalle normal") + traza + conMarca("INFO: después", "  otro detalle")
    assert list(fallos.filtrarFallos(lineas)) == traza


def test_quita_colores_y_retornos_de_carro():
    assert list(fallos.filtrarFallos([MARCA + "\x1b[31mERROR\x1b[0m: x\r", "", MARCA])) == [MARCA + "ERROR: x"]


def test_logs_se_queda_con_los_ultimos(monkeypatch):
    monkeypatch.setattr(fallos, "maxLineasFallo", 2)
    contenedor = ContenedorFalso(conMarca("ERROR 1", "ERROR 2", "INFO x", "ERROR 3"))
    assert fallos.leerLogs(contenedor) == {
        "lineas": conMarca("ERROR 2", "ERROR 3"), "omitidas": 1, "revisadas": fallos.lineasRevisadas}
    assert contenedor.tail == fallos.lineasRevisadas


def test_logs_de_las_ultimas_horas(monkeypatch):
    monkeypatch.setattr(fallos.time, "time", lambda: 1_000_000.9)
    contenedor = ContenedorFalso([])
    fallos.leerLogs(contenedor, 24)
    assert contenedor.since == 1_000_000 - 86400
    fallos.leerLogs(contenedor)
    assert contenedor.since is None


def test_logs_con_bytes_que_no_son_utf8():
    contenedor = SimpleNamespace(logs=lambda **_: MARCA.encode() + b"ERROR \xff\xfe\n")
    assert fallos.leerLogs(contenedor)["lineas"] == [MARCA + "ERROR \ufffd\ufffd"]


def test_logs_vacios():
    assert fallos.leerLogs(SimpleNamespace(logs=lambda **_: b""))["lineas"] == []


def test_salud_sin_salida_ni_codigo():
    salud = {"Status": "unhealthy", "Log": [{"Output": None}]}
    assert fallos.leerSalud({"State": {"Health": salud}}) == {
        "estado": "unhealthy", "seguidos": 0, "comprobaciones": [{"fecha": "", "codigo": None, "salida": ""}]}


def test_salud_solo_comprobaciones_fallidas():
    salud = {"Status": "unhealthy", "FailingStreak": 4, "Log": [
        {"Start": "2026-12-15T10:00:00Z", "ExitCode": 0, "Output": "ok"},
        {"Start": "2026-12-15T10:01:00Z", "ExitCode": 1, "Output": "wget: connection refused\n"}]}
    assert fallos.leerSalud({"State": {"Health": salud}}) == {
        "estado": "unhealthy", "seguidos": 4, "comprobaciones": [
            {"fecha": "2026-12-15T10:01:00Z", "codigo": 1, "salida": "wget: connection refused"}]}


@pytest.mark.parametrize("atributos", [{}, {"State": {}}, {"State": {"Health": None}}])
def test_salud_sin_healthcheck(atributos):
    assert fallos.leerSalud(atributos) is None


def test_endpoint(cliente, docker):  # noqa: F811
    contenedor = ContenedorFalso(conMarca("INFO x", "ERROR y"), {"Status": "unhealthy", "FailingStreak": 1, "Log": None})
    docker.containers = SimpleNamespace(get=lambda _: contenedor)
    assert cliente.get("/api/containers/web/fallos").status_code in (401, 403)
    configurar(cliente)
    datos = cliente.get("/api/containers/web/fallos").json()
    assert datos["logs"]["lineas"] == conMarca("ERROR y")
    assert datos["salud"] == {"estado": "unhealthy", "seguidos": 1, "comprobaciones": []}


def test_endpoint_por_horas(cliente, docker):  # noqa: F811
    contenedor = ContenedorFalso(conMarca("ERROR y"))
    docker.containers = SimpleNamespace(get=lambda _: contenedor)
    configurar(cliente)
    assert cliente.get("/api/containers/web/fallos?horas=24").status_code == 200
    assert contenedor.since is not None
    assert cliente.get("/api/containers/web/fallos?horas=0").status_code == 422


def test_endpoint_contenedor_inexistente(cliente, docker):  # noqa: F811
    def noExiste(_):
        raise NotFound("no")

    docker.containers = SimpleNamespace(get=noExiste)
    configurar(cliente)
    assert cliente.get("/api/containers/nada/fallos").status_code == 404


def test_endpoint_docker_no_puede_leer_los_logs(cliente, docker):  # noqa: F811
    def sinLogs(**_):
        raise APIError("configured logging driver does not support reading")

    docker.containers = SimpleNamespace(get=lambda _: SimpleNamespace(attrs={}, logs=sinLogs))
    configurar(cliente)
    respuesta = cliente.get("/api/containers/web/fallos")
    assert respuesta.status_code == 500
    assert "logging driver" in respuesta.json()["detail"]


@pytest.mark.parametrize("lineas,esperada", [
    (["FATAL: password authentication failed"], "critico"),
    (["OSError: [Errno 28] No space left on device"], "critico"),
    (['{"level":60,"msg":"x"}'], "critico"),
    (['{"level":"error","msg":"dial tcp: connection refused","uri":"/?fatal=timeout"}'], "error"),
    (['{"level":"error","msg":"cortad...'], "error"),
    (['GET /fatal HTTP/1.1" 500'], "error"),
    (["ERROR: connection timed out"], "error"),
    (["ValueError: x"], "error"),
    (["getUpdates: <urlopen error [Errno 104] Connection reset by peer>. Reintento en 5 s"], "advertencia"),
    (["ERROR: sin conexión, retrying"], "advertencia"),
    (["Traceback (most recent call last):", '  File "fatal.py"', "telegram.error.NetworkError: Bad Gateway"],
     "advertencia"),
    (["connection reset", "ValueError: x", "panic: y"], "critico"),
    ([], "error"),
])
def test_criticidad(lineas, esperada):
    assert fallos.criticidad(lineas) == esperada
