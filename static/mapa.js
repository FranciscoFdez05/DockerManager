'use strict';

// ── Mapa de conexiones ─────────────────────────────────────────────────────
// Pestaña «Mapa» de Conexiones: grafo SVG para seguir el rastro de nodo en
// nodo. Usa los mismos datos que las tablas (/api/conexiones) y los ayudantes
// de app.js (q, esc, plural, fmtWhen, connMatches), que se carga después.
//
// Cada nodo tiene un id con prefijo: «c:» contenedor o servidor, «i:» IP y
// «g:» grupo de contenedores, que no es un nodo pero puede ocupar el centro.
// Sin el prefijo, un contenedor llamado como una IP se confundiría con ella.
const MAP_SERVER = 'c:servidor';
const MAP_PAGE = 12;          // nodos que se despliegan de cada vez en un grupo
const MAP_PANEL_ROWS = 200;
const MAP_STACK_PEERS = 40;   // conexiones que enseña cada contenedor en la vista de grupo
const MAP_STACK_ROW_H = 26;
const MAP_ROW_H = 38;
const MAP_GROUP_H = 96;
const MAP_LABEL_MAX = 26;
const MAP_CHAR_W = 7.6;       // ancho estimado por carácter, para encuadrar las etiquetas
const MAP_DRAG_PX = 4;        // por debajo es un clic con el pulso movido
const MAP_SCOPES = [
  { key: 'internet', icon: 'globe', many: 'IPs de Internet' },
  { key: 'lan', icon: 'network', many: 'IPs de red local' },
  { key: 'docker', icon: 'box', many: 'contenedores' },
];

const map = {
  graph: null, containers: [], filter: '', dir: '',
  focus: null,            // id del nodo o grupo central; null = vista general
  open: new Map(),        // grupo desplegado ("in:lan") -> cuántos nodos enseña
  group: null,            // grupo que detalla el panel lateral
  trail: [],              // nodos anteriores, para «Atrás»
  view: null, box: '', drag: null, dragged: false,
};

/**
 * Convierte las filas de la API en nodos y aristas dirigidas (de quien abre la
 * conexión a quien la recibe).
 *
 * Una conexión entre dos contenedores se muestrea en los dos extremos: se funde
 * en una arista y se queda con el mayor número de muestras, no con la suma.
 *
 * @param {Array<object>} rows Filas de /api/conexiones.
 * @returns {{nodes: Map<string, object>, edges: Array<object>}} Grafo.
 */
function buildMapGraph(rows) {
  const nodes = new Map(), edges = new Map();
  const addNode = (id, label, scope) => { if (!nodes.has(id)) nodes.set(id, { id, label, scope }); };
  rows.forEach(r => {
    const own = `c:${r.contenedor}`, peer = r.origen ? `c:${r.origen}` : `i:${r.ip}`;
    if (own === peer) return;
    addNode(own, r.contenedor, 'docker');
    addNode(peer, r.origen || r.ip, r.ambito);
    const [from, to] = r.direccion === 'entrante' ? [peer, own] : [own, peer];
    const key = JSON.stringify([from, to, r.puerto]);
    const edge = edges.get(key);
    if (!edge) {
      edges.set(key, { from, to, port: r.puerto, first: r.primeraVez, last: r.ultimaVez, samples: r.muestras, ips: new Set([r.ip]) });
      return;
    }
    edge.first = Math.min(edge.first, r.primeraVez);
    edge.last = Math.max(edge.last, r.ultimaVez);
    edge.samples = Math.max(edge.samples, r.muestras);
    edge.ips.add(r.ip);
  });
  return { nodes, edges: [...edges.values()] };
}

/**
 * Conexiones de un nodo vistas desde él, las más recientes primero.
 *
 * @param {string} id Nodo.
 * @returns {Array<object>} Aristas con `peer` (el otro nodo) y `side` (`in` si la recibe, `out` si la abre).
 */
function mapLinks(id) {
  return map.graph.edges
    .filter(e => e.from === id || e.to === id)
    .map(e => ({ ...e, side: e.to === id ? 'in' : 'out', peer: map.graph.nodes.get(e.to === id ? e.from : e.to) }))
    .filter(l => !map.dir || l.side === (map.dir === 'entrante' ? 'in' : 'out'))
    .sort((a, b) => b.last - a.last);
}

