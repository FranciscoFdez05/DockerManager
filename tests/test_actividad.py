"""Tests de la ventana Actividad: ritmos.py, procesos.py, trafico.py y sus endpoints."""

import os
import sys
from types import SimpleNamespace

import docker.errors
import pytest
from fastapi.testclient import TestClient

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, RAIZ)

import conexiones  # noqa: E402
import procesos  # noqa: E402
import seguridad  # noqa: E402
import trafico  # noqa: E402
from conexiones import SocketTcp  # noqa: E402
from ritmos import CalculadorRitmo  # noqa: E402

ID_WEB = "a" * 64
ID_PROPIO = "c" * 64
CABECERA_TCP = "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n"
CABECERA_DEV = "Inter-|   Receive | Transmit\n face |bytes packets |bytes packets\n"
RUTAS = ("Iface\tDestination\tGateway\tFlags\tRefCnt\tUse\tMetric\tMask\tMTU\tWindow\tIRTT\n"
         "eth0\t00000000\t0101A8C0\t0003\t0\t0\t0\t00000000\t0\t0\t0\n"
         "tun0\t00000000\t00000000\t0001\t0\t0\t0\t00000080\t0\t0\t0\n"
         "docker0\t000011AC\t00000000\t0001\t0\t0\t0\t0000FFFF\t0\t0\t0\n")
CRUDOS = [{"Id": ID_WEB, "Names": ["/web"], "State": "running", "HostConfig": {"NetworkMode": "bridge"},
           "NetworkSettings": {"Networks": {"bridge": {"IPAddress": "172.17.0.2", "Gateway": "172.17.0.1"}}}}]


class Reloj:
    """Reloj manual."""

    def __init__(self) -> None:
        self.ahora = 100.0

    def __call__(self) -> float:
        return self.ahora


def lineaTcp(local: str, remota: str, estado: str) -> str:
    return f"   0: {local} {remota} {estado} 00000000:00000000 00:00000000 00000000  1000        0 12345\n"


def lineaDev(nombre: str, recibidos: int, enviados: int) -> str:
    return f"{nombre:>6}: {recibidos} 1 0 0 0 0 0 0 {enviados} 1 0 0 0 0 0 0\n"


def textoStat(pid: int, nombre: str, ticks: int, inicio: int = 1000) -> str:
    return f"{pid} ({nombre}) S 1 {pid} {pid} 0 -1 4194304 0 0 0 0 {ticks} 0 0 0 20 0 3 0 {inicio} 1000 50\n"


class ProcFalso:
    """Árbol /proc en un directorio temporal."""

    def __init__(self, raiz) -> None:
        self.raiz = raiz
        self.escribir("self/cgroup", "0::/\n")
        self.escribir("meminfo", "MemTotal:       1000 kB\nMemFree: 1 kB\n")
        self.escribir("uptime", "500.50 100.00\n")

    def escribir(self, ruta: str, texto: str) -> None:
        destino = self.raiz / ruta
        destino.parent.mkdir(parents=True, exist_ok=True)
        destino.write_text(texto)

    def proceso(self, pid: int, nombre: str, ticks: int, cgroup: str, uid: int = 0, kb: int | None = 100) -> None:
        self.escribir(f"{pid}/stat", textoStat(pid, nombre, ticks))
        memoria = "" if kb is None else f"VmRSS:\t     {kb} kB\n"
        self.escribir(f"{pid}/status", f"Name:\t{nombre}\nUid:\t1\t{uid}\t1\t1\n{memoria}")
        self.escribir(f"{pid}/cgroup", cgroup)
        self.escribir(f"{pid}/cmdline", f"{nombre}\0--password=secreto\0")

    def red(self, pid: int, tcp: str, dev: str) -> None:
        self.escribir(f"{pid}/net/tcp", CABECERA_TCP + tcp)
        self.escribir(f"{pid}/net/dev", CABECERA_DEV + dev)
        self.escribir(f"{pid}/net/route", RUTAS)


