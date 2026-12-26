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
    assert "Crítico" in evaluar("alertHtml(dato)", {**aviso, "criticidad": "critico"})


def contenedor(**cambios: object) -> dict:
    return {"id": "c1", "name": "web", "project": "tienda", "status": "running", "image": "img", "health": None, **cambios}


SERVIDOR = {"cpu_pct": 5, "mem_pct": 50, "disk_pct": 7, "cpu_temp": 44, "temp_warn": 75, "temp_crit": 90}


@pytest.mark.parametrize("cambios, servidor, niveles", [
    ({}, {}, []),
    ({"status": "exited", "finalizado": True}, {}, []),
    ({"status": "exited"}, {}, []),
    ({"status": "created"}, {}, []),
    ({"status": "exited", "error_salida": 1}, {}, ["crit"]),
    ({"status": "restarting"}, {}, ["crit"]),
    ({"health": "unhealthy"}, {}, ["crit"]),
    ({"status": "paused"}, {"disk_pct": 96}, ["crit"]),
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
    malo = contenedor(name=MALO, project=MALO, status="exited", error_salida=1)
    assert "<img" not in evaluar("homeIssuesHtml(homeIssues(dato, null)) + homeStacksHtml(dato)", [malo])


def test_la_grafica_de_inicio_distingue_parado_de_sin_medir():
    series = [{"pasoSegundos": 300, "puntos": [[0, 0, 0, 50], [300, 0, 0, 60], [900, 0, 0, 70]]},
              {"pasoSegundos": 300, "puntos": [[300, 0, 0, 10], [900, 0, 0, 20]]}]
    assert evaluar("homeChartData(dato, 3)", series) == {
        "times": [0, 300, 600, 900], "values": [[50, 60, None, 70], [0, 10, None, 20]]}
    assert evaluar("homeChartData(dato, 3)", [{"pasoSegundos": 0, "puntos": []}]) == {"times": [], "values": [[]]}


def test_la_grafica_de_inicio_no_cambia_de_color_a_los_que_siguen():
    slots = evaluar("[...homeSlots(['c', 'nuevo', 'a'], new Map([['a', 0], ['b', 1], ['c', 2]]))]")
    assert dict(slots) == {"a": 0, "c": 2, "nuevo": 1}


def linea(texto: str, **cambios: object) -> dict:
    return {"name": "web", "bad": False, "at": "2026-12-25T12:00:00.000000000Z", "text": texto, **cambios}


def test_los_registros_resaltan_lo_buscado_sin_romper_el_escape():
    html = evaluar("feedLineHtml(dato, 'a')", linea(f"a & {MALO}", name=MALO))
    assert "<img" not in html
    assert "<mark>a</mark> &amp; &lt;img" in html
    assert "<mark>(x</mark>" in evaluar("feedLineHtml(dato, '(X')", linea("f(x)"))


def test_los_registros_separan_los_dias():
    lineas = [linea("1"), linea("2"), linea("3", at="2026-12-27T12:00:00.000000000Z")]
    assert evaluar("feedLinesHtml(dato).split('logs-day').length - 1", lineas) == 2
    # Al añadir líneas del último día pintado no se repite su separador.
    assert "logs-day" not in evaluar("feedLinesHtml(dato, '', feedDay(dato[0].at))", lineas[:2])


def test_los_registros_quitan_los_colores_de_terminal():
    dato = {"contenedor": "web", "fallo": False, "texto": "2026-12-25T12:00:00Z \x1b[1;32mINFO\x1b[0m listo"}
    assert evaluar("feedLine(dato).text", dato) == "INFO listo"


def test_el_selector_de_registros_agrupa_y_marca_los_grupos_a_medias():
    dato = [contenedor(name="web", project="tienda"), contenedor(name="db", project="tienda"),
            contenedor(name="solo", project="solo"), contenedor(name=MALO, project=MALO)]
    html = evaluar("(feed.selected.add('web'), rebuildGroupTitles(), feedPickerHtml(dato))", dato)
    assert "<img" not in html
    assert html.count("data-group=") == 1 and "data-partial" in html and "1/2" in html


def test_los_registros_no_repiten_color_mientras_quedan_libres():
    assert evaluar("[...'abcdefgh'].map(feedColor)") == list(range(8))
    assert evaluar("([...'abcdefgh'].forEach(feedColor), feed.colors.delete('c'), feedColor('nuevo'))") == 2


def carpetasDe(nombre: str, proyecto: str | None, *rutas: str) -> dict:
    return {"nombre": nombre, "proyecto": proyecto,
            "carpetas": [{"ruta": r, "tipo": "volume", "origen": "v", "escritura": True} for r in rutas]}


def test_las_copias_agrupan_los_contenedores_por_proyecto():
    dato = [carpetasDe("bot", "bot", "/data"), carpetasDe("dm", "dockermanager", "/data"),
            carpetasDe("dm-caddy", "dockermanager", "/config"), carpetasDe("web-1", None), carpetasDe("web-2", None)]
    grupos = evaluar("copyGroups(dato).map(g => [g.title, g.items.map(c => c.nombre)])", dato)
    assert grupos == [["dockermanager", ["dm", "dm-caddy"]], ["web", ["web-1", "web-2"]], ["bot", ["bot"]]]
    html = evaluar("copyGroups(dato).map(copyGroupHtml)", dato)
    assert html[0].count('class="copy-item"') == 2 and "toggleCopyGroup" in html[0]
    assert "toggleCopyGroup" not in html[1]
    assert "copy-group" not in html[2]


def test_todo_el_proyecto_marca_y_desmarca_sus_carpetas():
    dato = [carpetasDe("dm", "dm", "/data", "/app"), carpetasDe("dm-caddy", "dm", "/config"), carpetasDe("bot", "bot", "/data")]
    preparar = "renderCopyList = () => {}; copyState.containers = dato; copyPaths('dm').add('/data'); toggleCopyGroup('grp:dm');"
    assert evaluar(f"{preparar} copySelection()", dato) == [
        {"contenedor": "dm", "rutas": ["/data", "/app"]}, {"contenedor": "dm-caddy", "rutas": ["/config"]}]
    assert evaluar(f"{preparar} toggleCopyGroup('grp:dm'); copySelection()", dato) == []


def test_los_nombres_del_bloque_de_copias_salen_escapados():
    dato = [carpetasDe(MALO, MALO, MALO), carpetasDe("otro", MALO)]
    assert "<img" not in evaluar("copyGroups(dato).map(copyGroupHtml).join('')", dato)


@pytest.mark.parametrize("nuevo, esperado", [(1.2, "abcde"), (30, "nabcd")])
def test_la_grafica_de_cpu_no_baila_por_diferencias_minimas(nuevo, esperado):
    usos = {"a": 9, "b": 8, "c": 7, "d": 6, "e": 0.5, "n": nuevo}
    dato = {"contenedores": [contenedor(id=n, name=n) for n in usos], "usos": usos}
    assert evaluar("""(() => {
      Object.entries(dato.usos).forEach(([id, cpu]) => miniStats.set(id, { cpu }));
      homeSlots(['a', 'b', 'c', 'd', 'e'], homeCharts.cpu.slots);
      return homePick(dato.contenedores, homeCharts.cpu).map(c => c.name).join('');
    })()""", dato) == esperado
