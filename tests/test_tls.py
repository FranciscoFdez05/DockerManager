"""Tests de tls.py: nombres, Caddyfile, estado, servicio, API de admin y handshakes.

La API de admin de Caddy se sustituye por ``CaddyFalso`` (el servicio la recibe
por inyección). ``ClienteCaddy`` sí se prueba contra un servidor HTTP local, y
los handshakes contra un servidor TLS local con una CA de pruebas generada con
el ``openssl`` del sistema (se omiten si no está).
"""

import http.server
import json
import os
import shutil
import socket
import ssl
import subprocess
import sys
import threading

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import tls  # noqa: E402

PEM_FALSO = "-----BEGIN CERTIFICATE-----\nMIIBszCCAVmgAwIBAgIUOZ2c\n-----END CERTIFICATE-----\n"


class CaddyFalso:
    """Sustituto de ClienteCaddy que apunta lo que se le carga."""

    def __init__(self, disponible: bool = True, raiz: str | None = None, fallosCarga: int = 0) -> None:
        self.cargados: list[str] = []
        self._disponible = disponible
        self.raiz = raiz
        self.fallosCarga = fallosCarga

    def cargar(self, caddyfile: str) -> None:
        if self.fallosCarga:
            self.fallosCarga -= 1
            raise tls.ErrorCaddy("caído")
        self.cargados.append(caddyfile)

    def raizCa(self) -> str:
        if self.raiz is None:
            raise tls.ErrorCaddy("sin CA")
        return self.raiz

    def configuracion(self) -> bytes:
        if not self._disponible:
            raise tls.ErrorCaddy("caído")
        return (self.cargados[-1] if self.cargados else "").encode()

    def disponible(self) -> bool:
        return self._disponible


@pytest.fixture(autouse=True)
def sinEsperas(monkeypatch):
    monkeypatch.setattr(tls, "esperaCa", 0)
    monkeypatch.setattr(tls, "esperaReintento", 0)
    monkeypatch.setattr(tls, "intentosCa", 2)


def crearServicio(tmp_path, caddy=None, **config):
    datos = {"dataDir": str(tmp_path), "adminUrl": "http://caddy:2019", **config}
    caddy = caddy or CaddyFalso(raiz=PEM_FALSO)
    return tls.ServicioTls(tls.ConfigTls(**datos), cliente=caddy), caddy


# ── Funciones puras ───────────────────────────────────────────────────────────
@pytest.mark.parametrize("valor, esperado", [
    ("3443", 3443), (3080, 3080), (" 8080 ", 8080), (80, None), (70000, None),
    (True, None), (None, None), ("abc", None),
])
def test_puerto_valido(valor, esperado):
    assert tls.puertoValido(valor) == esperado


def test_normalizar_nombres_acepta_urls_y_descarta_lo_peligroso():
    nombres = tls.normalizarNombres([
        "https://192.168.1.50:3443/ajustes", "Servidor.LAN.", "[fe80::1]:3443", "servidor.lan",
        "a b", "x{y}", "nas\n#evil", "*.casa.lan",
    ])
    assert nombres == ["192.168.1.50", "servidor.lan", "fe80::1", "*.casa.lan"]


def test_normalizar_nombres_desde_cadena():
    assert tls.normalizarNombres("nas, 10.0.0.2  nas") == ["nas", "10.0.0.2"]


@pytest.mark.parametrize("nombre, esperado", [
    ("nas.casa.lan:3443", True), ("casa.lan", False), ("a.b.casa.lan", False),
    ("localhost", True), ("127.0.0.1", True), ("192.168.1.9", False), ("", True),
])
def test_cubre_con_comodin_y_localhost(nombre, esperado):
    assert tls.cubre(["*.casa.lan"], nombre) is esperado


def test_host_sin_puerto_y_origen():
    assert tls.hostSinPuerto("[fe80::1]:3080") == "fe80::1"
    assert tls.hostSinPuerto("192.168.1.5:3080") == "192.168.1.5"
    assert tls.hostSinPuerto(None) == ""
    assert tls.origenHttps("fe80::1", 3443) == "https://[fe80::1]:3443"
    assert tls.origenHttps("nas", 3443) == "https://nas:3443"


