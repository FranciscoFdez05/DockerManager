'use strict';

// ── State ──────────────────────────────────────────────────────────────────
let logWs = null;
let statsWs = null;
let termWs = null;
let term = null;
let fitAddon = null;
let termResizeObserver = null;
let statsChart = null;
let currentLogId = null;
let currentLogName = null;
let prevContainerStates = {};
const data = { containers: [], images: [], volumes: [], networks: [], host: null, loaded: false, error: '' };
const collapsed = loadCollapsed();
const selected = new Set();  // ids marcados en la tabla de contenedores
const chartBuf = { labels: [], cpu: [], mem: [] };
const MAX_CHART_PTS = 60;

const STATUS_LABELS = {
  running: 'Corriendo', exited: 'Detenido', paused: 'Pausado',
  restarting: 'Reiniciando', dead: 'Muerto', created: 'Creado', finished: 'Finalizado',
};
const STATUS_CLASS = {
  running: 's-running', dead: 's-exited',
  paused: 's-paused', restarting: 's-restarting',
};

// ── Bootstrap ──────────────────────────────────────────────────────────────
document.addEventListener('DOMContentLoaded', async () => {
  // Enter en setup
  ['setup-user','setup-pass','setup-confirm'].forEach(id =>
    q(id).addEventListener('keydown', e => { if (e.key === 'Enter') doSetup(); })
  );
  // Enter en login
  ['login-user','login-pass','login-code'].forEach(id =>
    q(id).addEventListener('keydown', e => { if (e.key === 'Enter') doLogin(); })
  );

  loadVersion();
  const ok = await checkAuth();
  if (!ok) return;
  boot();
});

function boot() {
  requestNotifPermission();
  window.addEventListener('hashchange', showCurrentView);
  showCurrentView();
  loadAll();
  setInterval(loadContainers, 12000);
  setInterval(loadHostStats, 4000);
  loadHostStats();
  // Al arrancar y no al abrir el desplegable: el punto de «hay versión nueva»
  // tiene que salir sin que nadie vaya a mirar.
  refreshUpdate();
  setInterval(refreshUpdate, UPDATE_RECHECK_MS);

  q('pull-tag-input').addEventListener('keydown', e => { if (e.key === 'Enter') doPull(); });
  q('cp-new').addEventListener('keydown', e => { if (e.key === 'Enter') doChangePassword(); });
}

document.addEventListener('keydown', e => {
  // Sin sesión no hay nada que cerrar: el login y el alta no son descartables.
  const authOpen = ['setup-modal', 'login-modal'].some(id => !q(id).classList.contains('hidden'));
  if (e.key === 'Escape' && !authOpen) { closeAllModals(); closeVersionPopover(); toggleSidebar(false); }
});

document.addEventListener('click', e => {
  if (!e.target.closest('#version-popover, #app-version-btn')) closeVersionPopover();
});

// ── Vistas ─────────────────────────────────────────────────────────────────
// El hash (#/servidor) decide qué sección ocupa el contenido principal: así
// funcionan recargar, atrás, los favoritos y abrir dos vistas en dos pestañas.
// open/close arrancan y paran lo que cada vista consulta, para no pedir datos
// que no se ven. refresh es lo que hace el botón «Actualizar» de la cabecera.
const DEFAULT_VIEW = 'inicio';
const VIEWS = {
  inicio: { title: 'Inicio', desc: 'Estado general del servidor y de los contenedores', open: () => openHome(), close: () => closeHome(), refresh: () => refreshHome() },
  contenedores: { title: 'Contenedores', desc: 'Estado y acciones, agrupados por stack', open: openContainers, refresh: loadAll },
  imagenes: { title: 'Imágenes', desc: 'Imágenes descargadas y quién las usa', open: loadImageUpdates, refresh: () => { loadAll(); loadImageUpdates(); } },
  volumenes: { title: 'Volúmenes', desc: 'Datos persistentes de los contenedores', refresh: loadAll },
  redes: { title: 'Redes', desc: 'Redes definidas en Docker', refresh: loadAll },
  proyectos: { title: 'Proyectos', desc: 'Edita y despliega tus proyectos de Docker Compose', open: () => openProjects(), close: () => closeProjects(), refresh: () => loadProjects() },
  servidor: { title: 'Servidor', desc: 'CPU, memoria, disco y temperaturas en vivo', open: openServer, close: closeServer, refresh: loadServerMetrics },
  actividad: { title: 'Actividad', desc: 'Procesos, conexiones abiertas y tráfico en tiempo real', open: openActivity, close: closeActivity, refresh: () => loadActivity(true) },
  eventos: { title: 'Eventos', desc: 'Qué les ha pasado a los contenedores y cuándo', open: openEvents, close: closeEvents, refresh: loadEvents },
  registros: { title: 'Registros', desc: 'Logs en vivo de varios contenedores a la vez', open: openFeed, close: closeFeed, refresh: openFeed },
  avisos: { title: 'Avisos', desc: 'Todo lo que se ha avisado por Telegram', open: openAlerts, close: closeAlerts, refresh: loadAlerts },
  conexiones: { title: 'Conexiones', desc: 'Historial de quién se conecta a cada contenedor y al panel', open: openConnections, close: () => closeConnMap(), refresh: loadConnections },
  sistema: { title: 'Sistema', desc: 'Información de Docker y del host', open: openSystemInfo, refresh: openSystemInfo },
  copias: { title: 'Copias', desc: 'Guarda las carpetas importantes de los contenedores: ahora o a una hora fija', open: openCopies, refresh: openCopies },
  limpieza: { title: 'Limpieza', desc: 'Imágenes y volúmenes que no usa ningún contenedor', open: openCleanup, refresh: loadCleanup },
};
let currentView = null;

