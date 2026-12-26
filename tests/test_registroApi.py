"""Tests de los endpoints /api/conexiones y /api/auditoria de main.py."""

import os
import sqlite3
import sys
from types import SimpleNamespace

import docker.errors
import pytest
from fastapi.testclient import TestClient

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, RAIZ)

import conexiones  # noqa: E402
import registro  # noqa: E402
import seguridad  # noqa: E402
from telegrama import AvisoEnviado  # noqa: E402

CRUDOS = [{"Id": "a" * 64, "Names": ["/web"], "State": "running"}]


def noEncontrado(idContenedor: str):
    raise docker.errors.NotFound("no existe")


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
def reg(main, tmp_path, monkeypatch):
    falso = SimpleNamespace(api=SimpleNamespace(containers=lambda all=False: CRUDOS),
                            containers=SimpleNamespace(get=noEncontrado))
    monkeypatch.setattr(main, "dockerProveedor", SimpleNamespace(obtener=lambda: falso, cerrar=lambda: None))
    nombres = conexiones.NombresContenedores(lambda: CRUDOS)
    nuevo = registro.RegistroActividad(str(tmp_path / "registro.db"), nombres.resolver)
    monkeypatch.setattr(main, "_registro", nuevo)
    yield nuevo
    nuevo.cerrar()


@pytest.fixture
def cliente(main, reg, tmp_path, monkeypatch):
    monkeypatch.setattr(main, "_credenciales", seguridad.AlmacenCredenciales(str(tmp_path / "config.json")))
    monkeypatch.setattr(main, "_sesion", seguridad.GestorSesion(str(tmp_path / "session.json"), "clave", 3600))
    monkeypatch.setattr(main, "_limitador", seguridad.LimitadorIntentos(3, 60))
    monkeypatch.setattr(main.cfg_ini, "BCRYPT_COST", 4)
    main._hash_relleno.cache_clear()
    return TestClient(main.app)


def configurar(cliente: TestClient) -> None:
    assert cliente.post("/api/auth/setup", json={"username": "admin", "password": "secreto123",
                                                 "confirm": "secreto123"}).status_code == 200


def test_requieren_sesion(cliente):
    configurar(cliente)
    cliente.post("/api/auth/logout")
    assert cliente.get("/api/conexiones").status_code == 401
    assert cliente.get("/api/auditoria").status_code == 401


def test_auditoria_registra_acciones_y_fallos_de_login(cliente):
    configurar(cliente)
    cliente.post("/api/auth/logout")
    cliente.post("/api/auth/login", json={"username": "admin", "password": "mal"})
    cliente.post("/api/auth/login", json={"username": "admin", "password": "secreto123"})
    datos = cliente.get("/api/auditoria").json()
    assert datos["activo"] is True
    acciones = {(a["ruta"], a["estado"]) for a in datos["acciones"]}
    assert ("/api/auth/login", 401) in acciones
    assert ("/api/auth/login", 200) in acciones
    assert ("/api/auth/setup", 200) in acciones
    assert all(a["ip"] == "testclient" for a in datos["acciones"])


def test_auditoria_traduce_el_id_a_nombre(cliente):
    configurar(cliente)
    cliente.post("/api/containers/aaaaaaaaaaaa/restart")  # el Docker falso no lo tiene: 404, da igual
    datos = cliente.get("/api/auditoria", params={"contenedor": "web"}).json()
    assert [a["ruta"] for a in datos["acciones"]] == ["/api/containers/{container_id}/restart"]


def test_auditoria_desactivada(cliente, main, monkeypatch):
    configurar(cliente)
    monkeypatch.setattr(main.cfg_ini, "registroAuditoria", False)
    cliente.post("/api/auth/logout")
    monkeypatch.setattr(main.cfg_ini, "registroAuditoria", True)
    respuesta = cliente.post("/api/auth/login", json={"username": "admin", "password": "secreto123"})
    assert respuesta.status_code == 200
    rutas = [a["ruta"] for a in cliente.get("/api/auditoria").json()["acciones"]]
    assert "/api/auth/logout" not in rutas


def test_conexiones_filtra_y_explica_si_esta_inactivo(cliente, reg, main, monkeypatch):
    configurar(cliente)
    reg.registrarConexiones("web", [conexiones.Conexion("entrante", "192.168.1.50", 80)])
    reg.registrarConexiones("db", [conexiones.Conexion("entrante", "172.18.0.2", 5432, "web")])
    monkeypatch.setattr(main, "_lectorProc", SimpleNamespace(comprobar=lambda: None))
    datos = cliente.get("/api/conexiones", params={"ip": "192.168.1.50"}).json()
    assert datos["activo"] is True and datos["motivo"] is None
    assert [(c["contenedor"], c["puerto"]) for c in datos["conexiones"]] == [("web", 80)]

    def sinHost():
        raise conexiones.ProcNoDisponible("falta pid: host")

    monkeypatch.setattr(main, "_lectorProc", SimpleNamespace(comprobar=sinHost))
    datos = cliente.get("/api/conexiones").json()
    assert datos["activo"] is False and "pid: host" in datos["motivo"]
    assert len(datos["conexiones"]) == 2


