// Inicio: resumen de todo lo importante. Reutiliza los datos que app.js ya
// refresca (contenedores, consumo y servidor); solo pide aparte los eventos.
'use strict';

const HOME_EVENTS = 8;
const HOME_TOP = 5;
const HOME_DISK_WARN = 85;
const HOME_DISK_CRIT = 95;
const home = { events: null, eventsError: '', timer: null, chartTimer: null };

function openHome() {
  closeHome();
  home.timer = setInterval(loadHomeEvents, EVENTS_REFRESH_MS);
  home.chartTimer = setInterval(loadHomeCharts, HOME_CHART_REFRESH_MS);
  Object.values(homeCharts).forEach(h => h.series.clear());  // lo de la visita anterior puede ser viejo
  renderHome();
  refreshMiniStats();
  return loadHomeEvents();
}

function closeHome() {
  clearInterval(home.timer);
  home.timer = null;
  clearInterval(home.chartTimer);
  home.chartTimer = null;
  Object.values(homeCharts).forEach(h => { if (h.chart) { h.chart.destroy(); h.chart = null; } });
}

function refreshHome() { return Promise.all([loadAll(), loadHostStats(), loadHomeEvents(), loadHomeCharts()]); }

function loadHomeCharts() { return Promise.all(Object.values(homeCharts).map(h => loadHomeChart(h, true))); }

async function loadHomeEvents() {
  try {
    const res = await fetch(`/api/eventos?limite=${HOME_EVENTS}`);
    if (!res.ok) throw new Error(await apiError(res));
    home.events = await res.json();
    home.eventsError = '';
  } catch (err) {
    home.eventsError = err.message;
  }
  renderHome();
}

// Lo que pide atención, lo más grave primero: { level, title, detail, action }.
function homeIssues(containers, host) {
  const issues = [];
  const add = (level, title, detail, action = '') => issues.push({ level, title, detail, action });
  const button = (label, onclick) => `<button class="btn-xs" onclick="${onclick}">${label}</button>`;
  containers.forEach(c => {
    const args = `'${esc(c.id)}','${esc(c.name)}'`;
    if (c.health === 'unhealthy') add('crit', c.name, 'No supera su comprobación de salud', button('Ver fallos', `openFaults(${args})`));
    else if (c.status === 'restarting') add('crit', c.name, 'Se está reiniciando', button('Ver logs', `openLogs(${args})`));
    else if (hasFault(c)) {
      add('crit', c.name, c.error_salida != null ? `Terminó con error (código ${c.error_salida})` : 'Docker no pudo eliminarlo del todo',
        button('Ver logs', `openLogs(${args})`) + button('Iniciar', `action('${esc(c.id)}','start')`));
    }
  });
  if (host) {
    const link = '<a class="btn-link" href="#/servidor">Ver servidor</a>';
    const disk = levelOf(host.disk_pct, HOME_DISK_WARN, HOME_DISK_CRIT);
    const mem = levelOf(host.mem_pct, SERVER_PCT_CRIT, 95);
    const temp = levelOf(host.cpu_temp, host.temp_warn, host.temp_crit);
    if (disk) add(disk, 'Disco casi lleno', `${host.disk_pct}% ocupado`, '<a class="btn-link" href="#/limpieza">Ir a Limpieza</a>');
    if (mem) add(mem, 'Memoria casi llena', `${host.mem_pct.toFixed(0)}% en uso`, link);
    if (temp) add(temp, 'Temperatura alta', `CPU a ${host.cpu_temp.toFixed(0)} °C`, link);
  }
  const updates = containers.filter(c => c.imagen_nueva).map(c => c.name);
  if (updates.length) add('info', plural(updates.length, 'imagen con versión nueva', 'imágenes con versión nueva'), updates.join(', '), '<a class="btn-link" href="#/imagenes">Ver imágenes</a>');
  const order = { crit: 0, warn: 1, info: 2 };
  return issues.sort((a, b) => order[a.level] - order[b.level]);
}

function homeStatusHtml(issues, containers) {
  const problems = issues.filter(i => i.level !== 'info');
  const level = problems.some(i => i.level === 'crit') ? 'crit' : problems.length ? 'warn' : 'ok';
  const { running, expected } = countStates(containers);
  const title = level === 'ok' ? 'Todo funciona correctamente' : plural(problems.length, 'asunto requiere atención', 'asuntos requieren atención');
  return `<div class="home-status ${level}"><span class="home-status-ico">${svgIcon(level === 'ok' ? 'check' : 'alert')}</span>` +
    `<div><strong>${title}</strong><p>${running} de ${plural(expected, 'contenedor', 'contenedores')} en marcha</p></div>` +
    '<a class="btn-link" href="#/contenedores">Gestionar contenedores</a></div>';
}