function mapLinkMatches(l) { return connMatches(map.filter, l.peer.label, l.port, ...l.ips); }

/** Nodos distintos al otro extremo, conservando el orden de las conexiones. */
function mapPeers(links) { return [...new Map(links.map(l => [l.peer.id, l.peer])).values()]; }

function isMapStack(id) { return !!id && id.startsWith('g:'); }

function mapNode(id) {
  if (isMapStack(id)) return { id, label: groupTitleOf(id.slice(2)), scope: 'docker' };
  return map.graph.nodes.get(id) ||
    { id, label: id.slice(2), scope: id.startsWith('c:') ? 'docker' : 'lan' };
}

function mapIcon(node) {
  if (node.id === MAP_SERVER) return 'server';
  return MAP_SCOPES.find(s => s.key === node.scope)?.icon || 'network';
}

function mapKind(node) {
  if (node.id === MAP_SERVER) return 'Servidor';
  return { docker: 'Contenedor', lan: 'IP de la red local', internet: 'IP de Internet' }[node.scope];
}

// ── Disposición ────────────────────────────────────────────────────────────
// Devuelve { nodes, edges, titles } con coordenadas; el centro es (0, 0).

/** Contenedores del mapa: los que tiene Docker ahora y los que solo están en el historial. */
function mapContainerItems() {
  const current = new Map(map.containers.map(c => [`c:${c.name}`, c]));
  const ids = new Set([...current.keys(), ...[...map.graph.nodes.keys()].filter(id => id.startsWith('c:'))]);
  ids.delete(MAP_SERVER);
  return [...ids].map(id => {
    const node = mapNode(id), links = mapLinks(id);
    // Sin la lista de contenedores no se puede afirmar que uno ya no exista.
    const gone = map.containers.length > 0 && !current.has(id);
    return { ...node, links, gone, off: gone || (current.has(id) && current.get(id).status !== 'running'), peers: mapPeers(links).length,
      // Mismos grupos que la tabla de Contenedores. Uno borrado ya no dice su stack: se deduce del nombre.
      stack: `g:${current.has(id) ? groupKeyOf(current.get(id)) : matchGroupByName(node.label) || groupKeyOf({ name: node.label })}` };
  }).sort((a, b) => a.label.localeCompare(b.label));
}

function mapOverviewItems() {
  return mapContainerItems().filter(n => connMatches(map.filter, n.label) || n.links.some(mapLinkMatches));
}

/** Grupos de contenedores, por título: `{ id, label, count }`. */
function mapStacks() {
  const counts = new Map();
  mapContainerItems().forEach(n => counts.set(n.stack, (counts.get(n.stack) || 0) + 1));
  return [...counts].map(([id, count]) => ({ id, label: mapNode(id).label, count }))
    .sort((a, b) => a.label.localeCompare(b.label));
}

/**
 * Contenedores del grupo central con sus conexiones hacia fuera de él.
 *
 * Las que van a otro contenedor del grupo o al servidor se quitan de `outer`:
 * se dibujan entre las bolitas en vez de repetir el nodo.
 */
function mapStackItems() {
  const items = mapContainerItems().filter(n => n.stack === map.focus);
  const inside = new Set([MAP_SERVER, ...items.map(n => n.id)]);
  return items.map(n => ({ ...n, outer: n.links.filter(l => !inside.has(l.peer.id) && mapLinkMatches(l)) }));
}

