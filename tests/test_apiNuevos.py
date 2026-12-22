"""Tests HTTP de la verificación en dos pasos, los límites y los endpoints nuevos."""

import base64
import hashlib
import hmac
import os
import struct
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import seguridad
import totp

RAIZ = Path(__file__).resolve().parent.parent
CLAVE = "secreto123"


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
def cliente(main, tmp_path, monkeypatch) -> TestClient:
    monkeypatch.setattr(main, "_credenciales", seguridad.AlmacenCredenciales(str(tmp_path / "config.json")))
    monkeypatch.setattr(main, "_sesion", seguridad.GestorSesion(str(tmp_path / "session.json"), "clave", 3600))
    monkeypatch.setattr(main, "_segundoFactor", totp.SegundoFactor(main.load_config, main.save_config))
    monkeypatch.setattr(main.cfg_ini, "BCRYPT_COST", 4)  # bcrypt rápido en tests
    nuevo = TestClient(main.app)
    assert nuevo.post("/api/auth/setup", json={"username": "admin", "password": CLAVE, "confirm": CLAVE}).status_code == 200
    return nuevo


def codigo(secreto: str) -> str:
    """Código TOTP calculado aparte de totp.py (RFC 6238)."""
    clave = base64.b32decode(secreto + "=" * (-len(secreto) % 8))
    resumen = hmac.new(clave, struct.pack(">Q", int(time.time()) // 30), hashlib.sha1).digest()
    inicio = resumen[-1] & 15
    return f"{(struct.unpack('>I', resumen[inicio:inicio + 4])[0] & 0x7FFFFFFF) % 10**6:06d}"


def activar(cliente: TestClient) -> list[str]:
    alta = cliente.post("/api/auth/2fa/iniciar", json={"password": CLAVE}).json()
    assert alta["qr"].startswith("data:image/")
    return cliente.post("/api/auth/2fa/confirmar", json={"codigo": codigo(alta["secreto"])}).json()["codigosRecuperacion"]


def entrar(cliente: TestClient, **extra: str):
    return cliente.post("/api/auth/login", json={"username": "admin", "password": CLAVE, **extra})


@pytest.mark.parametrize("metodo,ruta", [
    ("POST", "/api/auth/2fa/iniciar"), ("POST", "/api/auth/2fa/confirmar"), ("POST", "/api/auth/2fa/desactivar"),
    ("GET", "/api/containers/x/limites"), ("PUT", "/api/containers/x/limites"), ("GET", "/api/containers/x/consumo"),
    ("GET", "/api/imagenes-nuevas"), ("POST", "/api/imagenes-nuevas"),
    ("GET", "/api/copias/programadas"), ("POST", "/api/copias/programadas"), ("DELETE", "/api/copias/programadas/x"),
    ("POST", "/api/copias/programadas/x/restaurar"), ("GET", "/api/copias/programadas/x/ficheros/y"),
    ("PUT", "/api/ajustes/copias-s3"), ("GET", "/api/proyectos"), ("GET", "/api/proyectos/ficheros"),
    ("PUT", "/api/proyectos/ficheros"), ("POST", "/api/proyectos/operacion"),
])
def test_sin_sesion_no_se_llega_a_nada(cliente, metodo, ruta):
    cliente.cookies.clear()
    assert cliente.request(metodo, ruta).status_code == 401


def test_con_dos_pasos_la_contrasena_sola_no_entra(cliente):
    recuperacion = activar(cliente)
    cliente.cookies.clear()
    sinCodigo = entrar(cliente)
    assert sinCodigo.status_code == 401 and sinCodigo.json()["requiereCodigo"] is True
    assert cliente.get("/api/auth/status").json()["authenticated"] is False
    assert entrar(cliente, codigo="000000").status_code == 401
    assert entrar(cliente, codigo=recuperacion[0]).status_code == 200
    # Un código de recuperación sirve una sola vez.
    assert entrar(cliente, codigo=recuperacion[0]).status_code == 401


def test_la_contrasena_mala_no_revela_que_hay_segundo_paso(cliente):
    activar(cliente)
    cliente.cookies.clear()
    respuesta = cliente.post("/api/auth/login", json={"username": "admin", "password": "otra-clave"})
    assert respuesta.status_code == 401 and "requiereCodigo" not in respuesta.json()


def test_dos_pasos_pide_la_contrasena_para_activarse_y_desactivarse(cliente):
    assert cliente.post("/api/auth/2fa/iniciar", json={"password": "mala"}).status_code == 403
    recuperacion = activar(cliente)
    assert cliente.post("/api/auth/2fa/desactivar", json={"password": "mala", "codigo": recuperacion[0]}).status_code == 403
    assert cliente.post("/api/auth/2fa/desactivar", json={"password": CLAVE, "codigo": recuperacion[0]}).status_code == 200
    cliente.cookies.clear()
    assert entrar(cliente).status_code == 200


@pytest.fixture
def docker(main, monkeypatch) -> list:
    """Docker simulado con un contenedor normal y otro protegido; devuelve lo enviado."""
    enviado: list = []
    attrs = {"HostConfig": {"RestartPolicy": {"Name": "always"}}}
    contenedores = {n: SimpleNamespace(id=n, name=n, status="exited", labels={}, attrs=attrs)
                    for n in ("web", "dockermanager-caddy")}
    api = SimpleNamespace(_url=lambda plantilla, ident: plantilla.format(ident),
                          _post_json=lambda url, data: enviado.append((url, data)),
                          _result=lambda respuesta, json: {"Warnings": None})
    falso = SimpleNamespace(api=api, containers=SimpleNamespace(get=contenedores.__getitem__),
                            info=lambda: {"MemTotal": 8 * 1024**3, "NCPU": 4})
    monkeypatch.setattr(main, "get_docker", lambda: falso)
    return enviado


def test_limites_se_envian_a_docker(cliente, docker):
    assert cliente.put("/api/containers/web/limites", json={"memoriaMb": 512}).json() == {"ok": True, "avisos": []}
    url, cuerpo = docker[0]
    assert url == "/containers/web/update" and cuerpo["Memory"] == 512 * 1024**2


def test_limites_rechaza_valores_malos_y_contenedores_protegidos(cliente, docker):
    assert cliente.put("/api/containers/web/limites", json={"memoriaMb": 999999}).status_code == 400
    assert cliente.put("/api/containers/dockermanager-caddy/limites", json={"memoriaMb": 512}).status_code in (400, 403, 409)
    assert docker == []


def test_proyectos_sin_carpeta_explica_como_activarlos(cliente, main, monkeypatch):
    monkeypatch.setattr(main._servicioProyectos, "_listarContenedores", lambda: [])
    datos = cliente.get("/api/proyectos").json()
    assert datos["activo"] is False and "PROYECTOS_DIR" in datos["motivo"]
    assert cliente.post("/api/proyectos", json={"nombre": "x", "contenido": "services: {}"}).status_code == 409