function showCurrentView() {
  const key = location.hash.replace(/^#\//, '');
  showView(Object.hasOwn(VIEWS, key) ? key : DEFAULT_VIEW);
}

function showView(key) {
  toggleSidebar(false);
  if (key === currentView) return;
  if (currentView) VIEWS[currentView].close?.();
  currentView = key;
  const view = VIEWS[key];
  Object.keys(VIEWS).forEach(k => q(`view-${k}`).classList.toggle('hidden', k !== key));
  document.querySelectorAll('.side-link[data-view]').forEach(a => {
    if (a.dataset.view === key) a.setAttribute('aria-current', 'page'); else a.removeAttribute('aria-current');
  });
  q('view-title').textContent = view.title;
  q('view-desc').textContent = view.desc;
  q('create-btn').classList.toggle('hidden', key !== 'contenedores');
  document.title = `${view.title} · DockerManager`;
  window.scrollTo(0, 0);
  // Después de mostrar la sección: Chart.js mide el canvas al crearse.
  view.open?.();
}

function refreshView() { VIEWS[currentView]?.refresh(); }

// Solo afecta en pantallas estrechas; en las anchas el menú está siempre visible.
function toggleSidebar(open = !q('sidebar').classList.contains('open')) {
  q('sidebar').classList.toggle('open', open);
  q('side-backdrop').classList.toggle('hidden', !open);
  q('menu-btn').setAttribute('aria-expanded', open);
}

// ── Versión ────────────────────────────────────────────────────────────────
// /api/health es público, así que la versión se ve también en la pantalla de login
async function loadVersion() {
  try {
    const res = await fetch('/api/health');
    const d = await res.json();
    if (!d.version) return;
    document.querySelectorAll('[data-app-version]').forEach(el => { el.textContent = d.version; });
  } catch (_) {}
}

// ── Actualización ──────────────────────────────────────────────────────────
// Desplegable de la versión de la cabecera. El botón no actualiza: deja una
// petición que recoge el vigilante del host (tools/actualizador/), que es quien
// ejecuta docker-update.sh. La app no puede hacerlo: recrearía su propio
// contenedor y se mataría a mitad.
const UPDATE_RECHECK_MS = 60 * 60 * 1000;
const UPDATE_POLL_MS = 2000;
// Al arrancar la versión nueva, la primera respuesta puede esperar a GitHub.
const UPDATE_REQUEST_TIMEOUT_MS = 20000;
// El vigilante pasa cada 30 s: el doble y algo sin recogerla ya es raro.
const UPDATE_SLOW_PICKUP_MS = 75 * 1000;
// Reinicio más comprobación y vuelta atrás, con margen: más tiempo sin respuesta ya es raro.
const UPDATE_SLOW_RESTART_MS = 5 * 60 * 1000;
const upd = {
  installed: null, published: null, hasNew: null, mine: null, poll: null, last: null,
  progress: null, ticker: null, notesKey: null,
};

// El primero es la espera al vigilante; los demás son los pasos de
// docker-update.sh, en el mismo orden que sus llamadas a `progreso`: el paso N
// del script es el índice N de esta lista. El título del paso en curso lo manda
// el servidor (lleva la versión); estos son para pintar la lista completa. Si
// el script cambia el total, se pinta solo el paso en curso en vez de una lista
// que no casa.
// weight: parte de la barra que ocupa. estimate: segundos típicos, solo para que
// la barra avance dentro del paso.
const UPDATE_STEPS = [
  { label: 'El servidor recoge la petición', weight: 8, estimate: 20 },
  { label: 'Comprobar el estado local', weight: 3, estimate: 3 },
  { label: 'Descargar la versión nueva', weight: 7, estimate: 10 },
  { label: 'Preparar la imagen', weight: 58, estimate: 150 },
  { label: 'Reiniciar con la versión nueva', weight: 12, estimate: 20 },
  { label: 'Comprobar que responde', weight: 12, estimate: 15 },
];
const UPDATE_SCRIPT_STEPS = UPDATE_STEPS.length - 1;
const UPDATE_BUILD_STEP = 3;
// Paso en el que DockerManager deja de responder: docker compose up recrea su contenedor.
const UPDATE_RESTART_STEP = 4;
// Solo existe si la versión nueva no arranca, así que no está en la lista fija.
const UPDATE_ROLLBACK_STEP = UPDATE_STEPS.length;

function updateRunning() {
  return Boolean(upd.progress) && !['ok', 'fail'].includes(upd.progress.phase);
}

// upd.progress: { phase, paso, total, titulo, volviendo, restored, from, to, resumed, startedAt, endedAt, starts }.
// phase: wait (pedida, sin recoger), run, restart (sin respuesta), ok, fail.
// starts: cuándo se vio empezar cada paso, para sus tiempos.
function setUpdateProgress(next) {
  if (!next) {
    upd.progress = null;
  } else {
    const now = Date.now();
    const p = { paso: 0, total: UPDATE_SCRIPT_STEPS, titulo: '', startedAt: now, starts: {}, ...upd.progress, ...next };
    const step = updateStepIndex(p);
    // Un corte de red puede adelantar el paso de reinicio; manda lo que diga el servidor.
    p.starts = Object.fromEntries(Object.entries(p.starts).filter(([n]) => Number(n) <= step));
    p.starts[step] ??= now;
    if (['ok', 'fail'].includes(p.phase)) p.endedAt ??= now;
    upd.progress = p;
  }
  if (updateRunning()) upd.ticker ??= setInterval(paintUpdateProgress, 1000);
  else { clearInterval(upd.ticker); upd.ticker = null; }
  paintUpdateProgress();
}

function updateStepIndex(p) {
  return p.volviendo ? UPDATE_ROLLBACK_STEP : p.paso;
}

function progressPercent(p) {
  if (p.phase === 'ok' || p.phase === 'fail') return 100;
  if (p.total !== UPDATE_SCRIPT_STEPS) return Math.round(((Math.max(p.paso, 1) - 0.5) / p.total) * 100);
  if (p.volviendo) return 99;
  const done = UPDATE_STEPS.slice(0, p.paso).reduce((sum, s) => sum + s.weight, 0);
  const { weight, estimate } = UPDATE_STEPS[p.paso];
  // Se acerca al final del paso sin llegar: solo el servidor dice cuándo ha terminado.
  const seconds = (Date.now() - p.starts[p.paso]) / 1000;
  return Math.round(done + weight * Math.min(0.92, 1 - Math.exp(-seconds / estimate)));
}

function progressHeadline(p) {
  const known = p.total === UPDATE_SCRIPT_STEPS;
  const label = known ? UPDATE_STEPS[p.paso].label : p.titulo;
  // La espera al vigilante cuenta como un paso más en la lista.
  const position = known ? `Paso ${p.paso + 1} de ${UPDATE_STEPS.length}` : `Paso ${p.paso} de ${p.total}`;
  if (p.phase === 'wait') return 'Petición enviada: esperando a que el servidor empiece';
  if (p.phase === 'ok') return `Actualización terminada${p.to ? `: ${p.to}` : ''}`;
  if (p.phase === 'fail') {
    if (p.volviendo) {
      return p.restored ? `La versión nueva no arrancó: se ha vuelto a la ${p.restored}`
        : 'La versión nueva no arrancó y no se pudo volver a la anterior';
    }
    return p.paso ? `Falló en: ${label}` : 'La actualización falló antes de empezar';
  }
  if (p.volviendo) return 'La versión nueva no arrancó: volviendo a la anterior';
  if (p.phase === 'restart') return `${position} · Reiniciando: DockerManager no responde mientras tanto`;
  return `${position} · ${p.titulo || label}`;
}

function clock(ms) {
  const s = Math.max(0, Math.round(ms / 1000));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
}

// Tiempo de un paso, o '' si no se vio empezar o acabar.
function stepTime(p, n) {
  const start = p.starts[n];
  // Retomada a mitad (recarga, otra pestaña): el primer paso visto ya iba empezado.
  if (start === undefined || (p.resumed && n === Math.min(...Object.keys(p.starts).map(Number)))) return '';
  if (n === updateStepIndex(p)) return clock((p.endedAt || Date.now()) - start);
  // Si se saltó alguno, su tiempo no se puede separar del de este.
  const end = p.starts[n + 1];
  return end === undefined ? '' : clock(end - start);
}

function stepState(p, n) {
  const step = updateStepIndex(p);
  if (p.phase === 'ok') return 'done';
  // Volver atrás significa que la comprobación de la versión nueva falló.
  if (p.volviendo && n === UPDATE_ROLLBACK_STEP - 1) return 'failed';
  if (n < step) return 'done';
  if (n > step) return '';
  if (p.phase !== 'fail') return 'active';
  return p.volviendo && p.restored ? 'done' : 'failed';
}

function paintUpdateSteps(list, p) {
  const labels = p.total === UPDATE_SCRIPT_STEPS ? UPDATE_STEPS.map(s => s.label) : [];
  if (labels.length && p.volviendo) labels.push('Volver a la versión anterior');
  // Los <li> se reutilizan: recrearlos cada segundo reiniciaría la animación.
  if (list.children.length !== labels.length) {
    list.innerHTML = labels.map(l => `<li><span>${esc(l)}</span><span class="upd-time"></span></li>`).join('');
  }
  [...list.children].forEach((li, n) => {
    li.className = stepState(p, n);
    li.lastElementChild.textContent = stepTime(p, n);
  });
}

function paintUpdateProgress() {
  const p = upd.progress;
  ['vp-progress', 'um-progress'].forEach(id => {
    const el = q(id);
    el.classList.toggle('hidden', !p);
    if (!p) { el.innerHTML = ''; return; }
    if (!el.firstElementChild) {
      // El desplegable es estrecho: barra y paso en curso; la lista va en el modal.
      // Solo se anuncia el titular: el reloj cambia cada segundo.
      el.innerHTML = `
        <div class="upd-bar" role="progressbar" aria-valuemin="0" aria-valuemax="100"
             aria-label="Progreso de la actualización"><span></span></div>
        <div class="upd-line"><div class="upd-head" aria-live="polite"></div><div class="upd-time"></div></div>
        ${el.classList.contains('compact') ? '' : '<ol class="upd-steps"></ol>'}`;
    }
    const pct = progressPercent(p);
    const bar = el.querySelector('.upd-bar');
    el.dataset.phase = p.phase;
    bar.setAttribute('aria-valuenow', pct);
    bar.firstElementChild.style.width = `${pct}%`;
    const head = el.querySelector('.upd-head'), headline = progressHeadline(p);
    if (head.textContent !== headline) head.textContent = headline;
    const elapsed = p.resumed ? '' : clock((p.endedAt || Date.now()) - p.startedAt);
    el.querySelector('.upd-line .upd-time').textContent =
      [updateRunning() ? `${pct} %` : '', elapsed].filter(Boolean).join(' · ');
    const list = el.querySelector('.upd-steps');
    if (list) paintUpdateSteps(list, p);
  });
}

// Traduce el estado del servidor mientras dura la actualización.
function progressFromStatus(d) {
  const pr = d.progreso;
  if (pr) {
    setUpdateProgress({ phase: 'run', paso: pr.paso, total: pr.total, titulo: pr.titulo, volviendo: Boolean(pr.volviendo) });
  } else if (!updateRunning() || upd.progress.phase === 'wait') {
    // Sin progreso: aún sin recoger, o un docker-update.sh anterior que no lo escribe.
    setUpdateProgress({ phase: 'wait' });
  }
}

function toggleVersionPopover(e) {
  e.stopPropagation();
  const open = q('version-popover').classList.toggle('hidden') === false;
  q('app-version-btn').setAttribute('aria-expanded', String(open));
  if (open) refreshUpdate();
}

function closeVersionPopover() {
  q('version-popover').classList.add('hidden');
  q('app-version-btn').setAttribute('aria-expanded', 'false');
}

function updateMsg(text, type = '') {
  // El mismo mensaje en el desplegable y en el modal: se puede comprobar desde los dos.
  ['vp-msg', 'um-msg'].forEach(id => {
    const el = q(id);
    el.textContent = text;
    el.className = `vp-msg ${type}`;
  });
}

function paintRemote(r) {
  const row = q('vp-remote-row'), tag = q('vp-tag');
  upd.published = r && r.publicada || null;
  upd.hasNew = r && r.hayNueva !== undefined ? r.hayNueva : null;

  if (!r || !r.activo) { row.classList.add('hidden'); return; }
  row.classList.remove('hidden');

  if (!r.publicada) {
    // Sin dato: se dice, en vez de un guion que se confunde con «al día».
    q('vp-remote').textContent = 'no se pudo comprobar';
    row.title = r.error || '';
    tag.classList.add('hidden');
    return;
  }
  q('vp-remote').textContent = r.publicada;
  row.title = r.error ? `${r.error}. Último dato: ${new Date(r.comprobado).toLocaleString()}` : '';

  if (upd.hasNew === null) { tag.classList.add('hidden'); return; }
  tag.classList.remove('hidden');
  tag.textContent = upd.hasNew ? 'Hay actualización' : 'Al día';
  tag.classList.toggle('has-update', upd.hasNew);
}

function paintUpdate(d) {
  upd.last = d;
  upd.installed = d.version;
  q('vp-version').textContent = d.version || '—';
  paintRemote(d.remota);

  const warning = q('vp-warning');
  const failed = !updateRunning() && !d.enMarcha && d.ultimo && d.ultimo.estado === 'fallo';
  if (!d.vigilanteVisto) {
    warning.innerHTML = 'El vigilante de actualizaciones no da señales de vida. Instálalo una vez en el servidor con ' +
      '<code>sudo ./tools/actualizador/instalar-vigilante.sh</code>; mientras tanto, actualiza por SSH con <code>./docker-update.sh</code>.';
  } else if (failed) {
    warning.textContent = `La última actualización falló${d.ultimo.codigo != null ? ` (código ${d.ultimo.codigo})` : ''}. ` +
      'Sigue en marcha la versión anterior; el detalle está debajo.';
  }
  warning.classList.toggle('hidden', d.vigilanteVisto && !failed);

  // En el modal solo si falló: es para entender el fallo, no un histórico.
  [['vp-detail', true], ['um-detail', failed]].forEach(([id, show]) => {
    const visible = Boolean(show && d.ultimo && d.ultimo.detalle);
    q(id).classList.toggle('hidden', !visible);
    if (visible) q(`${id}-text`).textContent = d.ultimo.detalle;
  });

  if (d.enMarcha && !upd.poll) {
    // Otra pestaña (o una recarga a mitad) pidió la actualización: se sigue igual.
    upd.mine = d.solicitadaEn;
    setUpdateProgress(null);
    setUpdateProgress({
      phase: 'wait', from: d.version, to: upd.hasNew ? upd.published : d.version, resumed: true,
      paso: d.progreso ? d.progreso.paso : 0,
    });
    startUpdatePoll();
  }
  if (d.enMarcha) progressFromStatus(d);

  // Con una actualización en curso (o recién acabada) el botón abre la ventana del progreso.
  const btn = q('vp-update-btn');
  btn.textContent = updateRunning() ? 'Ver cómo va'
    : upd.progress && upd.progress.phase === 'ok' ? 'Ver el resultado'
    : upd.hasNew && upd.published ? `Actualizar a la ${upd.published}` : 'Actualizar ahora';
  btn.disabled = !upd.progress && !d.vigilanteVisto;
  q('vp-check-btn').disabled = updateRunning();

  const marker = q('app-version-btn');
  marker.classList.toggle('has-update', upd.hasNew === true);
  marker.title = upd.hasNew === true ? `Hay una versión nueva: la ${upd.published}` : 'Versión de DockerManager';

  if (!q('update-modal').classList.contains('hidden')) paintUpdateModal(d);
}

async function fetchUpdate(force = false) {
  const res = await fetch('/api/actualizacion' + (force ? '?refrescar=1' : ''));
  if (!res.ok) throw new Error(await apiError(res));
  return res.json();
}

async function refreshUpdate() {
  try { paintUpdate(await fetchUpdate()); } catch (_) {}
}

// El resultado se enseña en el modal: qué hay publicado, qué trae y el botón de actualizar.
async function checkUpdate() {
  if (updateRunning()) { requestUpdate(); return; }
  setUpdateProgress(null);
  closeVersionPopover();
  if (upd.last) paintUpdateModal(upd.last);
  showModal('update-modal');
  q('vp-check-btn').disabled = true;
  q('um-check-btn').disabled = true;
  q('um-update-btn').disabled = true;
  updateMsg('Comprobando la versión publicada en GitHub…');
  try {
    const d = await fetchUpdate(true);
    paintUpdate(d);
    const r = d.remota || {};
    // Lo demás lo dice el estado del modal. Con error y versión a la vez, la
    // versión es la de la última comprobación que sí funcionó.
    updateMsg(r.error && r.publicada ? `No se pudo comprobar ahora: ${r.error}` : '', 'error');
  } catch (err) {
    if (upd.last) paintUpdate(upd.last);
    updateMsg(`Error: ${err.message}`, 'error');
  } finally {
    q('vp-check-btn').disabled = updateRunning();
    q('um-check-btn').disabled = updateRunning();
  }
}

// «Actualizar» del desplegable no actualiza: abre el modal, que dice a qué
// versión se va, qué trae y qué va a pasar, y es ahí donde se confirma.
function requestUpdate() {
  closeVersionPopover();
  updateMsg('');
  if (upd.last) paintUpdateModal(upd.last);
  showModal('update-modal');
  refreshUpdate();
}

// «hace un momento», «hace 5 min», «hace 3 h»: la caché de GitHub dura horas,
// y saber de cuándo es el dato importa más que la hora exacta.
function timeAgo(iso) {
  const ms = Date.now() - new Date(iso).getTime();
  if (!Number.isFinite(ms)) return '';
  const min = Math.floor(ms / 60000);
  if (min < 1) return 'hace un momento';
  if (min < 60) return `hace ${min} min`;
  const h = Math.floor(min / 60);
  return h < 48 ? `hace ${h} h` : `hace ${Math.floor(h / 24)} días`;
}

// Markdown en línea del CHANGELOG (**negrita** y `código`). Se escapa antes:
// el texto viene de GitHub y no se mete HTML ajeno en la página.
function inlineMd(text) {
  return esc(text)
    .replace(/`([^`]+)`/g, '<code>$1</code>')
    .replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');
}

function renderReleaseNotes(r) {
  const notes = r.novedades || [];
  const title = notes.length > 1
    ? `Novedades desde la ${esc(upd.installed)} (${notes.length} versiones)`
    : 'Novedades';
  if (!notes.length) {
    const why = r.errorNovedades
      ? `No se pudieron leer las notas de la versión: ${esc(r.errorNovedades)}`
      : 'El CHANGELOG publicado no tiene notas para esta versión.';
    return `<div class="um-notes-title">${title}</div><div class="um-notes-empty">${why}</div>`;
  }
  // La más nueva abierta; las intermedias, a un clic.
  return `<div class="um-notes-title">${title}</div>` + notes.map((n, i) => `
    <details class="um-release" ${i === 0 ? 'open' : ''}>
      <summary class="um-release-head"><strong>${esc(n.version)}</strong>${n.fecha ? `<span>${esc(n.fecha)}</span>` : ''}</summary>
      ${n.grupos.map(g => `
        ${g.titulo ? `<div class="um-group">${esc(g.titulo)}</div>` : ''}
        <ul>${g.elementos.map(e => `<li>${inlineMd(e)}</li>`).join('')}</ul>`).join('')}
    </details>`).join('');
}

// Solo si cambian: se repinta cada 2 s durante la actualización y reescribirlas
// cerraría lo que se esté leyendo.
function paintReleaseNotes(r) {
  const key = JSON.stringify([upd.installed, r.novedades, r.errorNovedades]);
  if (key === upd.notesKey) return;
  upd.notesKey = key;
  q('um-notes').innerHTML = renderReleaseNotes(r);
}

// Con una actualización en curso o recién acabada: versiones de partida y
// destino, y los botones que tocan en cada momento.
function paintUpdateModalProgress(d) {
  const p = upd.progress;
  q('um-installed').textContent = p.from || '—';
  q('um-published').textContent = p.to || '?';
  q('um-checked').textContent = '';
  q('um-tag').classList.add('hidden');
  q('um-status-text').textContent = p.phase === 'ok' ? 'Instalada. Recarga la página para usar la versión nueva.'
    : p.phase === 'fail' ? `Está en marcha la ${d.version}.`
    : 'Instalando en el servidor…';
  q('um-explain').textContent = updateRunning()
    ? 'Puedes cerrar esta ventana: la actualización sigue en el servidor y el botón de la versión la vuelve a abrir.' : '';
  if (upd.hasNew === true) paintReleaseNotes(d.remota);
  q('um-notes').classList.toggle('hidden', !q('um-notes').innerHTML);
  // El fallo ya lo cuentan el titular y el detalle.
  q('um-warning').classList.add('hidden');

  const failed = p.phase === 'fail';
  q('um-reload-btn').classList.toggle('hidden', p.phase !== 'ok');
  q('um-check-btn').classList.toggle('hidden', !failed);
  q('um-update-btn').classList.toggle('hidden', !failed);
  q('um-check-btn').disabled = false;
  q('um-update-btn').textContent = 'Reintentar';
  q('um-update-btn').disabled = !d.vigilanteVisto;
}

function paintUpdateModal(d) {
  if (upd.progress) { paintUpdateModalProgress(d); return; }
  q('um-reload-btn').classList.add('hidden');
  q('um-check-btn').classList.remove('hidden');
  q('um-update-btn').classList.remove('hidden');
  const r = d.remota || {};
  const tag = q('um-tag');
  q('um-installed').textContent = d.version || '—';
  q('um-published').textContent = r.publicada || (r.activo ? '?' : '—');
  q('um-checked').textContent = r.comprobado ? `Comprobado ${timeAgo(r.comprobado)}` : '';

  let status;
  if (!r.activo) status = 'La comprobación de versión está desactivada en config.ini.';
  else if (!r.publicada) status = r.error || 'No se pudo comprobar la versión publicada.';
  else if (upd.hasNew) status = `Hay una versión nueva: la ${r.publicada}.`;
  else if (upd.hasNew === false) status = 'Tienes la última versión publicada.';
  else status = 'No se pudo comparar con la versión publicada.';
  q('um-status-text').textContent = status;
  tag.classList.toggle('hidden', upd.hasNew === null);
  tag.textContent = upd.hasNew ? 'Hay actualización' : 'Al día';
  tag.classList.toggle('has-update', upd.hasNew === true);

  const notesEl = q('um-notes');
  notesEl.classList.toggle('hidden', upd.hasNew !== true);
  if (upd.hasNew === true) paintReleaseNotes(r);

  const restart = 'DockerManager se reiniciará: estará un par de ' +
    'minutos sin responder. Si la versión nueva no arranca, el servidor vuelve solo a la anterior.';
  q('um-explain').textContent = upd.hasNew === false
    ? `Ya estás en la última publicada (${d.version}): se volverá a instalar la misma versión, sin novedades. ${restart}`
    : restart;

  // El aviso (vigilante ausente, último fallo) es el mismo que el del desplegable.
  const warning = q('um-warning'), vpWarning = q('vp-warning');
  warning.innerHTML = vpWarning.innerHTML;
  warning.classList.toggle('hidden', vpWarning.classList.contains('hidden'));

  const btn = q('um-update-btn');
  btn.textContent = upd.hasNew && r.publicada ? `Actualizar a la ${r.publicada}`
    : upd.hasNew === false ? 'Reinstalar igualmente' : 'Actualizar ahora';
  btn.disabled = !d.vigilanteVisto;
  q('um-check-btn').disabled = false;
}

async function confirmUpdate() {
  q('um-update-btn').disabled = true;
  q('vp-update-btn').disabled = true;
  updateMsg('');
  try {
    const res = await fetch('/api/actualizacion', { method: 'POST' });
    if (!res.ok) throw new Error(await apiError(res));
    const d = await res.json();
    if (d.aceptada) {
      // Lo que quedase de una actualización anterior (un fallo) no se mezcla con esta.
      setUpdateProgress(null);
      upd.mine = d.solicitadaEn;
      setUpdateProgress({ phase: 'wait', from: d.version, to: upd.hasNew ? upd.published : d.version });
      startUpdatePoll();
    }
    // La respuesta del POST no trae la versión publicada: se conserva la que ya se sabe.
    paintUpdate({ ...d, remota: upd.last && upd.last.remota });
    if (!d.aceptada) updateMsg('Ya había una actualización en marcha');
  } catch (err) {
    await refreshUpdate();
    updateMsg(`Error: ${err.message}`, 'error');
  }
}

function stopUpdatePoll() {
  upd.poll = null;
}

// Cada consulta espera a la anterior: mientras la app reinicia pueden tardar
// más que el intervalo y se amontonarían.
function startUpdatePoll() {
  const token = upd.poll = {};
  const tick = async () => {
    if (upd.poll !== token) return;
    await pollUpdate();
    if (upd.poll === token) setTimeout(tick, UPDATE_POLL_MS);
  };
  setTimeout(tick, UPDATE_POLL_MS);
}

async function pollUpdate() {
  let d;
  try {
    const res = await fetch('/api/actualizacion', { signal: AbortSignal.timeout(UPDATE_REQUEST_TIMEOUT_MS) });
    if (res.status === 401) { location.reload(); return; }
    // Con la app parada, Caddy sigue en pie y contesta 502.
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    d = await res.json();
  } catch (_) {
    // Mientras se recrea el contenedor no responde nadie: es la señal de que va en serio.
    // Ocurre en el paso de reinicio aunque no se llegara a ver su progreso. Antes de
    // construir no toca reiniciar: es un corte de red y no se adelanta el paso.
    const { paso } = upd.progress;
    if (paso >= UPDATE_BUILD_STEP) {
      setUpdateProgress({ phase: 'restart', paso: Math.max(paso, UPDATE_RESTART_STEP), titulo: '' });
      if (Date.now() - upd.progress.starts[updateStepIndex(upd.progress)] > UPDATE_SLOW_RESTART_MS) {
        updateMsg('DockerManager lleva demasiado sin responder. Compruébalo en el servidor: docker ps -a y journalctl -u dockermanager-actualizador', 'error');
      }
    } else {
      updateMsg('Sin conexión con DockerManager: el paso que ves puede no ser el actual. Se sigue reintentando.', 'error');
    }
    return;
  }

  const { from } = upd.progress;
  const mine = d.ultimo && d.ultimo.solicitadaEn === upd.mine;
  if (mine && d.ultimo.estado === 'ok') {
    finishUpdate(d, { phase: 'ok', to: d.version });
  } else if (mine && d.ultimo.estado === 'fallo') {
    const pr = d.ultimo.progreso;
    finishUpdate(d, {
      phase: 'fail',
      // Retomada a mitad no se sabe de qué versión se partía; si contesta, es la recuperada.
      restored: d.version === from || upd.progress.resumed ? d.version : null,
      ...(pr && { paso: pr.paso, total: pr.total, titulo: pr.titulo, volviendo: Boolean(pr.volviendo) }),
    });
  } else if (d.enMarcha) {
    paintUpdate(d);
    const p = upd.progress;
    updateMsg(p.phase === 'wait' && Date.now() - p.startedAt > UPDATE_SLOW_PICKUP_MS
      ? 'El vigilante aún no ha recogido la petición. Compruébalo en el servidor: systemctl status dockermanager-actualizador.timer' : '');
  } else if (from && d.version !== from) {
    // El vigilante no llegó a escribir el resultado, pero la versión nueva está en marcha.
    finishUpdate(d, { phase: 'ok', to: d.version });
  } else {
    stopUpdatePoll();
    setUpdateProgress(null);
    paintUpdate(d);
    updateMsg('El servidor no ha dado el resultado a tiempo. ¿Está en marcha el vigilante?', 'error');
  }
}

function finishUpdate(d, result) {
  stopUpdatePoll();
  setUpdateProgress(result);
  updateMsg('');
  paintUpdate(d);
}

// ── Auth ───────────────────────────────────────────────────────────────────
async function checkAuth() {
  try {
    const res = await fetch('/api/auth/status');
    const d = await res.json();
    if (d.setup_needed) {
      showModal('setup-modal');
      setTimeout(() => q('setup-user').focus(), 50);
      return false;
    }
    if (!d.authenticated) {
      showModal('login-modal');
      setTimeout(() => q('login-user').focus(), 50);
      return false;
    }
    q('logout-btn').classList.remove('hidden');
    q('settings-btn').classList.remove('hidden');
    return true;
  } catch (_) {
    return true;
  }
}

async function doSetup() {
  const username = q('setup-user').value.trim();
  const password = q('setup-pass').value;
  const confirm  = q('setup-confirm').value;
  const errEl    = q('setup-error');
  errEl.classList.add('hidden');

  try {
    const res = await fetch('/api/auth/setup', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ username, password, confirm }),
    });
    const d = await res.json();
    if (!res.ok) {
      errEl.textContent = d.detail || 'Error';
      errEl.classList.remove('hidden');
      return;
    }
    closeAllModals();
    q('logout-btn').classList.remove('hidden');
    q('settings-btn').classList.remove('hidden');
    toast(`Cuenta creada. Bienvenido, ${username}`, 'success');
    boot();
  } catch (err) {
    errEl.textContent = err.message;
    errEl.classList.remove('hidden');
  }
}

async function doLogin() {
  const username = q('login-user').value.trim();
  const password = q('login-pass').value;
  const errEl    = q('login-error');
  errEl.classList.add('hidden');

  try {
    const res = await fetch('/api/auth/login', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ username, password, codigo: q('login-code').value.trim() || undefined }),
    });
    const d = await res.json();
    if (!res.ok) {
      errEl.textContent = d.detail || 'Credenciales incorrectas';
      errEl.classList.remove('hidden');
      if (d.requiereCodigo) {
        // La contraseña es correcta: se conserva y solo falta el código.
        q('login-code').value = '';
        q('login-code').classList.remove('hidden');
        q('login-code').focus();
        return;
      }
      q('login-pass').value = '';
      q('login-pass').focus();
      return;
    }
    closeAllModals();
    q('logout-btn').classList.remove('hidden');
    q('settings-btn').classList.remove('hidden');
    boot();
  } catch (err) {
    errEl.textContent = err.message;
    errEl.classList.remove('hidden');
  }
}

async function doLogout() {
  await fetch('/api/auth/logout', { method: 'POST' });
  location.reload();
}

function openChangePassword() {
  q('cp-current').value = '';
  q('cp-new').value = '';
  q('cp-confirm').value = '';
  q('cp-error').classList.add('hidden');
  showModal('chpass-modal');
  setTimeout(() => q('cp-current').focus(), 50);
}

async function doChangePassword() {
  const current  = q('cp-current').value;
  const new_pass = q('cp-new').value;
  const confirm  = q('cp-confirm').value;
  const errEl    = q('cp-error');
  errEl.classList.add('hidden');

  try {
    const res = await fetch('/api/auth/change-password', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ current, new_password: new_pass, confirm }),
    });
    const d = await res.json();
    if (!res.ok) {
      errEl.textContent = d.detail || 'Error';
      errEl.classList.remove('hidden');
      return;
    }
    closeModal('chpass-modal');
    toast('Contraseña actualizada', 'success');
  } catch (err) {
    errEl.textContent = err.message;
    errEl.classList.remove('hidden');
  }
}

// ── Ajustes ────────────────────────────────────────────────────────────────
// Solo lectura de /api/ajustes (config.ini y .env) con las acciones que ya
// había sueltas por la cabecera. Cada sección es una función que devuelve las
// tarjetas, así añadir una es añadir una entrada a SETTINGS_SECTIONS.
const SETTINGS_KEY = 'dm-settings-section';
const settingsState = { data: null, section: null };

const ST_ICONS = {
  user: '<circle cx="12" cy="8" r="4"/><path d="M4 21a8 8 0 0 1 16 0"/>',
  lock: '<rect x="4" y="11" width="16" height="10" rx="2"/><path d="M8 11V7a4 4 0 0 1 8 0v4"/>',
  send: '<path d="M22 2 11 13"/><path d="M22 2 15 22l-4-9-9-4 20-7z"/>',
  bell: '<path d="M18 8A6 6 0 0 0 6 8c0 7-3 9-3 9h18s-3-2-3-9"/><path d="M13.73 21a2 2 0 0 1-3.46 0"/>',
  tag: '<path d="M20.6 13.4 13.4 20.6a2 2 0 0 1-2.8 0L3 13V3h10l7.6 7.6a2 2 0 0 1 0 2.8z"/><path d="M7.5 7.5h.01"/>',
  git: '<circle cx="6" cy="6" r="2.5"/><circle cx="6" cy="18" r="2.5"/><circle cx="18" cy="8" r="2.5"/><path d="M6 8.5v7M18 10.5c0 4-6 3-11 5.5"/>',
  server: '<rect x="2" y="3" width="20" height="8" rx="2"/><rect x="2" y="13" width="20" height="8" rx="2"/><path d="M6 7h.01M6 17h.01"/>',
  temp: '<path d="M14 14.76V3.5a2.5 2.5 0 0 0-5 0v11.26a4.5 4.5 0 1 0 5 0z"/>',
  trash: '<path d="M3 6h18M8 6V4h8v2M19 6l-1 14H6L5 6M10 11v5M14 11v5"/>',
  shield: '<path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/><path d="m9 12 2 2 4-4"/>',
  key: '<circle cx="7.5" cy="15.5" r="4.5"/><path d="m10.7 12.3 9.3-9.3M17 6l3 3M14 9l2 2"/>',
  pulse: '<path d="M22 12h-4l-3 9L9 3l-3 9H2"/>',
  plug: '<path d="M9 2v6M15 2v6M6 8h12v4a6 6 0 0 1-12 0V8zM12 18v4"/>',
};

const SETTINGS_SECTIONS = {
  cuenta: { title: 'Cuenta y seguridad', render: settingsAccount },
  https: { title: 'HTTPS', render: settingsHttps, load: loadHttps },
  avisos: { title: 'Avisos', render: settingsAlerts },
  actualizaciones: { title: 'Actualizaciones', render: settingsUpdates },
  servidor: { title: 'Servidor y limpieza', render: settingsServer },
};

const TELEGRAM_STATUS = {
  activo: ['ok', 'Listo.', 'Los avisos se envían por Telegram.'],
  sin_configurar: ['', 'Sin configurar.', 'Pon el token del bot y tu ID abajo y pulsa Guardar.'],
  incompleto: ['warn', 'Incompleto.', 'Falta el token o los IDs; sin los dos, Telegram no arranca.'],
  error: ['err', 'No arrancó.', 'El token y los IDs están, pero algún valor no es válido. El motivo exacto está en el log de la app.'],
};

// Origen de cada valor de Telegram: el .env manda sobre lo guardado en la web.
const TG_FROM_ENV = stPill('Desde .env');
const TG_ENV_HELP = 'Definido en el <code>.env</code>, que tiene prioridad. Para gestionarlo desde aquí, quítalo de ahí y reinicia.';

function savedSettingsSection() {
  try {
    const s = localStorage.getItem(SETTINGS_KEY);
    return s in SETTINGS_SECTIONS ? s : 'cuenta';
  } catch (_) { return 'cuenta'; }
}

async function openSettings() {
  showModal('settings-modal');
  showSettingsSection(settingsState.section || savedSettingsSection());
  await loadSettings();
  // El estado de la versión lo guarda el desplegable de la cabecera (upd);
  // se refresca para que la sección Actualizaciones no enseñe uno viejo.
  await refreshUpdate();
  renderSettings();
}

async function loadSettings() {
  const errEl = q('st-error');
  errEl.classList.add('hidden');
  try {
    const res = await fetch('/api/ajustes');
    if (!res.ok) throw new Error(await apiError(res));
    settingsState.data = await res.json();
  } catch (err) {
    errEl.textContent = `No se pudieron cargar los ajustes: ${err.message}`;
    errEl.classList.remove('hidden');
  }
  renderSettings();
}

function showSettingsSection(key) {
  settingsState.section = key;
  try { localStorage.setItem(SETTINGS_KEY, key); } catch (_) {}
  document.querySelectorAll('#settings-modal .st-nav-item').forEach(b => {
    const on = b.dataset.section === key;
    b.classList.toggle('active', on);
    if (on) b.setAttribute('aria-current', 'page'); else b.removeAttribute('aria-current');
  });
  q('st-heading').textContent = SETTINGS_SECTIONS[key].title;
  renderSettings();
  // Las secciones con datos propios (HTTPS) los piden al entrar: consultar a
  // Caddy en cada apertura de Ajustes retrasaría las demás.
  SETTINGS_SECTIONS[key].load?.();
}

function renderSettings() {
  const body = q('st-body');
  const d = settingsState.data;
  if (!d) { body.innerHTML = '<p class="st-loading">Cargando…</p>'; return; }
  body.innerHTML = SETTINGS_SECTIONS[settingsState.section].render(d).join('');
}

// ── Ajustes: piezas ────────────────────────────────────────────────────────
// Todo valor que viene del servidor pasa por esc(); los textos fijos no.
function stCard({ icon, title, desc, source, body }) {
  return `<section class="st-card">
    <div class="st-card-head">
      <span class="st-card-icon"><svg viewBox="0 0 24 24" aria-hidden="true">${ST_ICONS[icon]}</svg></span>
      <div><h3 class="st-card-title">${title}</h3>${desc ? `<p class="st-card-desc">${desc}</p>` : ''}</div>
      ${source ? `<span class="st-source">${source}</span>` : ''}
    </div>
    <div class="st-card-body">${body}</div>
  </section>`;
}

function stRow(title, sub, right = '') {
  return `<div class="st-row">
    <div class="st-row-main"><div class="st-row-title">${title}</div>${sub ? `<div class="st-row-sub">${sub}</div>` : ''}</div>
    ${right}
  </div>`;
}

function stValue(v) { return `<span class="st-row-value">${esc(v)}</span>`; }
function stList(rows) { return `<div class="st-list">${rows.join('')}</div>`; }
function stPill(text, level = '') { return `<span class="st-pill ${level}">${text}</span>`; }
function stYesNo(v) { return v ? 'sí' : 'no'; }

function stStep(n, done, title, sub, right = '') {
  const mark = `<span class="st-step ${done ? 'done' : ''}" aria-label="${done ? 'Hecho' : 'Pendiente'}">${done ? '&#x2713;' : n}</span>`;
  return `<div class="st-row">${mark}
    <div class="st-row-main"><div class="st-row-title">${title}</div><div class="st-row-sub">${sub}</div></div>
    ${right}
  </div>`;
}

// ── Ajustes: secciones ─────────────────────────────────────────────────────
function settingsAccount(d) {
  const c = d.cuenta;
  return [
    stCard({
      icon: 'user', title: 'Cuenta',
      desc: 'Administrador único de DockerManager. El usuario se elige en el primer arranque y no se puede cambiar desde aquí.',
      source: 'data/config.json',
      body: stList([
        stRow('Usuario', null, stValue(c.usuario || '—')),
        stRow('Contraseña', 'Se guarda como hash bcrypt. Al cambiarla se avisa por Telegram si la categoría «seguridad» está activa.',
          '<button type="button" onclick="openChangePassword()">Cambiar contraseña</button>'),
        stRow('Verificación en dos pasos', c.segundoFactor
          ? `${stPill('Activada', 'ok')} Quedan ${esc(c.codigosRecuperacion)} códigos de recuperación.`
          : `${stPill('Desactivada', 'warn')} Pide además un código del móvil al entrar. Recomendada: quien entra aquí controla todo el servidor.`,
          `<button type="button" onclick="openTwoFactor(${!c.segundoFactor})">${c.segundoFactor ? 'Desactivar' : 'Activar'}</button>`),
      ]),
    }),
    stCard({
      icon: 'lock', title: 'Sesión y acceso',
      desc: 'Duración de la sesión y bloqueo por intentos fallidos de login.',
      source: 'config.ini › [security]',
      body: stList([
        stRow('Duración de la sesión', 'Pasado este tiempo hay que volver a entrar.', stValue(`${c.sesionDias} días`)),
        stRow('Intentos antes de bloquear', 'Logins fallidos seguidos desde la misma IP.', stValue(c.intentosMaximos)),
        stRow('Tiempo de bloqueo', null, stValue(`${c.bloqueoMinutos} min`)),
        stRow('Coste bcrypt', 'Solo afecta a las contraseñas que se guarden a partir de ahora.', stValue(c.costeBcrypt)),
      ]),
    }),
  ];
}

// ── Ajustes: verificación en dos pasos ─────────────────────────────────────
function openTwoFactor(enable) {
  q('tf-body').innerHTML = `
    <p class="modal-hint">${enable ? 'Necesitas una aplicación de verificación en el móvil: Google Authenticator, Aegis, 1Password, Bitwarden...'
    : 'A partir de ahora se entrará solo con la contraseña.'}</p>
    <input id="tf-pass" type="password" class="form-input" placeholder="Tu contraseña" aria-label="Tu contraseña" autocomplete="current-password" />
    ${enable ? '' : '<input id="tf-code" class="form-input" placeholder="Código actual o de recuperación" aria-label="Código" autocomplete="one-time-code" />'}
    <div id="tf-error" class="login-error hidden"></div>
    <button class="${enable ? 'btn-green' : 'btn-red'}" onclick="${enable ? 'beginTwoFactor()' : 'disableTwoFactor()'}">${enable ? 'Continuar' : 'Desactivar'}</button>`;
  showModal('twofa-modal');
  q('tf-pass').focus();
}

function submitTwoFactor(event) {
  if (event.key === 'Enter' && event.target.matches('input')) q('tf-body').querySelector('button').click();
}

// Vacía la ventana: el secreto y los códigos no deben quedarse en la página.
function closeTwoFactor() {
  closeModal('twofa-modal');
  q('tf-body').innerHTML = '';
}

async function twoFactorRequest(step, body) {
  q('tf-error').classList.add('hidden');
  try {
    const res = await fetch(`/api/auth/2fa/${step}`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
    });
    if (!res.ok) throw new Error(await apiError(res));
    return await res.json();
  } catch (err) {
    q('tf-error').textContent = err.message;
    q('tf-error').classList.remove('hidden');
    return null;
  }
}

async function beginTwoFactor() {
  const d = await twoFactorRequest('iniciar', { password: q('tf-pass').value });
  if (!d) return;
  q('tf-body').innerHTML = `
    <p class="modal-hint">1. Escanea este código con la aplicación, o escribe la clave a mano.</p>
    <img class="tf-qr" src="${esc(d.qr)}" alt="Código QR para la aplicación de verificación" />
    <code class="tf-secret">${esc(d.secreto.match(/.{1,4}/g).join(' '))}</code>
    <p class="modal-hint">2. Escribe el código de 6 cifras que te enseña.</p>
    <input id="tf-code" class="form-input" inputmode="numeric" placeholder="123456" aria-label="Código de 6 cifras" autocomplete="one-time-code" />
    <div id="tf-error" class="login-error hidden"></div>
    <button class="btn-green" onclick="confirmTwoFactor()">Activar</button>`;
  q('tf-code').focus();
}

async function confirmTwoFactor() {
  const d = await twoFactorRequest('confirmar', { codigo: q('tf-code').value });
  if (!d) return;
  q('tf-body').innerHTML = `
    <p><b>Activada.</b> Guarda estos códigos de recuperación fuera del móvil: cada uno sirve una vez para entrar si lo pierdes. No se volverán a mostrar.</p>
    <pre class="tf-codes">${esc(d.codigosRecuperacion.join('\n'))}</pre>
    <button class="btn-green" onclick="closeTwoFactor()">Ya los he guardado</button>`;
  loadSettings();
}

async function disableTwoFactor() {
  if (!await twoFactorRequest('desactivar', { password: q('tf-pass').value, codigo: q('tf-code').value })) return;
  closeTwoFactor();
  toast('Verificación en dos pasos desactivada', 'success');
  loadSettings();
}

// ── Ajustes: HTTPS ─────────────────────────────────────────────────────────
// El TLS lo termina el Caddy propio (tls.py); aquí solo se piden las acciones.
// El puerto HTTP sigue siempre en claro: es el acceso de rescate.
const httpsState = { data: null, error: null, busy: false, check: null, diag: null };

async function loadHttps() {
  try {
    const res = await fetch('/api/ajustes/https');
    if (!res.ok) throw new Error(await apiError(res));
    httpsState.data = await res.json();
    httpsState.error = null;
  } catch (err) {
    httpsState.error = err.message;
  }
  if (settingsState.section === 'https') renderSettings();
}

function settingsHttps() {
  if (httpsState.error) return [`<div class="st-help err">No se pudo leer el estado del HTTPS: ${esc(httpsState.error)}</div>`];
  const h = httpsState.data;
  if (!h) return ['<p class="st-loading">Consultando el proxy…</p>'];
  return [httpsStatusCard(h), ...(h.gestionado && !h.bloqueadoPorEnv ? [httpsStepsCard(h)] : []),
    httpsDiagCard(h), httpsPortsCard(h)];
}

function httpsStatusCard(h) {
  let level = '', label = 'Desactivado.', text = 'La contraseña y la sesión viajan en claro por la red.';
  if (h.activado) { level = 'ok'; label = 'Activo.'; text = `Cifrado en <code>${esc(h.origenPrueba)}</code>.`; }
  else if (h.hayCertificado) { level = 'warn'; label = 'Certificado emitido, sin activar.'; text = 'Instala la CA y comprueba cada aparato antes de activar.'; }

  const alerts = [];
  if (!h.gestionado) {
    alerts.push('DockerManager no se ha levantado con Docker, así que no tiene Caddy delante y el HTTPS no se gestiona desde aquí. Levántalo con <code>./docker-up.sh</code>, o pon delante tu propio proxy con TLS y añádelo a <code>[security] trusted_proxies</code>.');
  } else if (!h.proxyDisponible) {
    alerts.push('El proxy Caddy no responde. En el servidor: <code>docker compose ps</code> y <code>docker compose logs caddy</code>. La app sigue funcionando, pero no se puede cambiar el HTTPS.');
  }
  if (h.bloqueadoPorEnv) {
    alerts.push('<code>HTTPS_ENABLED=false</code> en <code>.env</code> fuerza el servidor a HTTP. Quítalo y ejecuta <code>./docker-up.sh</code> para volver a gestionar el HTTPS.');
  }
  if (h.nombres.length && h.cubreHostActual === false) {
    alerts.push(`El certificado no cubre <b>${esc(h.hostActual)}</b>, la dirección por la que has entrado: el navegador avisará por ella aunque la CA esté instalada. Reemítelo desde aquí (misma CA, no hay que reinstalar nada).`);
  }
  if (h.puertosPendientes) {
    alerts.push(`Hay puertos elegidos (HTTP ${esc(h.puertoHttpPedido)}, HTTPS ${esc(h.puertoHttpsPedido)}) que Docker todavía no publica. Ejecuta <code>./docker-up.sh</code> en el servidor.`);
  }

  return stCard({
    icon: 'shield', title: 'Estado',
    desc: `El cifrado lo pone el Caddy propio de DockerManager con su autoridad certificadora interna: se instala una vez en cada aparato y Caddy renueva el certificado solo. El puerto HTTP (${esc(h.puertoHttp)}) sigue siempre en claro, como acceso de rescate.`,
    source: 'data/tls/estado.json',
    body: `
      <div class="st-status"><span class="st-dot ${level}"></span><span><b>${label}</b> ${text}</span></div>
      ${alerts.map(a => `<div class="st-help err">${a}</div>`).join('')}
      ${stList([
        stRow('Conexión actual', null, h.httpsEnUso ? stPill('Cifrada (https)', 'ok') : stPill('Sin cifrar (http)', 'warn')),
        stRow('Puertos publicados', null, stValue(`HTTP ${h.puertoHttp} · HTTPS ${h.puertoHttps}`)),
        ...(h.nombres.length ? [stRow('Direcciones que cubre', 'Más localhost, que va siempre.', stValue(h.nombres.join(', ')))] : []),
        ...(h.huellaCa ? [stRow('Huella de la CA (SHA-256)', 'Compárala con la que enseña el aparato al instalarla.',
          `<code class="st-fingerprint">${esc(h.huellaCa)}</code>`)] : []),
      ])}`,
  });
}

function httpsStepsCard(h) {
  const busy = httpsState.busy || !h.proxyDisponible ? 'disabled' : '';
  const caUrl = `${location.protocol}//${location.host}/ca.crt`;
  const check = httpsState.check;
  const checkLine = !check ? ''
    : check.state === 'running' ? '<div class="st-help">Comprobando la conexión cifrada…</div>'
    : `<div class="st-help ${check.ok ? 'ok' : 'err'}">${esc(check.text)}
        ${check.ok ? '' : ` <a href="${esc(h.origenPrueba)}/" target="_blank" rel="noopener noreferrer">Abre la dirección en una pestaña</a> para ver qué dice el navegador. Si no carga, revisa el firewall: <code>sudo ufw allow ${esc(h.puertoHttps)}/tcp</code>.`}</div>`;

  const issueSub = h.activado
    ? 'Con el HTTPS activo se reemite al momento con la misma CA: úsalo si cambia la IP del servidor.'
    : `Cubre las direcciones de este servidor, incluida la que estás usando ahora. No enciende nada: el puerto ${esc(h.puertoHttps)} sirve solo una página de prueba hasta que actives el HTTPS.`;
  const installSub = h.caDisponible
    ? `Es la parte <b>pública</b> de la autoridad. Desde el móvil abre <code>${esc(caUrl)}</code> (sin iniciar sesión).
      <details class="st-details"><summary>Cómo instalarla en cada sistema</summary>
        <p><b>Windows:</b> doble clic &rarr; Instalar certificado &rarr; <b>Equipo local</b> &rarr; «Entidades de certificación raíz de confianza». Firefox usa su propio almacén: Ajustes &rarr; Privacidad y seguridad &rarr; Certificados &rarr; Importar.</p>
        <p><b>Android:</b> Ajustes &rarr; Seguridad &rarr; Cifrado y credenciales &rarr; Instalar un certificado &rarr; Certificado de CA. El aviso de «red supervisada» es el normal con una CA propia.</p>
        <p><b>iPhone y iPad:</b> ábrelo en Safari, acepta el perfil y ve a Ajustes &rarr; Perfil descargado &rarr; Instalar. Después, el paso que casi todos se saltan: Ajustes &rarr; General &rarr; Información &rarr; Ajustes de confianza de certificados, y activa «Caddy Local Authority».</p>
        <p><b>macOS:</b> doble clic &rarr; Acceso a Llaveros &rarr; el certificado &rarr; Obtener información &rarr; Confianza &rarr; Confiar siempre.</p>
        <p><b>Debian/Ubuntu:</b> <code>sudo cp ${esc(h.nombreCa)} /usr/local/share/ca-certificates/ &amp;&amp; sudo update-ca-certificates</code></p>
      </details>`
    : 'Aparece al emitir el certificado.';
  const toggle = h.activado
    ? stStep(4, true, 'HTTPS activo', `La CA se conserva en el volumen de Caddy: al reactivarlo no hay que reinstalarla.`,
        `<button type="button" class="st-btn-danger" onclick="httpsAction('desactivar')" ${busy}>Desactivar</button>`)
    : stStep(4, false, 'Activar el HTTPS', `Se aplica al momento, sin reiniciar nada. Después entra por <code>${esc(h.origenPrueba)}</code>.`,
        `<button type="button" class="btn-accent" onclick="httpsAction('activar')" ${busy || (h.hayCertificado ? '' : 'disabled')}>Activar</button>`);

  return stCard({
    icon: 'key', title: h.activado ? 'Certificado' : 'Activar HTTPS',
    desc: 'Emitir y encender van por separado: así se comprueba cada aparato antes de que dependa del certificado.',
    body: `${stList([
      stStep(1, h.hayCertificado, h.activado ? 'Reemitir el certificado' : 'Emitir el certificado', issueSub,
        `<button type="button" onclick="httpsAction('emitir')" ${busy}>${h.hayCertificado ? 'Reemitir' : 'Emitir'}</button>`),
      stStep(2, false, 'Instalar la CA en cada aparato', installSub,
        h.caDisponible ? `<a class="st-btn-link" href="/ca.crt">Descargar CA</a>` : ''),
      stStep(3, check?.ok === true, 'Comprobar este aparato',
        `Solo el propio aparato sabe si se fía del certificado: abre una conexión cifrada a <code>${esc(h.origenPrueba)}</code> desde este navegador.`,
        `<button type="button" onclick="httpsCheckDevice()" ${busy || (h.hayCertificado ? '' : 'disabled')}>Comprobar</button>`),
      toggle,
    ])}${checkLine}`,
  });
}

const DIAG_LEVEL = { ok: 'ok', aviso: 'warn', error: 'err', omitido: '' };

function httpsDiagCard() {
  const d = httpsState.diag;
  let body = '';
  if (d === 'running') body = '<p class="st-loading">Comprobando…</p>';
  else if (d && d.error) body = `<div class="st-help err">${esc(d.error)}</div>`;
  else if (d) {
    body = `<div class="st-status"><span class="st-dot ${d.ok ? 'ok' : 'err'}"></span><span><b>${d.ok ? 'Todo correcto.' : 'Hay algo que corregir:'}</b> ${d.ok ? '' : 'el primer paso en rojo dice qué.'}</span></div>
      ${stList(d.pasos.map(p => stRow(esc(p.titulo), esc(p.detalle), stPill(esc(p.estado), DIAG_LEVEL[p.estado] || ''))))}
      ${d.nombres.length ? stList(d.nombres.map(n => stRow(`<code>${esc(n.nombre)}</code>`,
        n.ok ? `Renueva en ${esc(n.horas)} h (${esc(n.caduca)} UTC)` : esc(n.error), stPill(n.ok ? 'ok' : 'error', n.ok ? 'ok' : 'err')))) : ''}`;
  }
  return stCard({
    icon: 'pulse', title: 'Diagnóstico',
    desc: 'Desde el servidor, paso a paso: que Caddy responde, que la CA existe, que el certificado valida nombre a nombre con un handshake real y que el puerto HTTPS lleva a esta aplicación.',
    body: `${body}<div class="st-actions"><button type="button" onclick="httpsDiagnose()" ${d === 'running' ? 'disabled' : ''}>Ejecutar diagnóstico</button></div>`,
  });
}