function homeIssuesHtml(issues) {
  if (!issues.length) return '';
  return `<section class="srv-panel home-issues"><h3>Requiere atención</h3>${issues.map(i =>
    `<div class="home-issue ${i.level}"><span class="home-dot"></span><strong>${esc(i.title)}</strong>` +
    `<span class="dim">${esc(i.detail)}</span><span class="home-issue-act">${i.action}</span></div>`).join('')}</section>`;
}

function homeHostHtml(h) {
  if (!h) return '<p class="dim">Cargando...</p>';
  const row = (label, pct, value, sub, level) => `<div class="home-meter"><div><span>${label}</span><b>${value}</b><small>${sub}</small></div>${srvBar(pct, level)}</div>`;
  return row('CPU', h.cpu_pct, `${h.cpu_pct.toFixed(1)}%`, '', levelOf(h.cpu_pct, SERVER_PCT_WARN, SERVER_PCT_CRIT)) +
    row('RAM', h.mem_pct, `${h.mem_pct.toFixed(1)}%`, `${fmtBytes(h.mem_used)} de ${fmtBytes(h.mem_total)}`, levelOf(h.mem_pct, SERVER_PCT_WARN, SERVER_PCT_CRIT)) +
    row('Disco', h.disk_pct, `${h.disk_pct}%`, `${fmtBytes(h.disk_used)} de ${fmtBytes(h.disk_total)}`, levelOf(h.disk_pct, HOME_DISK_WARN, HOME_DISK_CRIT)) +
    (h.cpu_temp == null ? '' : row('Temperatura', h.cpu_temp / h.temp_crit * 100, `${h.cpu_temp.toFixed(0)} °C`, `crítica a ${h.temp_crit} °C`, levelOf(h.cpu_temp, h.temp_warn, h.temp_crit)));
}

function homeStacksHtml(containers) {
  const groups = new Map();
  containers.forEach(c => {
    const key = groupKeyOf(c);
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(c);
  });
  const names = [...groups].sort(([a], [b]) => groupTitleOf(a).localeCompare(groupTitleOf(b)));
  return names.map(([key, items]) => `<button type="button" class="home-stack g-${groupLevel(items)}" data-key="${esc(key)}" onclick="openStack(this.dataset.key)">` +
    `<strong>${esc(groupTitleOf(key))}</strong><span class="home-stack-state">${groupStateHtml(items)}</span></button>`).join('');
}

function homeTop(containers, metric) {
  const value = c => miniStats.get(c.id)?.[metric] || 0;
  return containers.filter(c => c.status === 'running' && value(c) > 0).sort((a, b) => value(b) - value(a)).slice(0, HOME_TOP);
}

// Barras relativas al que más gasta, como en Actividad.
function homeTopHtml(containers, metric, text) {
  const value = c => miniStats.get(c.id)?.[metric] || 0;
  const top = homeTop(containers, metric);
  return actBars(top, value, c => c.name, c => text(value(c))) || '<p class="dim">Midiendo...</p>';
}

// ── Gráficas de CPU y RAM ──
// Áreas apiladas con el histórico de consumo.py. Sin histórico (desactivado, aún
// sin datos o sin Chart.js) el panel enseña las barras con el uso actual.
const HOME_CHART_REFRESH_MS = 60000;
// Comprobados para daltonismo, en este orden, sobre --surface.
const HOME_CHART_COLORS = ['#338ced', '#e76624', '#00a888', '#d28e05', '#e24d8b'];
// `point` es la posición de la media en cada punto del histórico; `scale` pasa a la
// unidad del eje, para que sus marcas salgan redondas. `margin`: ver homePick.
const homeChart = options => ({ hours: 24, series: new Map(), slots: new Map(), active: true, error: '', chart: null, key: '', ...options });
const homeCharts = {
  cpu: homeChart({ metric: 'cpu', point: 1, scale: 1, margin: 1, text: v => `${v.toFixed(1)}%`, tick: v => `${v.toLocaleString('es')}%` }),
  mem: homeChart({ metric: 'mem', point: 3, scale: 1024 ** 2, margin: 0, text: v => fmtBytes(v), tick: v => `${v.toLocaleString('es')} MB` }),
};

// Los que salen en la gráfica. Quien ya está solo cede el sitio a otro que lo supere
// en más de `margin`: la CPU de los que casi no hacen nada baila en cada lectura.
function homePick(containers, h) {
  const value = c => miniStats.get(c.id)?.[h.metric] || 0;
  const byUse = (a, b) => value(b) - value(a);
  const kept = containers.filter(c => c.status === 'running' && h.slots.has(c.name)).sort(byUse);
  const others = homeTop(containers.filter(c => !h.slots.has(c.name)), h.metric);
  while (others.length && (kept.length < HOME_TOP || value(others[0]) > value(kept[kept.length - 1]) + h.margin)) {
    if (kept.length >= HOME_TOP) kept.pop();
    kept.push(others.shift());
    kept.sort(byUse);
  }
  return kept;
}