def test_nombre_por_defecto_prefiere_la_ip_de_la_lan():
    assert tls.nombrePorDefecto(["nas", "10.0.0.2", "192.168.1.5"], ("192.168.1.5",)) == "192.168.1.5"
    assert tls.nombrePorDefecto(["*.casa", "nas", "10.0.0.2"]) == "10.0.0.2"
    assert tls.nombrePorDefecto(["*.casa", "nas"]) == "nas"
    assert tls.nombrePorDefecto([]) is None


# ── Caddyfile ─────────────────────────────────────────────────────────────────
def test_caddyfile_en_claro():
    texto = tls.construirCaddyfile(["nas"], 3080, 3443, "dockermanager", "claro")
    assert "auto_https off" in texto
    assert ":3080 {\n\treverse_proxy dockermanager:3080\n}" in texto
    assert "tls internal" not in texto and "3443" not in texto


def test_caddyfile_sin_nombres_cae_a_claro():
    assert "tls internal" not in tls.construirCaddyfile([], 3080, 3443, "dm", "activo")


def test_caddyfile_de_prueba_no_sirve_la_app_por_https():
    texto = tls.construirCaddyfile(["192.168.1.5"], 3080, 3443, "dm", "prueba", ("192.168.1.5",))
    cifrado = texto.split("https://", 1)[1]
    assert "https://192.168.1.5:3443, https://localhost:3443, https://127.0.0.1:3443" in texto
    assert "respond" in cifrado and "reverse_proxy" not in cifrado
    assert "default_sni 192.168.1.5" in texto and "disable_redirects" in texto
    assert "http://:3080 {" in texto


def test_caddyfile_activo_sirve_la_app_por_los_dos_puertos():
    texto = tls.construirCaddyfile(["nas"], 3080, 3443, "dm", "activo")
    assert texto.count("reverse_proxy dm:3080") == 2
    assert "tls internal" in texto and "respond" not in texto


def test_caddyfile_modo_desconocido():
    with pytest.raises(ValueError):
        tls.construirCaddyfile(["nas"], 3080, 3443, "dm", "raro")


def test_pagina_de_prueba_cabe_en_un_token_del_caddyfile():
    assert '"' not in tls.paginaPrueba and "{" not in tls.paginaPrueba


# ── Estado en disco ───────────────────────────────────────────────────────────
def test_estado_por_defecto_y_corrupto(tmp_path):
    almacen = tls.AlmacenEstado(str(tmp_path))
    assert almacen.leer()["activado"] is False
    almacen.directorio.mkdir()
    almacen.fichero.write_text("{no es json", "utf-8")
    assert almacen.leer() == tls.AlmacenEstado(str(tmp_path / "otro")).leer()


def test_estado_guarda_y_valida_al_leer(tmp_path):
    almacen = tls.AlmacenEstado(str(tmp_path))
    almacen.guardar(activado=True, nombres=["NAS", "mal nombre"], puertoHttp=8080, puertoHttps=80)
    estado = almacen.leer()
    assert estado["activado"] is True and estado["nombres"] == ["nas"]
    assert estado["puertoHttp"] == 8080 and estado["puertoHttps"] is None
    assert estado["actualizado"]


def test_estado_una_clave_por_linea_para_los_scripts(tmp_path):
    # docker-puertos.sh lo lee con sed: cada clave en su línea es el contrato.
    almacen = tls.AlmacenEstado(str(tmp_path))
    almacen.guardar(activado=True, puertoHttp=8080, puertoHttps=8443)
    lineas = almacen.fichero.read_text("utf-8").splitlines()
    assert '  "puertoHttp": 8080,' in lineas and '  "activado": true,' in lineas


# ── Servicio ──────────────────────────────────────────────────────────────────
def test_sin_caddy_todo_se_rechaza(tmp_path):
    servicio, _ = crearServicio(tmp_path, adminUrl="")
    assert servicio.gestionado() is False
    for operacion in (lambda: servicio.emitirCertificado(["nas"], "nas"), lambda: servicio.activar("nas"),
                      servicio.desactivar, servicio.raizCa, servicio.levantarComprobacion):
        with pytest.raises(tls.ErrorConflicto):
            operacion()
    assert servicio.converger() is False and servicio.convergerEnSegundoPlano() is None


