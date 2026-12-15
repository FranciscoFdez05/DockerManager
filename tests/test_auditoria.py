"""Tests del middleware de auditoría con una app FastAPI mínima."""

import os
import sys

import pytest
from fastapi import FastAPI, HTTPException, WebSocket
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.websockets import WebSocketDisconnect

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import auditoria  # noqa: E402


class RegistroFalso:
    def __init__(self) -> None:
        self.peticiones = []

    def anotarPeticion(self, peticion) -> None:
        self.peticiones.append(peticion)


class SinSesion(BaseHTTPMiddleware):
    """Como AuthMiddleware de main.py: corta /api/privado antes del router."""

    async def dispatch(self, request, call_next):
        if request.url.path.startswith("/api/privado"):
            return JSONResponse({"detail": "No autorizado"}, status_code=401)
        return await call_next(request)


def construir(registro) -> FastAPI:
    app = FastAPI()

    @app.post("/api/containers/{container_id}/stop")
    def parar(container_id: str):
        return {"ok": True}

    @app.get("/api/containers")
    def listar():
        return []

    @app.post("/api/containers/create")
    def crear():
        return {"ok": True}

    @app.get("/api/falla")
    def falla():
        raise RuntimeError("boom")

    @app.get("/api/no-existe-contenedor")
    def noEncontrado():
        raise HTTPException(404, "no")

    @app.get("/app.js")
    def estatico():
        return "js"

    @app.websocket("/ws/containers/{container_id}/exec")
    async def terminal(websocket: WebSocket, container_id: str):
        await websocket.accept()
        if websocket.query_params.get("sin") == "sesion":
            await websocket.close(code=4001)
            return
        await websocket.send_text("hola")
        await websocket.close()

    app.add_middleware(SinSesion)
    app.add_middleware(auditoria.MiddlewareAuditoria, obtenerRegistro=lambda: registro,
                       ipCliente=lambda ip, cabeceras: cabeceras.get("x-ip-real") or ip or "unknown")
    return app


@pytest.fixture
def registro():
    return RegistroFalso()


@pytest.fixture
def cliente(registro):
    return TestClient(construir(registro), raise_server_exceptions=False)


def test_accion_sobre_contenedor(cliente, registro):
    assert cliente.post("/api/containers/web/stop", headers={"X-Ip-Real": "192.168.1.50"}).status_code == 200
    p = registro.peticiones[0]
    assert (p.ip, p.metodo, p.ruta, p.detalle, p.contenedor, p.estado, p.individual) == (
        "192.168.1.50", "POST", "/api/containers/{container_id}/stop", "/api/containers/web/stop", "web", 200, True)


def test_lecturas_no_son_acciones_individuales(cliente, registro):
    cliente.get("/api/containers")
    assert registro.peticiones[0].individual is False
    assert registro.peticiones[0].contenedor == ""


def test_crear_no_se_confunde_con_un_contenedor(cliente, registro):
    cliente.post("/api/containers/create")
    assert registro.peticiones[0].contenedor == ""


def test_peticion_cortada_por_la_autenticacion_tambien_se_registra(cliente, registro):
    assert cliente.get("/api/privado").status_code == 401
    p = registro.peticiones[0]
    assert (p.estado, p.ruta, p.detalle) == (401, "/api/*", "/api/privado")


def test_urls_inventadas_no_multiplican_rutas_ni_contenedores(cliente, registro):
    for i in range(20):
        cliente.get(f"/api/privado/aleatorio{i}")
        cliente.post(f"/api/privado/containers/zz{i}/start")
        cliente.get(f"/api/no-existe{i}")
    assert {p.ruta for p in registro.peticiones} == {"/api/*"}
    assert {p.contenedor for p in registro.peticiones} == {""}


def test_detalle_recortado(cliente, registro):
    cliente.get("/api/privado/" + "x" * 5000)
    assert len(registro.peticiones[0].detalle) == auditoria.maxDetalle


def test_contenedor_solo_de_los_parametros_del_router():
    assert auditoria.contenedorDe({"path": "/api/containers/abc123/start"}) == ""
    assert auditoria.contenedorDe({"path_params": {"container_id": "abc123"}}) == "abc123"


def test_plantilla_sin_ruta():
    assert auditoria.plantillaDe({"type": "http", "path": "/"}) == "/"
    assert auditoria.plantillaDe({"type": "http", "path": "/api/loquesea"}) == "/api/*"
    assert auditoria.plantillaDe({"type": "websocket", "path": "/ws/otra"}) == "/ws/*"


def test_error_no_controlado_cuenta_como_500(cliente, registro):
    assert cliente.get("/api/falla").status_code == 500
    assert registro.peticiones[0].estado == 500


def test_estaticos_no_se_registran(cliente, registro):
    cliente.get("/app.js")
    assert registro.peticiones == []


def test_websocket_aceptado(cliente, registro):
    with cliente.websocket_connect("/ws/containers/web/exec") as ws:
        assert ws.receive_text() == "hola"
    p = registro.peticiones[0]
    assert (p.metodo, p.contenedor, p.estado, p.individual) == ("WS", "web", 101, True)


def test_websocket_sin_sesion(cliente, registro):
    with pytest.raises(WebSocketDisconnect):
        with cliente.websocket_connect("/ws/containers/web/exec?sin=sesion") as ws:
            ws.receive_text()
    assert registro.peticiones[0].estado == 401


def test_desactivado_no_registra():
    cliente = TestClient(construir(None))
    cliente.get("/api/containers")  # no debe fallar


def test_fallo_al_anotar_no_rompe_la_respuesta():
    class Roto:
        def anotarPeticion(self, peticion):
            raise RuntimeError("disco lleno")

    assert TestClient(construir(Roto())).get("/api/containers").status_code == 200