function layoutOverview() {
  const items = mapOverviewItems();
  const nodes = [{ ...mapNode(MAP_SERVER), x: 0, y: 0, r: 34, icon: 'server', center: true,
    sub: plural(mapPeers(mapLinks(MAP_SERVER)).length, 'conectado', 'conectados') }];
  // Anillos concéntricos: en uno solo, con decenas de contenedores las etiquetas se pisan.
  for (let ring = 0, i = 0; i < items.length; ring++) {
    const radius = 170 + ring * 110;
    const slots = Math.min(Math.floor(2 * Math.PI * radius / 105), items.length - i);
    for (let s = 0; s < slots; s++, i++) {
      const angle = 2 * Math.PI * (s + (ring % 2) / 2) / slots - Math.PI / 2;
      const item = items[i];
      nodes.push({ ...item, icon: 'box', x: radius * 1.5 * Math.cos(angle), y: radius * Math.sin(angle),
        r: 17 + Math.min(13, Math.sqrt(item.peers) * 2.2),
        sub: item.gone ? 'ya no existe' : plural(item.peers, 'conectado', 'conectados') });
    }
  }
  const at = new Map(nodes.map(n => [n.id, n]));
  const edges = new Map();
  map.graph.edges.forEach(e => {
    if (!at.has(e.from) || !at.has(e.to)) return;
    edges.set(JSON.stringify([e.from, e.to]), { a: at.get(e.from), b: at.get(e.to), cls: 'talk', arrow: 'talk', curve: 0.16 });
  });
  const spokes = nodes.slice(1).map(n => ({ a: nodes[0], b: n, cls: 'spoke' }));
  return { nodes, edges: [...spokes, ...edges.values()], titles: [] };
}

/** Elementos de un lado del nodo central: grupos por ámbito o, si no compensa agrupar, nodos sueltos. */
function mapSideItems(side, links) {
  const peers = mapPeers(links);
  // Al otro lado de una IP solo hay contenedores: agruparlos no diría nada.
  if (map.focus.startsWith('i:')) return peers.map(peer => ({ peer }));
  return MAP_SCOPES.flatMap(scope => {
    const members = peers.filter(p => p.scope === scope.key);
    if (members.length < 2) return members.map(peer => ({ peer }));
    const key = `${side}:${scope.key}`;
    const shown = Math.min(map.open.get(key) || 0, members.length);
    return [{ key, scope, count: members.length, shown, members: members.slice(0, shown) }];
  });
}

function mapItemHeight(item) {
  if (item.peer) return MAP_ROW_H + 6;
  const moreRow = item.shown && item.shown < item.count ? 1 : 0;
  return Math.max(MAP_GROUP_H, (item.members.length + moreRow) * MAP_ROW_H + 16);
}

function layoutSide(side, links, center) {
  const sign = side === 'in' ? -1 : 1, anchor = side === 'in' ? 'end' : 'start';
  const nodes = [], edges = [];
  const link = (inner, outer) => edges.push(side === 'in'
    ? { a: outer, b: inner, cls: 'in', arrow: 'in' } : { a: inner, b: outer, cls: 'out', arrow: 'out' });
  const items = mapSideItems(side, links);
  let y = -items.reduce((sum, item) => sum + mapItemHeight(item), 0) / 2;
  items.forEach(item => {
    const height = mapItemHeight(item), mid = y + height / 2;
    y += height;
    if (item.peer) {
      const node = { ...item.peer, x: sign * 240, y: mid, r: 15, icon: mapIcon(item.peer), anchor };
      nodes.push(node);
      link(center, node);
      return;
    }
    const group = { id: item.key, group: true, label: `${item.count} ${item.scope.many}`, x: sign * 240, y: mid, r: 21,
      icon: item.scope.icon, scope: item.scope.key, open: item.shown > 0 };
    nodes.push(group);
    link(center, group);
    const leaves = item.members.map(m => ({ ...m, icon: mapIcon(m) }));
    if (item.shown && item.shown < item.count) {
      leaves.push({ id: item.key, more: true, label: `+${item.count - item.shown} más`, icon: 'plus', scope: item.scope.key });
    }
    leaves.forEach((leaf, i) => {
      const node = { ...leaf, x: sign * 440, y: mid + (i - (leaves.length - 1) / 2) * MAP_ROW_H, r: 13, anchor };
      nodes.push(node);
      link(group, node);
    });
  });
  return { nodes, edges };
}

function layoutFocus() {
  const focus = mapNode(map.focus);
  const links = mapLinks(map.focus).filter(mapLinkMatches);
  const center = { ...focus, x: 0, y: 0, r: 34, icon: mapIcon(focus), center: true, sub: mapKind(focus) };
  const sides = ['in', 'out'].map(side => layoutSide(side, links.filter(l => l.side === side), center));
  const nodes = [center, ...sides.flatMap(s => s.nodes)];
  const top = Math.min(...nodes.map(n => n.y - n.r)) - 24;
  const titles = [{ text: 'Recibe', x: -240, y: top, cls: 'in' }, { text: 'Hace', x: 240, y: top, cls: 'out' }]
    .filter((t, i) => sides[i].nodes.length);
  return { nodes, edges: sides.flatMap(s => s.edges), titles };
}