def test_conexiones_incluye_el_ambito(cliente, reg, main, monkeypatch):
    configurar(cliente)
    monkeypatch.setattr(main, "_lectorProc", SimpleNamespace(comprobar=lambda: None))
    reg.registrarConexiones("web", [
        conexiones.Conexion("entrante", "192.168.1.50", 80),
        conexiones.Conexion("entrante", "8.8.8.8", 80),
        conexiones.Conexion("saliente", "2606:4700:4700::1111", 443),
        conexiones.Conexion("saliente", "172.18.0.3", 5432, "db"),
        conexiones.Conexion("saliente", "172.18.0.9", 6379),  # contenedor sin identificar
    ])
    ambitos = {c["ip"]: c["ambito"] for c in cliente.get("/api/conexiones").json()["conexiones"]}
    assert ambitos == {"192.168.1.50": "lan", "8.8.8.8": "internet", "2606:4700:4700::1111": "internet",
                       "172.18.0.3": "docker", "172.18.0.9": "lan"}


def test_conexiones_direccion_invalida(cliente):
    configurar(cliente)
    assert cliente.get("/api/conexiones", params={"direccion": "lateral"}).status_code == 400


def test_conexiones_sin_datos(cliente):
    configurar(cliente)
    assert cliente.get("/api/conexiones").json()["conexiones"] == []


@pytest.mark.parametrize("limite, esperadas", [(1, 1), (0, 1), (-5, 1), (10**9, 3)])
def test_conexiones_acota_el_limite(cliente, reg, limite, esperadas):
    configurar(cliente)
    reg.registrarConexiones("web", [conexiones.Conexion("entrante", f"192.168.1.{i}", 80) for i in range(3)])
    assert len(cliente.get("/api/conexiones", params={"limite": limite}).json()["conexiones"]) == esperadas


def test_conexiones_limite_no_numerico(cliente):
    configurar(cliente)
    assert cliente.get("/api/conexiones", params={"limite": "muchas"}).status_code == 422


def test_error_de_sqlite_da_500(cliente, main, monkeypatch):
    configurar(cliente)

    class Roto:
        def anotarPeticion(self, peticion) -> None:
            pass

        def __getattr__(self, nombre):
            def fallar(*args, **kwargs):
                raise sqlite3.OperationalError("disk I/O error")
            return fallar

    monkeypatch.setattr(main, "_registro", Roto())
    assert cliente.get("/api/conexiones").status_code == 500
    assert cliente.get("/api/auditoria").status_code == 500


def test_avisos_de_telegram(cliente, reg):
    assert cliente.get("/api/avisos").status_code in (401, 403)
    configurar(cliente)
    reg.registrarAviso(AvisoEnviado("logs", "Error en web", 1, 1))
    datos = cliente.get("/api/avisos").json()
    assert datos["activo"] is False
    assert [(a["categoria"], a["texto"]) for a in datos["avisos"]] == [("logs", "Error en web")]


def test_los_avisos_llevan_criticidad_aunque_no_se_guardara(cliente, reg):
    configurar(cliente)
    reg.registrarAviso(AvisoEnviado("logs", "Errores en los logs\nweb: 1 línea de error.\nFATAL: x", 1, 1))
    reg.registrarAviso(AvisoEnviado("logs", "Errores en los logs\nweb: 9 líneas de error.\nERROR: x", 1, 1, "critico"))
    reg.registrarAviso(AvisoEnviado("sistema", "Otro", 1, 1))
    assert [a["criticidad"] for a in cliente.get("/api/avisos").json()["avisos"]] == ["info", "critico", "critico"]


def test_avisar_deduce_la_criticidad_si_no_viene(main, monkeypatch):
    recibidos = []
    monkeypatch.setattr(main, "_telegram", SimpleNamespace(avisar=lambda *args: recibidos.append(args[-1])))
    main._avisar("contenedores", "<b>Bucle de reinicios</b>\nweb")
    main._avisar("sistema", "<b>Otro</b>")
    main._avisar("logs", "<b>Errores en los logs</b>", criticidad="critico")
    assert recibidos == ["critico", "info", "critico"]
