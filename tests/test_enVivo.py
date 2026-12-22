"""Tests de la ventana «En vivo» de un contenedor: lectores, endpoint y app.js."""

import json
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import docker.errors
import pytest

from test_actividad import (CABECERA_DEV, ID_WEB, Reloj, cliente, clienteFalso, crearLector,  # noqa: F401
                            crearProcesos, lineaDev, main, proc, textoStat)

import trafico

ESTATICOS = Path(__file__).resolve().parent.parent / "static"


def crudo(idContenedor: str, nombre: str, modo: str = "bridge") -> dict:
    return {"Id": idContenedor, "Names": [f"/{nombre}"], "State": "running", "HostConfig": {"NetworkMode": modo}}


# ── Lectores ────────────────────────────────────────────────────────────────
def test_procesos_de_un_contenedor(proc):  # noqa: F811
    reloj = Reloj()
    lector = crearProcesos(proc, reloj)
    lector.leer()
    proc.escribir("10/stat", textoStat(10, "app", 300))
    reloj.ahora += 2
    datos = lector.leerContenedor("web", ID_WEB)
    assert [p["pid"] for p in datos["procesos"]] == [10]
    assert datos["consumo"] == {"nombre": "web", "procesos": 1, "cpu": 50.0, "memoria": 250 * 1024}
    assert "secreto" not in json.dumps(datos)


def test_procesos_de_un_contenedor_sin_nombre_en_cache(proc):  # noqa: F811
    datos = crearProcesos(proc, Reloj(), resolver=lambda i: i).leerContenedor("web", ID_WEB)
    assert [(p["pid"], p["contenedor"]) for p in datos["procesos"]] == [(10, "web")]


def test_contenedor_sin_procesos(proc):  # noqa: F811
    datos = crearProcesos(proc, Reloj()).leerContenedor("parado", "f" * 64)
    assert datos["procesos"] == [] and datos["consumo"] is None


def test_red_de_un_contenedor(proc):  # noqa: F811
    reloj = Reloj()
    lector = trafico.LectorTrafico(crearLector(proc), clienteFalso, reloj=reloj)
    lector.leer()
    proc.escribir("10/net/dev", CABECERA_DEV + lineaDev("eth0", 300, 200))
    reloj.ahora += 2
    red = lector.leerContenedor("web")
    assert (red["tipo"], red["dueno"], red["total"], red["omitidas"]) == ("propia", "web", 1, 0)
    assert [(c["ip"], c["direccion"], c["puerto"]) for c in red["conexiones"]] == [("172.17.0.1", "entrante", 80)]
    assert red["velocidad"]["recibidosBps"] == 100


def test_el_tope_no_lo_gastan_otros_contenedores(proc):  # noqa: F811
    lector = trafico.LectorTrafico(crearLector(proc), clienteFalso, maxConexiones=1)
    assert lector.leer()["conexiones"][0]["contenedor"] == "servidor"
    assert len(lector.leerContenedor("web")["conexiones"]) == 1


def test_contenedor_recien_arrancado_no_espera_a_la_cache(proc, monkeypatch):  # noqa: F811
    reloj, estado = Reloj(), {}
    lector = trafico.LectorTrafico(crearLector(proc), lambda: clienteFalso(estado), reloj=reloj)
    estado["pid"] = 0  # todavía arrancando: no se puede leer su red
    assert lector.leerContenedor("web")["total"] == 0
    estado["pid"] = 10
    reloj.ahora += 2
    assert lector.leerContenedor("web", enMarcha=False)["total"] == 0
    reloj.ahora += 2
    assert lector.leerContenedor("web")["total"] == 1


def test_docker_caido_avisa(proc):  # noqa: F811
    red = trafico.LectorTrafico(crearLector(proc), lambda: clienteFalso({"caido": True})).leerContenedor("web")
    assert "Docker no responde" in red["aviso"]
    assert (red["tipo"], red["conexiones"], red["velocidad"]) == (None, [], None)


def test_tipos_de_red():
    assert trafico.redesContenedores([
        crudo("1", "web"), crudo("2", "ha", "host"), crudo("3", "solo", "none"),
        crudo("4", "torrent", "container:1"), crudo("5", "huerfano", "container:9"),
    ]) == {"web": ("propia", "web"), "ha": ("host", ""), "solo": ("ninguna", ""),
           "torrent": ("compartida", "web"), "huerfano": ("compartida", "9")}


