"""Tests del mapa de conexiones (static/mapa.js).

Se carga el JavaScript de verdad en Node, sin navegador ni paquetes npm: el
mapa calcula nodos, posiciones y HTML con funciones que no tocan el DOM.
"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ESTATICOS = Path(__file__).resolve().parent.parent / "static"

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="hace falta Node.js")

# app.js se carga antes que mapa.js para usar sus ayudantes reales (esc, plural...).
ARNES = r"""
const fs = require('fs'), vm = require('vm');
const { estaticos, filas, estado, expresion } = JSON.parse(fs.readFileSync(0, 'utf8'));
const nada = () => {};
const contexto = vm.createContext({
  console, window: { addEventListener: nada }, document: { addEventListener: nada },
  location: { hash: '' }, localStorage: { getItem: () => null, setItem: nada }, setTimeout: nada, setInterval: nada,
});
for (const fichero of ['app.js', 'mapa.js']) vm.runInContext(fs.readFileSync(`${estaticos}/${fichero}`, 'utf8'), contexto);
contexto.entrada = { filas, estado };
vm.runInContext('Object.assign(map, { graph: buildMapGraph(entrada.filas) }, entrada.estado)', contexto);
process.stdout.write(JSON.stringify(vm.runInContext(expresion, contexto)) ?? 'null');
"""


def fila(contenedor: str, ip: str, puerto: int = 443, direccion: str = "entrante", origen: str = "",
         ambito: str = "internet", primera: float = 100, ultima: float = 200, muestras: int = 1) -> dict:
    """Fila de ``GET /api/conexiones``."""
    return {"contenedor": contenedor, "ip": ip, "puerto": puerto, "direccion": direccion, "origen": origen,
            "ambito": ambito, "primeraVez": primera, "ultimaVez": ultima, "muestras": muestras}


def evaluar(expresion: str, filas: list[dict], **estado: object) -> object:
    """Evalúa una expresión de mapa.js con esas filas cargadas en el grafo."""
    entrada = json.dumps({"estaticos": str(ESTATICOS), "filas": filas, "estado": estado, "expresion": expresion})
    resultado = subprocess.run(["node", "-e", ARNES], input=entrada, capture_output=True, encoding="utf-8", timeout=30)
    assert resultado.returncode == 0, resultado.stderr
    return json.loads(resultado.stdout)


def test_una_conexion_vista_en_los_dos_extremos_es_una_arista():
    filas = [fila("web", "172.18.0.3", 5432, "saliente", "db", "docker", 100, 300, 4),
             fila("db", "172.18.0.2", 5432, "entrante", "web", "docker", 90, 250, 6)]
    aristas = evaluar("map.graph.edges.map(({ ips, ...e }) => ({ ...e, ips: [...ips] }))", filas)
    assert aristas == [{"from": "c:web", "to": "c:db", "port": 5432, "first": 90, "last": 300, "samples": 6,
                        "ips": ["172.18.0.3", "172.18.0.2"]}]


def test_un_contenedor_llamado_como_una_ip_no_se_confunde_con_ella():
    nodos = evaluar("[...map.graph.nodes.keys()]", [fila("10.0.0.1", "10.0.0.1", ambito="lan")])
    assert sorted(nodos) == ["c:10.0.0.1", "i:10.0.0.1"]


def test_ignora_la_conexion_de_un_contenedor_consigo_mismo():
    filas = [fila("web", "172.18.0.2", 80, "saliente", "web", "docker")]
    assert evaluar("map.graph.edges.length", filas) == 0


def test_sin_datos_solo_queda_el_servidor():
    assert evaluar("layoutOverview().nodes.map(n => n.id)", []) == ["c:servidor"]
    assert evaluar("Object.values(mapBounds(layoutOverview())).every(Number.isFinite)", []) is True
    assert "Ningún contenedor" in evaluar("renderMapOverviewPanel(layoutOverview())", [])


def test_nodo_sin_conexiones_tras_filtrar_o_caducar():
    # El nodo central puede desaparecer del registro entre un refresco y otro.
    assert evaluar("layoutFocus().nodes.map(n => n.id)", [], focus="i:8.8.8.8") == ["i:8.8.8.8"]
    assert "Sin conexiones registradas" in evaluar("renderMapFocusPanel()", [], focus="c:borrado")
    filtrado = evaluar("layoutFocus().nodes.length", [fila("web", "8.8.8.8")], focus="c:web", filter="no existe")
    assert filtrado == 1


def test_la_direccion_es_relativa_al_nodo_central():
    filas = [fila("web", "8.8.8.8"), fila("web", "1.1.1.1", direccion="saliente")]
    vecinos = "mapLinks(map.focus).map(l => [l.side, l.peer.label])"
    assert evaluar(vecinos, filas, focus="c:web", dir="entrante") == [["in", "8.8.8.8"]]
    assert evaluar(vecinos, filas, focus="c:web", dir="saliente") == [["out", "1.1.1.1"]]
    assert evaluar(vecinos, filas, focus="i:8.8.8.8") == [["out", "web"]]


def test_los_grupos_se_despliegan_por_partes():
    filas = [fila("web", f"203.0.113.{i}") for i in range(1, 31)]
    nodos = "layoutFocus().nodes.map(n => n.label)"
    assert evaluar(nodos, filas, focus="c:web") == ["web", "30 IPs de Internet"]
    for abiertos, esperados, resto in ((12, 12, "+18 más"), (24, 24, "+6 más"), (36, 30, None)):
        etiquetas = evaluar(f"(map.open.set('in:internet', {abiertos}), {nodos})", filas, focus="c:web")
        assert sum(e.startswith("203.") for e in etiquetas) == esperados
        assert (etiquetas[-1] == resto) if resto else not any(e.startswith("+") for e in etiquetas)


def test_no_se_afirma_que_un_contenedor_ya_no_exista_si_docker_no_responde():
    filas = [fila("web", "8.8.8.8")]
    marca = "mapOverviewItems().find(n => n.id === 'c:web').gone"
    assert evaluar(marca, filas, containers=[]) is False
    assert evaluar(marca, filas, containers=[{"name": "otro", "status": "running"}]) is True


def test_muchos_contenedores_no_se_solapan():
    contenedores = [{"name": f"servicio-{i}", "status": "running"} for i in range(120)]
    minima = evaluar("""(() => {
      const nodos = layoutOverview().nodes;
      let minima = Infinity;
      nodos.forEach((a, i) => nodos.slice(i + 1).forEach(b => { minima = Math.min(minima, Math.hypot(a.x - b.x, a.y - b.y) - a.r - b.r); }));
      return [nodos.length, minima];
    })()""", [], containers=contenedores)
    assert minima[0] == 121 and minima[1] > 0


def test_escapa_nombres_hostiles():
    # Los nombres llegan de la API y acaban en innerHTML, también dentro de atributos.
    nombre = "\"><img src=x onerror='alert(1)'>"
    filas = [fila(nombre, "8.8.8.8"), fila("web", "172.18.0.9", 80, "entrante", nombre, "docker")]
    vistas = evaluar("""(() => {
      const general = layoutOverview();
      const salida = [general.nodes.map(mapNodeSvg), general.edges.map(mapEdgeSvg), renderMapOverviewPanel(general)];
      map.focus = 'c:web';
      const foco = layoutFocus();
      return [...salida, foco.nodes.map(mapNodeSvg), foco.edges.map(mapEdgeSvg), renderMapFocusPanel()].flat().join('');
    })()""", filas)
    assert "&quot;&gt;&lt;img" in vistas
    assert "<img" not in vistas


def test_el_panel_avisa_si_recorta_conexiones():
    filas = [fila("web", "8.8.8.8", puerto) for puerto in range(1, 251)]
    panel = evaluar("renderMapFocusPanel()", filas, focus="c:web")
    assert "200 más recientes de 250" in panel
    assert panel.count("map-jump") == 200
