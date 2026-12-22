"""Tests de los logs en vivo de varios contenedores (seguidorLogs.py y /ws/registros)."""

import os
import sys
import threading
import time
from types import SimpleNamespace

import docker.errors
import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, RAIZ)

import seguidorLogs  # noqa: E402
from seguidorLogs import SeguidorLogs, parsearContenedores, separarLineas  # noqa: E402

MARCA = b"2026-12-16T10:00:00.000000000Z "


class FlujoVivo:
    """Entrega unos trozos y sigue abierto, en silencio, hasta ``close``."""

    def __init__(self, *trozos: bytes, vivo: bool = True) -> None:
        self._trozos, self._vivo, self.cerrado = trozos, vivo, threading.Event()

    def __iter__(self):
        yield from self._trozos
        if self._vivo:
            self.cerrado.wait(10)

    def close(self) -> None:
        self.cerrado.set()


class ContenedorFalso:
    def __init__(self, nombre: str, *flujos: object) -> None:
        self.name = self.id = nombre
        self.status = "running"
        self.pedidos: list[dict] = []
        self.previo = b""  # lo que devuelve la búsqueda de errores recientes
        self.pedidoPrevio: dict = {}
        self._flujos = list(flujos)

    def logs(self, **opciones: object):
        if not opciones["follow"]:
            self.pedidoPrevio = opciones
            return iter([self.previo])
        self.pedidos.append(opciones)
        flujo = self._flujos.pop(0)
        if isinstance(flujo, Exception):
            raise flujo
        return flujo

    def reload(self) -> None:
        pass


def crearCliente(*contenedores: ContenedorFalso):
    """Fábrica de clientes de Docker con esos contenedores."""
    def buscar(referencia: str) -> ContenedorFalso:
        for contenedor in contenedores:
            if contenedor.name == referencia:
                return contenedor
        raise docker.errors.NotFound("no existe")
    return lambda: SimpleNamespace(containers=SimpleNamespace(get=buscar), close=lambda: None)


def recoger(seguidor: SeguidorLogs, cantidad: int) -> list[dict]:
    """Espera a tener esas líneas."""
    lineas: list[dict] = []
    limite = time.monotonic() + 5
    while len(lineas) < cantidad:
        assert time.monotonic() < limite, lineas
        lineas += (seguidor.tomar() or {"lineas": []})["lineas"]
        time.sleep(0.01)
    return lineas


# ── Piezas sueltas ────────────────────────────────────────────────────────────
def test_parsear_contenedores():
    assert parsearContenedores(" web, db,,web ") == ["web", "db"]


@pytest.mark.parametrize("texto", ["", " , ", ",".join(str(i) for i in range(21))])
def test_selecciones_rechazadas(texto):
    with pytest.raises(seguidorLogs.SeleccionInvalida):
        parsearContenedores(texto)


@pytest.mark.parametrize("trozos, esperado", [
    ([b"uno\ndos\n"], ["uno", "dos"]),
    ([b"un", b"o\nd", b"os"], ["uno", "dos"]),
    (["texto\r\n", "fin\r\n"], ["texto", "fin"]),
    (["ñ".encode()[:1], "ñ".encode()[1:] + b"\n"], ["ñ"]),  # carácter partido entre trozos
    ([b"\xff\n"], ["�"]),
    ([], []),
])
def test_separar_lineas(trozos, esperado):
    assert list(separarLineas(trozos)) == esperado


def test_una_linea_sin_fin_no_se_acumula(monkeypatch):
    monkeypatch.setattr(seguidorLogs, "maxCaracteresLinea", 10)
    assert all(len(linea) <= 10 for linea in separarLineas([b"x" * 7] * 10))


# ── Seguimiento ───────────────────────────────────────────────────────────────
def test_mezcla_contenedores_y_marca_los_fallos():
    web = ContenedorFalso("web", FlujoVivo(MARCA + b"INFO bien\n" + MARCA + b"ERROR mal\n" + MARCA + b"  detalle\n"))
    db = ContenedorFalso("db", FlujoVivo(MARCA + b"lista\n"))
    seguidor = SeguidorLogs(crearCliente(web, db), ["web", "db"])
    seguidor.iniciar()
    lineas = recoger(seguidor, 4)
    seguidor.detener()
    assert [l["fallo"] for l in lineas if l["contenedor"] == "web"] == [False, True, True]
    assert [l["texto"] for l in lineas if l["contenedor"] == "db"] == [MARCA.decode() + "lista"]
    assert web.pedidos[0]["tail"] == seguidorLogs.lineasIniciales


