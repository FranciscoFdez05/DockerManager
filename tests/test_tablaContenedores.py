"""Tests de la tabla de contenedores (static/app.js): estados, orden y totales.

Como en test_mapa.py, se carga el JavaScript de verdad en Node, sin navegador.
"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

APP = Path(__file__).resolve().parent.parent / "static" / "app.js"

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="hace falta Node.js")

ARNES = r"""
const fs = require('fs'), vm = require('vm');
const { app, contenedores, consumos, orden, expresion } = JSON.parse(fs.readFileSync(0, 'utf8'));
const nada = () => {};
const contexto = vm.createContext({
  console, window: { addEventListener: nada }, document: { addEventListener: nada },
  location: { hash: '', hostname: 'servidor' }, setTimeout: nada, setInterval: nada,
  localStorage: { getItem: clave => (clave === 'dm-sort' ? orden : null), setItem: nada },
});
vm.runInContext(fs.readFileSync(app, 'utf8'), contexto);
contexto.entrada = { contenedores, consumos };
vm.runInContext(`data.containers = entrada.contenedores; rebuildGroupTitles();
  Object.entries(entrada.consumos).forEach(([id, c]) => miniStats.set(id, c));`, contexto);
process.stdout.write(JSON.stringify(vm.runInContext(expresion, contexto)) ?? 'null');
"""

NOMBRES_ORDENADOS = "sortedGroups(data.containers).map(([, items]) => items.map(c => c.name))"


def contenedor(nombre: str, proyecto: str, estado: str = "running", **extra: object) -> dict:
    """Entrada de ``GET /api/containers``; el id es el propio nombre."""
    return {"id": nombre, "name": nombre, "project": proyecto, "status": estado, "image": "img", "health": None,
            "ports": {}, **extra}


def evaluar(expresion: str, contenedores: list[dict], consumos: dict | None = None, orden: str | None = None) -> object:
    """Evalúa una expresión de app.js con esos contenedores, consumos y orden guardado."""
    entrada = json.dumps({"app": str(APP), "contenedores": contenedores, "consumos": consumos or {},
                          "orden": orden, "expresion": expresion})
    resultado = subprocess.run(["node", "-e", ARNES], input=entrada, capture_output=True, encoding="utf-8", timeout=30)
    assert resultado.returncode == 0, resultado.stderr
    return json.loads(resultado.stdout)


WEB, DB, API = contenedor("web", "tienda"), contenedor("db", "tienda"), contenedor("api", "blog")
PERMISOS = contenedor("permisos", "tienda", "exited", finalizado=True)
CONSUMOS = {"web": {"cpu": 1, "mem": 1048576}, "db": {"cpu": 5, "mem": 2097152}, "api": {"cpu": 20, "mem": 10}}


def test_el_finalizado_no_deja_el_grupo_en_ambar():
    html = evaluar("groupStateHtml(data.containers)", [WEB, DB, PERMISOS])
    assert "s-running" in html and "2/2 corriendo" in html and "1 finalizado" in html


def test_el_grupo_dice_cuantos_tienen_fallos():
    html = evaluar("groupStateHtml(data.containers)", [WEB, contenedor("db", "tienda", health="unhealthy")])
    assert "2/2 corriendo" in html and "1 con fallos" in html


def test_un_grupo_solo_con_finalizados_sale_en_gris():
    assert evaluar("groupStateHtml(data.containers)", [PERMISOS]) == '<span class="status-dot s-other">1 finalizado</span>'


def test_el_detenido_cuenta_pero_no_es_un_error():
    html = evaluar("groupStateHtml(data.containers)", [WEB, contenedor("db", "tienda", "exited")])
    assert "s-running" in html and "1/2 corriendo" in html and "con fallos" not in html


@pytest.mark.parametrize("entrada, clase, texto, filtro", [
    (PERMISOS, "s-other", "Finalizado", "finished"),
    (contenedor("db", "tienda", "exited"), "s-other", "Detenido", "stopped"),
    (contenedor("db", "tienda", "exited", error_salida=1), "s-exited", "Error (1)", "stopped"),
    (contenedor("db", "tienda", "paused"), "s-paused", "Pausado", "stopped"),
    (WEB, "s-running", "Corriendo", "running"),
])
def test_fila_segun_el_estado(entrada, clase, texto, filtro):
    html = evaluar("containerRow(data.containers[0])", [entrada])
    assert f'class="status-dot {clase}">{texto}<' in html and f'data-state="{filtro}"' in html


@pytest.mark.parametrize("estado, puertos, esperado, ausente", [
    ("running", {"80/tcp": ["8080"], "2019/tcp": []}, "8080&#8594;80</a>", "2019"),
    ("running", {"3000/tcp": [], "53/udp": []}, ">53/udp</span><span", "port-link"),
    ("exited", {"80/tcp": ["8080"]}, "8080&#8594;80</span>", "port-link"),
    ("running", {}, "Sin puertos", "port-tag"),
])
def test_puertos_en_todas_las_filas(estado, puertos, esperado, ausente):
    html = evaluar("containerRow(data.containers[0])", [contenedor("web", "tienda", estado, ports=puertos)])
    assert esperado in html and ausente not in html


@pytest.mark.parametrize("orden, esperado", [
    (None, [["api"], ["db", "web"]]),
    ('{"key":"name","desc":true}', [["web", "db"], ["api"]]),
    ('{"key":"cpu","desc":true}', [["api"], ["db", "web"]]),
    ('{"key":"cpu","desc":false}', [["web", "db"], ["api"]]),
    ('{"key":"mem","desc":true}', [["db", "web"], ["api"]]),
    ('{"key":"otra"}', [["api"], ["db", "web"]]),
    ("no es json", [["api"], ["db", "web"]]),
])
def test_orden(orden, esperado):
    assert evaluar(NOMBRES_ORDENADOS, [WEB, DB, API], CONSUMOS, orden) == esperado


@pytest.mark.parametrize("desc", ["true", "false"])
def test_sin_medicion_va_al_final_en_los_dos_sentidos(desc):
    consumos = {"db": CONSUMOS["db"]}
    orden = f'{{"key":"cpu","desc":{desc}}}'
    assert evaluar(NOMBRES_ORDENADOS, [WEB, DB, API], consumos, orden) == [["db", "web"], ["api"]]


def test_total_del_grupo():
    html = evaluar("groupUsageHtml('grp:tienda', data.containers)", [WEB, DB, PERMISOS], CONSUMOS)
    assert "6.00%" in html and "3.0" in html


def test_sin_todas_las_mediciones_no_hay_total():
    assert evaluar("groupUsageHtml('grp:tienda', data.containers)", [WEB, DB], {"web": CONSUMOS["web"]}) == ""


@pytest.mark.parametrize("segundos, esperado", [(0, "0 s"), (59, "59 s"), (60, "1 min"), (3600, "1 h"), (200000, "2 d")])
def test_tiempo_encendido(segundos, esperado):
    assert evaluar(f"shortUptime({segundos})", []) == esperado


def test_reinicios_solo_si_los_hay():
    consumos = {"web": {"uptime": 60, "restarts": 0}, "db": {"uptime": 60, "restarts": 1}}
    sin, con = evaluar("[uptimeHtml('web'), uptimeHtml('db')]", [WEB, DB], consumos)
    assert "restarts" not in sin and "1 reinicio automático" in con


@pytest.mark.parametrize("estado, texto, esperado", [
    ("", "", ["web", "db", "permisos"]), ("running", "", ["web"]), ("stopped", "", ["db"]),
    ("finished", "", ["permisos"]), ("unhealthy", "", ["web"]), ("", "tienda", ["web", "db", "permisos"]),
    ("running", "db", []),
])
def test_filtro(estado, texto, esperado):
    entradas = [contenedor("web", "tienda", health="unhealthy"), contenedor("db", "tienda", "exited"), PERMISOS]
    filtro = json.dumps({"state": estado, "text": texto})
    assert evaluar(f"Object.assign(containerFilter, {filtro}); data.containers.filter(matchesFilter).map(c => c.name)",
                   entradas) == esperado


def test_las_acciones_en_bloque_respetan_lo_protegido_y_el_estado():
    entradas = [contenedor("caddy", "dm", protegido=True), WEB, contenedor("db", "tienda", "exited")]
    assert evaluar("['start', 'restart', 'stop'].map(op => bulkTargets(data.containers, op).map(c => c.name))",
                   entradas) == [["db"], ["caddy", "web"], ["web"]]


def test_filtrando_se_abren_los_grupos_plegados():
    assert evaluar("collapsed['grp:tienda'] = true; const antes = groupOpen('grp:tienda'); "
                   "containerFilter.text = 'web'; [antes, groupOpen('grp:tienda')]", [WEB]) == [False, True]


@pytest.mark.parametrize("entradas, nivel", [
    ([WEB, DB], "ok"), ([WEB, PERMISOS], "ok"), ([PERMISOS], "off"),
    ([WEB, contenedor("db", "tienda", "exited")], "ok"), ([contenedor("db", "tienda", "exited")], "off"),
    ([WEB, contenedor("db", "tienda", "exited", error_salida=1)], "bad"),
    ([WEB, contenedor("db", "tienda", health="unhealthy")], "bad"),
])
def test_color_del_grupo(entradas, nivel):
    assert evaluar("groupLevel(data.containers)", entradas) == nivel
