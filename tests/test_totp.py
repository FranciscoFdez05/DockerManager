"""Tests de la verificación en dos pasos (totp.py y su paso por el login)."""

import base64
import os
import sys

import pytest
from fastapi.testclient import TestClient

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, RAIZ)

import seguridad  # noqa: E402
import totp  # noqa: E402

SECRETO_RFC = base64.b32encode(b"12345678901234567890").decode()


class Reloj:
    def __init__(self) -> None:
        self.ahora = 1_800_000_000.0

    def __call__(self) -> float:
        return self.ahora


@pytest.fixture
def reloj() -> Reloj:
    return Reloj()


@pytest.fixture
def factor(reloj):
    guardado = {"username": "admin", "password_hash": "x"}

    def guardar(datos: dict) -> None:
        guardado.clear()
        guardado.update(datos)
    creado = totp.SegundoFactor(lambda: dict(guardado), guardar, reloj)
    creado.guardado = guardado
    return creado


def codigoActual(secreto: str, reloj: Reloj, desfase: int = 0) -> str:
    return totp.calcularCodigo(secreto, int(reloj() // 30) + desfase)


@pytest.mark.parametrize("segundos, esperado", [(59, "287082"), (1111111109, "081804"), (20000000000, "353130")])
def test_vectores_de_la_rfc_6238(segundos, esperado):
    assert totp.calcularCodigo(SECRETO_RFC, segundos // 30) == esperado


def test_alta_guarda_solo_el_hash_de_los_codigos(factor, reloj):
    secreto = factor.iniciarAlta()
    assert not factor.activo()
    codigos = factor.confirmarAlta(codigoActual(secreto, reloj))
    assert factor.activo() and len(set(codigos)) == totp.totalRecuperacion
    assert not any(c in str(factor.guardado) for c in codigos)
    assert factor.guardado["username"] == "admin"


def test_un_codigo_no_se_puede_repetir(factor, reloj):
    secreto = factor.iniciarAlta()
    alta = codigoActual(secreto, reloj)
    factor.confirmarAlta(alta)
    assert not factor.comprobar(alta)
    reloj.ahora += 30
    codigo = codigoActual(secreto, reloj)
    assert factor.comprobar(f"{codigo[:3]} {codigo[3:]}")
    assert not factor.comprobar(codigo)


def test_margen_de_un_paso(factor, reloj):
    secreto = factor.iniciarAlta()
    factor.confirmarAlta(codigoActual(secreto, reloj))
    reloj.ahora += 300
    assert not factor.comprobar(codigoActual(secreto, reloj, -2))
    assert factor.comprobar(codigoActual(secreto, reloj, -1))


def test_codigo_de_recuperacion_de_un_solo_uso(factor, reloj):
    codigos = factor.confirmarAlta(codigoActual(factor.iniciarAlta(), reloj))
    assert factor.comprobar(codigos[0].lower())
    assert not factor.comprobar(codigos[0])
    assert factor.recuperacionRestantes() == totp.totalRecuperacion - 1


@pytest.mark.parametrize("malo", ["", None, "ñ", "000000000", {"a": 1}, 123])
def test_codigos_invalidos(factor, reloj, malo):
    factor.confirmarAlta(codigoActual(factor.iniciarAlta(), reloj))
    assert factor.comprobar(malo) is False


def test_el_alta_caduca(factor, reloj):
    secreto = factor.iniciarAlta()
    reloj.ahora += totp.caducidadAltaSegundos
    with pytest.raises(totp.ErrorSegundoFactor, match="caducado"):
        factor.confirmarAlta(codigoActual(secreto, reloj))


# ── Login ─────────────────────────────────────────────────────────────────────
@pytest.fixture(scope="module")
def main():
    anterior = os.getcwd()
    os.chdir(RAIZ)
    try:
        import main as modulo
    finally:
        os.chdir(anterior)
    return modulo


@pytest.fixture
def cliente(main, tmp_path, monkeypatch, reloj):
    monkeypatch.setattr(main, "_credenciales", seguridad.AlmacenCredenciales(str(tmp_path / "config.json")))
    monkeypatch.setattr(main, "_sesion", seguridad.GestorSesion(str(tmp_path / "session.json"), "clave", 3600))
    monkeypatch.setattr(main, "_limitador", seguridad.LimitadorIntentos(3, 60))
    monkeypatch.setattr(main, "_proxies_confiables", [])
    monkeypatch.setattr(main, "_segundoFactor", totp.SegundoFactor(main.load_config, main.save_config, reloj))
    monkeypatch.setattr(main.cfg_ini, "BCRYPT_COST", 4)
    main._hash_relleno.cache_clear()
    web = TestClient(main.app)
    web.post("/api/auth/setup", json={"username": "admin", "password": "secreto123", "confirm": "secreto123"})
    return web


def activar(web: TestClient, reloj: Reloj) -> str:
    alta = web.post("/api/auth/2fa/iniciar", json={"password": "secreto123"}).json()
    assert alta["qr"].startswith("data:image/svg+xml")
    respuesta = web.post("/api/auth/2fa/confirmar", json={"codigo": codigoActual(alta["secreto"], reloj)})
    assert respuesta.status_code == 200
    reloj.ahora += 60
    return alta["secreto"]


def entrar(web: TestClient, **extra):
    return web.post("/api/auth/login", json={"username": "admin", "password": "secreto123", **extra})


def test_login_pide_el_codigo_sin_abrir_sesion(cliente, main, reloj):
    secreto = activar(cliente, reloj)
    otro = TestClient(main.app)
    primera = entrar(otro)
    assert primera.status_code == 401 and primera.json()["requiereCodigo"] and not otro.cookies
    assert entrar(otro, codigo=codigoActual(secreto, reloj)).status_code == 200
    assert otro.get("/api/auth/status").json()["authenticated"]


def test_con_la_password_mal_no_se_revela_que_hay_segundo_factor(cliente, main, reloj):
    activar(cliente, reloj)
    respuesta = entrar(TestClient(main.app), password="mal")
    assert "requiereCodigo" not in respuesta.json()


def test_los_codigos_malos_bloquean_la_ip(cliente, main, reloj):
    secreto = activar(cliente, reloj)
    otro = TestClient(main.app)
    for _ in range(3):
        assert entrar(otro, codigo="000000").status_code == 401
    assert entrar(otro, codigo=codigoActual(secreto, reloj)).status_code == 429


def test_activar_cierra_las_demas_sesiones(cliente, main, reloj):
    vieja = TestClient(main.app, cookies=dict(cliente.cookies))
    assert vieja.get("/api/auth/status").json()["authenticated"]
    activar(cliente, reloj)
    assert not vieja.get("/api/auth/status").json()["authenticated"]
    assert cliente.get("/api/auth/status").json()["authenticated"]


def test_activar_y_desactivar_piden_la_password(cliente, reloj):
    assert cliente.post("/api/auth/2fa/iniciar", json={"password": "mal"}).status_code == 403
    secreto = activar(cliente, reloj)
    sinCodigo = cliente.post("/api/auth/2fa/desactivar", json={"password": "secreto123"})
    assert sinCodigo.status_code == 403
    codigo = codigoActual(secreto, reloj)
    assert cliente.post("/api/auth/2fa/desactivar", json={"password": "secreto123", "codigo": codigo}).status_code == 200
    assert entrar(cliente).status_code == 200


def test_cambiar_la_password_conserva_el_segundo_factor(cliente, main, reloj):
    activar(cliente, reloj)
    cliente.post("/api/auth/change-password", json={"current": "secreto123", "new_password": "otra12345",
                                                    "confirm": "otra12345"})
    assert main._segundoFactor.activo()


def test_sin_sesion_no_se_puede_tocar(cliente, main):
    otro = TestClient(main.app)
    for accion in ("iniciar", "confirmar", "desactivar"):
        assert otro.post(f"/api/auth/2fa/{accion}", json={"password": "secreto123"}).status_code == 401