function httpsPortsCard(h) {
  const input = (id, value, label) => `<input id="${id}" class="form-input st-num" type="number" min="1024" max="65535" step="1" value="${esc(value)}" aria-label="${label}">`;
  return stCard({
    icon: 'plug', title: 'Puertos',
    desc: 'Docker solo abre puertos al crear los contenedores: se aplican al ejecutar <code>./docker-up.sh</code> en el servidor. Con el HTTPS activo su puerto no se cambia, porque los aparatos ya apuntan a él.',
    source: h.puertosPendientes ? 'Pendiente de docker-up.sh' : 'config.ini › [server]',
    body: `${stList([
      stRow('Puerto HTTP', 'Siempre en claro.', input('st-https-phttp', h.puertoHttpPedido, 'Puerto HTTP')),
      stRow('Puerto HTTPS', null, input('st-https-phttps', h.puertoHttpsPedido, 'Puerto HTTPS')),
    ])}
    <div class="st-actions"><button type="button" class="btn-accent" onclick="httpsSavePorts()" ${h.gestionado ? '' : 'disabled'}>Guardar puertos</button></div>`,
  });
}

async function httpsRequest(url, options, what) {
  httpsState.busy = true;
  renderSettings();
  try {
    const res = await fetch(url, options);
    if (!res.ok) throw new Error(await apiError(res));
    return await res.json();
  } catch (err) {
    toast(`HTTPS: ${err.message}`, 'error');
    return null;
  } finally {
    httpsState.busy = false;
    await loadHttps();
  }
}

const HTTPS_CONFIRM = {
  desactivar: '¿Desactivar el HTTPS? El puerto HTTPS dejará de servir la aplicación. La CA se conserva.',
};

async function httpsAction(action) {
  if (HTTPS_CONFIRM[action] && !confirm(HTTPS_CONFIRM[action])) return;
  const r = await httpsRequest(`/api/ajustes/https/${action}`, { method: 'POST' });
  if (!r) return;
  if (action === 'emitir') {
    toast(r.activo ? 'Certificado reemitido con la misma CA: no hay que reinstalar nada'
      : 'Certificado emitido. Instala la CA y comprueba cada aparato antes de activar', 'success');
    httpsState.check = null;
  } else if (action === 'activar') {
    toast(`HTTPS activo en ${r.origen}. El puerto HTTP sigue en claro como acceso de rescate`, 'success');
  } else {
    toast('HTTPS desactivado. La CA se conserva', 'success');
  }
}

async function httpsCheckDevice() {
  const r = await httpsRequest('/api/ajustes/https/comprobar', { method: 'POST' });
  if (!r) return;
  httpsState.check = { state: 'running' };
  renderSettings();
  // Sin tope, un puerto filtrado por un firewall dejaría el «comprobando» para
  // siempre. no-cors: basta con saber si el handshake TLS se completa.
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), 8000);
  try {
    await fetch(r.url, { mode: 'no-cors', cache: 'no-store', signal: ctrl.signal });
    httpsState.check = { ok: true, text: 'Este aparato se fía del certificado: la conexión cifrada se ha completado sin avisos.' };
  } catch (_) {
    httpsState.check = { ok: false, text: 'Este aparato todavía no se fía del certificado, o el puerto HTTPS no llega. Instala la CA y vuelve a comprobar.' };
  } finally {
    clearTimeout(timer);
  }
  renderSettings();
}

async function httpsDiagnose() {
  httpsState.diag = 'running';
  renderSettings();
  try {
    const res = await fetch('/api/ajustes/https/diagnostico');
    if (!res.ok) throw new Error(await apiError(res));
    httpsState.diag = await res.json();
  } catch (err) {
    httpsState.diag = { error: err.message };
  }
  renderSettings();
}

async function httpsSavePorts() {
  const body = { puertoHttp: Number(q('st-https-phttp').value), puertoHttps: Number(q('st-https-phttps').value) };
  const r = await httpsRequest('/api/ajustes/https/puertos', {
    method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  });
  if (!r) return;
  toast(r.pendientes ? `Puertos guardados (HTTP ${r.puertoHttp}, HTTPS ${r.puertoHttps}). Se aplican al ejecutar ./docker-up.sh`
    : 'Puertos guardados: son los que ya están publicados', r.pendientes ? 'info' : 'success');
}

function settingsAlerts(d) {
  const t = d.telegram;
  const [level, label, text] = TELEGRAM_STATUS[t.estado] || ['', esc(t.estado), ''];
  const active = t.estado === 'activo';
  const tokenFromEnv = t.origenToken === 'env';
  const idsFromEnv = t.origenIds === 'env';
  const botLink = t.bot
    ? `<a href="https://t.me/${encodeURIComponent(t.bot)}" target="_blank" rel="noopener noreferrer">@${esc(t.bot)}</a>` : '';

  // Token: nunca llega al navegador. Si ya hay uno guardado, el campo solo
  // aparece al pulsar «Reemplazar»; vacío al guardar = se conserva el actual.
  let tokenSub, tokenRight = '';
  if (tokenFromEnv) {
    tokenSub = TG_ENV_HELP;
    tokenRight = TG_FROM_ENV;
  } else if (t.tokenConfigurado && !settingsState.tgReplaceToken) {
    tokenSub = `${stPill('Configurado', 'ok')} ${botLink ? `Bot ${botLink}.` : ''} El valor no se muestra nunca aquí.`;
    tokenRight = '<button type="button" onclick="settingsReplaceToken()">Reemplazar</button>';
  } else {
    tokenSub = 'Crea un bot con <a href="https://t.me/BotFather" target="_blank" rel="noopener noreferrer">@BotFather</a> (<code>/newbot</code>) y pega aquí el token. Se comprueba con Telegram antes de guardarlo.';
    tokenRight = `<input id="st-tg-token" class="form-input st-input" type="password" autocomplete="off" spellcheck="false"
      placeholder="123456789:AA…" aria-label="Token del bot">`;
  }

  const idsList = t.ids.length ? `Reciben avisos y pueden controlar los contenedores: ${t.ids.map(i => `<code>${esc(i)}</code>`).join(', ')}.` : '';
  const idsSub = t.errorIds ? `<span class="st-pill err">${esc(t.errorIds)}</span>`
    : idsFromEnv ? `${TG_ENV_HELP} ${idsList}`
    : 'Separados por comas. Consigue tu ID con <a href="https://t.me/userinfobot" target="_blank" rel="noopener noreferrer">@userinfobot</a>. Cualquier otro que escriba al bot se ignora.';
  const idsRight = idsFromEnv ? TG_FROM_ENV
    : `<input id="st-tg-ids" class="form-input st-input" type="text" inputmode="numeric" autocomplete="off" spellcheck="false"
        placeholder="123456789, 987654321" value="${esc(t.ids.join(', '))}" aria-label="IDs autorizados">`;

  const editable = !tokenFromEnv || !idsFromEnv;
  const connection = stCard({
    icon: 'send', title: 'Telegram',
    desc: 'Bot para recibir avisos en el móvil y gestionar los contenedores: escríbele «Dockers» para ver su estado y sus logs, encenderlos, apagarlos o reiniciarlos. Qué avisos llegan se elige en la tarjeta de al lado.',
    source: tokenFromEnv && idsFromEnv ? '.env' : 'data/telegram-config.json',
    body: `
      <div class="st-status"><span class="st-dot ${level}"></span><span><b>${label}</b> ${text}</span></div>
      ${stList([
        stStep(1, t.tokenConfigurado, 'Token del bot', tokenSub, tokenRight),
        stStep(2, t.ids.length > 0, 'IDs autorizados', idsSub, idsRight),
        stStep(3, false, 'Abrir el chat con el bot',
          `Abre el chat con ${botLink || 'tu bot'} y pulsa <b>Iniciar</b>. Un bot no puede escribir primero a nadie: sin este paso los avisos no llegan. Si otra persona le escribe, lo ignora.`),
        stStep(4, false, 'Comprobar', 'Manda un mensaje de prueba a los IDs autorizados, sin depender de las categorías activas.',
          `<button id="st-tg-test" type="button" onclick="sendTelegramTest()" ${active ? '' : 'disabled'}>Enviar prueba</button>`),
      ])}
      ${editable || t.guardadoWeb ? `<div class="st-actions">
        ${editable ? '<button id="st-tg-save" type="button" class="btn-accent" onclick="saveTelegramConnection()">Guardar y aplicar</button>' : ''}
        ${settingsState.tgReplaceToken ? '<button type="button" onclick="settingsReplaceToken(false)">Cancelar</button>' : ''}
        ${t.guardadoWeb ? '<button type="button" onclick="resetTelegramConfig()">Borrar configuración guardada</button>' : ''}
      </div>` : ''}`,
  });

  const r = t.rangos || {};
  const num = (id, key, value) => {
    const [min, max] = r[key] || [];
    return `<input id="${id}" class="form-input st-num" type="number" step="1" min="${esc(min)}" max="${esc(max)}" value="${esc(value)}">`;
  };
  const categories = stCard({
    icon: 'bell', title: 'Qué se avisa',
    desc: 'Categorías activas y umbrales de los avisos. Lo que guardes aquí tiene prioridad sobre config.ini.',
    source: t.guardadoWeb ? 'data/telegram-config.json' : 'config.ini › [telegram]',
    body: `
      ${t.errorCategorias ? `<div class="st-help err">${esc(t.errorCategorias)}</div>` : ''}
      ${stList(t.categorias.map(c => stRow(esc(c.id), esc(c.descripcion),
        `<input class="st-check" type="checkbox" data-tg-cat="${esc(c.id)}" ${c.activa ? 'checked' : ''} aria-label="Avisar de ${esc(c.id)}">`)))}
      ${stList([
        stRow('Disco lleno', 'Porcentaje de uso a partir del que se avisa.',
          `<span class="st-inline">${num('st-tg-disco', 'discoAvisoPct', t.discoAvisoPct)} %</span>`),
        stRow('Consumo de un contenedor', 'Memoria: % de su límite, o de la RAM del servidor si no tiene. CPU: 100 es un núcleo. 0 = no avisar.',
          `<span class="st-inline">RAM ${num('st-tg-ram', 'consumoMemoriaPct', t.consumoMemoriaPct)} % CPU ${num('st-tg-cpu', 'consumoCpuPct', t.consumoCpuPct)} %
           durante ${num('st-tg-consumo-min', 'consumoMinutos', t.consumoMinutos)} min</span>`),
        stRow('Bucle de reinicios', 'Caídas de un mismo contenedor dentro de la ventana.',
          `<span class="st-inline">${num('st-tg-reinicios', 'reiniciosBucle', t.reiniciosBucle)} en
           ${num('st-tg-ventana', 'ventanaBucleMinutos', t.ventanaBucleMinutos)} min</span>`),
        stRow('Comprobación de recursos', 'Cada cuánto se miran temperatura, disco, versión nueva y errores en los logs.',
          `<span class="st-inline">${num('st-tg-intervalo', 'intervaloSegundos', t.intervaloSegundos)} s</span>`),
        stRow('Timeout de la API', null,
          `<span class="st-inline">${num('st-tg-timeout', 'timeoutSegundos', t.timeoutSegundos)} s</span>`),
      ])}
      <div class="st-actions">
        <button id="st-tg-alerts-save" type="button" class="btn-accent" onclick="saveTelegramAlerts()">Guardar y aplicar</button>
      </div>`,
  });
  return [connection, categories];
}

function settingsUpdates(d) {
  const a = d.actualizacion;
  const u = upd.last;
  let tag = stPill('Sin comprobar');
  if (!a.comprobar) tag = stPill('Comprobación desactivada');
  else if (upd.hasNew === true) tag = stPill('Hay actualización', 'warn');
  else if (upd.hasNew === false) tag = stPill('Al día', 'ok');

  const watcher = !u ? stValue('—')
    : u.vigilanteVisto ? stPill('Activo', 'ok') : stPill('No da señales', 'err');

  return [
    stCard({
      icon: 'tag', title: 'Versión',
      desc: 'La app solo comprueba y deja la petición; quien actualiza es el vigilante instalado en el host.',
      body: `
        ${stList([
          stRow('Instalada', null, stValue(d.version)),
          stRow('Publicada', 'Última release en GitHub.', `${tag} ${stValue(upd.published || '—')}`),
          stRow('Vigilante del host', u && !u.vigilanteVisto
            ? 'Instálalo una vez con <code>sudo ./tools/actualizador/instalar-vigilante.sh</code>.' : null, watcher),
        ])}
        <div class="st-actions">
          <button id="st-upd-check" type="button" onclick="settingsCheckUpdate()" ${a.comprobar ? '' : 'disabled'}>Comprobar ahora</button>
          <button type="button" class="btn-accent" onclick="requestUpdate()">Actualizar…</button>
        </div>`,
    }),
    stCard({
      icon: 'git', title: 'Origen',
      desc: 'De dónde se lee la versión publicada.',
      source: 'config.ini › [actualizacion]',
      body: stList([
        stRow('Comprobar versiones', null, stValue(stYesNo(a.comprobar))),
        stRow('Repositorio', null, stValue(a.repositorio)),
        stRow('Rama', 'Solo se usa si el repositorio no tiene releases.', stValue(a.rama)),
        stRow('Caché de la respuesta', '«Comprobar ahora» se la salta.', stValue(`${a.cacheHoras} h`)),
        stRow('Timeout', null, stValue(`${a.timeoutSegundos} s`)),
      ]),
    }),
  ];
}

function settingsServer(d) {
  const s = d.servidor, l = d.limpieza;
  const exposed = s.bindHost === '0.0.0.0';
  return [
    stCard({
      icon: 'server', title: 'Servidor web',
      desc: 'Dónde escucha DockerManager. Las variables PORT y HOST del entorno tienen prioridad sobre config.ini.',
      source: 'config.ini › [server]',
      body: stList([
        stRow('Puerto', null, stValue(s.puerto)),
        stRow('Dirección', exposed ? 'Accesible desde cualquier interfaz de red.' : null, stValue(s.bindHost)),
      ]),
    }),
    stCard({
      icon: 'temp', title: 'Panel Servidor',
      desc: 'Umbrales de color de la temperatura cuando el sensor no publica los suyos. La crítica también dispara el aviso de recursos.',
      source: 'config.ini › [servidor]',
      body: stList([
        stRow('Temperatura de aviso', null, stValue(`${s.temperaturaAviso} °C`)),
        stRow('Temperatura crítica', null, stValue(`${s.temperaturaCritica} °C`)),
        stRow('Ruta medida como disco', null, stValue(s.rutaDisco)),
      ]),
    }),
    stCard({
      icon: 'trash', title: 'Limpieza',
      desc: 'Imágenes y volúmenes que no usa ningún contenedor, ni siquiera uno parado.',
      source: 'config.ini › [limpieza]',
      body: `
        ${stList([
          stRow('Antigüedad propuesta', 'Valor inicial de la ventana «Limpiar». 0 = cualquier antigüedad.', stValue(`${l.diasPorDefecto} días`)),
          stRow('Antigüedad máxima', null, stValue(`${l.diasMaximos} días`)),
        ])}
        <div class="st-actions"><button type="button" onclick="settingsOpenCleanup()">Abrir Limpiar</button></div>`,
    }),
  ];
}

// ── Ajustes: acciones ──────────────────────────────────────────────────────
async function sendTelegramTest() {
  const btn = q('st-tg-test');
  btn.disabled = true;
  try {
    const res = await fetch('/api/ajustes/telegram/prueba', { method: 'POST' });
    if (!res.ok) throw new Error(await apiError(res));
    toast('Prueba enviada: debería llegar en unos segundos', 'success');
  } catch (err) {
    toast(`Telegram: ${err.message}`, 'error');
  } finally {
    btn.disabled = false;
  }
}

function settingsReplaceToken(on = true) {
  settingsState.tgReplaceToken = on;
  renderSettings();
  if (on) q('st-tg-token')?.focus();
}

async function putTelegramSettings(body, btn) {
  if (btn) btn.disabled = true;
  try {
    const res = await fetch('/api/ajustes/telegram', {
      method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
    });
    if (!res.ok) throw new Error(await apiError(res));
    const r = await res.json();
    settingsState.tgReplaceToken = false;
    toast(r.activo ? 'Telegram guardado y aplicado' : 'Guardado. Telegram sigue inactivo: falta el token o los IDs', r.activo ? 'success' : 'info');
    await loadSettings();
  } catch (err) {
    toast(`Telegram: ${err.message}`, 'error');
    if (btn) btn.disabled = false;
  }
}

function saveTelegramConnection() {
  const body = {};
  const token = q('st-tg-token')?.value.trim();
  if (token) body.token = token;
  const ids = q('st-tg-ids');
  if (ids) body.ids = ids.value.trim();
  if (!Object.keys(body).length) { toast('No hay nada que guardar', 'info'); return; }
  putTelegramSettings(body, q('st-tg-save'));
}

function saveTelegramAlerts() {
  const body = {
    categorias: [...document.querySelectorAll('#st-body [data-tg-cat]')].filter(c => c.checked).map(c => c.dataset.tgCat),
  };
  const fields = {
    discoAvisoPct: 'st-tg-disco', reiniciosBucle: 'st-tg-reinicios', ventanaBucleMinutos: 'st-tg-ventana',
    intervaloSegundos: 'st-tg-intervalo', timeoutSegundos: 'st-tg-timeout',
    consumoMemoriaPct: 'st-tg-ram', consumoCpuPct: 'st-tg-cpu', consumoMinutos: 'st-tg-consumo-min',
  };
  for (const [key, id] of Object.entries(fields)) {
    const value = Number(q(id).value);
    if (!Number.isInteger(value)) { toast('Los umbrales deben ser números enteros', 'error'); q(id).focus(); return; }
    body[key] = value;
  }
  putTelegramSettings(body, q('st-tg-alerts-save'));
}

async function resetTelegramConfig() {
  if (!confirm('¿Borrar la configuración de Telegram guardada desde la web? Volverán a aplicarse el .env y config.ini.')) return;
  try {
    const res = await fetch('/api/ajustes/telegram', { method: 'DELETE' });
    if (!res.ok) throw new Error(await apiError(res));
    settingsState.tgReplaceToken = false;
    toast('Configuración de Telegram borrada', 'success');
    await loadSettings();
  } catch (err) {
    toast(`Telegram: ${err.message}`, 'error');
  }
}

async function settingsCheckUpdate() {
  q('st-upd-check').disabled = true;
  await checkUpdate();
  renderSettings();
}

function settingsOpenCleanup() {
  closeModal('settings-modal');
  location.hash = '#/limpieza';
}

// ── Notifications ──────────────────────────────────────────────────────────
function requestNotifPermission() {
  if ('Notification' in window && Notification.permission === 'default') {
    Notification.requestPermission();
  }
}

function checkContainerAlerts(list) {
  list.forEach(c => {
    const prev = prevContainerStates[c.id];
    // Preparar una copia pausa contenedores a propósito: no es una caída.
    const copying = c.status === 'paused' && copyBusy();
    if (prev === 'running' && c.status !== 'running' && hasFault(c) && !copying) {
      fireNotif(`Contenedor caído: ${c.name}`, `Estado: ${STATUS_LABELS[c.status] || c.status}`);
    }
  });
  prevContainerStates = Object.fromEntries(list.map(c => [c.id, c.status]));
}

function fireNotif(title, body) {
  if (Notification.permission === 'granted') {
    new Notification(title, { body, icon: '/favicon.svg' });
  }
}

// ── Data loading ───────────────────────────────────────────────────────────
async function apiError(res) {
  try { const b = await res.json(); return b.detail || `HTTP ${res.status}`; }
  catch (_) { return `HTTP ${res.status}`; }
}

function loadCollapsed() {
  try { return JSON.parse(localStorage.getItem('dm-collapsed') || '{}'); } catch (_) { return {}; }
}

function toggleGroup(key) {
  collapsed[key] = !collapsed[key];
  try { localStorage.setItem('dm-collapsed', JSON.stringify(collapsed)); } catch (_) {}
  renderContainers(data.containers);
  renderImages(data.images);
  renderVolumes(data.volumes);
}
async function loadAll() {
  await Promise.all([loadContainers(), loadImages(), loadVolumes(), loadNetworks()]);
}

async function loadContainers() {
  try {
    const res = await fetch('/api/containers');
    if (!res.ok) throw new Error(await apiError(res));
    const list = await res.json();
    checkContainerAlerts(list);
    renderContainers(list);
    // Los grupos de imágenes y volúmenes dependen de los contenedores
    if (data.images.length) renderImages(data.images);
    if (data.volumes.length) renderVolumes(data.volumes);
    renderSummary();
    setDockerStatus(true);
    data.error = '';
    data.loaded = true;
    renderHome();
  } catch (err) {
    setDockerStatus(false);
    data.error = err.message;
    renderHome();
    q('containers-body').innerHTML =
      `<tr><td colspan="7" class="empty" style="color:var(--red)">Error: ${esc(err.message)}</td></tr>`;
  }
}

async function loadImages() {
  try {
    const res = await fetch('/api/images');
    if (!res.ok) throw new Error(await apiError(res));
    renderImages(await res.json());
    renderSummary();
  } catch (err) {
    q('images-body').innerHTML =
      `<tr><td colspan="6" class="empty" style="color:var(--red)">${esc(err.message)}</td></tr>`;
  }
}

async function loadVolumes() {
  try {
    const res = await fetch('/api/volumes');
    if (!res.ok) throw new Error(await apiError(res));
    renderVolumes(await res.json());
    renderSummary();
  } catch (err) {
    q('volumes-body').innerHTML =
      `<tr><td colspan="6" class="empty" style="color:var(--red)">${esc(err.message)}</td></tr>`;
  }
}

async function loadNetworks() {
  try {
    const res = await fetch('/api/networks');
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    renderNetworks(await res.json());
    renderSummary();
  } catch (err) {
    q('networks-body').innerHTML =
      `<tr><td colspan="6" class="empty" style="color:var(--red)">${esc(err.message)}</td></tr>`;
  }
}

async function loadHostStats() {
  try {
    const res = await fetch('/api/system/host');
    if (!res.ok) return;
    const d = await res.json();
    data.host = d;
    renderHome();
    q('host-stats-bar').innerHTML =
      `<span class="hstat">CPU <b>${d.cpu_pct.toFixed(1)}%</b></span>` +
      `<span class="hstat">RAM <b>${d.mem_pct.toFixed(1)}%</b> <small>${fmtBytes(d.mem_used)}/${fmtBytes(d.mem_total)}</small></span>` +
      `<span class="hstat">Disco <b>${d.disk_pct}%</b> <small>${fmtBytes(d.disk_used)}/${fmtBytes(d.disk_total)}</small></span>` +
      (d.cpu_temp != null
        ? `<span class="hstat">Temp <b class="${levelOf(d.cpu_temp, d.temp_warn, d.temp_crit)}">${d.cpu_temp.toFixed(0)}°C</b></span>`
        : '');
  } catch (_) {}
}

// ── Rendering ──────────────────────────────────────────────────────────────
function renderSummary() {
  const c = data.containers;
  const { running, expected, finished } = countStates(c);
  const unusedImgs = data.images.filter(i => !i.used_by.length).length;
  const unusedVols = data.volumes.filter(v => !v.used_by.length).length;
  const card = (label, value, sub, { cls = '', view = '', unused = 0 } = {}) => {
    // Dos destinos en una tarjeta: un enlace no puede ir dentro de otro.
    if (unused) {
      return `<div class="sum-card sum-split ${cls}"><a class="sum-main" href="#/${view}"><div class="sum-val">${value}</div><div class="sum-label">${label}</div></a>` +
        `<a class="sum-sub sum-unused" href="#/limpieza" title="Ir a Limpieza, que lista los que llevan más días sin usar">${unused} sin usar</a></div>`;
    }
    const body = `<div class="sum-val">${value}</div><div class="sum-label">${label}</div><div class="sum-sub">${sub}</div>`;
    return view ? `<a class="sum-card ${cls}" href="#/${view}">${body}</a>` : `<div class="sum-card ${cls}">${body}</div>`;
  };
  q('summary').innerHTML =
    card('Contenedores', `${running}<small>/${expected}</small>`, 'corriendo / total' + (finished ? ` · ${plural(finished, 'finalizado', 'finalizados')}` : ''), { cls: c.some(hasFault) ? 'warn' : '', view: 'contenedores' }) +
    card('Stacks', new Set(c.map(x => x.project).filter(Boolean)).size, 'proyectos compose', { view: 'contenedores' }) +
    card('Imágenes', data.images.length, '0 sin usar', { view: 'imagenes', unused: unusedImgs }) +
    card('Volúmenes', data.volumes.length, '0 sin usar', { view: 'volumenes', unused: unusedVols }) +
    card('Redes', data.networks.length, 'definidas', { view: 'redes' });
  q('nav-contenedores').textContent = `${running}/${expected}`;
  q('nav-imagenes').textContent = data.images.length;
  q('nav-volumenes').textContent = data.volumes.length;
  q('nav-redes').textContent = data.networks.length;
}

// Cabecera de grupo colapsable, común a las tres tablas
function groupRow(key, title, meta, cols, extra = '', { select = '', cls = '', filtering = false } = {}) {
  // Filtrando, los grupos salen siempre abiertos: plegados esconderían coincidencias.
  const closed = !filtering && !!collapsed[key];
  return `<tr class="group-row ${cls}" data-key="${esc(key)}">${select && `<td class="col-sel">${select}</td>`}<td colspan="${cols}">
    <div class="group-head">
      <button class="group-toggle" data-key="${esc(key)}" onclick="toggleGroup(this.dataset.key)" aria-expanded="${!closed}" title="${closed ? 'Expandir' : 'Contraer'}"${filtering ? ' disabled' : ''}>${svgIcon('chevron')}</button>
      <span class="group-title">${esc(title)}</span>
      <span class="group-meta">${meta}</span>
      <span class="group-extra">${extra}</span>
    </div></td></tr>`;
}

// Agrupación: el stack de compose si existe; si no, el primer segmento del nombre
// ("PorfolioManager-caddy" → "porfoliomanager"). Así las distintas versiones y
// servicios de una misma app quedan juntos aunque no se lanzaran con compose.
const groupTitles = new Map();
function nameToken(name) { return String(name).split(/[-_.]/)[0]; }
function groupKeyOf(x) { return `grp:${(x.project || nameToken(x.name)).toLowerCase()}`; }
function rebuildGroupTitles() {
  groupTitles.clear();
  [...data.containers].sort((a, b) => a.name.localeCompare(b.name)).forEach(c => {
    const k = groupKeyOf(c);
    if (!groupTitles.has(k)) groupTitles.set(k, c.project || nameToken(c.name));
  });
}
function groupTitleOf(key, fallback) { return groupTitles.get(key) || fallback || key.slice(4); }

// Grupo de un recurso sin contenedores: por nombre contra los grupos conocidos
// (el más largo gana: "porfoliomanager_caddy_data" → porfoliomanager)
function matchGroupByName(name) {
  const n = String(name).toLowerCase();
  let best = null;
  for (const k of groupTitles.keys()) {
    const stem = k.slice(4);
    if (n.startsWith(stem) && (!best || stem.length > best.length)) best = stem;
  }
  return best ? `grp:${best}` : null;
}
function imageRepo(img) {
  const t = img.tags[0];
  return t ? t.replace(/:[^:/]*$/, '').split('/').pop() : '';
}
function volumeOwner(v) {
  const label = v.labels && v.labels['com.docker.compose.project'];
  return label ? `grp:${label.toLowerCase()}` : matchGroupByName(v.name);
}

function userChips(users) {
  if (!users.length) return '<span class="dim">—</span>';
  return users.map(u =>
    `<span class="port-tag chip-${u.status === 'running' ? 'up' : 'down'}" title="${esc(u.status)}">${esc(u.name)}</span>`
  ).join('');
}

// Agrupa por el primer usuario del recurso; si nadie lo usa, por nombre; si no, "Sin usar"
function groupByOwner(items, fallbackKey) {
  const groups = new Map();
  for (const it of items) {
    const first = it.used_by[0];
    let key = first ? groupKeyOf(first) : fallbackKey(it);
    const unused = !key;
    if (!key) key = 'unused';
    if (!groups.has(key)) {
      groups.set(key, { key, unused,
        title: unused ? 'Sin usar' : groupTitleOf(key, first && (first.project || nameToken(first.name))),
        items: [] });
    }
    groups.get(key).items.push(it);
  }
  return [...groups.values()].sort((a, b) => (a.unused - b.unused) || a.title.localeCompare(b.title));
}

function plural(n, one, many) { return `${n} ${n === 1 ? one : many}`; }

// Los de un solo uso que ya terminaron bien no son contenedores caídos: ni salen
// en rojo ni cuentan en el total que debería estar en marcha.
function stateOf(c) { return c.finalizado ? 'finished' : c.status; }

// Estar detenido o pausado no es un error; sí lo es haber terminado con error,
// reiniciarse sin parar o no superar la comprobación de salud.
function hasFault(c) {
  return c.health === 'unhealthy' || c.status === 'dead' || c.status === 'restarting' || c.error_salida != null;
}

function countStates(list) {
  const finished = list.filter(c => c.finalizado).length;
  return { running: list.filter(c => c.status === 'running').length, expected: list.length - finished, finished };
}

function groupStateHtml(items) {
  const { running, expected, finished } = countStates(items);
  const done = finished ? plural(finished, 'finalizado', 'finalizados') : '';
  const sick = items.filter(hasFault).length;
  if (!expected) return `<span class="status-dot s-other">${done}</span>`;
  const cls = running ? 's-running' : sick ? 's-exited' : 's-other';
  return `<span class="status-dot ${cls}">${running}/${expected} corriendo</span>${sick ? ` · <span class="ev-bad">${sick} con fallos</span>` : ''}${done && ` · ${done}`}`;
}

// Color del grupo: rojo si algo falla, gris si está todo parado.
function groupLevel(items) {
  if (items.some(hasFault)) return 'bad';
  return countStates(items).running ? 'ok' : 'off';
}

