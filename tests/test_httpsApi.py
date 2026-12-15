"""Tests de la parte HTTPS fuera de tls.py.

- ``seguridad.ProxiesConfiables`` (proxies por nombre de host) y
  ``seguridad.esConexionHttps``.
- Endpoints de Ajustes > HTTPS y /ca.crt en main.py, con el servicio de TLS
  apuntando a un Caddy falso.
- Cookie de sesión por esquema: Secure y con otro nombre por HTTPS.
"""

import os
import sys
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, RAIZ)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import seguridad  # noqa: E402
import tls  # noqa: E402
from test_tls import PEM_FALSO, CaddyFalso  # noqa: E402


# ── Proxies de confianza ──────────────────────────────────────────────────────
class Reloj:
    def __init__(self) -> None:
        self.ahora = 0.0

    def __call__(self) -> float:
        return self.ahora


def test_proxies_por_ip_red_y_nombre():
    proxies = seguridad.ProxiesConfiables("10.0.0.1, 172.16.0.0/12, Caddy", resolver=lambda n: ["172.18.0.3"])
    assert [str(r) for r in proxies] == ["10.0.0.1/32", "172.16.0.0/12", "172.18.0.3/32"]
    assert bool(proxies) is True
    assert bool(seguridad.ProxiesConfiables("")) is False


def test_proxies_entrada_invalida():
    with pytest.raises(ValueError):
        seguridad.ProxiesConfiables("caddy;rm")


def test_proxies_resuelve_con_cache_y_sigue_los_cambios_de_ip():
    reloj, llamadas, ips = Reloj(), [], ["172.18.0.3"]
    proxies = seguridad.ProxiesConfiables("caddy", resolver=lambda n: llamadas.append(n) or list(ips),
                                          ttlSegundos=30, reloj=reloj)
    assert [str(r) for r in proxies] == ["172.18.0.3/32"]
    list(proxies)
    assert len(llamadas) == 1
    ips[0] = "172.18.0.9"  # Docker recrea el contenedor con otra IP
    reloj.ahora = 31
    assert [str(r) for r in proxies] == ["172.18.0.9/32"]


def test_proxies_si_no_resuelve_no_confia_en_nadie():
    def falla(nombre):
        raise OSError("sin DNS")

    proxies = seguridad.ProxiesConfiables("caddy", resolver=falla)
    assert list(proxies) == []
    assert seguridad.ipCliente("172.18.0.3", {"x-forwarded-for": "6.6.6.6"}, list(proxies)) == "172.18.0.3"


def test_ip_real_detras_de_caddy():
    proxies = list(seguridad.ProxiesConfiables("caddy", resolver=lambda n: ["172.18.0.3"]))
    # La IP real de la LAN también es privada: no se salta como si fuera proxy.
    cabeceras = {"x-forwarded-for": "6.6.6.6, 192.168.1.20"}
    assert seguridad.ipCliente("172.18.0.3", cabeceras, proxies) == "192.168.1.20"


@pytest.mark.parametrize("ip, cabecera, esquema, esperado", [
    ("172.18.0.3", "https", "http", True),
    ("172.18.0.3", "http", "http", False),
    ("192.168.1.9", "https", "http", False),  # no es el proxy: la cabecera no vale
    (None, "https", "http", False),
    ("192.168.1.9", None, "https", True),
    ("172.18.0.3", "wss", "ws", True),
])
def test_es_conexion_https(ip, cabecera, esquema, esperado):
    proxies = seguridad.parsearProxies("172.18.0.3")
    cabeceras = {"x-forwarded-proto": cabecera} if cabecera else {}
    assert seguridad.esConexionHttps(ip, cabeceras, proxies, esquema) is esperado


# ── Endpoints ─────────────────────────────────────────────────────────────────
@pytest.fixture
def main():
    anterior = os.getcwd()
    os.chdir(RAIZ)  # StaticFiles se monta con la ruta relativa "static"
    try:
        import main as modulo
    finally:
        os.chdir(anterior)
    return modulo


@pytest.fixture
def caddy(main, tmp_path, monkeypatch):
    falso = CaddyFalso(raiz=PEM_FALSO)
    monkeypatch.setattr(tls, "esperaCa", 0)
    config = tls.ConfigTls(dataDir=str(tmp_path), adminUrl="http://caddy:2019", lanIps=("192.168.1.5",))
    monkeypatch.setattr(main, "_servicioTls", tls.ServicioTls(config, cliente=falso))
    return falso


def _cliente(main, tmp_path, monkeypatch, baseUrl: str = "http://testserver") -> TestClient:
    monkeypatch.setattr(main, "_credenciales", seguridad.AlmacenCredenciales(str(tmp_path / "config.json")))
    monkeypatch.setattr(main, "_sesion", seguridad.GestorSesion(str(tmp_path / "session.json"), "clave", 3600))
    monkeypatch.setattr(main, "_limitador", seguridad.LimitadorIntentos(3, 60))
    monkeypatch.setattr(main, "_proxies_confiables", [])
    monkeypatch.setattr(main.cfg_ini, "BCRYPT_COST", 4)
    main._hash_relleno.cache_clear()
    cliente = TestClient(main.app, base_url=baseUrl)
    respuesta = cliente.post("/api/auth/setup", json={"username": "admin", "password": "secreto123",
                                                       "confirm": "secreto123"})
    assert respuesta.status_code == 200
    return cliente