/** Coloca un contenedor del grupo y, hacia fuera, los nodos con los que habla. */
function layoutStackItem(item, sign, y) {
  const ball = { ...item, icon: 'box', x: sign * 250, y, r: 20, sub: item.gone ? 'ya no existe' : plural(item.peers, 'conectado', 'conectados') };
  const key = `peers:${item.id}`, anchor = sign < 0 ? 'end' : 'start';
  const shown = item.outerPeers.slice(0, map.open.get(key) || MAP_STACK_PEERS);
  const leaves = shown.map(p => ({ ...p, icon: mapIcon(p) }));
  if (shown.length < item.outerPeers.length) {
    leaves.push({ id: key, more: true, label: `+${item.outerPeers.length - shown.length} más`, icon: 'plus', scope: 'docker' });
  }
  const nodes = leaves.map((leaf, i) => ({ ...leaf, anchor, r: 10, x: sign * 500, y: y + (i - (leaves.length - 1) / 2) * MAP_STACK_ROW_H }));
  const sides = new Map();
  item.outer.forEach(l => sides.set(l.peer.id, (sides.get(l.peer.id) || new Set()).add(l.side)));
  const edges = nodes.flatMap(node => {
    if (node.more) return [{ a: ball, b: node, cls: 'spoke' }];
    const both = sides.get(node.id).size > 1;
    return [...sides.get(node.id)].map(side => side === 'in'
      ? { a: node, b: ball, cls: 'in', arrow: 'in', curve: both && 0.06 }
      : { a: ball, b: node, cls: 'out', arrow: 'out', curve: both && 0.06 });
  });
  return { ball, nodes, edges };
}

/** Servidor en el centro, los contenedores del grupo a los lados y sus conexiones por fuera. */
function layoutStack() {
  const server = { ...mapNode(MAP_SERVER), x: 0, y: 0, r: 34, icon: 'server', center: true, sub: mapNode(map.focus).label };
  const columns = [{ sign: 1, height: 0, items: [] }, { sign: -1, height: 0, items: [] }];
  mapStackItems().map(item => {
    const outerPeers = mapPeers(item.outer);
    const rows = Math.min(outerPeers.length, (map.open.get(`peers:${item.id}`) || MAP_STACK_PEERS) + 1);
    return { ...item, outerPeers, height: Math.max(MAP_GROUP_H + 14, rows * MAP_STACK_ROW_H + 24) };
  }).sort((a, b) => b.height - a.height).forEach(item => {
    // Cada uno, de mayor a menor, a la columna más corta: el dibujo queda equilibrado.
    const column = columns[0].height <= columns[1].height ? columns[0] : columns[1];
    column.items.push(item);
    column.height += item.height;
  });
  const placed = columns.flatMap(({ sign, height, items }) => {
    let y = -height / 2;
    return items.map(item => { y += item.height; return layoutStackItem(item, sign, y - item.height / 2); });
  });
  const balls = placed.map(p => p.ball);
  const at = new Map([server, ...balls].map(n => [n.id, n]));
  const inner = new Map();
  map.graph.edges.forEach(e => {
    if (!at.has(e.from) || !at.has(e.to)) return;
    inner.set(JSON.stringify([e.from, e.to]), { a: at.get(e.from), b: at.get(e.to), cls: 'talk', arrow: 'talk', curve: 0.2 });
  });
  return { nodes: [server, ...balls, ...placed.flatMap(p => p.nodes)], titles: [],
    edges: [...balls.map(b => ({ a: server, b, cls: 'spoke' })), ...placed.flatMap(p => p.edges), ...inner.values()] };
}

