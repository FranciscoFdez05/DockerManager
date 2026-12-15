"""Tests de conexiones.py: parser de /proc/net/tcp, clasificación y muestreo."""

import logging
import os
import sys
from types import SimpleNamespace

import docker.errors
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import conexiones  # noqa: E402
from conexiones import Conexion, SocketTcp  # noqa: E402

CABECERA = "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n"


def linea(local: str, remota: str, estado: str) -> str:
    return f"   0: {local} {remota} {estado} 00000000:00000000 00:00000000 00000000  1000        0 12345\n"


# 172.17.0.2:80 en escucha; 192.168.1.50:51000 conectado a él; salida a 1.1.1.1:443;
# y una conexión por el bucle local que no debe contar.
TCP4 = CABECERA + (
    linea("020011AC:0050", "00000000:0000", "0A")
    + linea("020011AC:0050", "3201A8C0:C738", "01")
    + linea("020011AC:D431", "01010101:01BB", "06")
    + linea("0100007F:1F90", "0100007F:D000", "01")
)


def test_parsea_ipv4_en_orden_de_bytes_del_kernel():
    sockets = conexiones.parsearTablaTcp(TCP4)
    assert sockets[0] == SocketTcp("172.17.0.2", 80, "0.0.0.0", 0, "0A")
    assert sockets[1] == SocketTcp("172.17.0.2", 80, "192.168.1.50", 51000, "01")


def test_parsea_ipv6_y_traduce_las_ipv4_mapeadas():
    texto = CABECERA + linea("0000000000000000FFFF00000200A8C0:01BB", "0000000000000000FFFF0000090A000A:C000", "01")
    socket = conexiones.parsearTablaTcp(texto)[0]
    assert socket.ipLocal == "192.168.0.2"
    assert socket.ipRemota == "10.0.10.9"
    assert socket.puertoLocal == 443


def test_parsea_ipv6_real():
    # 2001:db8::1 escrito como 4 palabras little endian
    texto = CABECERA + linea("B80D0120000000000000000001000000:0016", "00000000000000000000000000000000:0000", "0A")
    assert conexiones.parsearTablaTcp(texto)[0].ipLocal == "2001:db8::1"


def test_lineas_corruptas_se_ignoran():
    texto = CABECERA + "basura\n" + "   1: ZZZ:0050 00000000:0000 0A\n" + linea("0100007F:0050", "00000000:0000", "0A")
    assert len(conexiones.parsearTablaTcp(texto)) == 1


def test_fichero_vacio():
    assert conexiones.parsearTablaTcp("") == []


def test_clasifica_entrantes_y_salientes_e_ignora_el_bucle_local():
    resultado = conexiones.clasificar(conexiones.parsearTablaTcp(TCP4), {"1.1.1.1": "dns"})
    assert set(resultado) == {
        Conexion("entrante", "192.168.1.50", 80, ""),
        Conexion("saliente", "1.1.1.1", 443, "dns"),
    }


def test_varias_conexiones_del_mismo_cliente_cuentan_una():
    sockets = [
        SocketTcp("10.0.0.2", 80, "0.0.0.0", 0, "0A"),
        SocketTcp("10.0.0.2", 80, "10.0.0.9", 40000, "01"),
        SocketTcp("10.0.0.2", 80, "10.0.0.9", 40001, "06"),
    ]
    assert conexiones.clasificar(sockets) == [Conexion("entrante", "10.0.0.9", 80)]


def test_estados_sin_conexion_no_cuentan():
    sockets = [SocketTcp("10.0.0.2", 5000, "8.8.8.8", 53, "02"), SocketTcp("10.0.0.2", 5001, "8.8.8.8", 53, "07")]
    assert conexiones.clasificar(sockets) == []


def test_escaneo_a_medias_cuenta_como_entrante():
    sockets = [SocketTcp("10.0.0.2", 22, "0.0.0.0", 0, "0A"), SocketTcp("10.0.0.2", 22, "203.0.113.5", 6000, "03")]
    assert conexiones.clasificar(sockets) == [Conexion("entrante", "203.0.113.5", 22)]