@pytest.fixture
def cliente(main, caddy, tmp_path, monkeypatch):
    return _cliente(main, tmp_path, monkeypatch)


def test_https_requiere_sesion(main, caddy):
    assert TestClient(main.app).get("/api/ajustes/https").status_code in (401, 403)


def test_flujo_emitir_activar_desactivar(cliente, caddy):
    estado = cliente.get("/api/ajustes/https").json()
    assert estado["gestionado"] and not estado["activado"]
    assert estado["origenPrueba"] == "https://testserver:3443"

    emitido = cliente.post("/api/ajustes/https/emitir").json()
    assert emitido["nombres"] == ["testserver", "192.168.1.5"] and emitido["activo"] is False
    assert cliente.post("/api/ajustes/https/comprobar").json()["url"] == "https://testserver:3443/api/health"

    assert cliente.post("/api/ajustes/https/activar").json()["ok"] is True
    assert cliente.get("/api/ajustes/https").json()["activado"] is True
    assert "tls internal" in caddy.cargados[-1] and "respond" not in caddy.cargados[-1]

    assert cliente.post("/api/ajustes/https/desactivar").status_code == 200
    assert "auto_https off" in caddy.cargados[-1]


def test_errores_del_dominio_se_traducen_a_http(cliente, caddy):
    respuesta = cliente.post("/api/ajustes/https/activar")
    assert respuesta.status_code == 409 and "emitir" in respuesta.json()["detail"]
    respuesta = cliente.put("/api/ajustes/https/puertos", json={"puertoHttp": 80, "puertoHttps": 3443})
    assert respuesta.status_code == 400
    caddy.fallosCarga = 1
    assert cliente.post("/api/ajustes/https/emitir").status_code == 502


def test_puertos_pendientes(cliente):
    respuesta = cliente.put("/api/ajustes/https/puertos", json={"puertoHttp": 8080, "puertoHttps": 8443}).json()
    assert respuesta == {"ok": True, "puertoHttp": 8080, "puertoHttps": 8443, "pendientes": True}


def test_diagnostico(cliente):
    pasos = cliente.get("/api/ajustes/https/diagnostico").json()["pasos"]
    assert pasos[0]["estado"] == "ok" and pasos[1]["estado"] == "error"


def test_ca_publica_sin_sesion(main, caddy):
    anonimo = TestClient(main.app)
    respuesta = anonimo.get("/ca.crt")
    assert respuesta.status_code == 200 and respuesta.text == PEM_FALSO
    assert respuesta.headers["content-type"] == "application/x-x509-ca-cert"
    assert respuesta.headers["content-disposition"].startswith("inline;")
    caddy.raiz = None
    assert anonimo.get("/ca.crt").status_code == 404


def test_csp_abre_el_origen_https_solo_si_es_valido(main, caddy):
    anonimo = TestClient(main.app)
    assert "connect-src 'self' ws: wss: https://testserver:3443;" in anonimo.get("/").headers["content-security-policy"]
    csp = anonimo.get("/", headers={"host": "x;script-src *"}).headers["content-security-policy"]
    assert "https://localhost:3443" in csp and "script-src *" not in csp.split("connect-src")[1]


# ── Cookie por esquema ────────────────────────────────────────────────────────
def test_cookie_por_https_es_secure_y_con_otro_nombre(main, caddy, tmp_path, monkeypatch):
    cliente = _cliente(main, tmp_path, monkeypatch, baseUrl="https://testserver")
    cabecera = [v for k, v in cliente.post("/api/auth/login", json={
        "username": "admin", "password": "secreto123"}).headers.multi_items() if k == "set-cookie"][0]
    assert cabecera.startswith("dm_session_https=") and "Secure" in cabecera
    assert cliente.get("/api/auth/status").json()["authenticated"] is True


def test_cookie_por_http_sin_secure(cliente):
    cabecera = [v for k, v in cliente.post("/api/auth/login", json={
        "username": "admin", "password": "secreto123"}).headers.multi_items() if k == "set-cookie"][0]
    assert cabecera.startswith("dm_session=") and "Secure" not in cabecera


def test_nombre_de_cookie_detras_de_caddy(main, monkeypatch):
    monkeypatch.setattr(main, "_proxies_confiables", seguridad.parsearProxies("172.18.0.3"))
    desdeCaddy = SimpleNamespace(client=SimpleNamespace(host="172.18.0.3"), url=SimpleNamespace(scheme="http"),
                                 headers={"x-forwarded-proto": "https"})
    assert main._nombre_cookie(desdeCaddy) == "dm_session_https"
    desdeOtro = SimpleNamespace(client=SimpleNamespace(host="192.168.1.9"), url=SimpleNamespace(scheme="http"),
                                headers={"x-forwarded-proto": "https"})
    assert main._nombre_cookie(desdeOtro) == "dm_session"