// ── Dibujo ─────────────────────────────────────────────────────────────────
function mapEdgeSvg({ a, b, cls, arrow, curve = 0 }) {
  // Siempre se abre hacia el mismo lado del sentido: ida y vuelta no se solapan.
  const dx = b.x - a.x, dy = b.y - a.y;
  const cx = (a.x + b.x) / 2 - dy * curve, cy = (a.y + b.y) / 2 + dx * curve;
  // Se recorta en el borde de cada círculo para que se vea la punta de la flecha.
  const trim = (n, gap) => {
    const len = Math.hypot(cx - n.x, cy - n.y) || 1;
    return `${(n.x + (cx - n.x) / len * (n.r + gap)).toFixed(1)} ${(n.y + (cy - n.y) / len * (n.r + gap)).toFixed(1)}`;
  };
  return `<path class="map-edge ${cls}" data-from="${esc(a.id)}" data-to="${esc(b.id)}" ` +
    `d="M${trim(a, 2)}Q${cx.toFixed(1)} ${cy.toFixed(1)} ${trim(b, arrow ? 6 : 2)}"${arrow ? ` marker-end="url(#map-arrow-${arrow})"` : ''}/>`;
}

function mapShort(label) {
  // Las IP no se recortan: media IPv6 no sirve para investigar.
  return label.length > MAP_LABEL_MAX && !/^[\da-f:.]+$/i.test(label) ? `${label.slice(0, MAP_LABEL_MAX - 1)}…` : label;
}

function mapNodeSvg(n) {
  const size = n.r * 1.05;
  const classes = ['map-node', `scope-${n.scope}`, n.center && 'center', n.off && 'off', n.more && 'more'].filter(Boolean).join(' ');
  const label = n.anchor
    ? `<text x="${n.anchor === 'end' ? -n.r - 8 : n.r + 8}" y="4" text-anchor="${n.anchor}">${esc(mapShort(n.label))}</text>`
    : `<text y="${n.r + 17}" text-anchor="middle">${esc(mapShort(n.label))}</text>` +
      (n.sub ? `<text class="map-sub" y="${n.r + 32}" text-anchor="middle">${esc(n.sub)}</text>` : '');
  const act = n.more ? 'more' : n.group ? 'group' : 'focus';
  const expanded = n.group ? ` aria-expanded="${n.open}"` : '';
  return `<g class="${classes}" transform="translate(${n.x.toFixed(1)} ${n.y.toFixed(1)})" tabindex="0" role="button" ` +
    `data-act="${act}" data-id="${esc(n.id)}" aria-label="${esc(n.sub ? `${n.label}, ${n.sub}` : n.label)}"${expanded}>` +
    `<title>${esc(n.label)}</title><circle r="${n.r.toFixed(1)}"/>` +
    `<use href="#i-${n.icon}" x="${-size / 2}" y="${-size / 2}" width="${size}" height="${size}"/>${label}</g>`;
}

function mapMarkers() {
  return `<defs>${['in', 'out', 'talk'].map(k => `<marker id="map-arrow-${k}" class="map-arrow ${k}" viewBox="0 0 8 8" refX="5" refY="4" ` +
    'markerWidth="8" markerHeight="8" markerUnits="userSpaceOnUse" orient="auto"><path d="M0 0 8 4 0 8z"/></marker>').join('')}</defs>`;
}

/** Rectángulo que ocupa el grafo, etiquetas incluidas. */
function mapBounds({ nodes, titles }) {
  let x0 = 0, y0 = 0, x1 = 0, y1 = 0;
  nodes.forEach(n => {
    const text = mapShort(n.label).length * MAP_CHAR_W;
    const outside = n.r + 8 + text, inside = n.anchor ? n.r : Math.max(n.r, text / 2);
    x0 = Math.min(x0, n.x - (n.anchor === 'end' ? outside : inside));
    x1 = Math.max(x1, n.x + (n.anchor === 'start' ? outside : inside));
    y0 = Math.min(y0, n.y - n.r);
    y1 = Math.max(y1, n.y + n.r + (n.anchor ? 0 : 36));
  });
  titles.forEach(t => { y0 = Math.min(y0, t.y - 14); });
  return { x: x0 - 24, y: y0 - 20, w: x1 - x0 + 48, h: y1 - y0 + 40 };
}