const HEALTH_LABELS = { healthy: 'Sano', starting: 'Comprobando' };

// Sin el digest: ocupa toda la columna y el valor completo ya sale en el title.
function shortImage(ref) {
  const name = ref.split('@')[0];
  return name.startsWith('sha256:') ? name.slice(0, 19) : name;
}

const PROTECTED_BLOCKED_OPS = new Set(['stop', 'pause', 'remove']);

function containerRow(c) {
  const isRunning = c.status === 'running';
  const isPaused = c.status === 'paused';
  const state = stateOf(c);
  const failed = c.error_salida != null;
  const cls = failed ? 's-exited' : STATUS_CLASS[state] || 's-other';
  const label = failed ? `Error (${c.error_salida})` : STATUS_LABELS[state] || state;
  // Con fallos, el botón ocupa el sitio del texto: en otra línea la fila crecería.
  const health = c.health === 'unhealthy'
    ? `<button class="btn-xs btn-red faults-btn" title="Healthcheck: unhealthy" onclick="openFaults('${c.id}','${esc(c.name)}')">Ver fallos</button>`
    : c.health
    ? `<span class="health-${esc(c.health)}" title="Healthcheck: ${esc(c.health)}">${esc(HEALTH_LABELS[c.health] || c.health)}</span>` : '';
  const uptime = isRunning ? `<span class="uptime" id="mup-${c.id}">${uptimeHtml(c.id)}</span>` : '';
  const stateSub = health || uptime ? `<div class="cell-sub health">${health}${uptime}</div>` : '';

  // Docker publica el mismo puerto una vez por familia IP (v4 y v6): deduplicamos
  const portEntries = [...new Map(
    Object.entries(c.ports || {}).flatMap(([k, v]) =>
      v.map(p => [`${p}:${k}`, { host: p, container: k.split('/')[0] }])
    )
  ).values()];
  // Sin puertos publicados se enseñan los internos; con ellos, solo harían ruido
  // (la imagen de Caddy, por ejemplo, declara cuatro que aquí no se usan).
  const internalPorts = Object.keys(c.ports || {}).sort((a, b) => parseInt(a) - parseInt(b));
  const ports = portEntries.length
    ? portEntries.map(p => !isRunning
        ? `<span class="port-tag dim" title="Se publica al iniciar el contenedor">${esc(p.host)}&#8594;${esc(p.container)}</span>`
        : `<a class="port-tag port-link" href="http://${location.hostname}:${esc(p.host)}" target="_blank" rel="noopener" title="Abrir puerto ${esc(p.host)}">${esc(p.host)}&#8594;${esc(p.container)}</a>`
      ).join('')
    : internalPorts.length
    ? internalPorts.map(k =>
        `<span class="port-tag dim" title="Puerto interno ${esc(k)}: no está publicado en el servidor">${esc(k.replace('/tcp', ''))}</span>`
      ).join('')
    : '<span class="dim" title="El contenedor no declara ningún puerto">Sin puertos</span>';

  // Cada acción va en una ranura fija de la rejilla → columnas alineadas entre filas
  const icon = (slot, cls, glyph, title, onclick) =>
    `<button class="icon-btn ${cls}" style="grid-column:${slot}" title="${title}" aria-label="${title}" onclick="${onclick}">${svgIcon(glyph)}</button>`;
  // Protegido ([docker] contenedores_protegidos, el Caddy propio): es la
  // entrada a esta web, así que no se ofrece nada que la deje sin acceso. El
  // servidor también lo rechaza; esto solo evita ofrecer el botón.
  const op = (slot, cls, glyph, name, title) =>
    c.protegido && PROTECTED_BLOCKED_OPS.has(name) ? ''
      : icon(slot, cls, glyph, title, `action('${c.id}','${name}')`);

  const logBtn   = icon(5, 'btn-accent', 'logs', 'Logs',      `openLogs('${c.id}','${esc(c.name)}')`);
  const statsBtn = icon(6, 'btn-accent', 'chart', 'Stats',     `openStats('${c.id}','${esc(c.name)}')`);
  const inspBtn  = icon(7, '',           'search', 'Inspect',   `openInspect('${c.id}','${esc(c.name)}')`);
  const procsBtn = icon(8, '',           'activity', 'En vivo: procesos y conexiones',  `openProcs('${c.id}','${esc(c.name)}')`);
  const termBtn  = icon(9, 'btn-yellow', 'terminal', 'Terminal',  `openTerminal('${c.id}','${esc(c.name)}')`);
  const rmBtn    = op(11, 'btn-red', 'trash', 'remove', 'Eliminar');
  const sep      = col => `<span class="act-sep" style="grid-column:${col}"></span>`;

  let acts;
  if (isPaused) {
    acts = [op(3, 'btn-yellow', 'play', 'unpause', 'Reanudar'), logBtn, inspBtn, rmBtn];
  } else if (isRunning) {
    acts = [op(1, 'btn-red',    'stop', 'stop',    'Detener'),
            op(2, 'btn-yellow', 'refresh', 'restart', 'Reiniciar'),
            op(3, 'btn-yellow', 'pause', 'pause',   'Pausar'),
            logBtn, statsBtn, inspBtn, procsBtn, termBtn];
  } else {
    acts = [op(1, 'btn-green', 'play', 'start', 'Iniciar'), logBtn, inspBtn, rmBtn];
  }
  // El separador final solo si hay algo detrás de él
  acts = acts.join('') + sep(4) + (rmBtn && acts.includes(rmBtn) ? sep(10) : '');

  const statsCell = isRunning
    ? `<span class="mini-stats" id="mstat-${c.id}">${miniStatsHtml(c.id)}</span>`
    : `<span class="dim">—</span>`;
  const tags = (c.service && c.service !== c.name
    ? `<span title="Servicio compose">${esc(c.service)}</span>` : '')
    + (c.protegido
      ? `<span class="cell-lock" title="Es la entrada a esta web: no se puede detener, pausar ni eliminar desde aquí">${svgIcon('lock')}protegido</span>` : '');
  const service = tags ? `<div class="cell-sub">${tags}</div>` : '';
  const newImage = c.imagen_nueva
    ? '<div class="cell-sub"><span class="img-new" title="El registro tiene una versión más reciente de esta etiqueta. Para usarla hay que recrear el contenedor.">versión nueva</span></div>' : '';

  return `<tr class="${selected.has(c.id) ? 'selected' : ''}" data-id="${esc(c.id)}" data-state="${filterStateOf(c)}">
    <td class="col-sel"><input type="checkbox" class="sel-box" data-id="${esc(c.id)}" onchange="toggleSelected(this.dataset.id, this.checked)" aria-label="Seleccionar ${esc(c.name)}"${selected.has(c.id) ? ' checked' : ''} /></td>
    <td title="${esc(c.name)}"><span class="mono cell-name">${esc(c.name)}</span>${service}</td>
    <td title="${esc(c.image)}"><span class="mono dim">${esc(shortImage(c.image))}</span>${newImage}</td>
    <td><span class="state-pill"><span class="status-dot ${cls}">${label}</span></span>${stateSub}</td>
    <td>${ports}</td>
    <td>${statsCell}</td>
    <td class="col-actions"><div class="actions actions-grid">${acts}</div></td>
  </tr>`;
}

function containerGroup(c) { return groupKeyOf(c); }

// ── Orden de la tabla ──────────────────────────────────────────────────────
// Se ordenan los contenedores dentro de su grupo y los grupos entre sí (por la
// suma de su consumo): mezclarlos rompería la agrupación por stack.
const SORT_KEYS = ['name', 'cpu', 'mem'];
let containerSort = loadContainerSort();

function loadContainerSort() {
  try {
    const saved = JSON.parse(localStorage.getItem('dm-sort'));
    if (SORT_KEYS.includes(saved?.key)) return { key: saved.key, desc: !!saved.desc };
  } catch (_) {}
  return { key: 'name', desc: false };
}

function sortContainers(key) {
  // Primer clic: A-Z en el nombre y de mayor a menor en los consumos.
  const desc = containerSort.key === key ? !containerSort.desc : key !== 'name';
  containerSort = { key, desc };
  try { localStorage.setItem('dm-sort', JSON.stringify(containerSort)); } catch (_) {}
  paintContainers();
}

function paintSortHeaders() {
  const dir = containerSort.desc ? 'descending' : 'ascending';
  document.querySelectorAll('#containers-table th[data-sort]').forEach(th => {
    const keys = th.dataset.sort.split(' ');
    if (keys.includes(containerSort.key)) th.setAttribute('aria-sort', dir); else th.removeAttribute('aria-sort');
    th.querySelectorAll('.th-sort').forEach((btn, i) => btn.classList.toggle('active', keys[i] === containerSort.key));
  });
}

// Suma del consumo conocido de los que están en marcha; null si no hay ninguno.
function usageOf(items, metric) {
  const values = items.filter(c => c.status === 'running').map(c => miniStats.get(c.id)?.[metric]).filter(v => v != null);
  return values.length ? values.reduce((total, v) => total + v, 0) : null;
}

// Compara por consumo, con los que no tienen medición siempre al final.
function compareUsage(a, b) {
  const va = usageOf(a, containerSort.key), vb = usageOf(b, containerSort.key);
  if (va == null || vb == null) return (va == null) - (vb == null);
  return containerSort.desc ? vb - va : va - vb;
}

// Grupos en el orden elegido: [[clave, contenedores], ...]. El nombre desempata.
function sortedGroups(list) {
  const groups = new Map();
  [...list].sort((a, b) => a.name.localeCompare(b.name)).forEach(c => {
    const k = groupKeyOf(c);
    if (!groups.has(k)) groups.set(k, []);
    groups.get(k).push(c);
  });
  const entries = [...groups].sort(([a], [b]) => groupTitleOf(a).localeCompare(groupTitleOf(b)));
  if (containerSort.key === 'name') {
    if (containerSort.desc) entries.reverse().forEach(([, items]) => items.reverse());
    return entries;
  }
  entries.forEach(([, items]) => items.sort((a, b) => compareUsage([a], [b])));
  return entries.sort(([, a], [, b]) => compareUsage(a, b));
}

// Total del stack. Solo con todas las mediciones: una suma a medias engaña. Con
// el grupo plegado no se consulta el consumo, así que tampoco se enseña.
function groupUsageHtml(key, items) {
  const running = items.filter(c => c.status === 'running');
  if (!groupOpen(key) || running.length < 2) return '';
  if (!running.every(c => { const s = miniStats.get(c.id); return s?.cpu != null && s?.mem != null; })) return '';
  return ` · CPU <b>${usageOf(items, 'cpu').toFixed(2)}%</b> · RAM <b>${fmtBytes(usageOf(items, 'mem'))}</b>`;
}

function paintGroupUsage(key) {
  const el = document.getElementById(`gstat-${key}`);
  if (el) el.innerHTML = groupUsageHtml(key, data.containers.filter(c => groupKeyOf(c) === key));
}

function renderContainers(list) {
  data.containers = list;
  paintContainers();
  refreshMiniStats();
}

function paintContainers() {
  const list = data.containers;
  const shown = list.filter(matchesFilter);
  const filtering = isFiltering();
  // Lo que deja de verse o ya no existe se deselecciona: una acción en bloque no debe tocar nada oculto.
  const ids = new Set(shown.map(c => c.id));
  selected.forEach(id => { if (!ids.has(id)) selected.delete(id); });
  paintSortHeaders();
  paintStateTabs();
  q('container-count').textContent = filtering ? `${shown.length} de ${list.length}` : '';
  rebuildGroupTitles();
  if (!shown.length) {
    q('containers-body').innerHTML = `<tr><td colspan="7" class="empty">${list.length
      ? 'Ningún contenedor coincide con el filtro. <button class="btn-xs" onclick="clearContainerFilter()">Quitar filtro</button>'
      : 'Sin contenedores'}</td></tr>`;
    paintSelection();
    return;
  }

  let html = '';
  sortedGroups(shown).forEach(([key, visible]) => {
    const k = esc(key);
    // Los totales y las acciones del grupo son de todo el stack, también filtrando.
    const items = list.filter(c => groupKeyOf(c) === key);
    const title = groupTitleOf(key);
    const bulk = items.length < 2 ? '' :
      `<button class="btn-xs btn-green" onclick="groupAction(this.dataset.k,'start')" data-k="${k}" title="Iniciar todos">${svgIcon('play')}Iniciar</button>` +
      `<button class="btn-xs btn-yellow" onclick="groupAction(this.dataset.k,'restart')" data-k="${k}" title="Reiniciar todos">${svgIcon('refresh')}Reiniciar</button>` +
      `<button class="btn-xs btn-red" onclick="groupAction(this.dataset.k,'stop')" data-k="${k}" title="Detener todos">${svgIcon('stop')}Detener</button>`;
    const select = `<input type="checkbox" class="sel-box" data-key="${k}" onchange="toggleSelectedGroup(this.dataset.key, this.checked)" aria-label="Seleccionar el grupo ${esc(title)}" />`;
    html += groupRow(key, title, `${plural(items.length, 'contenedor', 'contenedores')} · ${groupStateHtml(items)}<span id="gstat-${k}">${groupUsageHtml(key, items)}</span>`, 6, bulk,
      { select, cls: `g-${groupLevel(items)}`, filtering });
    if (groupOpen(key)) html += visible.map(containerRow).join('');
  });
  q('containers-body').innerHTML = html;
  paintSelection();
}

// ── Filtro ─────────────────────────────────────────────────────────────────
const STATE_TABS = [
  ['', 'Todos'], ['running', 'Corriendo'], ['stopped', 'Detenidos'], ['unhealthy', 'Con fallos'], ['finished', 'Finalizados'],
];
const containerFilter = { state: '', text: '' };

function isFiltering() { return !!(containerFilter.state || containerFilter.text); }
function groupOpen(key) { return isFiltering() || !collapsed[key]; }

function filterStateOf(c) {
  const state = stateOf(c);
  return state === 'running' || state === 'finished' ? state : 'stopped';
}

function inState(c, state) {
  return !state || (state === 'unhealthy' ? hasFault(c) : filterStateOf(c) === state);
}

function matchesFilter(c) {
  return inState(c, containerFilter.state) &&
    `${c.name} ${c.project || ''} ${c.image}`.toLowerCase().includes(containerFilter.text);
}

function paintStateTabs() {
  q('state-tabs').innerHTML = STATE_TABS.map(([state, label]) => {
    const n = data.containers.filter(c => inState(c, state)).length;
    const active = containerFilter.state === state;
    // Una pestaña vacía solo estorba, salvo que sea la elegida.
    if (!n && state && !active) return '';
    return `<button type="button" class="seg ${active ? 'active' : ''} ${state && `seg-${state}`}" aria-pressed="${active}" onclick="setContainerState('${state}')">${label}<span>${n}</span></button>`;
  }).join('');
}

function setContainerState(state) {
  containerFilter.state = state;
  applyContainerFilter();
}

function filterContainers() {
  containerFilter.text = q('filter-input').value.trim().toLowerCase();
  applyContainerFilter();
}

function clearContainerFilter() {
  q('filter-input').value = '';
  containerFilter.state = containerFilter.text = '';
  applyContainerFilter();
}

function applyContainerFilter() {
  paintContainers();
  // Al filtrar se abren grupos plegados, de los que aún no hay consumo.
  if (data.containers.some(c => c.status === 'running' && groupOpen(groupKeyOf(c)) && matchesFilter(c) && !miniStats.has(c.id))) refreshMiniStats();
}

// ── Selección ──────────────────────────────────────────────────────────────
function toggleSelected(id, on) {
  if (on) selected.add(id); else selected.delete(id);
  paintSelection();
}

function toggleSelectedGroup(key, on) {
  data.containers.filter(c => groupKeyOf(c) === key && matchesFilter(c))
    .forEach(c => { if (on) selected.add(c.id); else selected.delete(c.id); });
  paintSelection();
}

function toggleSelectedAll(on) {
  selected.clear();
  if (on) data.containers.filter(matchesFilter).forEach(c => selected.add(c.id));
  paintSelection();
}

function setBox(box, items) {
  const n = items.filter(c => selected.has(c.id)).length;
  box.checked = n > 0 && n === items.length;
  box.indeterminate = n > 0 && n < items.length;
}

// Solo toca casillas y barra: repintar la tabla quitaría el foco del teclado.
function paintSelection() {
  const shown = data.containers.filter(matchesFilter);
  document.querySelectorAll('#containers-body tr[data-id]').forEach(row => {
    const on = selected.has(row.dataset.id);
    row.classList.toggle('selected', on);
    row.querySelector('.sel-box').checked = on;
  });
  document.querySelectorAll('#containers-body .group-row .sel-box').forEach(box =>
    setBox(box, shown.filter(c => groupKeyOf(c) === box.dataset.key)));
  setBox(q('select-all'), shown);
  const chosen = selectedContainers();
  q('bulk-bar').classList.toggle('hidden', !chosen.length);
  q('bulk-count').textContent = plural(chosen.length, 'seleccionado', 'seleccionados');
  q('bulk-names').textContent = chosen.map(c => c.name).join(', ');
  ['start', 'restart', 'stop'].forEach(op => { q(`bulk-${op}`).disabled = !bulkTargets(chosen, op).length; });
}

function selectedContainers() { return data.containers.filter(c => selected.has(c.id)); }

async function selectionAction(op) {
  // El título cuenta los afectados: de lo elegido se saltan los protegidos y los que ya están así.
  const targets = bulkTargets(selectedContainers(), op);
  await runBulk(plural(targets.length, 'contenedor', 'contenedores'), targets, op, true);
}

// ── Entrada a la vista ─────────────────────────────────────────────────────
let pendingGroup = null;  // grupo que hay que enseñar al abrir, elegido en Inicio

function openContainers() {
  refreshMiniStats();
  if (!pendingGroup) return;
  const key = pendingGroup;
  pendingGroup = null;
  const row = [...document.querySelectorAll('#containers-body .group-row')].find(r => r.dataset.key === key);
  row?.scrollIntoView({ block: 'start' });
}

// Último consumo de cada contenedor: al repintar la tabla se enseña este en vez
// de un guion mientras llega el nuevo.
const miniStats = new Map();

function miniStatsHtml(id) {
  const s = miniStats.get(id);
  if (!s) return '—';
  return `<b>${s.cpu != null ? `${s.cpu.toFixed(2)}%` : '—'}</b><span>${s.mem != null ? fmtBytes(s.mem) : '—'}</span>`;
}

// Compacto, en la unidad mayor: va en la misma línea que la salud y la fila no crece.
function shortUptime(secs) {
  if (secs < 60) return `${secs} s`;
  if (secs < 3600) return `${Math.floor(secs / 60)} min`;
  if (secs < 86400) return `${Math.floor(secs / 3600)} h`;
  return `${Math.floor(secs / 86400)} d`;
}

function uptimeHtml(id) {
  const s = miniStats.get(id);
  if (s?.uptime == null) return '';
  const restarts = s.restarts
    ? `<span class="restarts" title="${plural(s.restarts, 'reinicio automático', 'reinicios automáticos')} de Docker">${svgIcon('refresh')}${s.restarts}</span>` : '';
  return `<span title="Tiempo encendido">${shortUptime(s.uptime)}</span>${restarts}`;
}

// Una petición por contenedor: solo con la tabla o Inicio a la vista.
async function refreshMiniStats() {
  const home = currentView === 'inicio';
  if (!home && currentView !== 'contenedores') return;
  await Promise.all(data.containers.filter(c => c.status === 'running' && (home || groupOpen(containerGroup(c))))
      .map(c => loadMiniStats(c)));
  // Al final y no con cada respuesta: las filas no deben bailar mientras llegan.
  if (containerSort.key !== 'name') paintContainers();
  renderHome();
}

// Sobre cuáles tiene efecto la acción.
function bulkTargets(items, op) {
  return items.filter(c => (op === 'start' ? c.status !== 'running' : c.status === 'running') &&
    !(op === 'stop' && c.protegido));  // el proxy de esta web se queda en marcha
}

function groupAction(key, op) {
  return runBulk(groupTitleOf(key), bulkTargets(data.containers.filter(c => groupKeyOf(c) === key), op), op);
}

async function runBulk(title, targets, op, listNames = false) {
  const verb = { start: 'iniciar', stop: 'detener', restart: 'reiniciar' }[op];
  if (!targets.length) { toast(`${title}: nada que ${verb}`, 'info'); return; }
  const what = plural(targets.length, 'contenedor', 'contenedores');
  const question = listNames ? `${what}?\n\n${targets.map(c => c.name).join('\n')}` : `${what} de "${title}"?`;
  if (op !== 'start' && !confirm(`¿${verb[0].toUpperCase() + verb.slice(1)} ${question}`)) return;
  toast(`${title}: ${verb}…`, 'info');
  const results = await Promise.allSettled(targets.map(async c => {
    // Docker no arranca uno pausado: hay que reanudarlo.
    const real = op === 'start' && c.status === 'paused' ? 'unpause' : op;
    const res = await fetch(`/api/containers/${c.id}/${real}`, { method: 'POST' });
    if (!res.ok) throw new Error(`${c.name}: ${await apiError(res)}`);
  }));
  const failed = results.filter(r => r.status === 'rejected');
  if (failed.length) toast(`Error: ${failed.map(f => f.reason.message).join('; ')}`, 'error');
  else toast(`${title}: completado`, 'success');
  setTimeout(loadContainers, 800);
}

async function loadMiniStats(c) {
  const id = c.id;
  try {
    const res = await fetch(`/api/containers/${id}/stats_once`);
    if (!res.ok) return;
    const d = await res.json();
    // null = sin medición: se conserva el último valor de esa métrica
    const last = miniStats.get(id);
    const cpu = d.cpu_pct ?? last?.cpu;
    const mem = d.mem_usage ?? last?.mem;
    const uptime = d.uptime_seconds ?? last?.uptime;
    if (cpu == null && mem == null && uptime == null) return;
    miniStats.set(id, { cpu, mem, uptime, restarts: d.restart_count ?? last?.restarts });
    const el = document.getElementById(`mstat-${id}`);
    if (el) el.innerHTML = miniStatsHtml(id);
    const up = document.getElementById(`mup-${id}`);
    if (up) up.innerHTML = uptimeHtml(id);
    paintGroupUsage(containerGroup(c));
  } catch (_) {}
}

// ── Versiones nuevas de las imágenes ───────────────────────────────────────
let imageUpdatesTimer = null;

async function loadImageUpdates() {
  clearTimeout(imageUpdatesTimer);
  try {
    const res = await fetch('/api/imagenes-nuevas');
    if (!res.ok) throw new Error(await apiError(res));
    const d = await res.json();
    paintImageUpdates(d);
    if (d.comprobando) imageUpdatesTimer = setTimeout(loadImageUpdates, 2000);
    else loadContainers();
  } catch (err) {
    q('image-updates').textContent = `No se pudo saber si hay versiones nuevas: ${err.message}`;
  }
}

