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


CONTENEDORES = [{"name": n, "status": "running", "project": p} for n, p in (
    ("tienda-web", "tienda"), ("base", "tienda"), ("blog", "blog"))]
GRUPO = "g:grp:tienda"


def evaluarGrupo(expresion: str, filas: list[dict], **estado: object) -> object:
    """Como ``evaluar``, con los contenedores cargados también en app.js, que forma los grupos."""
    cargar = "data.containers = map.containers; rebuildGroupTitles();"
    return evaluar(f"{cargar} {expresion}", filas, containers=CONTENEDORES, **{"focus": GRUPO, **estado})


def test_los_grupos_son_los_stacks_y_un_contenedor_borrado_va_por_su_nombre():
    filas = [fila("tienda-vieja", "8.8.8.8"), fila("servidor", "8.8.8.8")]
    assert evaluarGrupo("mapStacks()", filas) == [
        {"id": "g:grp:blog", "label": "blog", "count": 1}, {"id": GRUPO, "label": "tienda", "count": 3}]


def test_grupo_con_sus_conexiones_hacia_fuera_y_entre_si():
    filas = [fila("tienda-web", "8.8.8.8"), fila("tienda-web", "8.8.8.8", direccion="saliente"),
             fila("tienda-web", "172.18.0.3", 5432, "saliente", "base", "docker"),
             fila("base", "8.8.8.8", direccion="saliente"), fila("base", "172.18.0.9", 80, "saliente", "blog", "docker"),
             fila("blog", "1.1.1.1")]
    nodos = evaluarGrupo("layoutStack().nodes.map(n => n.id)", filas)
    # La IP compartida cuelga de los dos contenedores; lo del blog con terceros no sale.
    assert sorted(nodos) == ["c:base", "c:blog", "c:servidor", "c:tienda-web", "i:8.8.8.8", "i:8.8.8.8"]
    aristas = evaluarGrupo("layoutStack().edges.filter(e => e.arrow).map(e => [e.a.id, e.b.id, e.cls])", filas)
    assert sorted(aristas) == [
        ["c:base", "c:blog", "out"], ["c:base", "i:8.8.8.8", "out"], ["c:tienda-web", "c:base", "talk"],
        ["c:tienda-web", "i:8.8.8.8", "out"], ["i:8.8.8.8", "c:tienda-web", "in"]]


def test_grupo_filtra_conexiones_pero_conserva_sus_contenedores():
    filas = [fila("tienda-web", "8.8.8.8"), fila("base", "1.1.1.1", direccion="saliente")]
    nodos = "layoutStack().nodes.map(n => n.id)"
    assert "i:1.1.1.1" not in evaluarGrupo(nodos, filas, filter="8.8.8.8")
    entrantes = evaluarGrupo(nodos, filas, dir="entrante")
    assert "i:8.8.8.8" in entrantes and "i:1.1.1.1" not in entrantes and "c:base" in entrantes


def test_grupo_con_muchas_conexiones_las_ensena_por_partes_y_sin_solaparse():
    filas = [fila(c, f"203.0.113.{i}") for c in ("tienda-web", "base") for i in range(60)]
    etiquetas = evaluarGrupo("layoutStack().nodes.filter(n => n.more).map(n => [n.id, n.label])", filas)
    assert sorted(etiquetas) == [["peers:c:base", "+20 más"], ["peers:c:tienda-web", "+20 más"]]
    assert evaluarGrupo("""(() => {
      map.open.set('peers:c:base', 60);
      const nodos = layoutStack().nodes;
      return nodos.every((a, i) => nodos.slice(i + 1).every(b => Math.hypot(a.x - b.x, a.y - b.y) > a.r + b.r));
    })()""", filas) is True


def test_grupo_que_ya_no_existe():
    assert evaluarGrupo("layoutStack().nodes.map(n => n.id)", [], focus="g:grp:nada") == ["c:servidor"]
    assert "Sin conexiones" in evaluarGrupo("renderMapStackPanel()", [], focus="g:grp:nada")


# ── En vivo ──────────────────────────────────────────────────────────────────
def abierta(contenedor: str, ip: str, cliente: int = 5000, estado: str = "ESTABLISHED", **cambios: object) -> dict:
    """Conexión de ``GET /api/actividad/red``."""
    return {"contenedor": contenedor, "direccion": "entrante", "ip": ip, "puerto": 443, "puertoCliente": cliente,
            "origen": "", "ambito": "internet", "estado": estado, **cambios}


