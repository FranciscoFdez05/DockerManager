"""Tests del historial de eventos: traducción, escucha, guardado y /api/eventos."""

import os
import sys
import threading

import pytest
from fastapi.testclient import TestClient

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, RAIZ)

import eventos  # noqa: E402
from eventos import EscuchaEventos, Evento, TraductorEventos  # noqa: E402
from registro import RegistroActividad  # noqa: E402

SEGUNDO = 1_000_000_000
BASE = 1_700_000_000 * SEGUNDO


def crudo(accion: str, momento: int = BASE, ident: str = "a" * 64, **atributos: str) -> dict:
    """Evento como los de ``client.events(decode=True)``."""
    return {"Type": "container", "Action": accion, "timeNano": momento,
            "Actor": {"ID": ident, "Attributes": {"name": "web", "com.docker.compose.project": "tienda", **atributos}}}


# ── Traducción ────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("accion, tipo", [
    ("create", "creado"), ("start", "arrancado"), ("oom", "sin_memoria"), ("pause", "pausado"), ("unpause", "reanudado"),
    ("destroy", "borrado"), ("health_status: healthy", "salud_bien"), ("health_status: unhealthy", "salud_mal"),
])
def test_acciones_que_se_guardan(accion, tipo):
    assert TraductorEventos().traducir(crudo(accion)) == Evento(BASE, "a" * 64, "web", "tienda", tipo)


@pytest.mark.parametrize("accion", ["exec_create: curl localhost", "exec_start: curl", "exec_die", "kill", "stop", "restart",
                                    "archive-path", "top", "health_status: starting", ""])
def test_el_ruido_se_descarta(accion):
    assert TraductorEventos().traducir(crudo(accion)) is None


@pytest.mark.parametrize("codigo, tipo", [("0", "terminado"), ("1", "caida"), ("137", "caida")])
def test_terminar_por_su_cuenta(codigo, tipo):
    evento = TraductorEventos().traducir(crudo("die", exitCode=codigo))
    assert (evento.tipo, evento.codigo) == (tipo, int(codigo))


def test_parada_pedida_no_es_una_caida():
    traductor = TraductorEventos()
    traductor.traducir(crudo("kill", BASE))
    assert traductor.traducir(crudo("die", BASE + 10 * SEGUNDO, exitCode="137")).tipo == "parado"
    # La señal ya se ha gastado: si vuelve a morir solo, es una caída.
    assert traductor.traducir(crudo("die", BASE + 12 * SEGUNDO, exitCode="1")).tipo == "caida"


def test_una_senal_antigua_o_de_otro_contenedor_no_tapa_la_caida():
    traductor = TraductorEventos()
    traductor.traducir(crudo("kill", BASE))
    assert traductor.traducir(crudo("die", BASE, ident="b" * 64, exitCode="1")).tipo == "caida"
    assert traductor.traducir(crudo("die", BASE + 60 * SEGUNDO, exitCode="1")).tipo == "caida"


@pytest.mark.parametrize("raro", [{}, {"Type": "network", "Action": "create"}, {"Type": "container", "Action": "start"},
                                  {**crudo("start"), "timeNano": None}])
def test_eventos_incompletos(raro):
    assert TraductorEventos().traducir(raro) is None


def test_codigo_ilegible_cuenta_como_caida():
    evento = TraductorEventos().traducir(crudo("die", exitCode="?"))
    assert (evento.tipo, evento.codigo) == ("caida", None)


# ── Guardado ──────────────────────────────────────────────────────────────────
@pytest.fixture
def reg(tmp_path):
    repositorio = RegistroActividad(str(tmp_path / "registro.db"), reloj=lambda: BASE / SEGUNDO)
    yield repositorio
    repositorio.cerrar()


def evento(momento: int = BASE, contenedor: str = "web", tipo: str = "arrancado", codigo: int | None = None) -> Evento:
    return Evento(momento, contenedor * 8, contenedor, "tienda", tipo, codigo)


def test_guardar_y_consultar(reg):
    assert reg.ultimoEvento() is None and reg.consultarEventos() == []
    reg.registrarEvento(evento())
    reg.registrarEvento(evento(BASE + SEGUNDO, "db", "caida", 1))
    reg.registrarEvento(evento(BASE + SEGUNDO, "db", "caida", 1))  # repetido al reconectar
    assert reg.ultimoEvento() == BASE + SEGUNDO
    filas = reg.consultarEventos()
    assert [f["contenedor"] for f in filas] == ["db", "web"]
    assert filas[0] == {"momento": BASE / SEGUNDO + 1, "contenedor": "db", "stack": "tienda", "tipo": "caida", "codigo": 1}
    assert [f["contenedor"] for f in reg.consultarEventos(contenedor="web")] == ["web"]
    assert len(reg.consultarEventos(limite=1)) == 1


