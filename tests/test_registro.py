"""Tests de registro.py: agregación, volcado, retención y consultas en SQLite."""

import os
import sqlite3
import sys
import threading

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import registro  # noqa: E402
from conexiones import Conexion  # noqa: E402
from registro import Peticion, RegistroActividad  # noqa: E402
from telegrama import AvisoEnviado  # noqa: E402

DIA = 86400


@pytest.fixture
def reloj():
    return [1_000_000.0]


@pytest.fixture
def reg(tmp_path, reloj):
    nombres = {"aaaaaaaaaaaa": "web"}
    r = RegistroActividad(str(tmp_path / "sub" / "registro.db"), lambda ref: nombres.get(ref, ref),
                          reloj=lambda: reloj[0])
    yield r
    r.cerrar()


def peticion(**cambios) -> Peticion:
    datos = dict(momento=1_000_000.0, ip="192.168.1.50", metodo="GET", ruta="/api/containers",
                 detalle="/api/containers", contenedor="", estado=200, duracionMs=3, individual=False)
    datos.update(cambios)
    return Peticion(**datos)


def test_no_crea_la_base_de_datos_hasta_usarla(tmp_path):
    r = RegistroActividad(str(tmp_path / "registro.db"))
    r.anotarPeticion(peticion())
    assert not (tmp_path / "registro.db").exists()
    r.volcar()
    assert (tmp_path / "registro.db").exists()
    r.cerrar()


def test_peticiones_repetidas_se_agregan(reg):
    for segundo in range(5):
        reg.anotarPeticion(peticion(momento=1_000_000.0 + segundo))
    reg.volcar()
    reg.anotarPeticion(peticion(momento=1_000_010.0))
    filas = reg.consultarPeticiones()
    assert len(filas) == 1
    assert filas[0]["total"] == 6
    assert filas[0]["primeraVez"] == 1_000_000.0
    assert filas[0]["ultimaVez"] == 1_000_010.0
    assert reg.consultarAcciones() == []


def test_acciones_individuales_con_nombre_de_contenedor(reg):
    reg.anotarPeticion(peticion(metodo="POST", ruta="/api/containers/{container_id}/stop",
                                detalle="/api/containers/aaaaaaaaaaaa/stop", contenedor="aaaaaaaaaaaa",
                                individual=True))
    accion = reg.consultarAcciones()[0]
    assert accion["contenedor"] == "web"
    assert accion["detalle"] == "/api/containers/aaaaaaaaaaaa/stop"
    assert reg.consultarPeticiones(contenedor="web")[0]["total"] == 1


def test_resolver_que_falla_guarda_la_referencia(tmp_path):
    def roto(ref: str) -> str:
        raise RuntimeError("Docker caído")

    r = RegistroActividad(str(tmp_path / "r.db"), roto)
    r.anotarPeticion(peticion(contenedor="abc123", individual=True, metodo="DELETE"))
    assert r.consultarAcciones()[0]["contenedor"] == "abc123"
    r.cerrar()


def test_bufer_lleno_descarta_sin_crecer(reg, monkeypatch):
    monkeypatch.setattr(registro, "maxAccionesPendientes", 2)
    for i in range(5):
        reg.anotarPeticion(peticion(metodo="POST", individual=True, momento=float(i)))
    assert len(reg.consultarAcciones()) == 2


def test_conexiones_cuentan_muestras_y_actualizan_la_ultima_vez(reg, reloj):
    vista = [Conexion("entrante", "192.168.1.50", 80), Conexion("entrante", "192.168.1.50", 80)]
    assert reg.registrarConexiones("web", vista) == 1
    reloj[0] += 15
    reg.registrarConexiones("web", vista)
    fila = reg.consultarConexiones()[0]
    assert (fila["contenedor"], fila["ip"], fila["puerto"], fila["direccion"]) == ("web", "192.168.1.50", 80, "entrante")
    assert fila["muestras"] == 2
    assert fila["ultimaVez"] - fila["primeraVez"] == 15


def test_registrar_lista_vacia_no_abre_nada(tmp_path):
    r = RegistroActividad(str(tmp_path / "r.db"))
    assert r.registrarConexiones("web", []) == 0
    assert not (tmp_path / "r.db").exists()


def test_filtros_de_conexiones(reg):
    reg.registrarConexiones("web", [Conexion("entrante", "1.1.1.1", 80), Conexion("saliente", "8.8.8.8", 53)])
    reg.registrarConexiones("db", [Conexion("entrante", "1.1.1.1", 5432, "web")])
    assert {f["contenedor"] for f in reg.consultarConexiones(ip="1.1.1.1")} == {"web", "db"}
    assert [f["ip"] for f in reg.consultarConexiones(contenedor="web", direccion="saliente")] == ["8.8.8.8"]
    assert reg.consultarConexiones(contenedor="db")[0]["origen"] == "web"


def test_filtro_con_comillas_no_inyecta_sql(reg):
    reg.registrarConexiones("web", [Conexion("entrante", "1.1.1.1", 80)])
    assert reg.consultarConexiones(contenedor="web' OR '1'='1") == []


def test_limite_se_acota(reg):
    reg.registrarConexiones("web", [Conexion("entrante", f"10.0.0.{i}", 80) for i in range(5)])
    assert len(reg.consultarConexiones(limite=2)) == 2
    assert len(reg.consultarConexiones(limite=0)) == 1
    assert len(reg.consultarConexiones(limite=10**9)) == 5