def enVivo(lecturas: list[list[dict]], expresion: str, omitidas: int = 0, **estado: object) -> object:
    """Aplica las lecturas, separadas 2 s, y evalúa la expresión con el mapa en vivo."""
    datos = json.dumps([{"aviso": None, "omitidas": omitidas, "conexiones": c, "totales": {"establecidas": len(c)}}
                        for c in lecturas])
    return evaluar(f"""map.live = newMapLive();
        {datos}.forEach((red, i) => applyLiveReading(map.live, red, 100 + i * 2));
        map.graph = buildMapGraph(liveMapRows(map.live.sockets));
        {expresion}""", [], **estado)


CAMBIOS = "map.live.events.map(e => [e.kind, e.from.label, e.to.label, e.count])"


def test_en_vivo_la_primera_lectura_no_son_conexiones_nuevas():
    assert enVivo([[abierta("web", "8.8.8.8")]], CAMBIOS) == []


def test_en_vivo_registra_aperturas_cierres_y_conexiones_breves():
    una = abierta("web", "8.8.8.8")
    assert enVivo([[], [una, abierta("web", "8.8.8.8", 5001)]], CAMBIOS) == [["new", "8.8.8.8", "web", 2]]
    assert enVivo([[una], []], CAMBIOS) == [["end", "8.8.8.8", "web", 1]]
    # El cierre se cuenta una vez, aunque antes de desaparecer pase por TIME_WAIT.
    assert enVivo([[una], [{**una, "estado": "TIME_WAIT"}], []], CAMBIOS) == [["end", "8.8.8.8", "web", 1]]
    assert enVivo([[], [{**una, "estado": "TIME_WAIT"}]], CAMBIOS) == [["short", "8.8.8.8", "web", 1]]


def test_en_vivo_entre_contenedores_cuenta_una_vez():
    extremos = [abierta("db", "172.18.0.2", origen="web", ambito="docker"),
                abierta("web", "172.18.0.3", origen="db", ambito="docker", direccion="saliente")]
    assert enVivo([[], extremos], CAMBIOS) == [["new", "web", "db", 1]]
    assert enVivo([extremos], "map.graph.edges.map(e => e.samples)") == [1]


def test_en_vivo_una_lista_recortada_no_inventa_cierres():
    assert enVivo([[abierta("web", "8.8.8.8")], []], CAMBIOS, omitidas=3) == []


def test_en_vivo_una_conexion_cerrada_se_atenua_y_acaba_desapareciendo():
    una = abierta("web", "8.8.8.8")
    lineas = "layoutOverview().edges.filter(e => e.cls === 'in').map(e => [e.a.id, e.b.id, e.open])"
    assert enVivo([[una]], lineas) == [["s:internet", "c:web", 1]]
    assert enVivo([[una], []], lineas) == [["s:internet", "c:web", 0]]
    assert enVivo([[una], [], [], [], []], lineas) == []


def test_en_vivo_sin_docker_se_conserva_lo_ultimo_leido():
    resultado = enVivo([[abierta("web", "8.8.8.8")]], """
        applyLiveReading(map.live, { aviso: 'Docker no responde', conexiones: [] }, 110);
        [map.live.stale, map.live.status, map.live.sockets.size]""")
    assert resultado == [True, "Docker no responde", 1]


def test_en_vivo_los_nodos_no_cambian_de_sitio_al_abrirse_conexiones():
    sitios = "layoutOverview().nodes.map(n => [n.id, n.x, n.y]).concat([mapBounds(layoutOverview())])"
    contenedores = [{"name": n, "status": "running"} for n in ("web", "db", "blog")]
    muchas = [abierta("web", f"203.0.113.{i}") for i in range(40)]
    assert enVivo([[]], sitios, containers=contenedores) == enVivo([[], muchas], sitios, containers=contenedores)


def test_en_vivo_escapa_nombres_hostiles():
    malo = "\"><img src=x onerror='alert(1)'>"
    conexiones = [abierta(malo, "8.8.8.8"), abierta("web", "172.18.0.9", origen=malo, ambito="docker")]
    html = enVivo([[], conexiones], """(() => {
      const general = layoutOverview();
      const salida = [general.nodes.map(mapNodeSvg), general.edges.map(mapEdgeSvg), renderMapOverviewPanel(general)];
      map.group = 's:internet';
      salida.push(renderMapOverviewPanel(general));
      map.group = null; map.focus = 'c:web';
      return [...salida, layoutFocus().edges.map(mapEdgeSvg), renderMapFocusPanel()].flat().join('');
    })()""")
    assert "&quot;&gt;&lt;img" in html and "<img" not in html