def test_rescata_los_errores_recientes_sin_repetirlos():
    antiguo = (b"2026-12-16T09:00:00.000000000Z Telegram: getUpdates: sin respuesta "
               b"(<urlopen error [Errno 104] Connection reset by peer>). Reintento en 5 s\n")
    reciente = MARCA + b"ERROR mal\n"
    web = ContenedorFalso("web", FlujoVivo(reciente + MARCA + b"fin\n"))
    web.previo = antiguo + MARCA + b"INFO bien\n" + reciente
    seguidor = SeguidorLogs(crearCliente(web), ["web"], reloj=lambda: 100_000.0)
    seguidor.iniciar()
    lineas = recoger(seguidor, 3)
    seguidor.detener()
    assert [(l["texto"].encode() + b"\n", l["fallo"]) for l in lineas] == [
        (antiguo, True), (reciente, True), (MARCA + b"fin\n", False)]
    assert web.pedidoPrevio["since"] == 100_000 - 24 * 3600


def test_si_el_contenedor_se_reinicia_se_le_sigue():
    web = ContenedorFalso("web", FlujoVivo(MARCA + b"uno\n", vivo=False), FlujoVivo(MARCA + b"dos\n"))
    seguidor = SeguidorLogs(crearCliente(web), ["web"], esperaReconexion=0.01, reloj=lambda: 123.0)
    seguidor.iniciar()
    lineas = recoger(seguidor, 2)
    seguidor.detener()
    assert [l["texto"][-3:] for l in lineas] == ["uno", "dos"]
    assert web.pedidos[1]["since"] == 123.0 and "tail" not in web.pedidos[1]


@pytest.mark.parametrize("contenedores, texto", [
    ([], "ya no existe"), ([ContenedorFalso("web", docker.errors.APIError("driver none"))], "no se pueden leer"),
])
def test_los_errores_se_ven_en_el_propio_registro(contenedores, texto):
    seguidor = SeguidorLogs(crearCliente(*contenedores), ["web"])
    seguidor.iniciar()
    linea = recoger(seguidor, 1)[0]
    assert texto in linea["texto"] and linea["fallo"] is True


def test_detener_termina_los_hilos_en_silencio():
    flujo = FlujoVivo(MARCA + b"hola\n")
    seguidor = SeguidorLogs(crearCliente(ContenedorFalso("silencioso", flujo)), ["silencioso"])
    seguidor.iniciar()
    recoger(seguidor, 1)
    seguidor.detener()
    assert flujo.cerrado.is_set()
    for hilo in [h for h in threading.enumerate() if h.name == "logs-silencioso"]:
        hilo.join(5)
        assert not hilo.is_alive()


def test_bufer_lleno_pierde_lo_mas_antiguo_y_lo_cuenta(monkeypatch):
    monkeypatch.setattr(seguidorLogs, "maxLineasPendientes", 2)
    seguidor = SeguidorLogs(lambda: None, [])
    for texto in "abcde":
        seguidor._anotar("web", texto, False)
    lote = seguidor.tomar()
    assert [l["texto"] for l in lote["lineas"]] == ["d", "e"] and lote["omitidas"] == 3
    assert seguidor.tomar() is None


# ── WebSocket ─────────────────────────────────────────────────────────────────
@pytest.fixture(scope="module")
def main():
    anterior = os.getcwd()
    os.chdir(RAIZ)  # StaticFiles se monta con la ruta relativa "static"
    try:
        import main as modulo
    finally:
        os.chdir(anterior)
    return modulo


def test_websocket_envia_y_al_cerrar_libera(main, monkeypatch):
    flujo = FlujoVivo(MARCA + b"hola\n")
    monkeypatch.setattr(main, "_ws_auth", lambda ws: True)
    monkeypatch.setattr(main.docker, "from_env", crearCliente(ContenedorFalso("web", flujo)))
    with TestClient(main.app).websocket_connect("/ws/registros?contenedores=web") as ws:
        assert ws.receive_json()["lineas"][0]["texto"].endswith("hola")
    # Sin líneas nuevas que enviar, tiene que enterarse igualmente de que se ha ido.
    assert flujo.cerrado.wait(5)


@pytest.mark.parametrize("autorizado, consulta, codigo", [(False, "web", 4001), (True, "", 4400)])
def test_websocket_rechaza(main, monkeypatch, autorizado, consulta, codigo):
    monkeypatch.setattr(main, "_ws_auth", lambda ws: autorizado)
    with TestClient(main.app).websocket_connect(f"/ws/registros?contenedores={consulta}") as ws:
        with pytest.raises(WebSocketDisconnect) as error:
            ws.receive_text()
    assert error.value.code == codigo