def test_emitir_carga_la_pagina_de_prueba_y_guarda_los_nombres(tmp_path):
    servicio, caddy = crearServicio(tmp_path, lanIps=("192.168.1.5",))
    nombres = servicio.emitirCertificado(servicio.nombresSugeridos("nas.lan"), "nas.lan")
    assert nombres == ["nas.lan", "192.168.1.5"]
    assert "respond" in caddy.cargados[-1]
    assert servicio.httpsActivo() is False
    assert servicio.almacen.leer()["nombres"] == nombres


def test_emitir_sin_ca_acaba_en_error_de_caddy(tmp_path):
    servicio, _ = crearServicio(tmp_path, caddy=CaddyFalso(raiz=None))
    with pytest.raises(tls.ErrorCaddy):
        servicio.emitirCertificado(["nas"], "nas")
    assert servicio.almacen.leer()["nombres"] == []


def test_emitir_valida_los_nombres(tmp_path):
    servicio, _ = crearServicio(tmp_path)
    with pytest.raises(tls.ErrorValidacion):
        servicio.emitirCertificado(["a b", ""], "nas")
    with pytest.raises(tls.ErrorValidacion):
        servicio.emitirCertificado([f"n{i}" for i in range(tls.maxNombres + 1)], "n0")


def test_activar_exige_certificado_que_cubra_la_direccion(tmp_path):
    servicio, caddy = crearServicio(tmp_path)
    with pytest.raises(tls.ErrorConflicto):
        servicio.activar("nas")
    servicio.emitirCertificado(["nas"], "nas")
    with pytest.raises(tls.ErrorValidacion):
        servicio.activar("192.168.1.9")
    servicio.activar("nas")
    assert servicio.httpsActivo() is True
    assert "respond" not in caddy.cargados[-1] and "tls internal" in caddy.cargados[-1]


def test_con_https_activo_reemitir_no_puede_dejar_fuera_la_direccion_actual(tmp_path):
    servicio, _ = crearServicio(tmp_path)
    servicio.emitirCertificado(["nas"], "nas")
    servicio.activar("nas")
    with pytest.raises(tls.ErrorValidacion):
        servicio.emitirCertificado(["otro"], "nas")
    assert servicio.emitirCertificado(["nas", "otro"], "nas") == ["nas", "otro"]
    assert servicio.httpsActivo() is True


def test_desactivar_vuelve_a_claro_y_conserva_los_nombres(tmp_path):
    servicio, caddy = crearServicio(tmp_path)
    servicio.emitirCertificado(["nas"], "nas")
    servicio.activar("nas")
    servicio.desactivar()
    assert servicio.httpsActivo() is False
    assert "auto_https off" in caddy.cargados[-1]
    assert servicio.almacen.leer()["nombres"] == ["nas"]


def test_bloqueado_por_env(tmp_path):
    servicio, _ = crearServicio(tmp_path, httpsBloqueado=True)
    servicio.almacen.guardar(activado=True, nombres=["nas"])
    assert servicio.httpsActivo() is False
    with pytest.raises(tls.ErrorConflicto):
        servicio.emitirCertificado(["nas"], "nas")
    with pytest.raises(tls.ErrorConflicto):
        servicio.activar("nas")


def test_levantar_comprobacion(tmp_path):
    servicio, caddy = crearServicio(tmp_path)
    with pytest.raises(tls.ErrorConflicto):
        servicio.levantarComprobacion()
    servicio.almacen.guardar(nombres=["nas"])
    assert servicio.levantarComprobacion() == 3443
    assert "respond" in caddy.cargados[-1]
    cargas = len(caddy.cargados)
    servicio.levantarComprobacion()  # ya cargada: no se vuelve a cargar
    assert len(caddy.cargados) == cargas


def test_elegir_puertos(tmp_path):
    servicio, _ = crearServicio(tmp_path)
    with pytest.raises(tls.ErrorValidacion):
        servicio.elegirPuertos("80", "3443")
    with pytest.raises(tls.ErrorValidacion):
        servicio.elegirPuertos(4000, 4000)
    assert servicio.puertosPendientes() is False
    servicio.elegirPuertos(8080, 8443)
    assert (servicio.puertoHttpPedido(), servicio.puertoHttpsPedido()) == (8080, 8443)
    assert servicio.puertosPendientes() is True