@pytest.fixture
def proc(tmp_path):
    falso = ProcFalso(tmp_path)
    falso.proceso(1, "systemd", 100, "0::/../../init.scope\n")
    falso.proceso(10, "mi (app) x", 200, f"0::/../docker-{ID_WEB}.scope\n", uid=1000, kb=250)
    falso.proceso(20, "python", 0, "0::/\n")
    falso.proceso(30, "kthreadd", 0, "0::/../..\n", kb=None)
    # Servidor: SSH desde la LAN, dos sockets a 1.1.1.1:443 y bucle local.
    falso.red(1, lineaTcp("0201A8C0:0016", "00000000:0000", "0A")
              + lineaTcp("0201A8C0:0016", "3201A8C0:C738", "01")
              + lineaTcp("0201A8C0:D431", "01010101:01BB", "01")
              + lineaTcp("0201A8C0:D432", "01010101:01BB", "06")
              + lineaTcp("0100007F:1F90", "0100007F:D000", "01"),
              lineaDev("lo", 9, 9) + lineaDev("eth0", 1000, 2000) + lineaDev("docker0", 5, 5) + lineaDev("veth1", 5, 5))
    falso.red(10, lineaTcp("020011AC:0050", "00000000:0000", "0A")
              + lineaTcp("020011AC:0050", "010011AC:9000", "01"),
              lineaDev("lo", 9, 9) + lineaDev("eth0", 100, 200))
    return falso


def crearLector(proc: ProcFalso) -> conexiones.LectorProc:
    return conexiones.LectorProc(str(proc.raiz), obtenerPid=lambda: 20)


def clienteFalso(estado: dict | None = None) -> SimpleNamespace:
    estado = estado if estado is not None else {}

    def containers(all: bool = False) -> list[dict]:
        estado["listados"] = estado.get("listados", 0) + 1
        if estado.get("caido"):
            raise docker.errors.DockerException("sin socket")
        return CRUDOS

    return SimpleNamespace(api=SimpleNamespace(containers=containers,
                                               inspect_container=lambda i: {"State": {"Pid": estado.get("pid", 10)}}))


# ── ritmos.py ────────────────────────────────────────────────────────────────
def test_ritmo_por_diferencia():
    reloj = Reloj()
    ritmo = CalculadorRitmo(reloj)
    assert ritmo.calcular({"a": 10, "b": 50}) == {}
    reloj.ahora += 2
    # "b" retrocede (contador reiniciado) y "c" es nueva: sin velocidad.
    assert ritmo.calcular({"a": 30, "b": 5, "c": 1}) == {"a": 10.0}


def test_ritmo_descarta_una_referencia_vieja_o_del_mismo_instante():
    reloj = Reloj()
    ritmo = CalculadorRitmo(reloj, antiguedadMaxima=30)
    ritmo.calcular({"a": 0})
    assert ritmo.calcular({"a": 5}) == {}
    reloj.ahora += 31
    assert ritmo.calcular({"a": 100}) == {}


# ── procesos.py ──────────────────────────────────────────────────────────────
def crearProcesos(proc: ProcFalso, reloj: Reloj, resolver=None, **opciones) -> procesos.LectorProcesos:
    nombres = {ID_WEB: "web", ID_PROPIO: "dockermanager"}
    return procesos.LectorProcesos(crearLector(proc), resolver or (lambda i: nombres.get(i, i)), reloj=reloj,
                                   ticksSegundo=100, idPropio=ID_PROPIO, **opciones)


def porPid(datos: dict) -> dict[int, dict]:
    return {p["pid"]: p for p in datos["procesos"]}


def test_procesos_cpu_memoria_y_contenedor(proc):
    reloj = Reloj()
    lector = crearProcesos(proc, reloj)
    assert all(p["cpu"] is None for p in lector.leer()["procesos"])
    proc.escribir("10/stat", textoStat(10, "mi (app) x", 500))
    reloj.ahora += 2
    datos = lector.leer()
    filas = porPid(datos)
    assert datos["total"] == 4 and datos["hilos"] == 12
    app = filas[10]
    assert app["nombre"] == "mi (app) x"
    assert app["cpu"] == 150.0  # 300 ticks en 2 s a 100 ticks/s: núcleo y medio
    assert (app["memoria"], app["memoriaPct"], app["uid"], app["segundos"]) == (250 * 1024, 25.0, 1000, 490)
    assert [filas[p]["contenedor"] for p in (1, 10, 20, 30)] == ["", "web", "dockermanager", ""]
    assert filas[30]["memoria"] == 0  # hilo del kernel
    assert datos["grupos"][0] == {"nombre": "web", "procesos": 1, "cpu": 150.0, "memoria": 250 * 1024}


def test_pid_reutilizado_no_hereda_la_cpu(proc):
    reloj = Reloj()
    lector = crearProcesos(proc, reloj)
    lector.leer()
    proc.escribir("10/stat", textoStat(10, "otro", 900, inicio=2000))
    reloj.ahora += 2
    assert porPid(lector.leer())[10]["cpu"] is None


