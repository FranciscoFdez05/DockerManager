"""Tests de la interfaz de copias programadas, proyectos e histórico.

Se carga el JavaScript de verdad en Node, como en test_mapa.py, y se comprueban
las funciones que generan datos o HTML sin tocar el DOM.
"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ESTATICOS = Path(__file__).resolve().parent.parent / "static"

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="hace falta Node.js")

ARNES = r"""
const fs = require('fs'), vm = require('vm');
const { estaticos, dato, expresion } = JSON.parse(fs.readFileSync(0, 'utf8'));
const nada = () => {};
const elementos = {};
const elemento = id => elementos[id] ??= { id, classList: { ocultas: 0, add() { this.ocultas++; }, remove: nada } };
const contexto = vm.createContext({
  console, dato, window: { addEventListener: nada }, document: { addEventListener: nada, getElementById: elemento },
  location: { hash: '' }, localStorage: { getItem: () => null, setItem: nada }, setTimeout: nada, setInterval: nada,
});
for (const fichero of ['mapa.js', 'programadas.js', 'proyectos.js', 'inicio.js', 'app.js'])
  vm.runInContext(fs.readFileSync(`${estaticos}/${fichero}`, 'utf8'), contexto);
process.stdout.write(JSON.stringify(vm.runInContext(expresion, contexto)) ?? 'null');
"""

MALO = "<img src=x onerror=alert(1)>"


def evaluar(expresion: str, dato: object = None) -> object:
    entrada = json.dumps({"estaticos": str(ESTATICOS), "dato": dato, "expresion": expresion})
    resultado = subprocess.run(["node", "-e", ARNES], input=entrada, capture_output=True, encoding="utf-8", timeout=30)
    assert resultado.returncode == 0, resultado.stderr
    return json.loads(resultado.stdout)


def programa(**cambios: object) -> dict:
    return {"id": "p1", "nombre": "Diaria", "activa": True, "hora": "03:00", "dias": [0, 1], "destino": "carpeta",
            "conservar": 7, "proxima": 1_800_000_000, "ultimo": None,
            "seleccion": [{"contenedor": "web", "rutas": ["/data"]}], **cambios}


def trabajo(**cambios: object) -> dict:
    return {"id": "t1", "nombre": "copia.tar.gz", "estado": "preparando", "tipo": "restauracion", "cancelable": False,
            "bytes": 0, "tamano": 0, "hechas": 0, "total": 1, "avisos": [], "error": "", "actual": "", **cambios}


def test_el_historico_corta_la_linea_donde_faltan_datos():
    puntos = [[0, 1, 2, 50, 60, 100], [300, 1, 2, 50, 60, 100], [1200, 1, 2, 25, 60, 100]]
    serie = evaluar("historySeries(dato)", {"puntos": puntos, "pasoSegundos": 300})
    assert serie["mem"] == [50, 50, None, 25]
    assert len(serie["labels"]) == 4


def test_cerrar_recursos_no_entra_en_bucle():
    """closeModal y closeStatsModal se llamaban la una a la otra."""
    assert evaluar("closeStatsModal(); closeModal('stats-modal'); q('stats-modal').classList.ocultas") >= 2


@pytest.mark.parametrize("expresion,dato", [
    ("scheduleHtml(dato)", programa(nombre=MALO, id=MALO, ultimo={"estado": "error", "momento": 1, "error": MALO})),
    ("scheduleHtml(dato)", programa(seleccion=[{"contenedor": MALO, "rutas": [MALO]}])),
    ("projectHtml(dato, false)", {"id": MALO, "nombre": MALO, "carpeta": MALO, "fichero": MALO, "total": 1,
                                  "enMarcha": 1, "intocable": False}),
])
def test_los_nombres_salen_escapados(expresion, dato):
    assert "<img" not in evaluar(expresion, dato)


def test_el_propio_proyecto_no_ofrece_acciones():
    html = evaluar("projectHtml(dato, false)", {"id": "dm", "nombre": "dm", "carpeta": "/p/dm", "fichero": "compose.yaml",
                                                "total": 2, "enMarcha": 2, "intocable": True})
    assert "runProject" not in html


def test_una_restauracion_que_escribe_no_ofrece_cancelar():
    assert "discardCopy" not in evaluar("copyJobHtml(dato)", trabajo())
    assert "discardCopy" in evaluar("copyJobHtml(dato)", trabajo(cancelable=True))


def test_el_final_de_una_restauracion_no_se_confunde_con_el_de_una_copia():
    assert "Copia restaurada" in evaluar("copyJobHtml(dato)", trabajo(estado="restaurada"))
    assert "La restauración no se ha completado" in evaluar("copyJobHtml(dato)", trabajo(estado="error", error="x"))


def test_el_editor_conserva_los_saltos_de_linea_del_fichero():
    assert evaluar("fromEditor(toEditor(dato), dato)", "a\r\nb\r\n") == "a\r\nb\r\n"
    assert evaluar("fromEditor(toEditor(dato), dato)", "a\nb\n") == "a\nb\n"


def test_los_avisos_salen_escapados_y_marcan_los_no_entregados():
    aviso = {"id": 1, "momento": 1, "categoria": MALO, "texto": MALO, "entregados": 1, "destinatarios": 1}
    html = evaluar("alertHtml(dato)", aviso)
    assert "<img" not in html and "ev-bad" not in html
    assert "No se pudo entregar" in evaluar("alertHtml(dato)", {**aviso, "entregados": 0})
    assert "1 de 2" in evaluar("alertHtml(dato)", {**aviso, "destinatarios": 2})


def contenedor(**cambios: object) -> dict:
    return {"id": "c1", "name": "web", "project": "tienda", "status": "running", "image": "img", "health": None, **cambios}


SERVIDOR = {"cpu_pct": 5, "mem_pct": 50, "disk_pct": 7, "cpu_temp": 44, "temp_warn": 75, "temp_crit": 90}


@pytest.mark.parametrize("cambios, servidor, niveles", [
    ({}, {}, []),
    ({"status": "exited", "finalizado": True}, {}, []),
    ({"status": "exited"}, {}, ["crit"]),
    ({"health": "unhealthy"}, {}, ["crit"]),
    ({"status": "paused"}, {"disk_pct": 96}, ["crit", "warn"]),
    ({"imagen_nueva": True}, {"cpu_temp": 80}, ["warn", "info"]),
    ({}, {"cpu_temp": None}, []),
])
def test_inicio_avisa_de_lo_que_requiere_atencion(cambios, servidor, niveles):
    dato = {"contenedores": [contenedor(**cambios)], "servidor": {**SERVIDOR, **servidor}}
    assert evaluar("homeIssues(dato.contenedores, dato.servidor).map(i => i.level)", dato) == niveles


def test_una_version_nueva_no_es_un_problema():
    html = evaluar("homeStatusHtml(homeIssues(dato, null), dato)", [contenedor(imagen_nueva=True)])
    assert "Todo funciona correctamente" in html and "1 de 1 contenedor en marcha" in html


def test_inicio_escapa_los_nombres():
    malo = contenedor(name=MALO, project=MALO, status="exited")
    assert "<img" not in evaluar("homeIssuesHtml(homeIssues(dato, null)) + homeStacksHtml(dato)", [malo])