function setHomeRange(metric, hours) {
  const h = homeCharts[metric];
  h.hours = Number(hours);
  h.series.clear();
  return loadHomeChart(h);
}

// Pide el histórico de los que más usan: solo el que falte, o todos con `all`.
async function loadHomeChart(h, all = false) {
  const { hours, series } = h;
  const wanted = homePick(data.containers, h).filter(c => all || !series.has(c.name));
  if (!wanted.length) return;
  // Se apunta antes de pedirlo: renderHome vuelve a pasar por aquí mientras llega.
  wanted.forEach(c => { if (!series.has(c.name)) series.set(c.name, null); });
  h.error = '';
  await Promise.all(wanted.map(async c => {
    try {
      const res = await fetch(`/api/containers/${c.id}/consumo?horas=${hours}`);
      if (!res.ok) throw new Error(await apiError(res));
      const d = await res.json();
      if (h.hours !== hours) return;  // cambió el periodo mientras llegaba
      h.active = d.activo;
      series.set(c.name, d);
    } catch (err) {
      if (h.hours !== hours) return;
      h.error = err.message;
      // Vacío y no borrado: se reintenta en la siguiente vuelta, no en cada repintado.
      if (!series.get(c.name)) series.set(c.name, { puntos: [], pasoSegundos: 0 });
    }
  }));
  renderHomeChart(h);
}

// El color es del contenedor: lo conserva mientras siga entre los que más usan.
function homeSlots(names, slots) {
  [...slots.keys()].forEach(n => { if (!names.includes(n)) slots.delete(n); });
  names.forEach(n => {
    if (slots.has(n)) return;
    const used = [...slots.values()];
    slots.set(n, HOME_CHART_COLORS.findIndex((_, i) => !used.includes(i)));
  });
  return slots;
}

// Une las series en una sola escala de tiempo. A quien le falta un tramo que otro
// sí tiene estaba parado (0); si no lo tiene nadie, no se midió (hueco).
function homeChartData(series, point) {
  const step = Math.max(0, ...series.map(s => s.pasoSegundos));
  const maps = series.map(s => new Map(s.puntos.map(p => [p[0], p[point]])));
  const known = new Set(maps.flatMap(m => [...m.keys()]));
  const times = [];
  if (!known.size || !step) return { times, values: maps.map(() => []) };
  const first = Math.min(...known), last = Math.max(...known);
  for (let t = first; t <= last; t += step) times.push(t);
  return { times, values: maps.map(m => times.map(t => (known.has(t) ? m.get(t) ?? 0 : null))) };
}

function homeLegendHtml(h, top) {
  return `<div class="home-legend">${top.map(c => `<div title="${esc(c.name)}"><i style="background:${HOME_CHART_COLORS[h.slots.get(c.name)]}"></i>` +
    `<span>${esc(c.name)}</span><b>${h.text(miniStats.get(c.id)?.[h.metric] || 0)}</b></div>`).join('')}</div>`;
}

function renderHomeChart(h) {
  const id = `home-${h.metric}`;
  if (currentView !== 'inicio') return;
  const top = homePick(data.containers, h);
  homeSlots(top.map(c => c.name), h.slots);
  const order = [...top].sort((a, b) => h.slots.get(a.name) - h.slots.get(b.name));
  const loading = top.some(c => !h.series.get(c.name));
  // Mientras llega un periodo nuevo se deja la gráfica anterior: sin parpadeos.
  if (loading && h.chart) return;
  const { times, values } = homeChartData(order.map(c => h.series.get(c.name)).filter(Boolean), h.point);
  const drawable = !loading && times.length > 1 && typeof Chart !== 'undefined';
  q(`${id}-chart`).classList.toggle('hidden', !drawable);
  paintHome(id, drawable ? homeLegendHtml(h, top) : homeTopHtml(data.containers, h.metric, h.text));
  const note = loading || !top.length ? ''
    : h.error ? `Error al leer el histórico: ${h.error}`
      : !h.active ? 'El histórico está desactivado ([consumo] historico en config.ini).'
        : times.length < 2 ? 'La gráfica aparecerá cuando haya datos de este periodo.' : '';
  q(`${id}-note`).textContent = note;
  q(`${id}-note`).classList.toggle('hidden', !note);
  if (drawable) drawHomeChart(h, order, times, values);
  else if (h.chart) { h.chart.destroy(); h.chart = null; }
}