CRUDOS = [
    {"Id": "a" * 64, "Names": ["/web"], "State": "running", "HostConfig": {"NetworkMode": "tienda_default"},
     "NetworkSettings": {"Networks": {"tienda_default": {"IPAddress": "172.18.0.2", "Gateway": "172.18.0.1"}}}},
    {"Id": "b" * 64, "Names": ["/db"], "State": "running", "HostConfig": {"NetworkMode": "tienda_default"},
     "NetworkSettings": {"Networks": {"tienda_default": {"IPAddress": "172.18.0.3", "Gateway": "172.18.0.1"}}}},
    {"Id": "c" * 64, "Names": ["/enhost"], "State": "running", "HostConfig": {"NetworkMode": "host"},
     "NetworkSettings": {"Networks": {"host": {}}}},
    {"Id": "d" * 64, "Names": ["/sidecar"], "State": "running", "HostConfig": {"NetworkMode": "container:" + "a" * 64}},
    {"Id": "e" * 64, "Names": ["/parado"], "State": "exited", "HostConfig": {"NetworkMode": "bridge"}},
    {"Id": "f" * 64, "Names": ["/muerto"], "State": "running", "HostConfig": {"NetworkMode": "bridge"}},
]


def test_etiquetas_de_ip_con_contenedores_y_pasarelas():
    etiquetas = conexiones.etiquetasIp(CRUDOS)
    assert etiquetas == {"172.18.0.2": "web", "172.18.0.3": "db", "172.18.0.1": "servidor"}


class FakeApi:
    def __init__(self) -> None:
        self.inspecciones: list[str] = []

    def containers(self, all: bool = False) -> list[dict]:
        return CRUDOS

    def inspect_container(self, idContenedor: str) -> dict:
        self.inspecciones.append(idContenedor)
        if idContenedor.startswith("f"):
            raise RuntimeError("ya no existe")
        return {"State": {"Pid": {"a": 100, "b": 200}[idContenedor[0]]}}


@pytest.fixture
def proc(tmp_path):
    """/proc falso: servidor (1), web (100) y db (200, sin tcp6)."""
    def escribir(pid: int, tcp: str, tcp6: str | None = CABECERA) -> None:
        carpeta = tmp_path / str(pid) / "net"
        carpeta.mkdir(parents=True)
        (carpeta / "tcp").write_text(tcp)
        if tcp6 is not None:
            (carpeta / "tcp6").write_text(tcp6)

    # Servidor: SSH en escucha y una sesión desde 192.168.1.50
    escribir(1, CABECERA + linea("00000000:0016", "00000000:0000", "0A") + linea("0A01A8C0:0016", "3201A8C0:E000", "01"))
    # web: escucha en 80; la recibe del servidor por docker-proxy y se conecta a db:5432
    escribir(100, CABECERA + linea("020012AC:0050", "00000000:0000", "0A")
             + linea("020012AC:0050", "010012AC:9000", "01")
             + linea("020012AC:A000", "030012AC:1538", "01"))
    escribir(200, CABECERA + linea("030012AC:1538", "00000000:0000", "0A")
             + linea("030012AC:1538", "020012AC:A000", "01"), tcp6=None)
    # El init del host y la app están en cgroups distintos (con pid: host).
    (tmp_path / "1" / "cgroup").write_text("0::/init.scope\n")
    (tmp_path / "self").mkdir()
    (tmp_path / "self" / "cgroup").write_text("0::/system.slice/docker-" + "9" * 64 + ".scope\n")
    return tmp_path


def test_comprobar_exige_ver_el_host(proc):
    conexiones.LectorProc(str(proc), obtenerPid=lambda: 4242).comprobar()
    with pytest.raises(conexiones.ProcNoDisponible, match="pid: host"):
        conexiones.LectorProc(str(proc), obtenerPid=lambda: 1).comprobar()


def test_comprobar_detecta_sin_pid_host_aunque_la_app_no_sea_el_pid_1(proc):
    # init: true en el compose: el PID 1 es el init del contenedor, en su mismo cgroup.
    (proc / "1" / "cgroup").write_text((proc / "self" / "cgroup").read_text())
    with pytest.raises(conexiones.ProcNoDisponible, match="pid: host"):
        conexiones.LectorProc(str(proc), obtenerPid=lambda: 7).comprobar()