def test_con_https_activo_no_se_cambia_su_puerto(tmp_path):
    servicio, _ = crearServicio(tmp_path)
    servicio.almacen.guardar(activado=True, nombres=["nas"])
    with pytest.raises(tls.ErrorConflicto):
        servicio.elegirPuertos(3080, 9443)
    servicio.elegirPuertos(9080, 3443)  # el HTTP sí
    assert servicio.puertoHttpPedido() == 9080


def test_estado_publico(tmp_path):
    servicio, _ = crearServicio(tmp_path, caddy=CaddyFalso(raiz=None), lanIps=("192.168.1.5",))
    estado = servicio.estadoPublico("nas")
    assert estado["gestionado"] and estado["proxyDisponible"]
    assert estado["hayCertificado"] is False and estado["huellaCa"] is None
    assert estado["nombresSugeridos"] == ["nas", "192.168.1.5"]
    assert estado["cubreHostActual"] is None
    json.dumps(estado)


def test_converger_reintenta_hasta_que_caddy_responde(tmp_path):
    servicio, caddy = crearServicio(tmp_path, caddy=CaddyFalso(fallosCarga=2))
    servicio.almacen.guardar(activado=True, nombres=["nas"])
    assert servicio.converger() is True
    assert len(caddy.cargados) == 1 and "tls internal" in caddy.cargados[0]


def test_converger_se_rinde_sin_lanzar(tmp_path, monkeypatch):
    monkeypatch.setattr(tls, "reintentosArranque", 3)
    servicio, caddy = crearServicio(tmp_path, caddy=CaddyFalso(fallosCarga=10))
    assert servicio.converger() is False
    assert caddy.cargados == []


def test_converger_en_segundo_plano(tmp_path):
    servicio, caddy = crearServicio(tmp_path)
    hilo = servicio.convergerEnSegundoPlano()
    hilo.join(timeout=5)
    assert "auto_https off" in caddy.cargados[-1]


def test_diagnostico_se_para_en_el_primer_fallo(tmp_path):
    servicio, _ = crearServicio(tmp_path, caddy=CaddyFalso(disponible=False))
    resultado = servicio.diagnosticar("nas")
    assert resultado["ok"] is False
    assert [p["estado"] for p in resultado["pasos"]] == ["error"] + ["omitido"] * 4

    servicio, _ = crearServicio(tmp_path / "b")
    resultado = servicio.diagnosticar("nas")
    assert [p["estado"] for p in resultado["pasos"]][:3] == ["ok", "error", "omitido"]


# ── ClienteCaddy contra un servidor HTTP local ───────────────────────────────
class AdminFalso(http.server.BaseHTTPRequestHandler):
    respuestas: dict[str, tuple[int, bytes]] = {}
    recibido: list[tuple[str, str, bytes]] = []

    def _responder(self) -> None:
        longitud = int(self.headers.get("Content-Length") or 0)
        AdminFalso.recibido.append((self.command, self.path, self.rfile.read(longitud)))
        codigo, cuerpo = AdminFalso.respuestas.get(self.path, (404, b"no"))
        self.send_response(codigo)
        self.send_header("Content-Length", str(len(cuerpo)))
        self.end_headers()
        self.wfile.write(cuerpo)

    do_GET = do_POST = _responder

    def log_message(self, *args) -> None:
        pass


@pytest.fixture
def admin():
    AdminFalso.respuestas, AdminFalso.recibido = {}, []
    servidor = http.server.ThreadingHTTPServer(("127.0.0.1", 0), AdminFalso)
    hilo = threading.Thread(target=servidor.serve_forever, daemon=True)
    hilo.start()
    yield f"http://127.0.0.1:{servidor.server_address[1]}"
    servidor.shutdown()
    servidor.server_close()


def test_cliente_caddy_carga_y_lee_la_ca(admin):
    AdminFalso.respuestas = {
        "/load": (200, b""),
        "/pki/ca/local": (200, json.dumps({"root_certificate": PEM_FALSO}).encode()),
        "/config/": (200, b"{}"),
    }
    cliente = tls.ClienteCaddy(admin, timeout=3)
    cliente.cargar(":3080 {}")
    assert AdminFalso.recibido[-1] == ("POST", "/load", b":3080 {}")
    assert cliente.raizCa() == PEM_FALSO
    assert cliente.disponible() is True