function applyMapView() {
  const v = map.view;
  q('map-svg').setAttribute('viewBox', `${v.x} ${v.y} ${v.w} ${v.h}`);
}

/** Encuadra el grafo entero sin ampliarlo por encima de su tamaño natural. */
function fitMap() {
  if (!map.box) return;
  const svg = q('map-svg'), b = JSON.parse(map.box);
  const w = Math.max(b.w, svg.clientWidth), h = Math.max(b.h, svg.clientHeight);
  map.view = { x: b.x - (w - b.w) / 2, y: b.y - (h - b.h) / 2, w, h };
  applyMapView();
}

/**
 * Amplía o aleja alrededor de un punto.
 *
 * @param {number} factor Menor que 1 acerca; mayor, aleja.
 * @param {{x: number, y: number}} [at] Punto fijo en coordenadas del grafo; por defecto, el centro.
 */
function zoomMap(factor, at) {
  const v = map.view;
  if (!v) return;
  const w = Math.min(12000, Math.max(200, v.w * factor)), k = w / v.w;
  const p = at || { x: v.x + v.w / 2, y: v.y + v.h / 2 };
  map.view = { x: p.x - (p.x - v.x) * k, y: p.y - (p.y - v.y) * k, w, h: v.h * k };
  applyMapView();
}

// ── Panel lateral ──────────────────────────────────────────────────────────
function mapJump(node) {
  return `<button type="button" class="map-jump" data-act="focus" data-id="${esc(node.id)}">${esc(node.label)}</button>`;
}

function renderMapOverviewPanel(layout) {
  const items = layout.nodes.slice(1).sort((a, b) => b.peers - a.peers);
  const body = items.map(n => `<tr><td>${mapJump(n)}</td><td class="act-num">${n.peers}</td></tr>`).join('');
  return '<h3>Vista general</h3><p class="dim">Pulsa un contenedor para ver qué recibe y qué hace, o elige un grupo encima del mapa.</p>' +
    (body ? `<table class="map-table"><thead><tr><th>Contenedor</th><th class="act-num">Conectados</th></tr></thead><tbody>${body}</tbody></table>`
          : '<p class="dim">Ningún contenedor coincide con estos filtros.</p>');
}

/** Fila de una conexión; `owner` es el contenedor al que pertenece si el panel mezcla varios. */
function mapLinkRow(l, owner = '') {
  return `<tr><td><span class="map-dir ${l.side}">${l.side === 'in' ? 'Recibe de' : 'Va a'}</span>${mapJump(l.peer)}` +
    `<span class="dim" title="Primera vez: ${fmtWhen(l.first)}">${owner ? `${esc(owner)} · ` : ''}${fmtWhen(l.last)} · ${plural(l.samples, 'muestra', 'muestras')}</span></td>` +
    `<td class="act-num">${l.port}</td></tr>`;
}

function renderMapFocusPanel() {
  const focus = mapNode(map.focus);
  let links = mapLinks(map.focus).filter(mapLinkMatches), groupHtml = '';
  if (map.group) {
    const [side, scope] = map.group.split(':');
    links = links.filter(l => l.side === side && l.peer.scope === scope);
    groupHtml = `<p>${side === 'in' ? 'Recibe de' : 'Se conecta a'} ${MAP_SCOPES.find(s => s.key === scope).many} ` +
      '<button type="button" class="btn-xs" data-act="clear">Ver todo</button></p>';
  }
  const head = `<h3 class="map-name">${esc(focus.label)}</h3><p class="dim">${mapKind(focus)}</p>${groupHtml}`;
  if (!links.length) return `${head}<p class="dim">Sin conexiones registradas con estos filtros.</p>`;
  const count = side => mapPeers(links.filter(l => l.side === side)).length;
  const first = links.reduce((min, l) => Math.min(min, l.first), Infinity);
  const facts = [['Recibe de', plural(count('in'), 'origen', 'orígenes'), 'in'], ['Se conecta a', plural(count('out'), 'destino', 'destinos'), 'out']]
    // Con un grupo elegido solo hay un lado: «0 destinos» parecería un dato del nodo.
    .filter(([, , side]) => !map.group || map.group.startsWith(side));
  facts.push(['Primera vez', fmtWhen(first)], ['Última vez', fmtWhen(links[0].last)]);
  return `${head}<dl class="map-facts">${facts.map(([k, v]) => `<dt>${k}</dt><dd>${v}</dd>`).join('')}</dl>` +
    `<table class="map-table"><thead><tr><th>Conexión</th><th class="act-num">Puerto</th></tr></thead>` +
    `<tbody>${links.slice(0, MAP_PANEL_ROWS).map(l => mapLinkRow(l)).join('')}</tbody></table>${mapCapNote(links)}`;
}