function imageUpdatesText(d) {
  if (d.comprobando) return 'Consultando los registros…';
  if (!d.comprobadoEn) return '';
  const by = state => d.imagenes.filter(i => i.estado === state);
  const fresh = by('nueva'), unknown = by('sin_comprobar');
  const when = new Date(d.comprobadoEn * 1000).toLocaleString('es', { day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit' });
  return (fresh.length ? `Con versión nueva: ${fresh.map(i => i.imagen).join(', ')}` : 'Ninguna en uso tiene versión nueva')
    + (unknown.length ? ` · ${unknown.length} sin comprobar` : '') + ` · ${when}`;
}

function paintImageUpdates(d) {
  const el = q('image-updates');
  el.textContent = imageUpdatesText(d);
  el.title = d.imagenes.filter(i => i.motivo).map(i => `${i.imagen}: ${i.motivo}`).join('\n');
  el.classList.toggle('has-new', d.imagenes.some(i => i.estado === 'nueva'));
  q('image-updates-btn').disabled = d.comprobando;
}

async function checkImageUpdates() {
  q('image-updates-btn').disabled = true;
  try {
    const res = await fetch('/api/imagenes-nuevas', { method: 'POST' });
    if (!res.ok) throw new Error(await apiError(res));
    q('image-updates').textContent = 'Consultando los registros…';
    imageUpdatesTimer = setTimeout(loadImageUpdates, 1000);
  } catch (err) {
    toast(`Error: ${err.message}`, 'error');
    q('image-updates-btn').disabled = false;
  }
}

function renderImages(list) {
  data.images = list;
  const unused = list.filter(i => !i.used_by.length).length;
  q('image-count').textContent = `${list.length} total` + (unused ? ` · ${unused} sin usar` : '');
  if (!list.length) {
    q('images-body').innerHTML = '<tr><td colspan="6" class="empty">Sin imágenes</td></tr>';
    return;
  }
  const row = img => {
    const tags = img.tags.length
      ? img.tags.map(t => `<span class="port-tag">${esc(t)}</span>`).join(' ')
      : '<span class="dim">sin tag</span>';
    return `<tr>
      <td>${tags}</td>
      <td><span class="mono dim">${esc(img.id)}</span></td>
      <td>${img.size_mb} MB</td>
      <td>${userChips(img.used_by)}</td>
      <td>${img.created}</td>
      <td class="col-actions"><div class="actions">
        <button class="icon-btn" title="Historial" aria-label="Historial" onclick="openHistory('${esc(img.id)}','${esc(img.tags[0] || img.id)}')">${svgIcon('history')}</button>
        <button class="icon-btn btn-red" title="Eliminar" aria-label="Eliminar" onclick="removeImage('${esc(img.id)}')">${svgIcon('trash')}</button>
      </div></td>
    </tr>`;
  };
  q('images-body').innerHTML = groupByOwner(list, img => matchGroupByName(imageRepo(img))).map(g => {
    const key = `img:${g.key}`;
    const mb = g.items.reduce((t, i) => t + i.size_mb, 0).toFixed(1);
    const old = g.items.filter(i => !i.used_by.length);
    const bulk = old.length
      ? `<button class="btn-xs btn-red" onclick="removeGroupImages(this.dataset.k)" data-k="${esc(g.key)}" title="Borrar las imágenes del grupo que no usa ningún contenedor">${svgIcon('trash')}Borrar sin usar (${old.length})</button>`
      : '';
    return groupRow(key, g.title, `${plural(g.items.length, 'imagen', 'imágenes')} · ${mb} MB`, 6, bulk) +
      (collapsed[key] ? '' : g.items.map(row).join(''));
  }).join('');
}

// Borra las imágenes sin contenedores de un grupo (versiones antiguas de una app).
// En serie: borrados paralelos de imágenes que comparten capas chocan en Docker.
async function removeGroupImages(groupKey) {
  const group = groupByOwner(data.images, img => matchGroupByName(imageRepo(img)))
    .find(g => g.key === groupKey);
  const targets = group ? group.items.filter(i => !i.used_by.length) : [];
  if (!targets.length) { toast('Nada que borrar', 'info'); return; }
  const mb = targets.reduce((t, i) => t + i.size_mb, 0).toFixed(1);
  if (!confirm(`¿Borrar ${plural(targets.length, 'imagen', 'imágenes')} sin usar de "${group.title}" (${mb} MB)?`)) return;
  toast(`${group.title}: borrando…`, 'info');
  const errors = [];
  for (const img of targets) {
    // Con varios tags Docker exige force para borrar por ID; ya está comprobado que no la usa nadie
    const force = img.tags.length > 1 ? '?force=true' : '';
    try {
      const res = await fetch(`/api/images/${img.id}${force}`, { method: 'DELETE' });
      if (!res.ok) throw new Error(await apiError(res));
    } catch (err) {
      errors.push(`${img.tags[0] || img.id}: ${err.message}`);
    }
  }
  const done = targets.length - errors.length;
  if (errors.length) toast(`${plural(done, 'imagen borrada', 'imágenes borradas')}; errores: ${errors.join('; ')}`, 'error');
  else toast(`${group.title}: ${plural(done, 'imagen borrada', 'imágenes borradas')}`, 'success');
  setTimeout(loadImages, 600);
}

function renderVolumes(list) {
  data.volumes = list;
  const unused = list.filter(v => !v.used_by.length).length;
  q('volume-count').textContent = `${list.length} total` + (unused ? ` · ${unused} sin usar` : '');
  if (!list.length) {
    q('volumes-body').innerHTML = '<tr><td colspan="6" class="empty">Sin volúmenes</td></tr>';
    return;
  }
  const row = v => `<tr>
    <td title="${esc(v.name)}"><span class="mono">${esc(v.name)}</span></td>
    <td><span class="dim">${esc(v.driver)}</span></td>
    <td title="${esc(v.mountpoint)}"><span class="mono dim" style="font-size:11px">${esc(v.mountpoint)}</span></td>
    <td>${userChips(v.used_by)}</td>
    <td>${v.created || '—'}</td>
    <td class="col-actions"><div class="actions">
      <button class="icon-btn btn-red" title="Eliminar" aria-label="Eliminar" onclick="removeVolume('${esc(v.name)}')">${svgIcon('trash')}</button>
    </div></td>
  </tr>`;
  q('volumes-body').innerHTML = groupByOwner(list, volumeOwner).map(g => {
    const key = `vol:${g.key}`;
    return groupRow(key, g.title, `${plural(g.items.length, 'volumen', 'volúmenes')}`, 6) +
      (collapsed[key] ? '' : g.items.map(row).join(''));
  }).join('');
}

function renderNetworks(list) {
  data.networks = list;
  q('network-count').textContent = `${list.length} total`;
  if (!list.length) {
    q('networks-body').innerHTML = '<tr><td colspan="6" class="empty">Sin redes</td></tr>';
    return;
  }
  q('networks-body').innerHTML = list.map(n => `<tr>
    <td><span class="mono">${esc(n.name)}</span></td>
    <td><span class="dim">${esc(n.driver)}</span></td>
    <td><span class="mono dim">${esc(n.subnet) || '—'}</span></td>
    <td>${esc(n.scope)}</td>
    <td>${n.containers}</td>
    <td class="col-actions"><div class="actions">
      <button class="icon-btn btn-red" title="Eliminar" aria-label="Eliminar" onclick="removeNetwork('${esc(n.id)}','${esc(n.name)}')">${svgIcon('trash')}</button>
    </div></td>
  </tr>`).join('');
}

// ── Container actions ──────────────────────────────────────────────────────
async function action(id, op) {
  if (op === 'remove' && !confirm('¿Eliminar este contenedor?')) return;
  const method = op === 'remove' ? 'DELETE' : 'POST';
  const url = op === 'remove' ? `/api/containers/${id}` : `/api/containers/${id}/${op}`;
  try {
    const res = await fetch(url, { method });
    const body = await res.json();
    if (!res.ok) throw new Error(body.detail || JSON.stringify(body));
    const labels = { start:'iniciado', stop:'detenido', restart:'reiniciado',
                     remove:'eliminado', pause:'pausado', unpause:'reanudado' };
    toast(`Contenedor ${labels[op]}`, 'success');
    setTimeout(loadContainers, 1200);
  } catch (err) {
    toast(`Error: ${err.message}`, 'error');
  }
}

async function removeImage(id) {
  if (!confirm('¿Eliminar esta imagen? Si la usa algún contenedor, Docker la rechazará.')) return;
  try {
    const res = await fetch(`/api/images/${id}`, { method: 'DELETE' });
    const body = await res.json();
    if (!res.ok) throw new Error(body.detail || JSON.stringify(body));
    toast('Imagen eliminada', 'success');
    setTimeout(loadImages, 600);
  } catch (err) {
    toast(`Error: ${err.message}`, 'error');
  }
}

async function removeVolume(name) {
  if (!confirm(`¿Eliminar volumen "${name}"? Los datos se perderán de forma permanente.`)) return;
  try {
    const res = await fetch(`/api/volumes/${encodeURIComponent(name)}`, { method: 'DELETE' });
    const body = await res.json();
    if (!res.ok) throw new Error(body.detail || JSON.stringify(body));
    toast('Volumen eliminado', 'success');
    setTimeout(loadVolumes, 600);
  } catch (err) {
    toast(`Error: ${err.message}`, 'error');
  }
}

async function removeNetwork(id, name) {
  if (!confirm(`¿Eliminar red "${name}"?`)) return;
  try {
    const res = await fetch(`/api/networks/${id}`, { method: 'DELETE' });
    const body = await res.json();
    if (!res.ok) throw new Error(body.detail || JSON.stringify(body));
    toast('Red eliminada', 'success');
    setTimeout(loadNetworks, 600);
  } catch (err) {
    toast(`Error: ${err.message}`, 'error');
  }
}

// ── Log modal ──────────────────────────────────────────────────────────────
function openLogs(id, name) {
  currentLogId = id;
  currentLogName = name;
  q('log-container-name').textContent = name;
  const out = q('log-output');
  out.textContent = '';
  showModal('log-modal');
  if (logWs) logWs.close();
  const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
  logWs = new WebSocket(`${proto}//${location.host}/ws/containers/${id}/logs`);
  logWs.onmessage = ({ data }) => {
    if (!data) return; // keepalive vacío
    const autoScroll = q('autoscroll-toggle').checked;
    out.textContent += data;
    if (autoScroll) out.scrollTop = out.scrollHeight;
  };
  logWs.onerror = () => { out.textContent += '\n[Error de conexión]\n'; };
  logWs.onclose = () => { out.textContent += '\n[Stream cerrado]\n'; };
}

function clearLogs() { q('log-output').textContent = ''; }

function downloadLogs() {
  if (!currentLogId) return;
  window.open(`/api/containers/${currentLogId}/logs/download`, '_blank');
}

// ── Fallos modal ───────────────────────────────────────────────────────────
let faultsTarget = null;
let faultsRequest = 0;

function openFaults(id, name) {
  faultsTarget = id;
  q('faults-container-name').textContent = name;
  q('faults-hours').value = '24'; // lo ya corregido no estorba al abrir
  showModal('faults-modal');
  loadFaults();
}

async function loadFaults() {
  const request = ++faultsRequest;
  const hours = q('faults-hours').value;
  q('faults-health').textContent = 'Cargando...';
  q('faults-streak').textContent = '';
  q('faults-logs').textContent = '';
  q('faults-logs-note').textContent = '';
  try {
    const res = await fetch(`/api/containers/${faultsTarget}/fallos${hours ? `?horas=${hours}` : ''}`);
    const body = await res.json();
    if (!res.ok) throw new Error(body.detail || JSON.stringify(body));
    if (faultsRequest !== request) return; // se ha pedido otro contenedor o periodo entretanto
    paintFaults(body, hours);
  } catch (err) {
    if (faultsRequest === request) q('faults-health').textContent = `Error: ${err.message}`;
  }
}

function paintFaults({ salud, logs }, hours) {
  const checks = salud ? salud.comprobaciones : [];
  q('faults-health').textContent = checks.length
    ? checks.map(c => `${new Date(c.fecha).toLocaleString('es')} · código ${c.codigo}\n${c.salida || '(sin salida)'}`).join('\n\n')
    : 'Sin comprobaciones fallidas.';
  q('faults-streak').textContent = salud && salud.seguidos ? plural(salud.seguidos, 'fallo seguido', 'fallos seguidos') : '';

  q('faults-logs-note').textContent = `${hours ? `últimas ${hours} horas, ` : ''}en las últimas ${logs.revisadas} líneas`
    + (logs.omitidas ? ` · ${plural(logs.omitidas, 'línea anterior omitida', 'líneas anteriores omitidas')}` : '');
  const out = q('faults-logs');
  out.textContent = logs.lineas.length ? logs.lineas.join('\n') : `Sin errores en los logs${hours ? ` en las últimas ${hours} horas` : ''}.`;
  out.scrollTop = out.scrollHeight;
}

// Histórico (consumo.py): la gráfica cambia de origen; las barras siguen en vivo.
let statsTarget = null;

async function setStatsRange(hours) {
  const id = statsTarget;
  const note = q('stats-note');
  note.classList.add('hidden');
  if (statsChart) { statsChart.destroy(); statsChart = null; }
  if (!hours) { initChart(); return; }
  try {
    const res = await fetch(`/api/containers/${id}/consumo?horas=${hours}`);
    if (!res.ok) throw new Error(await apiError(res));
    const d = await res.json();
    if (statsTarget !== id || q('stats-range').value !== hours) return; // cambió mientras llegaba
    note.textContent = !d.activo ? 'El histórico está desactivado ([consumo] historico en config.ini).'
      : !d.puntos.length ? 'Todavía no hay datos de este periodo.'
        : `Media de cada ${Math.round(d.pasoSegundos / 60)} minutos; la línea fina es el pico de CPU. La memoria es el % de su límite. Los huecos son ratos parado.`;
    note.classList.remove('hidden');
    if (d.puntos.length) initHistoryChart(d);
  } catch (err) {
    note.textContent = `Error: ${err.message}`;
    note.classList.remove('hidden');
  }
}

// Mete un punto vacío donde falten datos para que la línea se corte.
function historySeries({ puntos, pasoSegundos }) {
  const rows = [];
  puntos.forEach((p, i) => {
    if (i && p[0] - puntos[i - 1][0] > pasoSegundos * 1.5) rows.push([puntos[i - 1][0] + pasoSegundos, null, null, null, null, 1]);
    rows.push(p);
  });
  const pct = (used, limit) => (used == null || !limit ? null : +(used / limit * 100).toFixed(1));
  return {
    labels: rows.map(r => new Date(r[0] * 1000).toLocaleString('es', { day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit' })),
    cpu: rows.map(r => r[1]), cpuMax: rows.map(r => r[2]), mem: rows.map(r => pct(r[3], r[5])),
  };
}

function initHistoryChart(d) {
  const s = historySeries(d);
  const line = (label, data, color, width) => ({ label, data, borderColor: color, borderWidth: width, pointRadius: s.labels.length > 1 ? 0 : 3, tension: 0.2 });
  const datasets = [line('CPU %', s.cpu, '#58a6ff', 2), line('Pico de CPU %', s.cpuMax, 'rgba(88,166,255,.4)', 1), line('RAM %', s.mem, '#3fb950', 2)];
  // Con varios núcleos la CPU pasa de 100.
  initChart({ labels: s.labels, datasets }, { suggestedMax: 100 },
    { ticks: { color: '#8b949e', font: { size: 11 }, maxTicksLimit: 6, maxRotation: 0 }, grid: { display: false } });
}

// ── Stats modal ────────────────────────────────────────────────────────────
function openStats(id, name) {
  statsTarget = id;
  q('stats-range').value = '';
  q('stats-note').classList.add('hidden');
  q('stats-container-name').textContent = name;
  chartBuf.labels = []; chartBuf.cpu = []; chartBuf.mem = [];
  showModal('stats-modal');
  if (statsChart) { statsChart.destroy(); statsChart = null; }
  initChart();
  if (statsWs) statsWs.close();
  const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
  statsWs = new WebSocket(`${proto}//${location.host}/ws/containers/${id}/stats`);
  statsWs.onmessage = ({ data }) => {
    try {
      const d = JSON.parse(data);
      if (d.error) return;
      // null = sin medición: se deja en pantalla el último valor
      if (d.cpu_pct != null) {
        setBar('stats-cpu-bar', d.cpu_pct, 100);
        q('stats-cpu-val').textContent = `${d.cpu_pct.toFixed(2)}%`;
      }
      if (d.mem_usage != null) {
        setBar('stats-mem-bar', d.mem_pct, 100);
        q('stats-mem-val').textContent =
          `${fmtBytes(d.mem_usage)} / ${fmtBytes(d.mem_limit)} (${d.mem_pct.toFixed(1)}%)`;
      }
      q('stats-net-rx').textContent = fmtBytes(d.net_rx);
      q('stats-net-tx').textContent = fmtBytes(d.net_tx);
      pushChart(d.cpu_pct, d.mem_pct);
    } catch (_) {}
  };
  statsWs.onerror = () => toast('Error conectando stats', 'error');
}

// closeModal llama a esta función: aquí no se la puede volver a llamar.
function closeStatsModal() {
  q('stats-modal').classList.add('hidden');
  if (statsWs) { statsWs.close(); statsWs = null; }
  if (statsChart) { statsChart.destroy(); statsChart = null; }
}

function setBar(id, val, max) {
  const el = document.getElementById(id);
  if (!el) return;
  const pct = Math.min(100, (val / max) * 100);
  el.style.width = pct + '%';
  el.className = `bar ${pct > 80 ? 'bar-danger' : pct > 50 ? 'bar-warn' : (id.includes('cpu') ? 'bar-cpu' : 'bar-mem')}`;
}

// Sin argumentos es la gráfica en vivo. La configuración va entera al crearla:
// cambiar las opciones de un Chart ya creado puede acabar en recursión infinita.
function initChart(data = null, yRange = { max: 100 }, xAxis = { display: false }) {
  const canvas = q('stats-chart');
  if (!canvas) return;
  statsChart = new Chart(canvas.getContext('2d'), {
    type: 'line',
    data: data || {
      labels: chartBuf.labels,
      datasets: [
        { label: 'CPU %', data: chartBuf.cpu, borderColor: '#58a6ff',
          backgroundColor: 'rgba(88,166,255,0.08)', fill: true, tension: 0.4,
          pointRadius: 0, borderWidth: 2 },
        { label: 'RAM %', data: chartBuf.mem, borderColor: '#3fb950',
          backgroundColor: 'rgba(63,185,80,0.08)', fill: true, tension: 0.4,
          pointRadius: 0, borderWidth: 2 },
      ],
    },
    options: {
      responsive: true, maintainAspectRatio: false,
      animation: { duration: 0 },
      interaction: { mode: 'index', intersect: false },
      scales: {
        x: xAxis,
        y: { min: 0, ...yRange,
          ticks: { color: '#8b949e', font: { size: 11 }, callback: v => v + '%' },
          grid: { color: '#21262d' } },
      },
      plugins: {
        legend: { labels: { color: '#8b949e', font: { size: 11 }, boxWidth: 12 } },
        tooltip: {
          backgroundColor: '#161b22', borderColor: '#30363d', borderWidth: 1,
          titleColor: '#8b949e', bodyColor: '#c9d1d9',
        },
      },
    },
  });
}

function pushChart(cpu, mem) {
  const t = new Date().toLocaleTimeString('es', { hour: '2-digit', minute: '2-digit', second: '2-digit' });
  chartBuf.labels.push(t); chartBuf.cpu.push(cpu); chartBuf.mem.push(mem);
  if (chartBuf.labels.length > MAX_CHART_PTS) {
    chartBuf.labels.shift(); chartBuf.cpu.shift(); chartBuf.mem.shift();
  }
  if (statsChart && !q('stats-range').value) statsChart.update('none');
}

// ── Inspect modal ──────────────────────────────────────────────────────────
async function openInspect(id, name) {
  q('inspect-container-name').textContent = name;
  q('inspect-body').innerHTML = '<p class="dim" style="padding:20px">Cargando...</p>';
  showModal('inspect-modal');
  try {
    const [inspRes, netsRes, limitsRes] = await Promise.all([
      fetch(`/api/containers/${id}/inspect`),
      fetch('/api/networks'),
      fetch(`/api/containers/${id}/limites`),
    ]);
    const limits = limitsRes.ok ? await limitsRes.json() : null;
    const d = await inspRes.json();
    const allNets = await netsRes.json();

    const isProtected = data.containers.some(c => c.id === id && c.protegido);
    const nets = Object.entries(d.networks).map(([n, cfg]) =>
      `<div class="kv">
        <span class="kv-k">${esc(n)}</span>
        <span class="kv-v">IP: ${esc(cfg.ip || '—')} &nbsp;GW: ${esc(cfg.gateway || '—')} &nbsp;MAC: ${esc(cfg.mac || '—')}
          ${isProtected ? '' : `&nbsp;<button class="btn-xs btn-red" onclick="netDisconnect('${id}','${esc(n)}')">Desconectar</button>`}
        </span>
      </div>`
    ).join('') || '<span class="dim">Sin redes</span>';

    const netOptions = allNets.map(n =>
      `<option value="${esc(n.name)}">${esc(n.name)}</option>`
    ).join('');

    const mounts = d.mounts.map(m =>
      `<div class="kv"><span class="kv-k">${esc(m.type)}</span>
       <span class="kv-v mono" style="font-size:11px">${esc(m.source)} → ${esc(m.destination)} [${m.rw ? 'rw' : 'ro'}]</span></div>`
    ).join('') || '<span class="dim">Sin mounts</span>';

    const envs = (d.env || []).map(e => `<div class="env-line">${esc(e)}</div>`).join('')
      || '<span class="dim">Sin variables</span>';

    const memLimit = d.memory_limit > 0 ? fmtBytes(d.memory_limit) : 'Sin límite';

    q('inspect-body').innerHTML = `
      <div class="inspect-grid">
        <div class="inspect-section">
          <h3>General</h3>
          ${kv('ID', d.id)} ${kv('Hostname', d.hostname)} ${kv('Estado', d.status)}
          ${kv('Creado', d.created)} ${kv('Iniciado', d.started_at)}
          ${kv('Restart policy', d.restart_policy)}
          ${kv('Límite RAM', memLimit)} ${kv('CPU shares', d.cpu_shares || 'Por defecto')}
        </div>
        <div class="inspect-section">
          <h3>Redes</h3>
          ${nets}
          <div style="margin-top:10px;display:flex;gap:6px;align-items:center">
            <select id="net-connect-select" class="form-input form-select" style="flex:1">
              ${netOptions}
            </select>
            <button class="btn-green btn-xs" onclick="netConnect('${id}')">Conectar</button>
          </div>
        </div>
        <div class="inspect-section">
          <h3>Mounts</h3>${mounts}
        </div>
        ${limits ? limitsHtml(id, limits) : ''}
        <div class="inspect-section full-width">
          <h3>Variables de entorno</h3>
          <div class="env-block">${envs}</div>
        </div>
      </div>`;
  } catch (err) {
    q('inspect-body').innerHTML =
      `<p style="color:var(--red);padding:20px">Error: ${esc(err.message)}</p>`;
  }
}

function limitsHtml(id, l) {
  if (l.protegido) return '<div class="inspect-section"><h3>Límites</h3><span class="dim">Contenedor protegido: no se pueden cambiar desde aquí.</span></div>';
  const policies = ['no', 'on-failure', 'unless-stopped', 'always'];
  return `<div class="inspect-section">
    <h3>Límites y reinicio</h3>
    <div class="limits-form">
      <label>Memoria (MB) <input id="lim-mem" type="number" min="6" max="${esc(l.memoriaServidorMb)}" class="form-input" value="${esc(l.memoriaMb ?? '')}" data-old="${esc(l.memoriaMb ?? '')}" placeholder="Sin límite" /></label>
      <label>CPU (núcleos) <input id="lim-cpu" type="number" min="0.01" max="${esc(l.cpusServidor)}" step="0.01" class="form-input" value="${esc(l.cpus ?? '')}" data-old="${esc(l.cpus ?? '')}" placeholder="Sin límite" /></label>
      <label>Reinicio <select id="lim-policy" class="form-input" data-old="${esc(l.politica)}" onchange="q('lim-retries-wrap').classList.toggle('hidden', this.value !== 'on-failure')">
        ${policies.map(p => `<option ${p === l.politica ? 'selected' : ''}>${p}</option>`).join('')}</select></label>
      <label id="lim-retries-wrap" class="${l.politica === 'on-failure' ? '' : 'hidden'}">Reintentos (0 = sin tope) <input id="lim-retries" type="number" min="0" max="1000" class="form-input" value="${esc(l.reintentos)}" data-old="${esc(l.reintentos)}" /></label>
    </div>
    <p class="modal-hint">Se aplican al momento, sin reiniciar.${l.compose ? ' Al volver a desplegar con Compose mandan los valores de su fichero.' : ''}</p>
    <button class="btn-green btn-xs" onclick="saveLimits('${id}')">Aplicar</button>
  </div>`;
}

async function saveLimits(id) {
  const changed = el => el.value !== el.dataset.old;
  const number = el => (el.value === '' ? null : Number(el.value));
  const body = {};
  if (changed(q('lim-mem'))) body.memoriaMb = number(q('lim-mem'));
  if (changed(q('lim-cpu'))) body.cpus = number(q('lim-cpu'));
  const onFailure = q('lim-policy').value === 'on-failure';
  if (changed(q('lim-policy')) || (onFailure && changed(q('lim-retries')))) {
    body.politica = q('lim-policy').value;
    body.reintentos = onFailure ? Number(q('lim-retries').value) : 0;
  }
  if (!Object.keys(body).length) { toast('No has cambiado nada', 'info'); return; }
  try {
    const res = await fetch(`/api/containers/${id}/limites`, {
      method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
    });
    if (!res.ok) throw new Error(await apiError(res));
    const { avisos } = await res.json();
    toast(avisos.length ? `Aplicado, con avisos: ${avisos.join('; ')}` : 'Límites aplicados', avisos.length ? 'info' : 'success');
    openInspect(id, q('inspect-container-name').textContent);
  } catch (err) {
    toast(`Error: ${err.message}`, 'error');
  }
}

async function netConnect(containerId) {
  const network = q('net-connect-select').value;
  if (!network) return;
  try {
    const res = await fetch(`/api/containers/${containerId}/networks/connect`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ network }),
    });
    const d = await res.json();
    if (!res.ok) throw new Error(d.detail);
    toast(`Conectado a ${network}`, 'success');
    const name = q('inspect-container-name').textContent;
    openInspect(containerId, name);
  } catch (err) {
    toast(`Error: ${err.message}`, 'error');
  }
}

async function netDisconnect(containerId, network) {
  try {
    const res = await fetch(`/api/containers/${containerId}/networks/disconnect`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ network }),
    });
    const d = await res.json();
    if (!res.ok) throw new Error(d.detail);
    toast(`Desconectado de ${network}`, 'success');
    const name = q('inspect-container-name').textContent;
    openInspect(containerId, name);
  } catch (err) {
    toast(`Error: ${err.message}`, 'error');
  }
}

function kv(label, value) {
  return `<div class="kv"><span class="kv-k">${esc(label)}</span><span class="kv-v">${esc(String(value ?? '—'))}</span></div>`;
}

// ── Ventana «En vivo» de un contenedor ─────────────────────────────────────
// Procesos y conexiones de un solo contenedor (/api/containers/{id}/actividad),
// más un historial de lo que aparece y desaparece mientras está abierta. Es un
// muestreo: lo que empieza y acaba entre dos lecturas no se ve.
const LIVE_REFRESH_MS = 1500;
const LIVE_MAX_EVENTS = 300;
// Tiempo que se resalta una fila recién aparecida.
const LIVE_FRESH_MS = 5000;
// Estados del kernel en los que la conexión sigue en uso; en los demás se está cerrando.
const LIVE_OPEN_STATES = new Set(['ESTABLISHED', 'SYN_RECV']);
const LIVE_STATE_NAMES = {
  ESTABLISHED: 'Abierta', SYN_RECV: 'Abriéndose', FIN_WAIT1: 'Cerrándose', FIN_WAIT2: 'Cerrándose',
  CLOSING: 'Cerrándose', LAST_ACK: 'Cerrándose', CLOSE_WAIT: 'Cerrada por el otro', TIME_WAIT: 'Recién cerrada',
};
const live = { id: null, timer: null, seq: 0, tab: 'procesos', paused: false, data: null, events: [], fresh: new Map() };

function openProcs(id, name) {
  closeLive();
  Object.assign(live, { id, tab: 'procesos', paused: false, data: null, events: [], fresh: new Map() });
  q('proc-container-name').textContent = name;
  q('live-pause').textContent = 'Pausar';
  q('live-updated').textContent = '';
  showModal('proc-modal');
  setLiveTab('procesos');
  loadLive();
}

function closeLive() {
  clearTimeout(live.timer);
  live.seq++; // descarta la respuesta que siga en camino
  live.id = null;
}

function toggleLivePause() {
  live.paused = !live.paused;
  q('live-pause').textContent = live.paused ? 'Reanudar' : 'Pausar';
  clearTimeout(live.timer);
  live.seq++;
  if (!live.paused) loadLive();
}

// La siguiente lectura se programa al acabar esta: no se acumulan si el servidor va lento.
async function loadLive() {
  const seq = ++live.seq;
  try {
    const res = await fetch(`/api/containers/${live.id}/actividad`);
    if (!res.ok) throw new Error(await apiError(res));
    const next = await res.json();
    if (seq !== live.seq) return;
    const now = Date.now();
    if (live.data?.activo && next.activo) {
      const { events, fresh } = liveChanges(live.data, next);
      const time = clockTime();
      live.events = [...events.map(e => ({ ...e, time })), ...live.events].slice(0, LIVE_MAX_EVENTS);
      fresh.forEach(key => live.fresh.set(key, now));
    }
    live.fresh.forEach((since, key) => { if (now - since > LIVE_FRESH_MS) live.fresh.delete(key); });
    live.data = next;
    q('live-updated').textContent = 'Actualizado ' + clockTime();
    renderLive();
  } catch (err) {
    if (seq !== live.seq) return;
    q('live-updated').textContent = 'Error: ' + err.message;
    if (!live.data) renderLive(err.message);
  }
  if (live.id && !live.paused) live.timer = setTimeout(loadLive, LIVE_REFRESH_MS);
}

function liveProcKey(p) { return `p:${p.pid}`; }
function liveConnKey(c) { return `c:${c.direccion}|${c.ip}|${c.puerto}|${c.puertoCliente}`; }

function liveConnText(c) {
  const peer = c.origen ? `${c.ip} (${c.origen})` : c.ip;
  return c.direccion === 'entrante' ? `${peer} → puerto ${c.puerto}` : `hacia ${peer}, puerto ${c.puerto}`;
}

// Diferencias entre dos lecturas: qué procesos y conexiones han aparecido y
// cuáles han terminado. No toca el DOM.
function liveChanges(prev, next) {
  const events = [], fresh = [];
  const add = (kind, what, text) => events.push({ kind, what, text });

  const before = new Map(prev.procesos.map(p => [p.pid, p]));
  const after = new Map(next.procesos.map(p => [p.pid, p]));
  after.forEach((p, pid) => {
    const old = before.get(pid);
    if (!old) {
      fresh.push(liveProcKey(p));
      add('new', 'Proceso nuevo', `${p.argumentos || p.nombre} (PID ${pid})`);
    } else if (old.nombre !== p.nombre) {
      add('info', 'Proceso', `${old.nombre} pasa a ejecutar ${p.nombre} (PID ${pid})`);
    }
  });
  before.forEach((p, pid) => {
    if (!after.has(pid)) add('end', 'Proceso terminado', `${p.argumentos || p.nombre} (PID ${pid})`);
  });

  // Con Docker caído o la lista recortada faltan conexiones que siguen abiertas:
  // compararlas daría cierres falsos.
  const partial = r => r.aviso || r.omitidas || !r.dueno;
  if (partial(prev.red) || partial(next.red)) return { events, fresh };
  const connsBefore = new Map(prev.red.conexiones.map(c => [liveConnKey(c), c]));
  const connsAfter = new Map(next.red.conexiones.map(c => [liveConnKey(c), c]));
  const isOpen = c => Boolean(c) && LIVE_OPEN_STATES.has(c.estado);
  connsAfter.forEach((c, key) => {
    const old = connsBefore.get(key);
    if (!old) fresh.push(key);
    if (isOpen(c) && !isOpen(old)) add('new', `Conexión ${c.direccion}`, liveConnText(c));
    else if (!old) add('info', `Conexión ${c.direccion} breve`, `${liveConnText(c)} (ya cerrada)`);
  });
  connsBefore.forEach((c, key) => {
    if (isOpen(c) && !isOpen(connsAfter.get(key))) add('end', 'Conexión cerrada', liveConnText(c));
  });
  return { events, fresh };
}

function setLiveTab(tab) {
  live.tab = tab;
  document.querySelectorAll('#proc-modal .conn-tab').forEach(b => {
    b.classList.toggle('active', b.dataset.tab === tab);
    b.setAttribute('aria-selected', b.dataset.tab === tab);
  });
  q('live-top-refresh').classList.toggle('hidden', tab !== 'comandos');
  q('live-body').classList.toggle('hidden', tab === 'comandos');
  q('live-top').classList.toggle('hidden', tab !== 'comandos');
  if (tab === 'comandos') loadLiveTop(); else renderLive();
}

function renderLive(error = '') {
  const d = live.data;
  if (!d) {
    q('live-cards').innerHTML = '';
    q('live-body').innerHTML = error ? `<p class="act-warn">Error: ${esc(error)}</p>` : '<p class="dim">Cargando...</p>';
    return;
  }
  if (!d.activo) {
    q('live-cards').innerHTML = '';
    q('live-body').innerHTML = `<p class="act-warn">No se puede ver la actividad en vivo: ${esc(d.motivo)}</p>` +
      '<p class="dim">La pestaña «Comandos» sí funciona.</p>';
    return;
  }
  const { consumo, red } = d;
  const isOpen = c => LIVE_OPEN_STATES.has(c.estado);
  q('live-cards').innerHTML = srvCard('CPU', actPct(consumo?.cpu), '100 % es un núcleo') +
    srvCard('RAM', fmtBytes(consumo?.memoria ?? 0), 'suma de sus procesos') +
    srvCard('Procesos', d.procesos.length, plural(d.procesos.reduce((n, p) => n + p.hilos, 0), 'hilo', 'hilos')) +
    srvCard('Conexiones', red.dueno ? red.total : '—', red.dueno ? `${red.conexiones.filter(isOpen).length} abiertas ahora` : 'sin red propia') +
    srvCard('Recibe', fmtRate(red.velocidad?.recibidosBps), 'por la red') +
    srvCard('Envía', fmtRate(red.velocidad?.enviadosBps), 'por la red');
  q('live-body').innerHTML = { procesos: renderLiveProcs, conexiones: renderLiveConns, cambios: renderLiveEvents }[live.tab]?.(d) ?? '';
}

function liveRow(key) { return live.fresh.has(key) ? '<tr class="live-new">' : '<tr>'; }

function renderLiveProcs(d) {
  if (!d.procesos.length) return `<p class="dim">Sin procesos: el contenedor está ${esc(STATUS_LABELS[d.estado] || d.estado)}.</p>`;
  const rows = [...d.procesos].sort((a, b) => (b.cpu || 0) - (a.cpu || 0) || a.pid - b.pid).map(p => {
    const detail = p.argumentos || p.nombre;
    return `${liveRow(liveProcKey(p))}${actNum(p.pid)}<td class="mono" title="${esc(detail)}">${esc(detail)}</td><td>${actUser(p.uid)}</td>` +
      `${actNum(actPct(p.cpu))}${actNum(fmtBytes(p.memoria))}${actNum(p.hilos)}<td>${esc(ACT_STATES[p.estado] || p.estado)}</td>${actNum(actAge(p.segundos))}</tr>`;
  }).join('');
  const hint = d.argumentos ? '' : '<p class="modal-hint">Aquí solo sale el nombre de cada proceso. La línea completa está en «Comandos» y puede llevar contraseñas.</p>';
  return hint + actTable([['PID', 1], ['Proceso', 0, 1], ['Usuario'], ['CPU', 1], ['RAM', 1], ['Hilos', 1], ['Estado'], ['Antigüedad', 1]], rows);
}

function liveNetNote(red) {
  if (red.aviso) return red.aviso;
  if (!red.tipo) return 'Docker todavía no ha dado los datos de red de este contenedor.';
  if (red.tipo === 'host') return 'Este contenedor usa la red del servidor: sus conexiones no se distinguen de las del resto. Están en Actividad › Conexiones, en «servidor».';
  if (red.tipo === 'ninguna') return 'Este contenedor no tiene red.';
  if (red.tipo === 'compartida') return `Comparte la red de «${red.dueno}»: se ven las conexiones de los dos.`;
  if (red.omitidas) return `Se muestran ${red.conexiones.length} conexiones; ${red.omitidas} quedan fuera por el tope de config.ini, y los cambios no las siguen.`;
  return '';
}

