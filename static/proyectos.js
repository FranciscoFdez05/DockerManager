'use strict';

// ── Proyectos de Compose ───────────────────────────────────────────────────
// Ver, editar y desplegar los docker-compose.yml de PROYECTOS_DIR. Guardar no
// despliega: son dos pasos a propósito.
const PROJ_POLL_MS = 1500;
const PROJ_ACTIONS = {
  desplegar: { label: 'Desplegar', cls: 'btn-green', doing: 'Desplegando' },
  actualizar: { label: 'Actualizar imágenes', cls: 'btn-accent', doing: 'Actualizando',
    ask: 'Se descargarán las versiones nuevas de sus imágenes y se recrearán los contenedores que cambien. Haz antes una copia de sus datos: una versión nueva puede no poder volver atrás.' },
  detener: { label: 'Detener', cls: 'btn-yellow', doing: 'Deteniendo', ask: 'Se pararán todos sus contenedores.' },
  retirar: { label: 'Retirar', cls: 'btn-red', doing: 'Retirando',
    ask: 'Se borrarán sus contenedores y redes. Los volúmenes y los ficheros del proyecto se conservan.' },
};
const NEW_PROJECT = 'services:\n  app:\n    image: nginx:latest\n    restart: unless-stopped\n    ports:\n      - "8080:80"\n';
const proj = { data: null, timer: null, open: false, editor: null, output: false };

function openProjects() { proj.open = true; loadProjects(); }
function closeProjects() { proj.open = false; clearTimeout(proj.timer); }

async function loadProjects() {
  clearTimeout(proj.timer);
  const wasRunning = proj.data?.operacion?.estado === 'en_curso';
  try {
    const res = await fetch('/api/proyectos');
    if (!res.ok) throw new Error(await apiError(res));
    proj.data = await res.json();
    renderProjects();
  } catch (err) {
    q('proj-list').innerHTML = `<p class="copy-error">Error: ${esc(err.message)}</p>`;
  }
  const op = proj.data?.operacion;
  if (op?.estado === 'en_curso') {
    if (proj.open) proj.timer = setTimeout(loadProjects, PROJ_POLL_MS);
  } else if (wasRunning && op) {
    toast(op.estado === 'ok' ? `${op.proyecto}: terminado` : `${op.proyecto}: ha fallado`, op.estado === 'ok' ? 'success' : 'error');
    loadContainers();
  }
}

function projectState(p) {
  if (!p.total) return '<span class="status-dot s-other">Sin desplegar</span>';
  const cls = p.enMarcha === p.total ? 's-running' : p.enMarcha ? 's-paused' : 's-exited';
  return `<span class="status-dot ${cls}">${p.enMarcha} de ${p.total} en marcha</span>`;
}

function projectHtml(p, busy) {
  const id = esc(p.id);
  const button = key => `<button class="btn-xs ${PROJ_ACTIONS[key].cls}" data-id="${id}" data-op="${key}" ${busy ? 'disabled' : ''}
    onclick="runProject(this.dataset.id, this.dataset.op)">${PROJ_ACTIONS[key].label}</button>`;
  const actions = p.intocable
    ? '<span class="dim">Es el propio DockerManager: se actualiza desde el menú de la versión.</span>'
    : ['desplegar', ...(p.total ? ['actualizar', 'detener', 'retirar'] : [])].map(button).join('');
  return `<div class="copy-item">
    <div class="copy-head"><b>${esc(p.nombre)}</b>${projectState(p)}</div>
    <p class="sched-line mono dim">${esc(p.carpeta)}/${esc(p.fichero)}</p>
    <div class="sched-actions"><button class="btn-xs" data-id="${id}" onclick="openProject(this.dataset.id)">${p.intocable ? 'Ver' : 'Editar'}</button>${actions}</div>
  </div>`;
}

function renderProjects() {
  const d = proj.data;
  const busy = d.operacion?.estado === 'en_curso';
  q('proj-new').disabled = !d.activo;
  q('proj-hint').innerHTML = d.activo ? `Proyectos dentro de <code>${esc(d.raiz)}</code>. Guardar un cambio no lo aplica: hay que desplegar.` : '';
  q('proj-list').innerHTML = d.activo
    ? d.proyectos.map(p => projectHtml(p, busy)).join('') || '<p class="dim">No hay ningún fichero de Compose en esa carpeta.</p>'
    : `<p class="copy-note">${esc(d.motivo)}</p>`;
  q('proj-external').innerHTML = d.externos.length ? `<h3>Desplegados desde otras carpetas</h3>
    <p class="modal-hint">Para editarlos aquí, su carpeta tiene que estar dentro de la de proyectos.</p>
    ${d.externos.map(e => `<div class="sched-file"><b>${esc(e.nombre)}</b><span class="mono dim">${esc(e.carpeta)}</span>${projectState(e)}</div>`).join('')}` : '';
  q('proj-external').classList.toggle('hidden', !d.externos.length);
  renderProjectOutput(d.operacion);
}