function mapCapNote(links) {
  return links.length > MAP_PANEL_ROWS ? `<p class="dim">Se muestran las ${MAP_PANEL_ROWS} más recientes de ${links.length}. Usa el filtro para acotar.</p>` : '';
}

function renderMapStackPanel() {
  const items = mapStackItems();
  const count = (n, side) => mapPeers(n.links.filter(l => l.side === side)).length;
  const head = `<h3 class="map-name">${esc(mapNode(map.focus).label)}</h3><p class="dim">Grupo · ${plural(items.length, 'contenedor', 'contenedores')}</p>` +
    `<table class="map-table"><thead><tr><th>Contenedor</th><th class="act-num map-dir in">Recibe</th><th class="act-num map-dir out">Hace</th></tr></thead><tbody>` +
    items.map(n => `<tr><td>${mapJump(n)}</td><td class="act-num">${count(n, 'in')}</td><td class="act-num">${count(n, 'out')}</td></tr>`).join('') + '</tbody></table>';
  const links = items.flatMap(n => n.outer.map(l => ({ ...l, owner: n.label }))).sort((a, b) => b.last - a.last);
  if (!links.length) return `${head}<p class="dim">Sin conexiones con el exterior del grupo con estos filtros.</p>`;
  return `${head}<table class="map-table"><thead><tr><th>Con el exterior del grupo</th><th class="act-num">Puerto</th></tr></thead>` +
    `<tbody>${links.slice(0, MAP_PANEL_ROWS).map(l => mapLinkRow(l, l.owner)).join('')}</tbody></table>${mapCapNote(links)}`;
}

// ── Estado y eventos ───────────────────────────────────────────────────────
/** Vista que toca según lo que ocupe el centro. */
function mapScene() {
  if (isMapStack(map.focus)) return { layout: layoutStack(), panel: renderMapStackPanel() };
  if (map.focus) return { layout: layoutFocus(), panel: renderMapFocusPanel() };
  const layout = layoutOverview();
  return { layout, panel: renderMapOverviewPanel(layout) };
}

function paintMapStacks() {
  const select = q('map-stack');
  select.innerHTML = '<option value="">Todos los grupos</option>' +
    mapStacks().map(s => `<option value="${esc(s.id)}">${esc(s.label)} (${s.count})</option>`).join('');
  select.value = isMapStack(map.focus) ? map.focus : '';
}

function drawMap() {
  const svg = q('map-svg');
  const focusedId = svg.contains(document.activeElement) ? document.activeElement.dataset.id : null;
  const { layout, panel } = mapScene();
  svg.classList.remove('hovering');
  svg.innerHTML = mapMarkers() + layout.edges.map(mapEdgeSvg).join('') +
    layout.titles.map(t => `<text class="map-title ${t.cls}" x="${t.x}" y="${t.y}" text-anchor="middle">${t.text}</text>`).join('') +
    layout.nodes.map(mapNodeSvg).join('');
  q('map-panel').innerHTML = panel;
  paintMapStacks();
  q('map-back').disabled = !map.trail.length;
  q('map-home').disabled = !map.focus;
  q('map-where').textContent = map.focus ? mapNode(map.focus).label : 'Vista general';
  // Con «Actualizar» y el mismo dibujo se respeta el zoom que haya puesto el usuario.
  const box = JSON.stringify(mapBounds(layout));
  if (box !== map.box || !map.view) { map.box = box; fitMap(); }
  // Al redibujar se pierde el foco del teclado: se devuelve al mismo nodo.
  if (focusedId) [...svg.querySelectorAll('.map-node')].find(g => g.dataset.id === focusedId)?.focus({ preventScroll: true });
}