def test_retencion_y_tope(reg):
    reg.registrarEvento(evento(BASE - 31 * 86400 * SEGUNDO))
    for i in range(5):
        reg.registrarEvento(evento(BASE - i))
    assert reg.purgar(30) == 1
    assert reg.limitarFilas(3) == 2
    assert reg.ultimoEvento() == BASE and len(reg.consultarEventos()) == 3


# ── Escucha ───────────────────────────────────────────────────────────────────
class FlujoFalso:
    """Entrega unos eventos y luego se queda en silencio hasta que lo cierran."""

    def __init__(self, crudos: list[dict]) -> None:
        self._crudos, self.cerrado = iter(crudos), threading.Event()

    def __iter__(self):
        yield from self._crudos
        self.cerrado.wait(10)

    def close(self) -> None:
        self.cerrado.set()


def test_escucha_reconecta_desde_lo_ultimo_guardado(reg):
    pedidos, listo = [], threading.Event()
    ultimo = FlujoFalso([crudo("start", BASE + 5), crudo("pause", BASE + 7)])

    def abrir(desde: str):
        pedidos.append(desde)
        if len(pedidos) == 1:
            return [crudo("start", BASE + 5)]  # se corta enseguida
        if len(pedidos) == 2:
            raise ConnectionError("Docker se está reiniciando")
        return ultimo

    def guardar(nuevo: Evento) -> None:
        reg.registrarEvento(nuevo)
        if nuevo.tipo == "pausado":
            listo.set()

    escucha = EscuchaEventos(abrir, guardar, reg.ultimoEvento, esperaReintento=0.01)
    escucha.iniciar()
    assert listo.wait(5)
    escucha.detener()
    assert ultimo.cerrado.is_set() and not escucha._hilo.is_alive()
    assert pedidos == ["1.000000000", "1700000000.000000005", "1700000000.000000005"]
    assert [f["tipo"] for f in reg.consultarEventos()] == ["pausado", "arrancado"]


def test_un_fallo_al_guardar_no_para_la_escucha():
    intentos, listo = [], threading.Event()

    def guardar(nuevo: Evento) -> None:
        intentos.append(nuevo)
        if len(intentos) == 1:
            raise OSError("disco lleno")
        listo.set()

    escucha = EscuchaEventos(lambda desde: [crudo("start")], guardar, lambda: None, esperaReintento=0.01)
    escucha.iniciar()
    assert listo.wait(5)
    escucha.detener()


def test_cerrar_un_flujo_ya_terminado_no_lanza():
    class Roto:
        def close(self) -> None:
            raise AttributeError("fp")
    eventos.cerrarFlujo(Roto())
    eventos.cerrarFlujo(None)


# ── API ───────────────────────────────────────────────────────────────────────
@pytest.fixture(scope="module")
def main():
    anterior = os.getcwd()
    os.chdir(RAIZ)  # StaticFiles se monta con la ruta relativa "static"
    try:
        import main as modulo
    finally:
        os.chdir(anterior)
    return modulo


def test_api(main, reg, monkeypatch):
    monkeypatch.setattr(main, "_registro", reg)
    monkeypatch.setattr(main, "load_config", lambda: {"username": "admin"})
    monkeypatch.setattr(main, "_sesion_valida", lambda token: token == "buena")
    reg.registrarEvento(evento())
    cliente = TestClient(main.app)
    assert cliente.get("/api/eventos").status_code == 401
    cliente.cookies.set("dm_session", "buena")
    datos = cliente.get("/api/eventos").json()
    assert datos["activo"] is True and [e["contenedor"] for e in datos["eventos"]] == ["web"]
    assert cliente.get("/api/eventos?contenedor=otro").json()["eventos"] == []


@pytest.mark.parametrize("fichero", ["Dockerfile", "install.sh"])
def test_los_modulos_se_copian_al_desplegar(fichero):
    with open(os.path.join(RAIZ, fichero), encoding="utf-8") as contenido:
        texto = contenido.read()
    assert " eventos.py" in texto and " seguidorLogs.py" in texto