function renderLiveConns({ red }) {
  const note = liveNetNote(red);
  const noteHtml = note ? `<p class="act-warn live-note">${esc(note)}</p>` : '';
  if (!red.conexiones.length) return noteHtml + (red.dueno ? '<p class="dim">Ninguna conexión TCP en este momento.</p>' : '');
  const rows = red.conexiones.map(c => `${liveRow(liveConnKey(c))}<td>${c.direccion === 'entrante' ? 'Entra' : 'Sale'}</td>${actIp(c)}` +
    `<td>${actScope(c.ambito)}</td>${actNum(c.puerto)}${actNum(c.puertoCliente)}` +
    `<td title="${esc(c.estado)}">${esc(LIVE_STATE_NAMES[c.estado] || c.estado)}</td></tr>`).join('');
  return noteHtml + actTable([['Dirección'], ['IP', 0, 1], ['Red'], ['Puerto', 1], ['Puerto cliente', 1], ['Estado']], rows);
}

function renderLiveEvents() {
  const hint = '<p class="modal-hint">Lo que ha cambiado desde que abriste esta ventana. Lo que dura menos de 2 segundos puede no aparecer.</p>';
  if (!live.events.length) return hint + '<p class="dim">Sin cambios todavía.</p>';
  return `${hint}<ul class="live-events">${live.events.map(e =>
    `<li class="live-${e.kind}"><time class="mono dim">${e.time}</time><strong>${esc(e.what)}</strong><span class="mono">${esc(e.text)}</span></li>`).join('')}</ul>`;
}

// «Comandos» es docker top: enseña la línea completa y no necesita pid: host.
async function loadLiveTop() {
  const id = live.id;
  const box = q('live-top');
  box.innerHTML = '<p class="dim">Cargando...</p>';
  try {
    const res = await fetch(`/api/containers/${id}/processes`);
    if (!res.ok) throw new Error(await apiError(res));
    const d = await res.json();
    if (id !== live.id) return;
    const header = `<tr>${(d.titles || []).map(t => `<th>${esc(t)}</th>`).join('')}</tr>`;
    const rows = (d.processes || []).map(p => `<tr>${p.map(c => `<td>${esc(c)}</td>`).join('')}</tr>`).join('');
    box.innerHTML = `<div class="table-wrapper"><table><thead>${header}</thead><tbody>${rows}</tbody></table></div>`;
  } catch (err) {
    if (id === live.id) box.innerHTML = `<p class="act-warn">Error: ${esc(err.message)}</p>`;
  }
}

// ── Terminal modal ─────────────────────────────────────────────────────────
function openTerminal(id, name) {
  q('term-container-name').textContent = name;
  q('term-status').textContent = 'Conectando...';
  showModal('term-modal');

  if (termWs) termWs.close();
  if (term) { term.dispose(); term = null; }
  if (termResizeObserver) { termResizeObserver.disconnect(); termResizeObserver = null; }

  const container = q('terminal-container');
  container.innerHTML = '';

  term = new Terminal({
    cursorBlink: true,
    fontSize: 13,
    fontFamily: "'Cascadia Code', 'Fira Code', Consolas, monospace",
    theme: {
      background: '#010409', foreground: '#c9d1d9', cursor: '#58a6ff',
      black: '#0d1117', red: '#f85149', green: '#3fb950', yellow: '#d29922',
      blue: '#58a6ff', magenta: '#bc8cff', cyan: '#39c5cf', white: '#b1bac4',
      brightBlack: '#6e7681', brightWhite: '#f0f6fc',
    },
    scrollback: 5000,
  });

  fitAddon = new FitAddon.FitAddon();
  term.loadAddon(fitAddon);
  term.open(container);
  setTimeout(() => fitAddon.fit(), 50);

  termResizeObserver = new ResizeObserver(() => {
    if (fitAddon) fitAddon.fit();
  });
  termResizeObserver.observe(container);

  const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
  termWs = new WebSocket(`${proto}//${location.host}/ws/containers/${id}/exec`);
  termWs.binaryType = 'arraybuffer';

  termWs.onopen = () => {
    q('term-status').textContent = 'Conectado';
    if (term && termWs.readyState === WebSocket.OPEN) {
      termWs.send(JSON.stringify({ type: 'resize', rows: term.rows, cols: term.cols }));
    }
  };

  termWs.onmessage = (e) => {
    if (!term) return;
    if (e.data instanceof ArrayBuffer) {
      term.write(new Uint8Array(e.data));
    } else {
      term.write(e.data);
    }
  };

  termWs.onclose = () => {
    q('term-status').textContent = 'Desconectado';
    if (term) term.write('\r\n\x1b[33m[Sesión cerrada]\x1b[0m\r\n');
  };

  termWs.onerror = () => {
    if (term) term.write('\r\n\x1b[31m[Error de conexión]\x1b[0m\r\n');
  };

  term.onData(data => {
    if (termWs && termWs.readyState === WebSocket.OPEN) {
      termWs.send(new TextEncoder().encode(data));
    }
  });

  term.onResize(({ rows, cols }) => {
    if (termWs && termWs.readyState === WebSocket.OPEN) {
      termWs.send(JSON.stringify({ type: 'resize', rows, cols }));
    }
  });
}

function closeTerminal() {
  closeModal('term-modal');
  if (termWs) { termWs.close(); termWs = null; }
  if (term) { term.dispose(); term = null; }
  if (termResizeObserver) { termResizeObserver.disconnect(); termResizeObserver = null; }
}

// ── Create container modal ─────────────────────────────────────────────────
async function openCreate() {
  q('c-image').value = ''; q('c-name').value = '';
  q('c-command').value = '';
  q('c-restart').value = 'unless-stopped';
  q('ports-list').innerHTML = '';
  q('env-list').innerHTML = '';
  q('vol-list').innerHTML = '';
  q('create-error').classList.add('hidden');

  // Populate networks
  try {
    const res = await fetch('/api/networks');
    const nets = await res.json();
    q('c-network').innerHTML = '<option value="">Por defecto</option>' +
      nets.map(n => `<option value="${esc(n.name)}">${esc(n.name)}</option>`).join('');
  } catch (_) {}

  showModal('create-modal');
  setTimeout(() => q('c-image').focus(), 50);
}

function addRow(listId, placeholder) {
  const list = q(listId);
  const row = document.createElement('div');
  row.className = 'dynamic-row';
  row.innerHTML = `
    <input type="text" class="form-input" placeholder="${esc(placeholder)}" />
    <button class="btn-red btn-xs" onclick="this.parentElement.remove()">&#x2715;</button>`;
  list.appendChild(row);
  row.querySelector('input').focus();
}

function getRows(listId) {
  return [...q(listId).querySelectorAll('input')].map(i => i.value).filter(v => v.trim());
}

async function submitCreate() {
  const image = q('c-image').value.trim();
  if (!image) {
    showCreateError('La imagen es obligatoria');
    return;
  }
  q('create-error').classList.add('hidden');

  const body = {
    image,
    name: q('c-name').value.trim() || undefined,
    restart_policy: q('c-restart').value,
    network: q('c-network').value || undefined,
    command: q('c-command').value.trim() || undefined,
    ports: getRows('ports-list'),
    env: getRows('env-list'),
    volumes: getRows('vol-list'),
  };

  try {
    const res = await fetch('/api/containers/create', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    const d = await res.json();
    if (!res.ok) throw new Error(d.detail || JSON.stringify(d));
    toast(`Contenedor "${d.name}" creado`, 'success');
    closeModal('create-modal');
    setTimeout(loadContainers, 800);
  } catch (err) {
    showCreateError(err.message);
  }
}

function showCreateError(msg) {
  const el = q('create-error');
  el.textContent = msg;
  el.classList.remove('hidden');
}

// ── Image history modal ────────────────────────────────────────────────────
async function openHistory(id, name) {
  q('history-image-name').textContent = name;
  q('history-body').innerHTML = '<p class="dim" style="padding:20px">Cargando...</p>';
  showModal('history-modal');
  try {
    const res = await fetch(`/api/images/${id}/history`);
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const list = await res.json();
    const rows = list.map(h => `<tr>
      <td>${h.tags.length ? h.tags.map(t => `<span class="port-tag">${esc(t)}</span>`).join('') : '<span class="dim">—</span>'}</td>
      <td><span class="mono" style="font-size:11px">${esc(h.created_by || '<vacío>')}</span></td>
      <td style="white-space:nowrap">${h.size > 0 ? fmtBytes(h.size) : '<span class="dim">0 B</span>'}</td>
    </tr>`).join('');
    q('history-body').innerHTML = `<div class="table-wrapper">
      <table><thead><tr><th>Tag</th><th>Comando</th><th>Tamaño</th></tr></thead>
      <tbody>${rows}</tbody></table></div>`;
  } catch (err) {
    q('history-body').innerHTML =
      `<p style="color:var(--red);padding:20px">Error: ${esc(err.message)}</p>`;
  }
}

// ── System info ────────────────────────────────────────────────────────────
async function openSystemInfo() {
  q('sysinfo-body').innerHTML = '<p class="dim">Cargando...</p>';
  try {
    const res = await fetch('/api/system/info');
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const d = await res.json();
    const panel = (title, rows) => `<section class="srv-panel"><h3>${title}</h3>${rows}</section>`;
    q('sysinfo-body').innerHTML = `<div class="srv-grid">
      ${panel('Host', kv('Hostname', d.hostname) + kv('IP del host', d.host_ip) +
        kv('Sistema operativo', d.os) + kv('Kernel', d.kernel) + kv('Arquitectura', d.arch) +
        kv('CPUs', d.cpus) + kv('Memoria total', d.memory_gb + ' GB') +
        (d.host_ip ? `<a class="port-tag port-link sys-link" href="http://${esc(d.host_ip)}" target="_blank" rel="noopener">Abrir http://${esc(d.host_ip)} en navegador</a>` : ''))}
      ${panel('Docker', kv('DockerManager', 'v' + d.app_version) + kv('Docker versión', d.docker_version) +
        kv('API versión', d.api_version) + kv('Storage driver', d.storage_driver) + kv('Logging driver', d.logging_driver))}
      ${panel('Recursos', kv('Contenedores corriendo', d.containers_running) +
        kv('Contenedores detenidos', d.containers_stopped) + kv('Imágenes', d.images))}
    </div>`;
  } catch (err) {
    q('sysinfo-body').innerHTML = `<p style="color:var(--red)">Error: ${esc(err.message)}</p>`;
  }
}

// ── Servidor ───────────────────────────────────────────────────────────────
// Métricas del host (/api/system/metrics). Solo se consultan con la vista
// abierta: el resto del tiempo basta con la barra de la cabecera.
const SERVER_REFRESH_MS = 3000;
const SERVER_PCT_WARN = 70;
const SERVER_PCT_CRIT = 90;
const serverState = { timer: null, chart: null, buf: { labels: [], cpu: [], mem: [], temp: [] } };

function openServer() {
  closeServer();
  serverState.buf = { labels: [], cpu: [], mem: [], temp: [] };
  q('srv-cards').innerHTML = '<p class="dim">Cargando...</p>';
  ['srv-cores', 'srv-temps', 'srv-mem', 'srv-sys'].forEach(id => { q(id).innerHTML = ''; });
  q('srv-updated').textContent = '';
  initServerChart();
  serverState.timer = setInterval(loadServerMetrics, SERVER_REFRESH_MS);
  loadServerMetrics();
}

function closeServer() {
  if (serverState.timer) { clearInterval(serverState.timer); serverState.timer = null; }
  if (serverState.chart) { serverState.chart.destroy(); serverState.chart = null; }
}

async function loadServerMetrics() {
  try {
    const res = await fetch('/api/system/metrics');
    if (!res.ok) throw new Error(await apiError(res));
    const d = await res.json();
    // La respuesta puede llegar después de salir de la vista.
    if (!serverState.timer) return;
    renderServer(d);
    pushServerChart(d);
    q('srv-updated').textContent = 'Actualizado ' + clockTime();
  } catch (err) {
    q('srv-updated').textContent = 'Error: ' + err.message;
  }
}

function levelOf(val, warn, crit) {
  if (val == null) return '';
  return val >= crit ? 'crit' : val >= warn ? 'warn' : '';
}

function srvBar(pct, level) {
  const cls = level === 'crit' ? 'bar-danger' : level === 'warn' ? 'bar-warn' : 'bar-cpu';
  return `<div class="bar-wrap"><div class="bar ${cls}" style="width:${Math.min(100, Math.max(0, pct))}%"></div></div>`;
}

function srvCard(label, value, sub, level = '') {
  return `<div class="sum-card srv-card ${level}"><div class="sum-val">${value}</div>` +
    `<div class="sum-label">${label}</div><div class="sum-sub">${sub}</div></div>`;
}

function renderServer(d) {
  const { cpu, memory: mem, swap, disk } = d;
  const temp = d.cpu_temp;
  const load = cpu.load_avg;
  const cores = cpu.cores_logical || 1;
  const freq = cpu.freq_mhz ? ` · ${cpu.freq_mhz} MHz` : '';
  q('srv-cards').innerHTML =
    srvCard('CPU', `${cpu.pct.toFixed(1)}<small>%</small>`, `${plural(cores, 'núcleo', 'núcleos')}${freq}`,
      levelOf(cpu.pct, SERVER_PCT_WARN, SERVER_PCT_CRIT)) +
    // Carga por encima del número de núcleos = hay procesos esperando CPU.
    srvCard('Carga', load ? load[0].toFixed(2) : '—', load ? `5m ${load[1].toFixed(2)} · 15m ${load[2].toFixed(2)}` : 'no disponible',
      load ? levelOf(load[0] / cores * 100, SERVER_PCT_WARN, 100) : '') +
    srvCard('RAM', `${mem.pct.toFixed(1)}<small>%</small>`, `${fmtBytes(mem.used)} / ${fmtBytes(mem.total)}`,
      levelOf(mem.pct, SERVER_PCT_WARN, SERVER_PCT_CRIT)) +
    srvCard('Swap', swap.total ? `${swap.pct.toFixed(1)}<small>%</small>` : '—',
      swap.total ? `${fmtBytes(swap.used)} / ${fmtBytes(swap.total)}` : 'sin swap',
      swap.total ? levelOf(swap.pct, SERVER_PCT_WARN, SERVER_PCT_CRIT) : '') +
    srvCard('Disco', `${disk.pct.toFixed(1)}<small>%</small>`, `${fmtBytes(disk.used)} / ${fmtBytes(disk.total)}`,
      levelOf(disk.pct, SERVER_PCT_WARN, SERVER_PCT_CRIT)) +
    srvCard('Temp. CPU', temp != null ? `${temp.toFixed(0)}<small>°C</small>` : '—',
      temp != null ? 'sensor más caliente' : 'sin sensor de CPU',
      levelOf(temp, d.thresholds.temp_warn, d.thresholds.temp_crit)) +
    srvCard('Encendido', fmtUptime(d.uptime_seconds), 'desde ' + new Date(d.boot_time).toLocaleString('es'));

  q('srv-cores').innerHTML = cpu.per_core.map((pct, i) =>
    `<div class="srv-row"><span class="srv-row-k">#${i}</span>` +
    `${srvBar(pct, levelOf(pct, SERVER_PCT_WARN, SERVER_PCT_CRIT))}<span class="srv-row-v">${pct.toFixed(0)}%</span></div>`
  ).join('');

  q('srv-temps').innerHTML = d.temperatures.length
    ? d.temperatures.map(t =>
        `<div class="srv-row" title="${esc(t.sensor)} · aviso ${t.high}°C · crítica ${t.critical}°C">` +
        `<span class="srv-row-k">${esc(t.label)}</span>` +
        `${srvBar(t.current / t.critical * 100, levelOf(t.current, t.high, t.critical))}` +
        `<span class="srv-row-v">${t.current.toFixed(1)}°C</span></div>`).join('') +
      d.fans.map(f => kv(f.label, `${f.rpm} RPM`)).join('')
    : '<p class="dim">El hardware no publica sensores de temperatura (habitual en máquinas virtuales).</p>';

  q('srv-mem').innerHTML =
    kv('Total', fmtBytes(mem.total)) + kv('En uso', fmtBytes(mem.used)) +
    kv('Disponible', fmtBytes(mem.available)) +
    (mem.cached != null ? kv('Caché', fmtBytes(mem.cached)) : '') +
    (mem.buffers != null ? kv('Buffers', fmtBytes(mem.buffers)) : '') +
    kv('Swap', swap.total ? `${fmtBytes(swap.used)} / ${fmtBytes(swap.total)}` : 'sin swap');

  q('srv-sys').innerHTML =
    kv('Disco medido', disk.path) + kv('Libre', fmtBytes(disk.free)) +
    kv('Lectura', fmtRate(disk.read_bps)) + kv('Escritura', fmtRate(disk.write_bps)) +
    kv('Núcleos', `${cores} lógicos${cpu.cores_physical ? ` · ${cpu.cores_physical} físicos` : ''}`) +
    (cpu.freq_mhz ? kv('Frecuencia', `${cpu.freq_mhz} MHz${cpu.freq_max_mhz ? ` (máx. ${cpu.freq_max_mhz})` : ''}`) : '') +
    (load ? kv('Carga 1/5/15', load.map(v => v.toFixed(2)).join(' · ')) : '');
}

function initServerChart() {
  const b = serverState.buf;
  const line = (label, data, color, fill) => ({
    label, data, borderColor: color, backgroundColor: fill, fill: true,
    tension: 0.4, pointRadius: 0, borderWidth: 2, spanGaps: true,
  });
  serverState.chart = new Chart(q('srv-chart').getContext('2d'), {
    type: 'line',
    data: {
      labels: b.labels,
      datasets: [
        line('CPU %', b.cpu, '#58a6ff', 'rgba(88,166,255,0.08)'),
        line('RAM %', b.mem, '#3fb950', 'rgba(63,185,80,0.08)'),
        line('Temp. CPU °C', b.temp, '#f85149', 'rgba(248,81,73,0.05)'),
      ],
    },
    options: {
      responsive: true, maintainAspectRatio: false,
      animation: { duration: 0 },
      interaction: { mode: 'index', intersect: false },
      scales: {
        x: { display: false },
        // Porcentajes y grados comparten eje: las temperaturas de trabajo
        // caen dentro de 0-100 y así no hace falta un segundo eje.
        y: { min: 0, max: 100, ticks: { color: '#8b949e', font: { size: 11 } }, grid: { color: '#21262d' } },
      },
      plugins: {
        legend: { labels: { color: '#8b949e', font: { size: 11 }, boxWidth: 12 } },
        tooltip: {
          backgroundColor: '#161b22', borderColor: '#30363d', borderWidth: 1,
          titleColor: '#8b949e', bodyColor: '#c9d1d9',
        },
      },
    },
  });
}

function pushServerChart(d) {
  const b = serverState.buf;
  b.labels.push(clockTime()); b.cpu.push(d.cpu.pct); b.mem.push(d.memory.pct); b.temp.push(d.cpu_temp);
  if (b.labels.length > MAX_CHART_PTS) { b.labels.shift(); b.cpu.shift(); b.mem.shift(); b.temp.shift(); }
  if (serverState.chart) serverState.chart.update('none');
}

function clockTime() {
  return new Date().toLocaleTimeString('es', { hour: '2-digit', minute: '2-digit', second: '2-digit' });
}

function fmtRate(bps) { return bps == null ? '—' : fmtBytes(bps) + '/s'; }

function fmtUptime(secs) {
  const days = Math.floor(secs / 86400);
  const hours = Math.floor(secs % 86400 / 3600);
  const mins = Math.floor(secs % 3600 / 60);
  return days ? `${days}<small>d</small> ${hours}<small>h</small>` : `${hours}<small>h</small> ${mins}<small>m</small>`;
}

// ── Prune ──────────────────────────────────────────────────────────────────
async function confirmPrune() {
  if (!confirm('¿Eliminar los contenedores parados, las imágenes sin etiqueta y los volúmenes y redes sin uso?')) return;
  try {
    const res = await fetch('/api/system/prune', { method: 'POST' });
    const d = await res.json();
    if (!res.ok) throw new Error(d.detail);
    toast(`Prune OK — ${d.freed_mb} MB liberados`, 'success');
    setTimeout(loadAll, 800);
  } catch (err) {
    toast(`Error: ${err.message}`, 'error');
  }
}

// ── Limpieza selectiva ─────────────────────────────────────────────────────
// Vista previa de imágenes y volúmenes en desuso con cierta antigüedad. El
// servidor recalcula la lista al borrar, así que lo mostrado es orientativo.
let cleanupData = null;

async function openCleanup() {
  cleanupData = null;
  q('cleanup-days').value = '';
  await loadCleanup();
}

async function loadCleanup() {
  const days = q('cleanup-days').value.trim();
  q('cleanup-list').innerHTML = '<span class="dim">Buscando...</span>';
  q('cleanup-run-btn').disabled = true;
  try {
    const res = await fetch('/api/limpieza' + (days ? `?dias=${encodeURIComponent(days)}` : ''));
    const d = await res.json();
    if (!res.ok) throw new Error(d.detail || JSON.stringify(d));
    cleanupData = d;
    q('cleanup-days').value = d.dias;
    renderCleanup();
  } catch (err) {
    cleanupData = null;
    q('cleanup-list').innerHTML = `<span style="color:var(--red)">Error: ${esc(err.message)}</span>`;
  }
}

function cleanupTypes() {
  const types = [];
  if (q('cleanup-images').checked) types.push('imagenes');
  if (q('cleanup-volumes').checked) types.push('volumenes');
  return types;
}

function renderCleanup() {
  if (!cleanupData) return;
  const types = cleanupTypes();
  const imgs = types.includes('imagenes') ? cleanupData.imagenes : [];
  const vols = types.includes('volumenes') ? cleanupData.volumenes : [];
  const mb = imgs.reduce((t, i) => t + i.size_mb, 0).toFixed(1);
  const imgRows = imgs.map(i => `<tr>
    <td>${i.tags.length ? i.tags.map(t => `<span class="port-tag">${esc(t)}</span>`).join(' ') : '<span class="dim">sin tag</span>'}</td>
    <td><span class="mono dim">${esc(i.id)}</span></td><td>${i.size_mb} MB</td><td>${esc(i.created)}</td></tr>`).join('');
  const volRows = vols.map(v => `<tr>
    <td><span class="mono">${esc(v.name)}</span></td>
    <td><span class="dim">${esc(v.driver)}</span></td><td>—</td><td>${esc(v.created)}</td></tr>`).join('');
  q('cleanup-list').innerHTML = (imgs.length || vols.length)
    ? `<p class="dim" style="font-size:12px;margin:8px 0">${plural(imgs.length, 'imagen', 'imágenes')} (${mb} MB) · ${plural(vols.length, 'volumen', 'volúmenes')}</p>
       <div class="table-wrapper"><table><tbody>${imgRows}${volRows}</tbody></table></div>`
    : '<p class="dim" style="margin-top:8px">Nada que limpiar con estos filtros.</p>';
  q('cleanup-run-btn').disabled = !(imgs.length || vols.length);
}

async function runCleanup() {
  const types = cleanupTypes();
  if (!cleanupData || !types.length) return;
  const warn = types.includes('volumenes') ? ' Los datos de los volúmenes se perderán de forma permanente.' : '';
  if (!confirm(`¿Borrar los recursos listados?${warn}`)) return;
  q('cleanup-run-btn').disabled = true;
  try {
    const res = await fetch('/api/limpieza', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ dias: cleanupData.dias, tipos: types }),
    });
    const d = await res.json();
    if (!res.ok) throw new Error(d.detail || JSON.stringify(d));
    const msg = `Limpieza: ${plural(d.images_deleted.length, 'imagen', 'imágenes')}, ` +
      `${plural(d.volumes_deleted.length, 'volumen', 'volúmenes')} · ${d.freed_mb} MB`;
    if (d.errors.length) {
      toast(`${msg} · ${d.errors.length} no se pudieron borrar: ${d.errors.map(e => e.item).join(', ')}`, 'error');
    } else {
      toast(msg, 'success');
    }
    setTimeout(loadAll, 600);
    await loadCleanup();
  } catch (err) {
    toast(`Error: ${err.message}`, 'error');
    q('cleanup-run-btn').disabled = false;
  }
}

// ── Eventos ────────────────────────────────────────────────────────────────
// Historial guardado por el servidor (/api/eventos). Se filtra en el navegador.
const EVENTS_REFRESH_MS = 10000;
const EVENTS_LIMIT = 2000;
const EVENT_TYPES = {
  creado: ['Creado', ''], arrancado: ['Arrancado', 'ok'], parado: ['Parado', ''], terminado: ['Terminado', ''],
  caida: ['Caída', 'bad'], sin_memoria: ['Sin memoria', 'bad'], pausado: ['Pausado', ''], reanudado: ['Reanudado', ''],
  salud_bien: ['Sano', 'ok'], salud_mal: ['Con fallos', 'bad'], borrado: ['Borrado', ''],
};
// Solo los códigos con un significado fijo; los demás los decide cada aplicación.
const EXIT_CODES = {
  125: 'Docker no pudo arrancarlo', 126: 'el comando no se puede ejecutar', 127: 'comando no encontrado',
  134: 'abortado (SIGABRT)', 137: 'matado (SIGKILL)', 139: 'violación de segmento (SIGSEGV)', 143: 'terminado (SIGTERM)',
};
const eventsState = { data: null, timer: null };

function openEvents() {
  closeEvents();
  eventsState.timer = setInterval(loadEvents, EVENTS_REFRESH_MS);
  return loadEvents();
}

function closeEvents() {
  clearInterval(eventsState.timer);
  eventsState.timer = null;
}

async function loadEvents() {
  try {
    const res = await fetch(`/api/eventos?limite=${EVENTS_LIMIT}`);
    if (!res.ok) throw new Error(await apiError(res));
    eventsState.data = await res.json();
    fillEventContainers();
    renderEvents();
  } catch (err) {
    // Con datos en pantalla, un fallo puntual no los borra.
    if (!eventsState.data) q('events-list').innerHTML = `<span style="color:var(--red)">Error: ${esc(err.message)}</span>`;
  }
}

function fillEventContainers() {
  const sel = q('events-container'), current = sel.value;
  const names = [...new Set(eventsState.data.eventos.map(e => e.contenedor))].sort((a, b) => a.localeCompare(b));
  if (current && !names.includes(current)) names.push(current);
  sel.innerHTML = '<option value="">Todos</option>' + names.map(n => `<option value="${esc(n)}">${esc(n)}</option>`).join('');
  sel.value = current;
}

function eventIsProblem(e) { return EVENT_TYPES[e.tipo]?.[1] === 'bad'; }

function eventDetail(e) {
  if (e.codigo == null) return '';
  return `código ${e.codigo}${EXIT_CODES[e.codigo] ? `: ${EXIT_CODES[e.codigo]}` : ''}`;
}

function eventRow(e) {
  const [label, level] = EVENT_TYPES[e.tipo] || [e.tipo, ''];
  const time = new Date(e.momento * 1000).toLocaleTimeString('es');
  return `<tr><td>${time}</td><td><span class="status-dot ev-${level || 'none'}">${esc(label)}</span></td>
    <td><span class="mono">${esc(e.contenedor)}</span></td><td><span class="dim">${esc(e.stack)}</span></td><td>${esc(eventDetail(e))}</td></tr>`;
}

// Agrupados por día, con los problemas de cada uno en la cabecera.
function eventsHtml(rows) {
  const days = new Map();
  rows.forEach(e => {
    const day = new Date(e.momento * 1000).toLocaleDateString('es', { weekday: 'long', day: 'numeric', month: 'long' });
    if (!days.has(day)) days.set(day, []);
    days.get(day).push(e);
  });
  return [...days].map(([day, list]) => {
    const bad = list.filter(eventIsProblem).length;
    return `<h3 class="conn-group ev-day">${esc(day)} <span class="dim">· ${plural(list.length, 'evento', 'eventos')}</span>${bad ? ` <span class="conn-bad">· ${plural(bad, 'problema', 'problemas')}</span>` : ''}</h3>` +
      connTable(['Hora', 'Evento', 'Contenedor', 'Stack', 'Detalle'], list.map(eventRow).join(''));
  }).join('');
}

function renderEvents() {
  const d = eventsState.data;
  if (!d) return;
  const name = q('events-container').value, onlyBad = q('events-bad').checked;
  const rows = d.eventos.filter(e => (!name || e.contenedor === name) && (!onlyBad || eventIsProblem(e)));
  const keep = d.retencion_dias > 0 ? `Se guardan ${d.retencion_dias} días.` : 'Se guardan sin límite de tiempo.';
  q('events-hint').textContent = (d.activo
    ? `Arranques, paradas, caídas y cambios de salud de los contenedores. ${keep}`
    : 'El historial de eventos está desactivado ([registro] eventos en config.ini): solo se ve lo guardado antes.')
    + (d.eventos.length >= EVENTS_LIMIT ? ` Solo se muestran los ${EVENTS_LIMIT} más recientes.` : '');
  q('events-list').innerHTML = eventsHtml(rows) || `<p class="dim">${onlyBad ? 'Ningún problema registrado.' : 'Sin eventos todavía.'}</p>`;
}

// ── Avisos ─────────────────────────────────────────────────────────────────
// Lo enviado por Telegram (/api/avisos), lo más reciente arriba. Se filtra en el navegador.
const ALERTS_REFRESH_MS = 5000;
const ALERTS_LIMIT = 1000;
const alertsState = { data: null, timer: null, html: null };

function openAlerts() {
  closeAlerts();
  alertsState.timer = setInterval(loadAlerts, ALERTS_REFRESH_MS);
  return loadAlerts();
}

function closeAlerts() {
  clearInterval(alertsState.timer);
  alertsState.timer = null;
}