def test_comprobar_sin_cgroup_legible(proc):
    (proc / "1" / "cgroup").unlink()
    with pytest.raises(conexiones.ProcNoDisponible):
        conexiones.LectorProc(str(proc), obtenerPid=lambda: 4242).comprobar()


def test_comprobar_sin_proc(tmp_path):
    with pytest.raises(conexiones.ProcNoDisponible, match="Linux"):
        conexiones.LectorProc(str(tmp_path), obtenerPid=lambda: 4242).comprobar()


def test_lector_sin_proceso_lanza_oserror(proc):
    with pytest.raises(OSError):
        conexiones.LectorProc(str(proc)).sockets(999)


def test_muestreo_completo(proc):
    api = FakeApi()
    cliente = SimpleNamespace(api=api)
    registradas: dict[str, set] = {}

    def registrar(nombre: str, lista: list[Conexion]) -> int:
        registradas[nombre] = set(lista)
        return len(lista)

    nombres = conexiones.NombresContenedores(lambda: CRUDOS)
    muestreador = conexiones.Muestreador(lambda: cliente, registrar,
                                         conexiones.LectorProc(str(proc), obtenerPid=lambda: 4242), nombres)
    assert muestreador.muestrear() == 4
    # Ni el de red host, ni el que comparte red, ni el parado se inspeccionan.
    assert sorted(i[0] for i in api.inspecciones) == ["a", "b", "f"]
    assert registradas == {
        "servidor": {Conexion("entrante", "192.168.1.50", 22)},
        "web": {Conexion("entrante", "172.18.0.1", 80, "servidor"), Conexion("saliente", "172.18.0.3", 5432, "db")},
        "db": {Conexion("entrante", "172.18.0.2", 5432, "web")},
    }
    assert nombres.resolver("aaaaaaaaaaaa") == "web"


def test_muestreo_sin_host_no_registra_nada(proc):
    muestreador = conexiones.Muestreador(lambda: pytest.fail("no debe llamar a Docker"), lambda *a: 0,
                                         conexiones.LectorProc(str(proc), obtenerPid=lambda: 1))
    assert muestreador.muestrear() == 0


def test_docker_caido_avisa_una_vez_y_al_recuperarse(proc, caplog):
    estado = {"caido": True}
    api = FakeApi()

    def cliente():
        if estado["caido"]:
            raise docker.errors.DockerException("socket no disponible")
        return SimpleNamespace(api=api)

    muestreador = conexiones.Muestreador(cliente, lambda nombre, lista: len(lista),
                                         conexiones.LectorProc(str(proc), obtenerPid=lambda: 4242))
    with caplog.at_level(logging.INFO, logger="conexiones"):
        assert muestreador.muestrear() == 0
        assert muestreador.muestrear() == 0
        estado["caido"] = False
        assert muestreador.muestrear() == 4
    mensajes = [r.getMessage() for r in caplog.records]
    assert sum("socket no disponible" in m for m in mensajes) == 1
    assert any("recuperado" in m for m in mensajes)
    assert not any(r.exc_info for r in caplog.records)


def test_nombres_resuelve_por_nombre_id_corto_y_recarga_si_falta():
    cargas = []
    reloj = [0.0]

    def cargar() -> list[dict]:
        cargas.append(1)
        return CRUDOS

    nombres = conexiones.NombresContenedores(cargar, caducidad=30, reloj=lambda: reloj[0])
    assert nombres.resolver("web") == "web"
    assert nombres.resolver("b" * 12) == "db"
    assert len(cargas) == 1
    # Referencia desconocida con la caché reciente: no se vuelve a llamar a Docker.
    assert nombres.resolver("borrado") == "borrado"
    assert len(cargas) == 1
    reloj[0] = 31
    assert nombres.resolver("borrado") == "borrado"
    assert len(cargas) == 2


def test_prefijo_corto_no_se_atribuye_a_nadie():
    nombres = conexiones.NombresContenedores(lambda: CRUDOS)
    assert nombres.resolver("a") == "a"
    assert nombres.resolver("aaaa") == "aaaa"
    assert nombres.resolver("A" * 12) == "A" * 12  # Docker solo usa hexadecimal en minúsculas
    assert nombres.resolver("a" * 64) == "web"