def test_argumentos_ocultos_por_defecto(proc):
    assert "secreto" not in str(crearProcesos(proc, Reloj()).leer())
    datos = crearProcesos(proc, Reloj(), mostrarArgumentos=True).leer()
    assert porPid(datos)[1]["argumentos"] == "systemd --password=secreto"


def test_proceso_terminado_o_corrupto_se_ignora(proc):
    (proc.raiz / "10" / "status").unlink()
    proc.escribir("30/stat", "basura")
    assert set(porPid(crearProcesos(proc, Reloj()).leer())) == {1, 20}


def test_docker_caido_deja_el_id_corto_y_no_insiste(proc):
    llamadas = []

    def resolver(referencia: str) -> str:
        llamadas.append(referencia)
        raise docker.errors.DockerException("sin socket")

    filas = porPid(crearProcesos(proc, Reloj(), resolver).leer())
    assert filas[10]["contenedor"] == ID_WEB[:12]
    assert len(llamadas) == 1


def test_lecturas_seguidas_comparten_resultado(proc):
    reloj = Reloj()
    lector = crearProcesos(proc, reloj)
    primera = lector.leer()
    reloj.ahora += 0.5
    assert lector.leer() is primera


@pytest.mark.parametrize("cgroup, propio, esperado", [
    (f"12:cpu:/docker/{ID_WEB}\n", "x", ID_WEB),                       # cgroup v1
    (f"0::/../{ID_WEB}/docker/{'b' * 64}\n", "0::/\n", ID_WEB),        # Docker dentro de Docker
    ("0::/\n", "0::/\n", ID_PROPIO),
    ("0::/user.slice\n", "0::/user.slice\n", ""),                      # app sin contenedor
    ("", "", ""),
])
def test_id_contenedor(cgroup, propio, esperado):
    assert procesos.idContenedor(cgroup, propio, ID_PROPIO) == esperado


# ── trafico.py ───────────────────────────────────────────────────────────────
@pytest.mark.parametrize("ip, ambito", [
    ("172.17.0.2", "docker"), ("192.168.1.5", "lan"), ("100.64.0.1", "lan"), ("fe80::1", "lan"),
    ("8.8.8.8", "internet"), ("2606:4700::1111", "internet"),
])
def test_ambito(ip, ambito):
    assert trafico.clasificarAmbito(ip, {"172.17.0.2": "web"}) == ambito


def test_trafico_completo(proc):
    reloj = Reloj()
    lector = trafico.LectorTrafico(crearLector(proc), clienteFalso, reloj=reloj)
    primera = lector.leer()
    assert primera["servidor"]["recibidosBps"] is None
    proc.escribir("1/net/dev", CABECERA_DEV + lineaDev("eth0", 3000, 2000) + lineaDev("docker0", 5, 5)
                  + lineaDev("veth1", 5, 5))
    reloj.ahora += 2
    datos = lector.leer()
    assert datos["aviso"] is None and datos["omitidas"] == 0
    assert datos["totales"] == {"conexiones": 4, "entrantes": 2, "salientes": 2, "establecidas": 3,
                                "lan": 1, "internet": 2, "docker": 1}
    # Solo la interfaz de la ruta por defecto: docker0 contaría dos veces.
    assert datos["servidor"] == {"recibidos": 3000, "recibidosBps": 1000, "enviados": 2000, "enviadosBps": 0}
    assert [(i["nombre"], i["principal"]) for i in datos["interfaces"]] == [("eth0", True), ("docker0", False)]
    assert [(c["nombre"], c["recibidos"]) for c in datos["contenedores"]] == [("web", 100)]
    assert datos["salientes"] == [{"ip": "1.1.1.1", "origen": "", "ambito": "internet", "conexiones": 2,
                                   "establecidas": 1, "contenedores": ["servidor"], "puertos": [443]}]
    web = next(c for c in datos["conexiones"] if c["contenedor"] == "web")
    assert web == {"contenedor": "web", "direccion": "entrante", "ip": "172.17.0.1", "puerto": 80,
                   "puertoCliente": 36864, "origen": "servidor", "ambito": "docker", "estado": "ESTABLISHED"}


def test_tope_de_conexiones_no_afecta_a_los_totales(proc):
    datos = trafico.LectorTrafico(crearLector(proc), clienteFalso, maxConexiones=3).leer()
    assert (len(datos["conexiones"]), datos["omitidas"], datos["totales"]["conexiones"]) == (3, 1, 4)
    assert all(c["estado"] == "ESTABLISHED" for c in datos["conexiones"])