function drawHomeChart(h, order, times, values) {
  const format = h.hours > 24 ? { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' } : { hour: '2-digit', minute: '2-digit' };
  const chartData = {
    labels: times.map(t => new Date(t * 1000).toLocaleString('es', format)),
    datasets: order.map((c, i) => {
      const color = HOME_CHART_COLORS[h.slots.get(c.name)];
      return { label: c.name, data: values[i].map(v => (v == null ? null : v / h.scale)), borderColor: color, backgroundColor: `${color}59`,
        fill: i ? '-1' : 'origin', borderWidth: 2, pointRadius: 0, pointHoverRadius: 4, tension: 0.2 };
    }),
  };
  // renderHome pasa por aquí cada pocos segundos: sin cambios no se toca, para no cerrar el tooltip.
  const key = JSON.stringify(chartData);
  if (h.chart && h.key === key) return;
  h.key = key;
  if (h.chart) { h.chart.data = chartData; h.chart.update('none'); return; }
  const text = v => h.text(v * h.scale);
  h.chart = new Chart(q(`home-${h.metric}-canvas`).getContext('2d'), {
    type: 'line',
    data: chartData,
    options: {
      responsive: true, maintainAspectRatio: false,
      animation: { duration: 0 },
      interaction: { mode: 'index', intersect: false },
      scales: {
        x: { ticks: { color: '#8b949e', font: { size: 11 }, maxTicksLimit: 6, maxRotation: 0 }, grid: { display: false } },
        y: { stacked: true, min: 0, ticks: { color: '#8b949e', font: { size: 11 }, maxTicksLimit: 5, callback: h.tick }, grid: { color: '#21262d' } },
      },
      plugins: {
        legend: { display: false },  // la leyenda, con el uso actual, va debajo en HTML
        tooltip: {
          backgroundColor: '#161b22', borderColor: '#30363d', borderWidth: 1,
          titleColor: '#8b949e', bodyColor: '#c9d1d9', footerColor: '#f0f6fc',
          itemSort: (a, b) => b.datasetIndex - a.datasetIndex,  // de arriba abajo, como las áreas
          callbacks: {
            label: i => ` ${i.dataset.label}: ${text(i.raw)}`,
            footer: items => `Suma: ${text(items.reduce((sum, i) => sum + i.raw, 0))}`,
          },
        },
      },
    },
  });
}

function homeEventsHtml() {
  if (!home.events) return `<p class="dim">${home.eventsError ? `Error: ${esc(home.eventsError)}` : 'Cargando...'}</p>`;
  if (!home.events.eventos.length) return '<p class="dim">Sin eventos todavía.</p>';
  return home.events.eventos.map(e => {
    const [label, level] = EVENT_TYPES[e.tipo] || [e.tipo, ''];
    const when = new Date(e.momento * 1000).toLocaleString('es', { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' });
    return `<div class="home-event" title="${esc(eventDetail(e))}"><span class="status-dot ev-${level || 'none'}">${esc(label)}</span>` +
      `<span class="home-event-name">${esc(e.contenedor)}</span><time class="dim">${when}</time></div>`;
  }).join('');
}

// Solo se reescribe lo que cambia: se llama cada pocos segundos y repintarlo
// todo quitaría el foco y el texto seleccionado.
const homePainted = {};
function paintHome(id, html) {
  if (homePainted[id] === html) return;
  homePainted[id] = html;
  q(id).innerHTML = html;
}

function renderHome() {
  if (currentView !== 'inicio') return;
  paintHome('home-host', homeHostHtml(data.host));
  paintHome('home-events', homeEventsHtml());
  if (data.error) {
    paintHome('home-status', `<div class="home-status crit"><span class="home-status-ico">${svgIcon('alert')}</span><div><strong>No se puede leer Docker</strong><p>${esc(data.error)}</p></div></div>`);
    paintHome('home-issues', '');
    return;
  }
  if (!data.loaded) return;  // hasta la primera respuesta no se afirma que todo va bien
  const list = data.containers;
  const issues = homeIssues(list, data.host);
  paintHome('home-status', homeStatusHtml(issues, list));
  paintHome('home-issues', homeIssuesHtml(issues));
  paintHome('home-stacks', homeStacksHtml(list));
  Object.values(homeCharts).forEach(h => { renderHomeChart(h); loadHomeChart(h); });
}

// Abre Contenedores con ese grupo desplegado y a la vista.
function openStack(key) {
  pendingGroup = key;
  if (isFiltering()) clearContainerFilter();
  if (collapsed[key]) toggleGroup(key);
  location.hash = '#/contenedores';
}