async function loadAlerts() {
  try {
    const res = await fetch(`/api/avisos?limite=${ALERTS_LIMIT}`);
    if (!res.ok) throw new Error(await apiError(res));
    alertsState.data = await res.json();
    fillAlertCategories();
    renderAlerts();
  } catch (err) {
    // Con datos en pantalla, un fallo puntual no los borra.
    if (!alertsState.data) q('alerts-output').innerHTML = `<span style="color:var(--red)">Error: ${esc(err.message)}</span>`;
  }
}

function fillAlertCategories() {
  const sel = q('alerts-category'), current = sel.value;
  const names = [...new Set(alertsState.data.avisos.map(a => a.categoria))].sort();
  if (current && !names.includes(current)) names.push(current);
  sel.innerHTML = '<option value="">Todas</option>' + names.map(n => `<option value="${esc(n)}">${esc(n)}</option>`).join('');
  sel.value = current;
}

// Criticidad que da el servidor: etiqueta y clase de color.
const ALERT_LEVELS = { critico: ['Crítico', 'crit'], error: ['Error', 'err'], advertencia: ['Advertencia', 'warn'], info: ['Info', 'info'] };

function alertHtml(a) {
  const [level, cls] = ALERT_LEVELS[a.criticidad] || ALERT_LEVELS.info;
  const failed = a.entregados < a.destinatarios;
  const note = !failed ? '' : a.entregados
    ? `Solo llegó a ${a.entregados} de ${a.destinatarios} destinatarios` : 'No se pudo entregar por Telegram';
  const time = new Date(a.momento * 1000).toLocaleString('es', { dateStyle: 'short', timeStyle: 'medium' });
  return `<div class="feed-line alert-line"><span class="feed-time">${esc(time)}</span>` +
    `<span class="alert-level ${cls}">${level}</span>` +
    `<span class="alert-cat">${esc(a.categoria)}</span>` +
    `<span class="feed-text">${esc(a.texto)}${note ? `\n<span class="ev-bad">${note}</span>` : ''}</span></div>`;
}

function renderAlerts() {
  const d = alertsState.data;
  if (!d) return;
  const category = q('alerts-category').value, level = q('alerts-level').value, text = q('alerts-filter').value.trim().toLowerCase();
  const rows = d.avisos.filter(a => (!category || a.categoria === category) && (!level || a.criticidad === level)
    && (!text || a.texto.toLowerCase().includes(text)));
  const keep = d.retencion_dias > 0 ? `Se guardan ${d.retencion_dias} días.` : 'Se guardan sin límite de tiempo.';
  q('alerts-hint').textContent = (d.activo
    ? `Los mismos avisos que llegan a Telegram. ${keep}`
    : 'Telegram no está activo: solo se ve lo enviado antes. Se configura en Ajustes › Avisos.')
    + (d.avisos.length >= ALERTS_LIMIT ? ` Solo se muestran los ${ALERTS_LIMIT} más recientes.` : '');
  q('alerts-count').textContent = plural(rows.length, 'aviso', 'avisos');
  const html = rows.map(alertHtml).join('')
    || `<span class="dim">${d.avisos.length ? 'Ningún aviso coincide con el filtro.' : 'Sin avisos todavía.'}</span>`;
  // Sin cambios no se repinta: se perdería el texto seleccionado.
  if (html === alertsState.html) return;
  alertsState.html = html;
  q('alerts-output').innerHTML = html;
}

// ── Registros ──────────────────────────────────────────────────────────────
// Logs en vivo de varios contenedores por un solo WebSocket. El servidor marca
// qué líneas son fallos; el texto y «solo errores» se filtran aquí.
const FEED_MAX_LINES = 5000;
const FEED_MAX_CONTAINERS = 20;
const FEED_COLORS = 8;
const FEED_KEY = 'dm-registros';
// Margen para dar por hecho que se está al final de la consola.
const FEED_BOTTOM_PX = 24;
const feed = {
  ws: null, selected: new Set(), restored: false, colors: new Map(), lines: [], dropped: 0,
  onlyBad: false, paused: false, follow: true, unseen: 0, shown: 0, lastDay: '',
};

async function openFeed() {
  if (!data.containers.length) await loadContainers();
  if (currentView !== 'registros') return;  // se cambió de sección mientras cargaba
  if (!feed.restored) {
    feed.restored = true;
    feed.selected = new Set(savedFeed());
  }
  const names = new Set(data.containers.map(c => c.name));
  [...feed.selected].filter(n => !names.has(n)).forEach(n => feed.selected.delete(n));
  paintFeedPicker();
  connectFeed();
}

function savedFeed() {
  try {
    const names = JSON.parse(localStorage.getItem(FEED_KEY));
    return Array.isArray(names) ? names.slice(0, FEED_MAX_CONTAINERS) : [];
  } catch (_) { return []; }
}

function closeFeed() {
  if (!feed.ws) return;
  feed.ws.onclose = feed.ws.onmessage = null;
  feed.ws.close();
  feed.ws = null;
}

function feedRowHtml(c, child) {
  const on = feed.selected.has(c.name);
  const [cls, label] = hasFault(c) ? ['s-exited', 'Con fallos'] : c.status === 'running' ? ['s-running', 'En marcha'] : ['s-other', 'Parado'];
  return `<label class="logs-row ${child ? 'child' : ''} ${on ? `feed-c${feedColor(c.name)}` : ''} ${c.status === 'running' ? '' : 'off'}">` +
    `<input type="checkbox" class="sel-box" data-name="${esc(c.name)}" ${on ? 'checked' : ''} onchange="toggleFeed(this.dataset.name)" />` +
    `<span class="logs-name" title="${esc(c.name)}">${esc(c.name)}</span><span class="logs-bad" data-bad="${esc(c.name)}"></span>` +
    `<span class="status-dot ${cls}" role="img" aria-label="${label}" title="${label}"></span></label>`;
}

// Un grupo de un solo contenedor no lleva cabecera: repetiría el nombre.
function feedPickerHtml(containers) {
  const groups = new Map();
  [...containers].sort((a, b) => a.name.localeCompare(b.name)).forEach(c => {
    const key = groupKeyOf(c);
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(c);
  });
  return [...groups].sort(([a], [b]) => groupTitleOf(a).localeCompare(groupTitleOf(b))).map(([key, items]) => {
    if (items.length === 1) return `<div class="logs-group">${feedRowHtml(items[0], false)}</div>`;
    const title = esc(groupTitleOf(key)), on = items.filter(c => feed.selected.has(c.name)).length;
    return `<div class="logs-group" role="group" aria-label="${title}"><label class="logs-row group">` +
      `<input type="checkbox" class="sel-box" data-group="${esc(key)}" ${on === items.length ? 'checked' : ''} ${on && on < items.length ? 'data-partial' : ''} onchange="toggleFeedGroup(this.dataset.group)" />` +
      `<span class="logs-name" title="${title}">${title}</span><span class="dim">${on ? `${on}/` : ''}${items.length}</span></label>` +
      `${items.map(c => feedRowHtml(c, true)).join('')}</div>`;
  }).join('');
}

function paintFeedPicker() {
  const picker = q('feed-picker');
  // Al repintar se perdería el foco de quien elige con el teclado.
  const { name, group } = picker.contains(document.activeElement) ? document.activeElement.dataset : {};
  picker.innerHTML = feedPickerHtml(data.containers) || '<div class="empty">No hay contenedores.</div>';
  picker.querySelectorAll('input').forEach(input => {
    input.indeterminate = 'partial' in input.dataset;
    if ((name && input.dataset.name === name) || (group && input.dataset.group === group)) input.focus();
  });
  q('feed-selected').textContent = feed.selected.size ? plural(feed.selected.size, 'elegido', 'elegidos') : '';
  q('feed-none').classList.toggle('hidden', !feed.selected.size);
}

// El color menos usado: no se repite ninguno hasta que hay más contenedores que colores.
function feedColor(name) {
  if (!feed.colors.has(name)) {
    const uses = Array(FEED_COLORS).fill(0);
    feed.colors.forEach(color => uses[color]++);
    feed.colors.set(name, uses.indexOf(Math.min(...uses)));
  }
  return feed.colors.get(name);
}

function selectFeed(names) {
  if (names.length > FEED_MAX_CONTAINERS) {
    toast(`Como mucho ${FEED_MAX_CONTAINERS} contenedores a la vez`, 'error');
    paintFeedPicker();  // la casilla ya se había marcado
    return;
  }
  feed.selected = new Set(names);
  [...feed.colors.keys()].filter(n => !feed.selected.has(n)).forEach(n => feed.colors.delete(n));
  try { localStorage.setItem(FEED_KEY, JSON.stringify(names)); } catch (_) {}
  paintFeedPicker();
  connectFeed();
}

function toggleFeed(name) {
  selectFeed(feed.selected.has(name) ? [...feed.selected].filter(n => n !== name) : [...feed.selected, name]);
}

// Completa el grupo o, si ya estaba entero, lo quita.
function toggleFeedGroup(key) {
  const names = data.containers.filter(c => groupKeyOf(c) === key).map(c => c.name);
  selectFeed(names.every(n => feed.selected.has(n))
    ? [...feed.selected].filter(n => !names.includes(n))
    : [...new Set([...feed.selected, ...names])]);
}

function setFeedStatus(text, cls = 's-other') {
  q('feed-status').textContent = text;
  q('feed-status').className = `status-dot ${cls}`;
}

// Al reconectar el servidor vuelve a mandar el final de cada log: se empieza de cero.
function connectFeed() {
  closeFeed();
  feed.follow = true;
  setFeedPaused(false);
  const names = [...feed.selected];
  q('feed-output').classList.toggle('single', names.length === 1);
  q('feed-output').style.setProperty('--feed-name', `${Math.min(26, Math.max(0, ...names.map(n => n.length)))}ch`);
  clearFeed();
  if (!names.length) { setFeedStatus(''); return; }
  setFeedStatus('Conectando...');
  const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
  feed.ws = new WebSocket(`${proto}//${location.host}/ws/registros?contenedores=${encodeURIComponent(names.join(','))}`);
  feed.ws.onopen = () => setFeedStatus('En vivo', 's-running');
  feed.ws.onmessage = ({ data: raw }) => addFeedLines(JSON.parse(raw));
  feed.ws.onclose = () => { feed.ws = null; setFeedStatus('Conexión cerrada: pulsa Actualizar', 's-exited'); };
}

// Sin los códigos de color de terminal, que aquí se verían como texto suelto.
function feedLine(l) {
  const cut = l.texto.indexOf(' ');
  return { name: l.contenedor, bad: l.fallo, at: l.texto.slice(0, cut), text: l.texto.slice(cut + 1).replace(/\x1b\[[0-9;]*m/g, '') };
}

function addFeedLines({ lineas, omitidas }) {
  feed.dropped += omitidas;
  const byTime = (a, b) => (a.at < b.at ? -1 : a.at > b.at ? 1 : 0);
  // Los contenedores escriben a la vez: dentro del lote se mezclan.
  const added = lineas.map(feedLine).sort(byTime);
  // El historial de cada contenedor llega por separado; después, casi siempre en orden.
  const inOrder = !added.length || added[0].at >= (feed.lines.at(-1)?.at ?? '');
  feed.lines.push(...added);
  if (!inOrder) feed.lines.sort(byTime);
  const removed = feed.lines.splice(0, Math.max(0, feed.lines.length - FEED_MAX_LINES));
  if (feed.paused || !feed.follow) feed.unseen += added.filter(feedMatches).length;
  if (feed.paused) paintFeedCount();
  // Si el lote no cabe entero, lo que sobra puede ser del propio lote.
  else if (inOrder && added.length < FEED_MAX_LINES) appendFeed(added, removed);
  else renderFeed();
}

function feedSearch() { return q('feed-filter').value.trim(); }

function feedMatches(l) {
  const text = feedSearch().toLowerCase();
  return (!feed.onlyBad || l.bad) && (!text || l.text.toLowerCase().includes(text) || l.name.toLowerCase().includes(text));
}

// Uno para todas las líneas: crear el formato en cada una tarda más que pintarla.
const feedTimeFormat = new Intl.DateTimeFormat('es', { hour: '2-digit', minute: '2-digit', second: '2-digit' });
const feedDayFormat = new Intl.DateTimeFormat('es', { weekday: 'long', day: 'numeric', month: 'long' });

function feedTime(at) {
  const date = new Date(at);
  return Number.isNaN(date.getTime()) ? at : feedTimeFormat.format(date);
}

function feedDay(at) {
  const date = new Date(at);
  return Number.isNaN(date.getTime()) ? '' : feedDayFormat.format(date);
}

// Escapa cada trozo por separado: marcar sobre el HTML ya escapado rompería las entidades.
function feedMark(text, search) {
  if (!search) return esc(text);
  const pattern = new RegExp(`(${search.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')})`, 'gi');
  return text.split(pattern).map((part, i) => (i % 2 ? `<mark>${esc(part)}</mark>` : esc(part))).join('');
}

function feedLineHtml(l, search = '') {
  return `<div class="feed-line ${l.bad ? 'bad' : ''}"><span class="feed-time" title="${esc(l.at)}">${esc(feedTime(l.at))}</span>` +
    `<span class="feed-name feed-c${feedColor(l.name)}" title="${esc(l.name)}">${feedMark(l.name, search)}</span><span class="feed-text">${feedMark(l.text, search)}</span></div>`;
}

// Las líneas con un separador donde cambia el día. ``lastDay`` es el de la última ya pintada.
function feedLinesHtml(lines, search = '', lastDay = '') {
  return lines.map(l => {
    const day = feedDay(l.at), changed = day && day !== lastDay;
    if (changed) lastDay = day;
    return (changed ? `<div class="logs-day"><span>${esc(day)}</span></div>` : '') + feedLineHtml(l, search);
  }).join('');
}

function paintFeedCount() {
  const bad = new Map();
  let total = 0;
  feed.lines.filter(l => l.bad).forEach(l => { total++; bad.set(l.name, (bad.get(l.name) || 0) + 1); });
  q('feed-n-all').textContent = feed.lines.length;
  q('feed-n-bad').textContent = total;
  q('feed-picker').querySelectorAll('[data-bad]').forEach(el => {
    const n = bad.get(el.dataset.bad);
    el.textContent = n || '';
    el.title = n ? plural(n, 'línea de error', 'líneas de error') : '';
  });
  q('feed-count').textContent = [
    feedSearch() && feed.lines.length ? plural(feed.shown, 'coincidencia', 'coincidencias') : '',
    feed.lines.length >= FEED_MAX_LINES ? `solo las últimas ${FEED_MAX_LINES} líneas` : '',
    feed.dropped ? `${feed.dropped} perdidas por ir demasiado rápido` : '',
  ].filter(Boolean).join(' · ');
  paintFeedJump();
}

function paintFeedJump() {
  const jump = q('feed-jump');
  jump.classList.toggle('hidden', !feed.shown && !feed.unseen || (feed.follow && !(feed.paused && feed.unseen)));
  jump.textContent = `↓ ${feed.unseen ? plural(feed.unseen, 'línea nueva', 'líneas nuevas') : 'Ir al final'}`;
}

function scrollFeed() {
  if (feed.follow) q('feed-output').scrollTop = q('feed-output').scrollHeight;
}

// Con otro ancho las líneas ocupan otro alto y el final se mueve.
window.addEventListener('resize', scrollFeed);

// Subir a leer deja de seguir el final; volver abajo lo retoma.
function onFeedScroll() {
  const out = q('feed-output');
  feed.follow = out.scrollHeight - out.scrollTop - out.clientHeight < FEED_BOTTOM_PX;
  if (feed.follow && !feed.paused) feed.unseen = 0;
  paintFeedJump();
}

function followFeed() {
  feed.follow = true;
  if (feed.paused) setFeedPaused(false);
  feed.unseen = 0;
  renderFeed();
}

function appendFeed(added, removed) {
  const out = q('feed-output'), shown = added.filter(feedMatches);
  const gone = removed.filter(feedMatches).length;
  if (shown.length) {
    out.querySelector('.empty')?.remove();
    out.insertAdjacentHTML('beforeend', feedLinesHtml(shown, feedSearch(), feed.lastDay));
    feed.lastDay = feedDay(shown.at(-1).at) || feed.lastDay;
  }
  // Solo se quitan las que salen: repintar miles de líneas en cada lote bloquearía la página.
  for (let i = 0; i < gone; i++) {
    const line = out.querySelector('.feed-line');
    const day = line?.previousElementSibling;
    // El separador se queda mientras le sigan líneas de su día.
    if (day && !line.nextElementSibling?.classList.contains('feed-line')) day.remove();
    line?.remove();
  }
  feed.shown += shown.length - gone;
  scrollFeed();
  paintFeedCount();
}

function feedEmptyText() {
  if (!feed.selected.size) return 'Marca en la lista los contenedores que quieras seguir, o un grupo entero.';
  if (!feed.lines.length) return 'Sin líneas todavía.';
  return feed.onlyBad && !feedSearch() ? 'Ningún error en estas líneas.' : 'Ninguna línea coincide con el filtro.';
}

function renderFeed() {
  const lines = feed.lines.filter(feedMatches), out = q('feed-output'), top = out.scrollTop;
  feed.shown = lines.length;
  feed.lastDay = lines.length ? feedDay(lines.at(-1).at) : '';
  out.innerHTML = feedLinesHtml(lines, feedSearch()) || `<div class="empty">${feedEmptyText()}</div>`;
  if (!feed.follow) out.scrollTop = top;
  scrollFeed();
  paintFeedCount();
}

function setFeedOnlyBad(on) {
  feed.onlyBad = on;
  [['feed-all', !on], ['feed-bad', on]].forEach(([id, active]) => {
    q(id).classList.toggle('active', active);
    q(id).setAttribute('aria-pressed', active);
  });
  renderFeed();
}

function setFeedPaused(on) {
  feed.paused = on;
  q('feed-pause').classList.toggle('paused', on);
  q('feed-pause').innerHTML = on ? `${svgIcon('play')}Reanudar` : `${svgIcon('pause')}Pausar`;
}

function toggleFeedPause() {
  setFeedPaused(!feed.paused);
  if (feed.paused) return;
  if (feed.follow) feed.unseen = 0;
  renderFeed();
}

function clearFeed() {
  feed.lines = [];
  feed.dropped = feed.unseen = 0;
  feed.follow = true;
  renderFeed();
}

// Lo que se ve, con el filtro puesto.
function downloadFeed() {
  const lines = feed.lines.filter(feedMatches);
  if (!lines.length) { toast('No hay líneas que descargar', 'info'); return; }
  const url = URL.createObjectURL(new Blob([lines.map(l => `${l.at} ${l.name} ${l.text}\n`).join('')], { type: 'text/plain' }));
  const link = document.createElement('a');
  link.href = url;
  link.download = `registros-${new Date().toISOString().slice(0, 19).replace(/[:T]/g, '-')}.log`;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

// ── Copias ─────────────────────────────────────────────────────────────────
// El servidor prepara un .tar.gz temporal con las carpetas elegidas y, al estar
// listo, se descarga solo si lo pidió esta pestaña.
const COPY_POLL_MS = 1000;
const copyState = { containers: [], selected: new Map(), job: null, mine: null, timer: null };

async function openCopies() {
  if (!copyState.containers.length) q('copy-list').innerHTML = '<span class="dim">Cargando...</span>';
  pollCopy();
  loadSchedules();
  try {
    const res = await fetch('/api/copias/carpetas');
    if (!res.ok) throw new Error(await apiError(res));
    copyState.containers = await res.json();
    const names = new Set(copyState.containers.map(c => c.nombre));
    [...copyState.selected.keys()].filter(n => !names.has(n)).forEach(n => copyState.selected.delete(n));
    renderCopyList();
  } catch (err) {
    q('copy-list').innerHTML = `<span style="color:var(--red)">Error: ${esc(err.message)}</span>`;
  }
}

function copyPaths(name) {
  if (!copyState.selected.has(name)) copyState.selected.set(name, new Set());
  return copyState.selected.get(name);
}

const COPY_TYPES = { volume: 'volumen', bind: 'carpeta del servidor' };

function copyFolderHtml(c, path, folder) {
  const info = folder
    ? `${COPY_TYPES[folder.tipo] || folder.tipo}: ${folder.origen}${folder.escritura ? '' : ' (solo lectura)'}`
    : 'añadida a mano';
  const checked = copyState.selected.get(c.nombre)?.has(path) ? 'checked' : '';
  return `<label class="copy-folder"><input type="checkbox" data-name="${esc(c.nombre)}" data-path="${esc(path)}" ${checked} onchange="toggleCopyPath(this)" />` +
    `<span class="mono">${esc(path)}</span><span class="dim" title="${esc(info)}">${esc(info)}</span></label>`;
}

function copyContainerHtml(c, grouped = false) {
  const known = new Set(c.carpetas.map(f => f.ruta));
  const extra = [...(copyState.selected.get(c.nombre) || [])].filter(p => !known.has(p));
  const folders = c.carpetas.map(f => copyFolderHtml(c, f.ruta, f)).join('') + extra.map(p => copyFolderHtml(c, p)).join('');
  const name = esc(c.nombre);
  return `<div class="copy-item" data-search="${esc(`${c.nombre} ${c.proyecto || ''}`.toLowerCase())}">
    <div class="copy-head"><span class="mono cell-name">${name}</span>${c.proyecto && !grouped ? `<span class="dim">${esc(c.proyecto)}</span>` : ''}
      ${c.carpetas.length > 1 ? `<button class="btn-xs section-action" data-name="${name}" onclick="toggleCopyAll(this.dataset.name)">Todas</button>` : ''}</div>
    ${folders || '<p class="dim copy-none">Sin volúmenes ni carpetas montadas: lo que guarde se pierde al recrearlo.</p>'}
    <form class="copy-add" data-name="${name}" onsubmit="addCopyPath(event)">
      <input class="form-input" placeholder="Otra carpeta del contenedor, p. ej. /app/datos" aria-label="Otra carpeta de ${name}" />
      <button class="btn-xs" type="submit">Añadir</button>
    </form>
  </div>`;
}

// Mismos grupos que en «Contenedores». Primero los de varios contenedores, que
// ocupan todo el ancho: así los sueltos se reparten las columnas sin dejar huecos.
function copyGroups(containers) {
  const groups = new Map();
  containers.forEach(c => {
    const key = groupKeyOf({ project: c.proyecto, name: c.nombre });
    if (!groups.has(key)) groups.set(key, { key, title: c.proyecto || nameToken(c.nombre), items: [] });
    groups.get(key).items.push(c);
  });
  const all = [...groups.values()];
  return [...all.filter(g => g.items.length > 1), ...all.filter(g => g.items.length === 1)];
}

function copyGroupHtml(g) {
  if (g.items.length === 1) return copyContainerHtml(g.items[0]);
  return `<section class="copy-group">
    <div class="copy-head"><b>${esc(g.title)}</b><span class="dim">${plural(g.items.length, 'contenedor', 'contenedores')}</span>
      ${g.items.some(c => c.carpetas.length) ? `<button class="btn-xs section-action" data-key="${esc(g.key)}" onclick="toggleCopyGroup(this.dataset.key)">Todo el proyecto</button>` : ''}</div>
    <div class="copy-group-items">${g.items.map(c => copyContainerHtml(c, true)).join('')}</div>
  </section>`;
}

function renderCopyList() {
  q('copy-list').innerHTML = copyGroups(copyState.containers).map(copyGroupHtml).join('') || '<p class="dim">No hay contenedores.</p>';
  filterCopies();
  updateCopyCount();
}

function filterCopies() {
  const text = q('copy-filter').value.trim().toLowerCase();
  document.querySelectorAll('#copy-list .copy-item').forEach(el => el.classList.toggle('hidden', !el.dataset.search.includes(text)));
  document.querySelectorAll('#copy-list .copy-group').forEach(el => el.classList.toggle('hidden', !el.querySelector('.copy-item:not(.hidden)')));
}

function toggleCopyPath(input) {
  const paths = copyPaths(input.dataset.name);
  if (input.checked) paths.add(input.dataset.path); else paths.delete(input.dataset.path);
  updateCopyCount();
}

// Marca todas las carpetas de esos contenedores o, si ya lo estaban, las desmarca.
function toggleCopyFolders(containers) {
  const all = containers.flatMap(c => c.carpetas.map(f => [copyPaths(c.nombre), f.ruta]));
  const marked = all.every(([paths, p]) => paths.has(p));
  all.forEach(([paths, p]) => (marked ? paths.delete(p) : paths.add(p)));
  renderCopyList();
}
function toggleCopyAll(name) { toggleCopyFolders(copyState.containers.filter(c => c.nombre === name)); }
function toggleCopyGroup(key) { toggleCopyFolders(copyGroups(copyState.containers).find(g => g.key === key).items); }

function addCopyPath(event) {
  event.preventDefault();
  const path = event.target.querySelector('input').value.trim().replace(/(.)\/+$/, '$1');
  if (!path.startsWith('/') || path === '/') { toast('Escribe una ruta absoluta, como /app/datos', 'error'); return; }
  copyPaths(event.target.dataset.name).add(path);
  renderCopyList();
}

function copySelection() {
  return [...copyState.selected].filter(([, paths]) => paths.size)
    .map(([contenedor, paths]) => ({ contenedor, rutas: [...paths] }));
}

function copyBusy() { return copyState.job?.estado === 'preparando'; }

function updateCopyCount() {
  const total = copySelection().reduce((n, s) => n + s.rutas.length, 0);
  const btn = q('copy-start-btn');
  btn.disabled = !total || copyBusy();
  q('copy-schedule-btn').disabled = !total;
  btn.textContent = total ? `Preparar copia (${plural(total, 'carpeta', 'carpetas')})` : 'Preparar copia';
}

async function startCopy() {
  const pause = q('copy-pause').checked;
  const selection = copySelection();
  if (pause && !confirm(`Cada contenedor elegido (${selection.length}) dejará de responder mientras se leen sus carpetas. ¿Preparar la copia?`)) return;
  q('copy-start-btn').disabled = true;
  try {
    const res = await fetch('/api/copias', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ seleccion: selection, pausar: pause, configuracion: q('copy-config').checked }),
    });
    if (!res.ok) throw new Error(await apiError(res));
    const { copia } = await res.json();
    copyState.mine = copia.id;
    paintCopyJob(copia);
    scheduleCopyPoll();
  } catch (err) {
    toast(`Error: ${err.message}`, 'error');
    updateCopyCount();
  }
}

function scheduleCopyPoll() {
  clearTimeout(copyState.timer);
  copyState.timer = setTimeout(pollCopy, COPY_POLL_MS);
}

// Sigue aunque se cambie de sección: la descarga tiene que saltar igualmente.
async function pollCopy() {
  try {
    const res = await fetch('/api/copias');
    if (res.status === 401) return;
    if (!res.ok) throw new Error(await apiError(res));
    const { copia } = await res.json();
    const wasBusy = copyBusy();
    paintCopyJob(copia);
    if (wasBusy && !copyBusy() && currentView === 'copias') { sched.files = {}; loadSchedules(); }
    if (copia && copia.id === copyState.mine && copia.estado !== 'preparando') {
      copyState.mine = null;
      if (copia.estado === 'lista') downloadCopy(copia.id);
    }
  } catch (_) {
    // Un corte puntual no pierde la copia: se vuelve a preguntar.
  }
  if (copyBusy()) scheduleCopyPoll();
}

function downloadCopy(id) {
  const link = document.createElement('a');
  link.href = `/api/copias/${encodeURIComponent(id)}/descarga`;
  link.download = '';
  document.body.appendChild(link);
  link.click();
  link.remove();
}

function copyJobHtml(job) {
  const notes = job.avisos.map(a => `<p class="copy-note">${esc(a)}</p>`).join('');
  const id = esc(job.id);
  const restore = job.tipo === 'restauracion';
  if (job.estado === 'preparando') {
    const title = restore ? 'Restaurando la copia' : job.tipo === 'programada' ? 'Haciendo una copia programada' : 'Preparando la copia';
    return `<h3>${title}</h3><div class="copy-job-row"><div><b>${fmtBytes(job.leidos)} leídos</b><p class="dim">${esc(job.paso || 'Empezando')}</p></div>
      ${job.cancelable ? `<button class="btn-red section-action" onclick="discardCopy('${id}')">Cancelar</button>` : '<span class="dim section-action">Escribiendo datos: ya no se puede cancelar</span>'}</div>${notes}`;
  }
  if (job.estado === 'lista') {
    const until = new Date(job.caduca * 1000).toLocaleTimeString('es', { hour: '2-digit', minute: '2-digit' });
    return `<h3>Copia lista</h3><div class="copy-job-row"><div><b class="mono">${esc(job.nombre)}</b><p class="dim">${fmtBytes(job.tamano)} · se borra del servidor a las ${until}</p></div>
      <button class="btn-accent section-action" onclick="downloadCopy('${id}')">Descargar</button>
      <button class="btn-red" onclick="discardCopy('${id}')">Borrar del servidor</button></div>${notes}`;
  }
  if (job.estado === 'restaurada') {
    return `<h3>Copia restaurada</h3><div class="copy-job-row"><b class="mono">${esc(job.nombre)}</b>
      <button class="section-action" onclick="discardCopy('${id}')">Cerrar</button></div>${notes}`;
  }
  return `<h3>${restore ? 'La restauración no se ha completado' : 'La copia no se ha completado'}</h3><div class="copy-job-row"><p class="copy-error">${esc(job.error)}</p>
    <button class="section-action" onclick="discardCopy('${id}')">Cerrar</button></div>${notes}`;
}

function paintCopyJob(job) {
  copyState.job = job;
  const visible = job && job.estado !== 'cancelada';
  q('copy-job').innerHTML = visible ? `<section class="srv-panel copy-job" aria-live="polite">${copyJobHtml(job)}</section>` : '';
  updateCopyCount();
}

async function discardCopy(id) {
  try {
    const res = await fetch(`/api/copias/${encodeURIComponent(id)}`, { method: 'DELETE' });
    if (!res.ok && res.status !== 404) throw new Error(await apiError(res));
  } catch (err) {
    toast(`Error: ${err.message}`, 'error');
  }
  pollCopy();
}