# ── Endpoint ────────────────────────────────────────────────────────────────
@pytest.fixture
def conDocker(main, monkeypatch):  # noqa: F811
    def obtener(referencia: str) -> SimpleNamespace:
        if referencia != "web":
            raise docker.errors.NotFound("no")
        return SimpleNamespace(id=ID_WEB, name="web", status="running")

    monkeypatch.setattr(main, "get_docker", lambda: SimpleNamespace(containers=SimpleNamespace(get=obtener)))


def test_endpoint(cliente, conDocker):  # noqa: F811
    datos = cliente.get("/api/containers/web/actividad").json()
    assert datos["activo"] and datos["estado"] == "running"
    assert len(datos["procesos"]) == 1 and datos["red"]["total"] == 1
    assert cliente.get("/api/containers/otro/actividad").status_code == 404


def test_endpoint_sin_pid_host(cliente, conDocker, proc):  # noqa: F811
    proc.escribir("1/cgroup", "0::/\n")
    datos = cliente.get("/api/containers/web/actividad").json()
    assert datos["activo"] is False and "pid: host" in datos["motivo"]


def test_endpoint_exige_sesion(cliente, conDocker):  # noqa: F811
    cliente.post("/api/auth/logout")
    assert cliente.get("/api/containers/web/actividad").status_code == 401


# ── Cambios entre lecturas (app.js) ─────────────────────────────────────────
ARNES = r"""
const fs = require('fs'), vm = require('vm');
const { fichero, antes, despues } = JSON.parse(fs.readFileSync(0, 'utf8'));
const nada = () => {};
const contexto = vm.createContext({
  console, window: { addEventListener: nada }, document: { addEventListener: nada },
  location: { hash: '' }, localStorage: { getItem: () => null, setItem: nada }, setTimeout: nada, setInterval: nada,
});
vm.runInContext(fs.readFileSync(fichero, 'utf8'), contexto);
contexto.entrada = { antes, despues };
process.stdout.write(JSON.stringify(vm.runInContext('liveChanges(entrada.antes, entrada.despues)', contexto)));
"""


def proceso(pid: int, nombre: str) -> dict:
    return {"pid": pid, "nombre": nombre}


def conexion(ip: str, estado: str = "ESTABLISHED", cliente: int = 5000) -> dict:  # noqa: F811
    return {"direccion": "entrante", "ip": ip, "puerto": 80, "puertoCliente": cliente, "origen": "", "estado": estado}


def lectura(procesos: list | None = None, conexiones: list | None = None, **red: object) -> dict:
    return {"procesos": procesos or [],
            "red": {"aviso": None, "omitidas": 0, "dueno": "web", "conexiones": conexiones or [], **red}}


def cambios(antes: dict, despues: dict) -> list[tuple[str, str]]:
    if shutil.which("node") is None:
        pytest.skip("hace falta Node.js")
    entrada = json.dumps({"fichero": str(ESTATICOS / "app.js"), "antes": antes, "despues": despues})
    resultado = subprocess.run(["node", "-e", ARNES], input=entrada, capture_output=True, encoding="utf-8", timeout=30)
    assert resultado.returncode == 0, resultado.stderr
    return [(e["kind"], e["what"]) for e in json.loads(resultado.stdout)["events"]]


def test_cambios_de_procesos():
    antes = lectura([proceso(1, "sh"), proceso(2, "cron")])
    despues = lectura([proceso(1, "nginx"), proceso(3, "curl")])
    assert cambios(antes, despues) == [("info", "Proceso"), ("new", "Proceso nuevo"), ("end", "Proceso terminado")]
    assert cambios(antes, antes) == []


def test_cambios_de_conexiones():
    abierta, cerrandose = lectura(None, [conexion("1.1.1.1")]), lectura(None, [conexion("1.1.1.1", "TIME_WAIT")])
    assert cambios(lectura(), abierta) == [("new", "Conexión entrante")]
    assert cambios(abierta, cerrandose) == [("end", "Conexión cerrada")]
    # El cierre se cuenta una sola vez.
    assert cambios(cerrandose, lectura()) == []
    assert cambios(lectura(), cerrandose) == [("info", "Conexión entrante breve")]


@pytest.mark.parametrize("parcial", [{"aviso": "Docker no responde"}, {"omitidas": 3}, {"dueno": ""}])
def test_una_lista_incompleta_no_inventa_cierres(parcial):
    assert cambios(lectura(None, [conexion("1.1.1.1")]), lectura(None, [], **parcial)) == []