function renderProjectOutput(op) {
  q('proj-output').classList.toggle('hidden', !op);
  if (!op) return;
  const action = PROJ_ACTIONS[op.accion];
  const title = op.estado === 'en_curso' ? `${action.doing} ${op.proyecto}…`
    : `${action.label} ${op.proyecto}: ${op.estado === 'ok' ? 'terminado' : 'ha fallado'}`;
  q('proj-output-title').textContent = title;
  q('proj-output-title').className = op.estado === 'error' ? 'copy-error' : '';
  const log = q('proj-output-text');
  const atEnd = log.scrollHeight - log.scrollTop - log.clientHeight < 40;
  log.textContent = op.salida;
  if (atEnd) log.scrollTop = log.scrollHeight;
}

async function runProject(id, op) {
  const action = PROJ_ACTIONS[op];
  if (action.ask && !confirm(`${action.label} «${id}». ${action.ask} ¿Seguir?`)) return;
  try {
    await sendJson('/api/proyectos/operacion', 'POST', { proyecto: id, accion: op });
  } catch (err) { toast(`Error: ${err.message}`, 'error'); }
  loadProjects();
}

// ── Editor ─────────────────────────────────────────────────────────────────
// Un <textarea> siempre devuelve saltos \n: se recuerda si el fichero usaba
// \r\n para no cambiarle todas las líneas al guardar.
function toEditor(text) { return text.replace(/\r\n/g, '\n'); }
function fromEditor(text, original) { return original.includes('\r\n') ? text.replace(/\n/g, '\r\n') : text; }

async function openProject(id) {
  try {
    const res = await fetch(`/api/proyectos/ficheros?proyecto=${encodeURIComponent(id)}`);
    if (!res.ok) throw new Error(await apiError(res));
    const d = await res.json();
    const readOnly = proj.data.proyectos.find(p => p.id === id)?.intocable;
    proj.editor = { id, readOnly, current: 0, files: d.ficheros.map(f => ({ ...f, text: toEditor(f.contenido) })) };
    q('pe-name').textContent = id;
    q('pe-new-name').classList.add('hidden');
    paintProjectEditor();
    showModal('project-modal');
  } catch (err) { toast(`Error: ${err.message}`, 'error'); }
}

function openNewProject() {
  proj.editor = { id: null, current: 0, files: [{ nombre: 'compose.yaml', existe: false, contenido: '', huella: '', text: NEW_PROJECT }] };
  q('pe-name').textContent = 'Proyecto nuevo';
  q('pe-new-name').value = '';
  q('pe-new-name').classList.remove('hidden');
  paintProjectEditor();
  showModal('project-modal');
}

function editorDirty(f) { return f.text !== toEditor(f.contenido); }

function paintProjectEditor() {
  const e = proj.editor;
  q('pe-tabs').innerHTML = e.files.map((f, i) =>
    `<button class="conn-tab ${i === e.current ? 'active' : ''}" role="tab" onclick="showProjectFile(${i})">${esc(f.nombre)}${f.existe || !e.id ? '' : ' (no existe)'}</button>`).join('');
  q('pe-text').value = e.files[e.current].text;
  q('pe-text').readOnly = !!e.readOnly;
  q('pe-text').setAttribute('aria-label', `Contenido de ${e.files[e.current].nombre}`);
  q('pe-save').classList.toggle('hidden', !!e.readOnly);
  q('pe-error').classList.add('hidden');
}

function showProjectFile(i) { proj.editor.current = i; paintProjectEditor(); }
function editProjectFile(text) { proj.editor.files[proj.editor.current].text = text; }

async function saveProject() {
  const e = proj.editor;
  const f = e.files[e.current];
  const btn = q('pe-save');
  btn.disabled = true;
  q('pe-error').classList.add('hidden');
  try {
    if (e.id === null) {
      await sendJson('/api/proyectos', 'POST', { nombre: q('pe-new-name').value.trim(), contenido: f.text });
      closeModal('project-modal');
      toast('Proyecto creado. Falta desplegarlo', 'success');
    } else {
      const saved = await sendJson('/api/proyectos/ficheros', 'PUT',
        { proyecto: e.id, nombre: f.nombre, contenido: fromEditor(f.text, f.contenido), huella: f.huella });
      Object.assign(f, saved, { text: toEditor(saved.contenido) });
      paintProjectEditor();
      toast(`${f.nombre} guardado. Para aplicarlo, despliega`, 'success');
    }
    loadProjects();
  } catch (err) {
    q('pe-error').textContent = err.message;
    q('pe-error').classList.remove('hidden');
  } finally {
    btn.disabled = false;
  }
}

function closeProjectEditor() {
  if (!proj.editor.readOnly && proj.editor.files.some(editorDirty) && !confirm('Hay cambios sin guardar. ¿Cerrar igualmente?')) return;
  closeModal('project-modal');
}