// ── Conexiones ─────────────────────────────────────────────────────────────
// Quién se conecta a cada contenedor (muestreo de sockets, /api/conexiones) y
// quién usa el panel (/api/auditoria). Se filtra en el navegador: los datos
// ya vienen acotados por el servidor.
let connData = null;
let connTab = 'mapa';
// Máximo que admite la API: el mapa pierde nodos si se queda corto.
const CONN_LIMIT = 5000;
// El mapa arranca con las dos direcciones y las tablas con las entrantes; cada
// uno recuerda la suya al cambiar de pestaña.
const connDirs = { mapa: '', tablas: 'entrante' };

async function openConnections() {
  setConnTab(connTab);
  await loadConnections();
}

async function loadConnections() {
  q('conn-list').innerHTML = '<span class="dim">Cargando...</span>';
  try {
    const [rc, ra] = await Promise.all([fetch(`/api/conexiones?limite=${CONN_LIMIT}`), fetch('/api/auditoria'),
      // Entrando directamente por la URL, la lista de contenedores aún no ha llegado.
      data.containers.length ? null : loadContainers()]);
    if (!rc.ok) throw new Error(await apiError(rc));
    if (!ra.ok) throw new Error(await apiError(ra));
    connData = { conexiones: await rc.json(), auditoria: await ra.json() };
    renderConnections();
  } catch (err) {
    connData = null;
    q('conn-mapa').classList.add('hidden');
    q('conn-list').innerHTML = `<span style="color:var(--red)">Error: ${esc(err.message)}</span>`;
  }
}

function connDirKey() { return connTab === 'mapa' ? 'mapa' : 'tablas'; }

function setConnTab(tab) {
  if (tab !== 'mapa') closeConnMap();
  connTab = tab;
  q('conn-dir').value = connDirs[connDirKey()];
  document.querySelectorAll('#view-conexiones .conn-tab').forEach(b => {
    b.classList.toggle('active', b.dataset.tab === tab);
    b.setAttribute('aria-selected', b.dataset.tab === tab);
  });
  q('conn-dir-wrap').classList.toggle('hidden', tab === 'panel');
  renderConnections();
}

function fmtWhen(epoch) {
  return new Date(epoch * 1000).toLocaleString('es', { dateStyle: 'short', timeStyle: 'medium' });
}

function connMatches(filter, ...fields) {
  return !filter || fields.some(f => String(f ?? '').toLowerCase().includes(filter));
}

function connIp(ip, origen) {
  return `<span class="mono">${esc(ip)}</span>${origen ? ` <span class="port-tag">${esc(origen)}</span>` : ''}`;
}

function connGroups(rows, key) {
  const groups = new Map();
  rows.forEach(r => {
    if (!groups.has(r[key])) groups.set(r[key], []);
    groups.get(r[key]).push(r);
  });
  return groups;
}

function connTable(headers, rowsHtml) {
  return `<div class="table-wrapper"><table class="conn-table"><thead><tr>${headers.map(h => `<th>${h}</th>`).join('')}</tr></thead>` +
    `<tbody>${rowsHtml}</tbody></table></div>`;
}

function renderConnHint() {
  const c = connData.conexiones, a = connData.auditoria;
  if (connTab === 'panel') {
    return a.activo
      ? `Peticiones al panel de DockerManager con la IP de origen. Se guardan ${a.retencion_dias} días.`
      : 'La auditoría del panel está desactivada ([registro] auditoria en config.ini).';
  }
  if (connTab === 'mapa' && isMapLive()) {
    return `Conexiones abiertas ahora mismo, cada ${MAP_LIVE_MS / 1000} s; las que se están cerrando salen atenuadas. ` +
      'Las que empiezan y acaban entre dos lecturas pueden no aparecer.';
  }
  const capped = c.conexiones.length >= CONN_LIMIT ? ` Solo se muestran las ${CONN_LIMIT} más recientes.` : '';
  return c.activo
    ? `Muestreo cada ${c.intervalo_segundos} s: las conexiones más cortas pueden no aparecer. ` +
      `Detrás de un proxy inverso se ve la IP del proxy. Se guardan ${c.retencion_dias} días.${capped}`
    : `El muestreo de conexiones no está activo: ${c.motivo}`;
}

function renderConnByContainer(rows) {
  const groups = connGroups(rows, 'contenedor');
  return [...groups].map(([name, list]) => {
    const ips = new Set(list.map(r => r.ip)).size;
    const body = list.map(r => `<tr><td>${connIp(r.ip, r.origen)}</td><td>${r.puerto}</td><td>${esc(r.direccion)}</td>
      <td>${fmtWhen(r.primeraVez)}</td><td>${fmtWhen(r.ultimaVez)}</td><td>${r.muestras}</td></tr>`).join('');
    return `<h3 class="conn-group">${esc(name)} <span class="dim">· ${plural(ips, 'IP', 'IPs')}</span></h3>` +
      connTable(['IP', 'Puerto', 'Dirección', 'Primera vez', 'Última vez', 'Muestras'], body);
  }).join('');
}

function renderConnByIp(rows) {
  const groups = connGroups(rows, 'ip');
  return [...groups].map(([ip, list]) => {
    const names = new Set(list.map(r => r.contenedor)).size;
    const body = list.map(r => `<tr><td>${esc(r.contenedor)}</td><td>${r.puerto}</td><td>${esc(r.direccion)}</td>
      <td>${fmtWhen(r.primeraVez)}</td><td>${fmtWhen(r.ultimaVez)}</td><td>${r.muestras}</td></tr>`).join('');
    return `<h3 class="conn-group">${connIp(ip, list[0].origen)} <span class="dim">· ${plural(names, 'contenedor', 'contenedores')}</span></h3>` +
      connTable(['Contenedor', 'Puerto', 'Dirección', 'Primera vez', 'Última vez', 'Muestras'], body);
  }).join('');
}

function connStatus(code) {
  const cls = code >= 400 ? 'conn-bad' : 'conn-ok';
  return `<span class="${cls}">${code}</span>`;
}

function renderConnPanel(filter) {
  const a = connData.auditoria;
  const acciones = a.acciones.filter(r => connMatches(filter, r.ip, r.contenedor, r.ruta, r.detalle));
  const peticiones = a.peticiones.filter(r => connMatches(filter, r.ip, r.contenedor, r.ruta));
  const accRows = acciones.map(r => `<tr><td>${fmtWhen(r.momento)}</td><td class="mono">${esc(r.ip)}</td>
    <td>${esc(r.metodo)}</td><td class="mono" title="${esc(r.ruta)}">${esc(r.detalle)}</td><td>${esc(r.contenedor)}</td>
    <td>${connStatus(r.estado)}</td><td>${r.duracionMs} ms</td></tr>`).join('');
  const petRows = peticiones.map(r => `<tr><td class="mono">${esc(r.ip)}</td><td>${esc(r.metodo)}</td>
    <td class="mono">${esc(r.ruta)}</td><td>${esc(r.contenedor)}</td><td>${connStatus(r.estado)}</td>
    <td>${r.total}</td><td>${fmtWhen(r.ultimaVez)}</td></tr>`).join('');
  const ips = new Set(peticiones.map(r => r.ip)).size;
  return `<h3 class="conn-group">Acciones <span class="dim">· cambios, terminales y logs</span></h3>` +
    (accRows ? connTable(['Fecha', 'IP', 'Método', 'Ruta', 'Contenedor', 'Estado', 'Duración'], accRows)
             : '<p class="dim">Sin acciones registradas.</p>') +
    `<h3 class="conn-group">Todas las peticiones <span class="dim">· ${plural(ips, 'IP', 'IPs')}</span></h3>` +
    (petRows ? connTable(['IP', 'Método', 'Ruta', 'Contenedor', 'Estado', 'Total', 'Última vez'], petRows)
             : '<p class="dim">Sin peticiones registradas.</p>');
}

function renderConnections() {
  connDirs[connDirKey()] = q('conn-dir').value;
  if (!connData) return;
  q('conn-hint').textContent = renderConnHint();
  const filter = q('conn-filter').value.trim().toLowerCase();
  q('conn-mapa').classList.toggle('hidden', connTab !== 'mapa');
  if (connTab === 'mapa') {
    q('conn-list').innerHTML = '';
    renderConnMap(connData.conexiones.conexiones, data.containers, filter, q('conn-dir').value);
    return;
  }
  if (connTab === 'panel') {
    q('conn-list').innerHTML = renderConnPanel(filter);
    return;
  }
  const dir = q('conn-dir').value;
  const rows = connData.conexiones.conexiones.filter(r =>
    (!dir || r.direccion === dir) && connMatches(filter, r.ip, r.contenedor, r.origen));
  q('conn-list').innerHTML = rows.length
    ? (connTab === 'ip' ? renderConnByIp(rows) : renderConnByContainer(rows))
    : '<p class="dim" style="margin-top:8px">Sin conexiones registradas con estos filtros.</p>';
}

// ── Actividad ──────────────────────────────────────────────────────────────
// Procesos (/api/actividad/procesos), conexiones abiertas y tráfico
// (/api/actividad/red) en tiempo real. El histórico está en «Conexiones».
const ACT_REFRESH_MS = 3000;
// CPU y velocidades salen de comparar dos lecturas: la segunda se adelanta
// para no tener las columnas vacías 3 s. El servidor no relee antes de 1 s.
const ACT_SECOND_READ_MS = 1200;
const ACT_TOP = 8;
const ACT_SOURCES = {
  resumen: ['procesos', 'red', 'metricas'],
  procesos: ['procesos'],
  conexiones: ['red'],
  trafico: ['red'],
};
const ACT_URLS = {
  procesos: '/api/actividad/procesos',
  red: '/api/actividad/red',
  metricas: '/api/system/metrics',
};
const ACT_SCOPES = { lan: 'Red local', internet: 'Internet', docker: 'Docker' };
const ACT_STATES = {
  R: 'En ejecución', S: 'En espera', D: 'Espera de disco', I: 'Inactivo', Z: 'Zombi', T: 'Detenido', t: 'Depurado', X: 'Terminado',
};
const ACT_PLACEHOLDERS = {
  procesos: 'Filtrar por nombre, PID, usuario o contenedor',
  conexiones: 'Filtrar por IP, puerto, contenedor o estado',
  trafico: 'Filtrar por IP, puerto o contenedor',
};
const ACT_PROC_COLS = [
  { key: 'pid', label: 'PID', width: 7, num: true },
  { key: 'nombre', label: 'Proceso', width: 17 },
  { key: 'contenedor', label: 'Contenedor', width: 16 },
  { key: 'uid', label: 'Usuario', width: 10 },
  { key: 'cpu', label: 'CPU', width: 9, num: true },
  { key: 'memoria', label: 'RAM', width: 11, num: true },
  { key: 'hilos', label: 'Hilos', width: 7, num: true },
  { key: 'estado', label: 'Estado', width: 12 },
  { key: 'segundos', label: 'Antigüedad', width: 11, num: true },
];
const act = { timer: null, tab: 'resumen', paused: false, loading: false, seq: 0, data: {}, sort: { key: 'cpu', desc: true } };

function openActivity() {
  closeActivity();
  act.data = {};
  act.paused = false;
  q('act-pause').textContent = 'Pausar';
  q('act-updated').textContent = '';
  act.timer = setInterval(() => { if (!act.paused) loadActivity(); }, ACT_REFRESH_MS);
  setActivityTab(act.tab);
}

function closeActivity() {
  if (act.timer) { clearInterval(act.timer); act.timer = null; }
  // Descarta las respuestas que sigan en camino.
  act.seq++;
  act.loading = false;
}

function toggleActivityPause() {
  act.paused = !act.paused;
  q('act-pause').textContent = act.paused ? 'Reanudar' : 'Pausar';
  if (!act.paused) loadActivity();
}

async function fetchActivity(source) {
  const res = await fetch(ACT_URLS[source]);
  if (!res.ok) throw new Error(await apiError(res));
  return res.json();
}

// force: al cambiar de pestaña no se espera a la petición en curso. El
// temporizador sí, para no acumularlas si el servidor va lento.
async function loadActivity(force = false) {
  if (!act.timer || (act.loading && !force)) return;
  const seq = ++act.seq;
  const sources = ACT_SOURCES[act.tab];
  const first = sources.some(s => !act.data[s]);
  act.loading = true;
  try {
    const results = await Promise.all(sources.map(fetchActivity));
    if (seq !== act.seq) return;
    sources.forEach((s, i) => { act.data[s] = results[i]; });
    renderActivity();
    q('act-updated').textContent = 'Actualizado ' + clockTime();
    if (first) setTimeout(() => { if (!act.paused) loadActivity(); }, ACT_SECOND_READ_MS);
  } catch (err) {
    if (seq === act.seq) q('act-updated').textContent = 'Error: ' + err.message;
  } finally {
    if (seq === act.seq) act.loading = false;
  }
}

function setActivityTab(tab) {
  act.tab = tab;
  document.querySelectorAll('#view-actividad .conn-tab').forEach(b => {
    b.classList.toggle('active', b.dataset.tab === tab);
    b.setAttribute('aria-selected', b.dataset.tab === tab);
  });
  q('act-controls').classList.toggle('hidden', tab === 'resumen');
  q('act-dir-wrap').classList.toggle('hidden', tab !== 'conexiones');
  q('act-scope-wrap').classList.toggle('hidden', tab === 'procesos');
  q('act-filter').placeholder = ACT_PLACEHOLDERS[tab] || '';
  q('act-filter').value = '';
  renderActivity();
  loadActivity(true);
}

function sortActivity(key) {
  const numeric = ACT_PROC_COLS.find(c => c.key === key).num;
  act.sort = { key, desc: act.sort.key === key ? !act.sort.desc : Boolean(numeric) };
  renderActivity();
}

function renderActivity() {
  if (ACT_SOURCES[act.tab].some(s => !act.data[s])) {
    q('act-hint').textContent = '';
    q('act-list').innerHTML = '<p class="dim">Cargando...</p>';
    return;
  }
  const { procesos, red } = act.data;
  const source = act.tab === 'procesos' ? procesos : red;
  if (!source.activo) {
    q('act-hint').textContent = '';
    q('act-list').innerHTML = `<p class="act-warn">No se puede leer la actividad del servidor: ${esc(source.motivo)}</p>`;
    return;
  }
  const filter = q('act-filter').value.trim().toLowerCase();
  const render = { resumen: renderActSummary, procesos: renderActProcs, conexiones: renderActConns, trafico: renderActTraffic }[act.tab];
  q('act-hint').textContent = activityHint();
  q('act-list').innerHTML = (red?.aviso && act.tab !== 'procesos' ? `<p class="act-warn">${esc(red.aviso)}</p>` : '') + render(filter);
}

function activityHint() {
  const { procesos, red } = act.data;
  if (act.tab === 'procesos') {
    return `${plural(procesos.total, 'proceso', 'procesos')} y ${plural(procesos.hilos, 'hilo', 'hilos')}. En CPU, 100 % es un núcleo completo.` +
      (procesos.argumentos ? '' : ' Los argumentos están ocultos: pueden llevar contraseñas ([actividad] mostrar_argumentos en config.ini).');
  }
  if (act.tab === 'conexiones') {
    const t = red.totales;
    return `${plural(t.conexiones, 'conexión TCP', 'conexiones TCP')}: ${t.entrantes} entrantes, ${t.salientes} salientes, ${t.establecidas} establecidas.` +
      (red.omitidas ? ` Se muestran ${red.conexiones.length}; ${red.omitidas} quedan fuera por el tope de config.ini.` : '');
  }
  if (act.tab === 'trafico') {
    return 'Las IPs se ordenan por número de conexiones TCP, incluidas las que se acaban de cerrar. Los bytes solo se conocen por interfaz y por contenedor.';
  }
  return 'En CPU por proceso y contenedor, 100 % es un núcleo completo. La RAM de un contenedor suma la de sus procesos y cuenta varias veces la compartida.';
}

function actPct(v) { return v == null ? '—' : v.toFixed(1) + ' %'; }
function actNum(v) { return `<td class="act-num">${v}</td>`; }
function actIp(r) { return `<td title="${esc(r.ip)}${r.origen ? ` (${esc(r.origen)})` : ''}">${connIp(r.ip, r.origen)}</td>`; }
function actUser(uid) { return uid === 0 ? 'root' : `UID ${uid}`; }
function actOwner(name) { return name ? esc(name) : '<span class="dim">servidor</span>'; }
function actScope(scope) { return `<span class="port-tag act-scope-${scope}">${ACT_SCOPES[scope]}</span>`; }

function actAge(secs) {
  const days = Math.floor(secs / 86400);
  const hours = Math.floor(secs % 86400 / 3600);
  const mins = Math.floor(secs % 3600 / 60);
  if (days) return `${days}d ${hours}h`;
  if (hours) return `${hours}h ${mins}m`;
  return mins ? `${mins}m` : `${secs}s`;
}

function actPanel(title, rowsHtml) {
  return `<section class="srv-panel"><h3>${title}</h3>${rowsHtml || '<p class="dim">Sin datos.</p>'}</section>`;
}

// Filas con barra relativa a la mayor: compara entre ellas, no contra un máximo.
function actBars(items, value, label, text) {
  const top = items.filter(i => value(i) > 0).sort((a, b) => value(b) - value(a)).slice(0, ACT_TOP);
  const max = top.length ? value(top[0]) : 0;
  return top.map(i => `<div class="srv-row"><span class="srv-row-k" title="${esc(label(i))}">${esc(label(i))}</span>` +
    `${srvBar(value(i) / max * 100, '')}<span class="srv-row-v">${text(i)}</span></div>`).join('');
}

function renderActSummary() {
  const { procesos, red, metricas: m } = act.data;
  const { cpu, memory: mem } = m;
  const t = red.totales, net = red.servidor;
  const cores = cpu.cores_logical || 1;
  const load = cpu.load_avg;
  const cards = srvCard('CPU', `${cpu.pct.toFixed(1)}<small>%</small>`, plural(cores, 'núcleo', 'núcleos'),
      levelOf(cpu.pct, SERVER_PCT_WARN, SERVER_PCT_CRIT)) +
    srvCard('RAM', `${mem.pct.toFixed(1)}<small>%</small>`, `${fmtBytes(mem.used)} / ${fmtBytes(mem.total)}`,
      levelOf(mem.pct, SERVER_PCT_WARN, SERVER_PCT_CRIT)) +
    srvCard('Carga', load ? load[0].toFixed(2) : '—', load ? `5m ${load[1].toFixed(2)} · 15m ${load[2].toFixed(2)}` : 'no disponible',
      load ? levelOf(load[0] / cores * 100, SERVER_PCT_WARN, 100) : '') +
    srvCard('Recibe', fmtRate(net.recibidosBps), `${fmtBytes(net.recibidos)} desde el arranque`) +
    srvCard('Envía', fmtRate(net.enviadosBps), `${fmtBytes(net.enviados)} desde el arranque`) +
    (procesos.activo ? srvCard('Procesos', procesos.total, plural(procesos.hilos, 'hilo', 'hilos')) : '') +
    srvCard('Conexiones', t.conexiones, `${t.entrantes} entran · ${t.salientes} salen`);

  const procLabel = p => p.contenedor ? `${p.nombre} (${p.contenedor})` : p.nombre;
  const ipLabel = i => i.origen ? `${i.ip} (${i.origen})` : i.ip;
  const list = procesos.procesos || [];
  const ipCount = i => i.conexiones;
  return `<div class="srv-cards">${cards}</div><div class="srv-grid act-list-grid">` +
    actPanel('Procesos con más CPU', actBars(list, p => p.cpu || 0, procLabel, p => actPct(p.cpu))) +
    actPanel('Procesos con más RAM', actBars(list, p => p.memoria, procLabel, p => fmtBytes(p.memoria))) +
    actPanel('Quién pide más al servidor', actBars(red.entrantes, ipCount, ipLabel, ipCount)) +
    actPanel('A quién se conecta más el servidor', actBars(red.salientes, ipCount, ipLabel, ipCount)) +
    `</div><h3 class="conn-group">Consumo por contenedor</h3>` + renderActGroups(procesos.grupos || [], red);
}

function renderActGroups(groups, red) {
  // Sin red en la fila del servidor: su tráfico es el de toda la máquina,
  // contenedores incluidos, y ya sale en las tarjetas.
  const net = new Map(red.contenedores.map(c => [c.nombre, c]));
  const rows = groups.map(g => {
    const n = net.get(g.nombre);
    return `<tr><td>${esc(g.nombre)}</td>${actNum(g.procesos)}${actNum(actPct(g.cpu))}${actNum(fmtBytes(g.memoria))}` +
      `${actNum(fmtRate(n?.recibidosBps))}${actNum(fmtRate(n?.enviadosBps))}</tr>`;
  }).join('');
  return actTable([['Contenedor'], ['Procesos', 1], ['CPU', 1], ['RAM', 1], ['Recibe', 1], ['Envía', 1]], rows);
}

// cols: [título, esNumérica, esAncha]
function actTable(cols, rowsHtml) {
  if (!rowsHtml) return '<p class="dim">Sin datos con estos filtros.</p>';
  const head = cols.map(([label, num, wide]) => `<th class="${num ? 'act-num' : wide ? 'act-wide' : ''}">${label}</th>`).join('');
  return `<div class="table-wrapper"><table class="conn-table"><thead><tr>${head}</tr></thead><tbody>${rowsHtml}</tbody></table></div>`;
}

function compareProcs(a, b) {
  const { key, desc } = act.sort;
  const x = a[key], y = b[key];
  // Sin dato (CPU de un proceso recién visto) siempre al final.
  if (x == null || y == null) return (x == null) - (y == null) || a.pid - b.pid;
  const order = typeof x === 'string' ? x.localeCompare(y) : x - y;
  return (desc ? -order : order) || a.pid - b.pid;
}

function renderActProcs(filter) {
  const d = act.data.procesos;
  const head = ACT_PROC_COLS.map(c => {
    const on = act.sort.key === c.key;
    const aria = on ? ` aria-sort="${act.sort.desc ? 'descending' : 'ascending'}"` : '';
    return `<th${c.num ? ' class="act-num"' : ''} style="width:${c.width}%"${aria}><button class="act-sort" onclick="sortActivity('${c.key}')">` +
      `${c.label}${on ? (act.sort.desc ? ' ↓' : ' ↑') : ''}</button></th>`;
  }).join('');
  const rows = d.procesos
    .filter(p => connMatches(filter, p.pid, p.nombre, p.contenedor || 'servidor', actUser(p.uid), p.argumentos))
    .sort(compareProcs)
    .map(p => {
      const detail = p.argumentos || p.nombre;
      return `<tr>${actNum(p.pid)}<td class="mono" title="${esc(detail)}">${esc(detail)}</td><td title="${esc(p.contenedor)}">${actOwner(p.contenedor)}</td>` +
        `<td>${actUser(p.uid)}</td>${actNum(actPct(p.cpu))}<td class="act-num" title="${actPct(p.memoriaPct)} de la RAM">${fmtBytes(p.memoria)}</td>` +
        `${actNum(p.hilos)}<td>${esc(ACT_STATES[p.estado] || p.estado)}</td>${actNum(actAge(p.segundos))}</tr>`;
    }).join('');
  if (!rows) return '<p class="dim">Ningún proceso coincide con el filtro.</p>';
  return `<div class="table-wrapper"><table class="conn-table act-procs"><thead><tr>${head}</tr></thead><tbody>${rows}</tbody></table></div>`;
}

function renderActConns(filter) {
  const dir = q('act-dir').value, scope = q('act-scope').value;
  const rows = act.data.red.conexiones
    .filter(c => (!dir || c.direccion === dir) && (!scope || c.ambito === scope) &&
      connMatches(filter, c.ip, c.puerto, c.contenedor, c.origen, c.estado))
    .map(c => `<tr><td>${esc(c.contenedor)}</td><td>${esc(c.direccion)}</td>${actIp(c)}` +
      `<td>${actScope(c.ambito)}</td>${actNum(c.puerto)}${actNum(c.puertoCliente)}<td class="mono">${esc(c.estado)}</td></tr>`).join('');
  return actTable([['Contenedor'], ['Dirección'], ['IP', 0, 1], ['Red'], ['Puerto', 1], ['Puerto cliente', 1], ['Estado']], rows);
}

function renderActTraffic(filter) {
  const { red } = act.data;
  const scope = q('act-scope').value;
  const ranking = (title, list) => Object.keys(ACT_SCOPES).filter(s => !scope || s === scope).map(s => {
    const rows = list
      .filter(i => i.ambito === s && connMatches(filter, i.ip, i.origen, ...i.contenedores, ...i.puertos))
      .map(i => `<tr>${actIp(i)}${actNum(i.conexiones)}${actNum(i.establecidas)}` +
        `<td title="${esc(i.contenedores.join(', '))}">${esc(i.contenedores.join(', '))}</td>` +
        `<td class="mono" title="${i.puertos.join(', ')}">${i.puertos.join(', ')}</td></tr>`).join('');
    return rows ? `<h3 class="conn-group">${title} <span class="dim">· ${ACT_SCOPES[s]}</span></h3>` +
      actTable([['IP', 0, 1], ['Conexiones', 1], ['Establecidas', 1], ['Contenedores'], ['Puertos']], rows) : '';
  }).join('');
  const netRows = (list, extra) => [...list]
    .sort((a, b) => (b.recibidosBps + b.enviadosBps) - (a.recibidosBps + a.enviadosBps) || (b.recibidos + b.enviados) - (a.recibidos + a.enviados))
    .filter(n => connMatches(filter, n.nombre))
    .map(n => `<tr><td>${esc(n.nombre)}${extra(n)}</td>${actNum(fmtRate(n.recibidosBps))}${actNum(fmtRate(n.enviadosBps))}` +
      `${actNum(fmtBytes(n.recibidos))}${actNum(fmtBytes(n.enviados))}</tr>`).join('');
  const netCols = first => [[first], ['Recibe', 1], ['Envía', 1], ['Total recibido', 1], ['Total enviado', 1]];
  const rankings = ranking('Más conexiones al servidor', red.entrantes) + ranking('Más conexiones desde el servidor', red.salientes);
  return (rankings || '<p class="dim">Ninguna IP coincide con estos filtros.</p>') +
    `<h3 class="conn-group">Tráfico por contenedor</h3>` + actTable(netCols('Contenedor'), netRows(red.contenedores, () => '')) +
    `<h3 class="conn-group">Tráfico por interfaz del servidor</h3>` +
    actTable(netCols('Interfaz'), netRows(red.interfaces, n => n.principal ? ' <span class="port-tag">principal</span>' : ''));
}

// ── Pull image ─────────────────────────────────────────────────────────────
function openPullModal() {
  q('pull-tag-input').value = '';
  q('pull-status').textContent = '';
  showModal('pull-modal');
  setTimeout(() => q('pull-tag-input').focus(), 50);
}

async function doPull() {
  const tag = q('pull-tag-input').value.trim();
  if (!tag) return;
  q('pull-status').innerHTML = '<span class="dim">Descargando... (puede tardar)</span>';
  try {
    const res = await fetch('/api/images/pull', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ tag }),
    });
    const d = await res.json();
    if (!res.ok) throw new Error(d.detail || JSON.stringify(d));
    q('pull-status').innerHTML = `<span style="color:var(--green)">✓ ${esc(tag)} descargada</span>`;
    toast(`Imagen ${tag} descargada`, 'success');
    setTimeout(loadImages, 600);
  } catch (err) {
    q('pull-status').innerHTML = `<span style="color:var(--red)">Error: ${esc(err.message)}</span>`;
    toast(`Error: ${err.message}`, 'error');
  }
}

// ── Modal helpers ──────────────────────────────────────────────────────────
function showModal(id) { q(id).classList.remove('hidden'); }

function closeModal(id) {
  q(id).classList.add('hidden');
  if (id === 'stats-modal') closeStatsModal();
  if (id === 'log-modal') { if (logWs) { logWs.close(); logWs = null; } }
  if (id === 'term-modal') closeTerminal();
  if (id === 'faults-modal') faultsTarget = null;
  if (id === 'proc-modal') closeLive();
}

function closeAllModals() {
  ['setup-modal','login-modal','log-modal','faults-modal','stats-modal','inspect-modal','proc-modal',
   'pull-modal','term-modal','create-modal','history-modal','chpass-modal','update-modal','settings-modal','sched-modal','s3-modal','restore-modal']
    .forEach(id => q(id).classList.add('hidden'));
  if (statsWs) { statsWs.close(); statsWs = null; }
  if (statsChart) { statsChart.destroy(); statsChart = null; }
  if (logWs) { logWs.close(); logWs = null; }
  if (termWs) { termWs.close(); termWs = null; }
  if (term) { term.dispose(); term = null; }
  if (termResizeObserver) { termResizeObserver.disconnect(); termResizeObserver = null; }
  closeLive();
}

// ── UI helpers ─────────────────────────────────────────────────────────────
function setDockerStatus(ok) {
  const el = q('docker-status');
  el.textContent = ok ? '● Docker conectado' : '● Docker desconectado';
  el.className = 'status-badge ' + (ok ? 'ok' : 'err');
}

function toast(msg, type = 'info') {
  const el = document.createElement('div');
  el.className = `toast ${type}`;
  el.textContent = msg;
  q('toast-container').appendChild(el);
  setTimeout(() => el.remove(), 3500);
}

function fmtBytes(bytes) {
  if (bytes == null) return '—';
  if (bytes < 1024) return bytes + ' B';
  if (bytes < 1024 ** 2) return (bytes / 1024).toFixed(1) + ' KB';
  if (bytes < 1024 ** 3) return (bytes / 1024 ** 2).toFixed(1) + ' MB';
  return (bytes / 1024 ** 3).toFixed(2) + ' GB';
}

// Icono del sprite de index.html (<symbol id="i-nombre">).
function svgIcon(name) { return `<svg class="ico" aria-hidden="true"><use href="#i-${name}"/></svg>`; }

function q(id) { return document.getElementById(id); }

function esc(s) {
  return String(s ?? '')
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}