def test_cliente_caddy_errores(admin):
    AdminFalso.respuestas = {"/load": (400, b"adapting config: mal"), "/pki/ca/local": (200, b"{}")}
    cliente = tls.ClienteCaddy(admin, timeout=3)
    with pytest.raises(tls.ErrorCaddy, match="mal"):
        cliente.cargar("x")
    with pytest.raises(tls.ErrorCaddy, match="aún no ha generado"):
        cliente.raizCa()
    caido = tls.ClienteCaddy("http://127.0.0.1:1", timeout=1)
    with pytest.raises(tls.ErrorCaddy, match="dockermanager-caddy"):
        caido.cargar("x")
    assert caido.disponible() is False


# ── Handshakes reales con una CA de pruebas ──────────────────────────────────
def _openssl(*args: str, cwd) -> None:
    subprocess.run(["openssl", *args], cwd=cwd, check=True, capture_output=True, timeout=30)


@pytest.fixture(scope="module")
def certificados(tmp_path_factory):
    if not shutil.which("openssl"):
        pytest.skip("openssl no está instalado")
    carpeta = tmp_path_factory.mktemp("pki")
    _openssl("req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes",
             "-keyout", "ca.key", "-out", "ca.crt", "-days", "1", "-subj", "/CN=CA de pruebas",
             "-addext", "basicConstraints=critical,CA:TRUE", "-addext", "keyUsage=critical,keyCertSign,cRLSign",
             cwd=carpeta)
    _openssl("req", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes",
             "-keyout", "hoja.key", "-out", "hoja.csr", "-subj", "/CN=nas.lan", cwd=carpeta)
    # Desde Python 3.13 se exige el identificador de la clave de la CA, que Caddy sí pone en los suyos.
    (carpeta / "ext.cnf").write_text("subjectAltName=DNS:nas.lan,DNS:localhost,IP:127.0.0.1\n"
                                     "subjectKeyIdentifier=hash\nauthorityKeyIdentifier=keyid\n", "utf-8")
    _openssl("x509", "-req", "-in", "hoja.csr", "-CA", "ca.crt", "-CAkey", "ca.key", "-CAcreateserial",
             "-out", "hoja.crt", "-days", "1", "-extfile", "ext.cnf", cwd=carpeta)
    return carpeta


@pytest.fixture
def servidorTls(certificados):
    contexto = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    contexto.load_cert_chain(certificados / "hoja.crt", certificados / "hoja.key")
    escucha = socket.create_server(("127.0.0.1", 0))
    parar = threading.Event()

    def atender() -> None:
        escucha.settimeout(0.2)
        while not parar.is_set():
            try:
                conexion, _ = escucha.accept()
            except OSError:
                continue
            try:
                with contexto.wrap_socket(conexion, server_side=True) as seguro:
                    seguro.recv(1024)
            except (OSError, ssl.SSLError):
                pass

    hilo = threading.Thread(target=atender, daemon=True)
    hilo.start()
    yield escucha.getsockname()[1]
    parar.set()
    hilo.join(timeout=2)
    escucha.close()


def test_probar_nombre_valida_contra_la_ca(certificados, servidorTls):
    raiz = (certificados / "ca.crt").read_text("utf-8")
    bueno = tls.probarNombre("127.0.0.1", servidorTls, raiz, "nas.lan")
    assert bueno["ok"] is True and "nas.lan" in bueno["cubre"] and bueno["horas"] is not None
    malo = tls.probarNombre("127.0.0.1", servidorTls, raiz, "otro.lan")
    assert malo["ok"] is False and "no vale para este nombre" in malo["error"]
    assert len(tls.huellaSha256(raiz)) == 64


def test_probar_nombre_sin_proxy(certificados):
    raiz = (certificados / "ca.crt").read_text("utf-8")
    resultado = tls.probarNombre("127.0.0.1", 1, raiz, "nas.lan", timeout=1)
    assert resultado["ok"] is False and "No se puede conectar" in resultado["error"]