/**
 * Pinta el mapa con los datos y filtros actuales de la vista Conexiones.
 *
 * @param {Array<object>} rows Filas de /api/conexiones.
 * @param {Array<object>} containers Contenedores actuales (`name`, `status`).
 * @param {string} filter Texto en minúsculas.
 * @param {string} dir `entrante`, `saliente` o vacío para las dos.
 */
function renderConnMap(rows, containers, filter, dir) {
  Object.assign(map, { graph: buildMapGraph(rows), containers, filter, dir });
  drawMap();
}

function showMapNode(id) {
  map.focus = id;
  map.group = null;
  map.open.clear();
  map.view = null;
  drawMap();
  q('map-panel').scrollTop = 0;
}

function focusMap(id) {
  if (id === map.focus) return;
  map.trail.push(map.focus);
  showMapNode(id);
}

function mapBack() { if (map.trail.length) showMapNode(map.trail.pop()); }

function mapHome() { focusMap(null); }

function toggleMapGroup(key) {
  const wasOpen = map.open.has(key);
  if (wasOpen) map.open.delete(key); else map.open.set(key, MAP_PAGE);
  map.group = wasOpen ? null : key;
  drawMap();
}

function mapAction({ act, id }) {
  if (act === 'focus') focusMap(id);
  if (act === 'group') toggleMapGroup(id);
  if (act === 'more') { map.open.set(id, (map.open.get(id) || MAP_STACK_PEERS) + MAP_PAGE); drawMap(); }
  if (act === 'clear') { map.group = null; drawMap(); }
}

/** Al pasar por un nodo, atenúa las líneas que no son suyas. */
function highlightMap(node) {
  const svg = q('map-svg');
  svg.classList.toggle('hovering', !!node);
  svg.querySelectorAll('.map-edge').forEach(p =>
    p.classList.toggle('lit', !!node && (p.dataset.from === node.dataset.id || p.dataset.to === node.dataset.id)));
}

function initMapDrag(svg) {
  svg.addEventListener('pointerdown', e => {
    map.dragged = false;
    if (e.button === 0) map.drag = { x: e.clientX, y: e.clientY, view: map.view, scale: svg.getScreenCTM().a };
  });
  svg.addEventListener('pointermove', e => {
    const d = map.drag;
    if (!d) return;
    const dx = e.clientX - d.x, dy = e.clientY - d.y;
    if (!map.dragged) {
      if (Math.hypot(dx, dy) < MAP_DRAG_PX) return;
      map.dragged = true;
      // Se captura aquí y no al pulsar: capturado, el clic no llegaría al nodo.
      svg.setPointerCapture(e.pointerId);
      svg.classList.add('dragging');
    }
    map.view = { ...d.view, x: d.view.x - dx / d.scale, y: d.view.y - dy / d.scale };
    applyMapView();
  });
  const endDrag = () => { map.drag = null; svg.classList.remove('dragging'); };
  window.addEventListener('pointerup', endDrag);
  window.addEventListener('pointercancel', endDrag);
}

function initConnMap() {
  const svg = q('map-svg');
  svg.addEventListener('click', e => {
    const target = e.target.closest('[data-act]');
    // Soltar tras arrastrar también genera un clic.
    if (target && !map.dragged) mapAction(target.dataset);
  });
  q('map-panel').addEventListener('click', e => {
    const target = e.target.closest('[data-act]');
    if (target) mapAction(target.dataset);
  });
  svg.addEventListener('keydown', e => {
    const node = e.target.closest('.map-node');
    if (!node || (e.key !== 'Enter' && e.key !== ' ')) return;
    e.preventDefault();
    mapAction(node.dataset);
  });
  svg.addEventListener('wheel', e => {
    e.preventDefault();
    zoomMap(e.deltaY > 0 ? 1.15 : 1 / 1.15,
      new DOMPoint(e.clientX, e.clientY).matrixTransform(svg.getScreenCTM().inverse()));
  }, { passive: false });
  svg.addEventListener('pointerover', e => highlightMap(e.target.closest('.map-node')));
  svg.addEventListener('pointerleave', () => highlightMap(null));
  initMapDrag(svg);
}

document.addEventListener('DOMContentLoaded', initConnMap);