def test_docker_caido_muestra_el_servidor_y_se_recupera(proc):
    estado = {"caido": True}
    reloj = Reloj()
    lector = trafico.LectorTrafico(crearLector(proc), lambda: clienteFalso(estado), reloj=reloj)
    datos = lector.leer()
    assert "Docker no responde" in datos["aviso"]
    assert {c["contenedor"] for c in datos["conexiones"]} == {"servidor"}
    estado["caido"] = False
    reloj.ahora += 2
    datos = lector.leer()
    assert datos["aviso"] is None and len(datos["contenedores"]) == 1


def test_contenedores_en_cache_hasta_que_uno_desaparece(proc):
    estado: dict = {}
    reloj = Reloj()
    lector = trafico.LectorTrafico(crearLector(proc), lambda: clienteFalso(estado), reloj=reloj)
    lector.leer()
    reloj.ahora += 2
    lector.leer()
    assert estado["listados"] == 1
    (proc.raiz / "10" / "net" / "tcp").unlink()
    for _ in range(2):
        reloj.ahora += 2
        lector.leer()
    assert estado["listados"] == 2


def test_ranking_limita_por_ambito():
    sockets = [SocketTcp("10.0.0.1", 5000, f"192.168.1.{n}", 80, "01") for n in range(1, 31) for _ in range(2)]
    sockets.append(SocketTcp("10.0.0.1", 5000, "8.8.8.8", 53, "01"))
    filas = trafico.ranking(trafico.conexionesAbiertas("web", sockets, {}), conexiones.saliente)
    assert sum(f["ambito"] == "lan" for f in filas) == trafico.maxPorRanking
    assert filas[-1]["ip"] == "8.8.8.8"


def test_interfaces_sin_ruta_por_defecto():
    assert trafico.interfacesPrincipales("", ["eth0", "docker0", "br-1", "wlan0"]) == {"eth0", "wlan0"}


def test_interfaces_corruptas_se_ignoran():
    assert list(trafico.parsearInterfaces(CABECERA_DEV + "basura\n" + lineaDev("eth0", 1, 2))) == ["eth0"]


# ── Endpoints ────────────────────────────────────────────────────────────────
RUTAS_API = ("/api/actividad/procesos", "/api/actividad/red")


@pytest.fixture(scope="module")
def main():
    anterior = os.getcwd()
    os.chdir(RAIZ)  # StaticFiles se monta con la ruta relativa "static"
    try:
        import main as modulo
    finally:
        os.chdir(anterior)
    return modulo


@pytest.fixture
def cliente(main, proc, tmp_path, monkeypatch):
    monkeypatch.setattr(main, "_credenciales", seguridad.AlmacenCredenciales(str(tmp_path / "config.json")))
    monkeypatch.setattr(main, "_sesion", seguridad.GestorSesion(str(tmp_path / "session.json"), "clave", 3600))
    monkeypatch.setattr(main.cfg_ini, "BCRYPT_COST", 4)
    monkeypatch.setattr(main, "_lectorProcesos", crearProcesos(proc, Reloj()))
    monkeypatch.setattr(main, "_lectorTrafico", trafico.LectorTrafico(crearLector(proc), clienteFalso))
    nuevo = TestClient(main.app)
    assert nuevo.post("/api/auth/setup", json={"username": "admin", "password": "secreto123",
                                               "confirm": "secreto123"}).status_code == 200
    return nuevo


@pytest.mark.parametrize("ruta", RUTAS_API)
def test_endpoint_exige_sesion(cliente, ruta):
    assert cliente.get(ruta).status_code == 200
    cliente.post("/api/auth/logout")
    assert cliente.get(ruta).status_code == 401


def test_endpoints_devuelven_datos(cliente):
    datosProcesos, datosRed = (cliente.get(ruta).json() for ruta in RUTAS_API)
    assert datosProcesos["activo"] and datosProcesos["total"] == 4
    assert datosRed["activo"] and datosRed["totales"]["conexiones"] == 4


@pytest.mark.parametrize("ruta", RUTAS_API)
def test_endpoint_sin_pid_host_explica_el_motivo(cliente, proc, ruta):
    proc.escribir("1/cgroup", "0::/\n")
    datos = cliente.get(ruta).json()
    assert datos["activo"] is False and "pid: host" in datos["motivo"]