def test_purgar_borra_solo_lo_caducado(reg, reloj):
    reg.registrarConexiones("web", [Conexion("entrante", "1.1.1.1", 80)], momento=reloj[0] - 40 * DIA)
    reg.registrarConexiones("web", [Conexion("entrante", "2.2.2.2", 80)])
    reg.anotarPeticion(peticion(momento=reloj[0] - 40 * DIA, metodo="POST", individual=True))
    reg.anotarPeticion(peticion())
    reg.volcar()
    assert reg.purgar(30) == 3
    assert [f["ip"] for f in reg.consultarConexiones()] == ["2.2.2.2"]
    assert len(reg.consultarPeticiones()) == 1
    assert reg.consultarAcciones() == []


def test_conexiones_conservan_el_ultimo_origen_conocido(reg, reloj):
    reg.registrarConexiones("db", [Conexion("entrante", "172.18.0.2", 5432, "web")])
    reloj[0] += 15
    reg.registrarConexiones("db", [Conexion("entrante", "172.18.0.2", 5432, "")])
    assert reg.consultarConexiones()[0]["origen"] == "web"
    reg.registrarConexiones("db", [Conexion("entrante", "172.18.0.2", 5432, "api")])
    assert reg.consultarConexiones()[0]["origen"] == "api"


def test_limitar_filas_deja_las_mas_recientes(reg, reloj):
    for i in range(10):
        reg.anotarPeticion(peticion(ip=f"10.0.0.{i}", momento=float(i), metodo="POST", individual=True))
        reg.registrarConexiones("web", [Conexion("entrante", f"10.0.0.{i}", 80)], momento=float(i))
    reg.volcar()
    assert reg.limitarFilas(4) == 18
    assert [a["ip"] for a in reg.consultarAcciones()] == [f"10.0.0.{i}" for i in (9, 8, 7, 6)]
    assert [c["ip"] for c in reg.consultarConexiones()] == [f"10.0.0.{i}" for i in (9, 8, 7, 6)]
    assert len(reg.consultarPeticiones()) == 4


def test_limitar_filas_sin_tope_o_por_debajo(reg):
    reg.registrarConexiones("web", [Conexion("entrante", "1.1.1.1", 80)])
    assert reg.limitarFilas(0) == 0
    assert reg.limitarFilas(5) == 0
    assert len(reg.consultarConexiones()) == 1


def test_anotar_y_volcar_desde_varios_hilos(reg):
    def anotar():
        for _ in range(200):
            reg.anotarPeticion(peticion(metodo="POST", individual=True))

    hilos = [threading.Thread(target=anotar) for _ in range(4)]
    volcador = threading.Thread(target=lambda: [reg.volcar() for _ in range(20)])
    for hilo in hilos + [volcador]:
        hilo.start()
    for hilo in hilos + [volcador]:
        hilo.join()
    assert reg.consultarPeticiones()[0]["total"] == 800
    assert len(reg.consultarAcciones(limite=5000)) == 800


def test_purgar_con_cero_dias_no_borra(reg, reloj):
    reg.registrarConexiones("web", [Conexion("entrante", "1.1.1.1", 80)], momento=0)
    assert reg.purgar(0) == 0
    assert len(reg.consultarConexiones()) == 1


def test_persiste_entre_instancias(tmp_path):
    ruta = str(tmp_path / "r.db")
    primero = RegistroActividad(ruta)
    primero.anotarPeticion(peticion(metodo="POST", individual=True))
    primero.cerrar()
    segundo = RegistroActividad(ruta)
    assert len(segundo.consultarAcciones()) == 1
    segundo.cerrar()


def test_avisos_se_guardan_caducan_y_tienen_tope(reg, reloj):
    reg.registrarAviso(AvisoEnviado("logs", "viejo", 1, 1))
    reloj[0] += 10 * DIA
    for texto in ("a", "b", "c"):
        reg.registrarAviso(AvisoEnviado("recursos", texto, 0, 1))
    assert [a["texto"] for a in reg.consultarAvisos()] == ["c", "b", "a", "viejo"]
    assert reg.purgar(5) == 1
    assert reg.limitarFilas(2) == 1
    filas = reg.consultarAvisos()
    assert [a["texto"] for a in filas] == ["c", "b"]
    assert (filas[0]["categoria"], filas[0]["entregados"], filas[0]["destinatarios"]) == ("recursos", 0, 1)


def test_un_registro_sin_criticidad_se_amplia_sin_perder_avisos(tmp_path):
    ruta = str(tmp_path / "viejo.db")
    bd = sqlite3.connect(ruta)
    bd.execute("CREATE TABLE avisos (id INTEGER PRIMARY KEY, momento REAL NOT NULL, categoria TEXT NOT NULL, "
               "texto TEXT NOT NULL, entregados INTEGER NOT NULL, destinatarios INTEGER NOT NULL)")
    bd.execute("INSERT INTO avisos VALUES (1, 1, 'logs', 'viejo', 1, 1)")
    bd.commit()
    bd.close()
    registro = RegistroActividad(ruta)
    registro.registrarAviso(AvisoEnviado("logs", "nuevo", 1, 1, "critico"))
    assert [(a["texto"], a["criticidad"]) for a in registro.consultarAvisos()] == [("nuevo", "critico"), ("viejo", "")]
    registro.cerrar()
