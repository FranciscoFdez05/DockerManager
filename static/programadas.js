'use strict';

// ── Copias programadas ─────────────────────────────────────────────────────
// Vista «Copias»: qué se copia solo, cuándo y dónde, y restaurar lo guardado.
// Usa los ayudantes de app.js, que se carga después: aquí solo hay funciones.
const DAY_NAMES = ['L', 'M', 'X', 'J', 'V', 'S', 'D'];
const DAY_FULL = ['lunes', 'martes', 'miércoles', 'jueves', 'viernes', 'sábado', 'domingo'];
const BEFORE_RESTORE = 'antes-de-restaurar';
const sched = { data: null, editing: null, files: {}, restoring: null };

async function sendJson(url, method, body) {
  const res = await fetch(url, {
    method, headers: { 'Content-Type': 'application/json' }, body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!res.ok) throw new Error(await apiError(res));
  return res.json();
}

async function loadSchedules() {
  try {
    const res = await fetch('/api/copias/programadas');
    if (!res.ok) throw new Error(await apiError(res));
    sched.data = await res.json();
    renderSchedules();
  } catch (err) {
    q('sched-list').innerHTML = `<p class="copy-error">Error: ${esc(err.message)}</p>`;
  }
}

function fmtDateTime(epoch) {
  return new Date(epoch * 1000).toLocaleString('es', { day: '2-digit', month: '2-digit', year: 'numeric', hour: '2-digit', minute: '2-digit' });
}

function scheduleDays(days) {
  if (days.length === 7) return 'todos los días';
  return days.map(d => DAY_FULL[d]).join(', ');
}

function scheduleFolders(selection) {
  return selection.map(s => `${s.contenedor} (${s.rutas.join(', ')})`).join(' · ');
}

function scheduleLastHtml(last) {
  if (!last) return '<span class="dim">Aún no se ha hecho ninguna</span>';
  if (last.estado === 'ok') {
    const notes = (last.avisos || []).map(a => `<div class="copy-note">${esc(a)}</div>`).join('');
    return `<span class="sched-ok">Última: ${fmtDateTime(last.momento)} · ${fmtBytes(last.tamano)}</span>${notes}`;
  }
  return `<span class="copy-error">Falló el ${fmtDateTime(last.momento)}: ${esc(last.error)}</span>`;
}

function scheduleHtml(p) {
  const id = esc(p.id);
  const next = p.activa ? `Próxima: ${fmtDateTime(p.proxima)}` : 'Desactivada';
  const where = p.destino === 's3' ? 'S3' : 'carpeta del servidor';
  return `<div class="copy-item">
    <div class="copy-head"><b>${esc(p.nombre)}</b><span class="dim">${esc(p.hora)}, ${scheduleDays(p.dias)}</span></div>
    <p class="sched-line">${next} · ${where} · conserva ${p.conservar}</p>
    <p class="sched-line dim">${esc(scheduleFolders(p.seleccion))}</p>
    <p class="sched-line">${scheduleLastHtml(p.ultimo)}</p>
    <div class="sched-actions">
      <button class="btn-xs btn-accent" data-id="${id}" onclick="runSchedule(this.dataset.id)">Hacer ahora</button>
      <button class="btn-xs" data-id="${id}" onclick="toggleScheduleFiles(this.dataset.id)">Copias guardadas</button>
      <button class="btn-xs" data-id="${id}" onclick="openScheduleForm(this.dataset.id)">Editar</button>
      <button class="btn-xs btn-red" data-id="${id}" onclick="deleteSchedule(this.dataset.id)">Borrar</button>
    </div>
    ${scheduleFilesHtml(p.id, p.destino)}
  </div>`;
}

function scheduleFilesHtml(id, target) {
  const files = sched.files[id];
  if (!files) return '';
  if (files === 'loading') return '<p class="dim sched-line">Cargando…</p>';
  if (!files.length) return '<p class="dim sched-line">No hay copias guardadas.</p>';
  return `<div class="sched-files">${files.map(f => `<div class="sched-file">
    <span>${fmtDateTime(f.momento)}</span><span class="dim">${fmtBytes(f.tamano)}</span>
    ${target === 'carpeta' ? `<a class="btn-link" href="/api/copias/programadas/${encodeURIComponent(id)}/ficheros/${encodeURIComponent(f.nombre)}" download>Descargar</a>` : ''}
    <button class="btn-xs btn-yellow" data-id="${esc(id)}" data-file="${esc(f.nombre)}" onclick="openRestore(this.dataset.id, this.dataset.file)">Restaurar</button>
  </div>`).join('')}</div>`;
}

function renderSchedules() {
  const d = sched.data;
  if (!d) return;
  q('sched-list').innerHTML = d.programas.map(scheduleHtml).join('')
    || '<p class="dim">Ninguna todavía. Marca abajo las carpetas y pulsa «Programar».</p>';
  q('sched-where').innerHTML = `Carpeta del servidor: <code>${esc(d.carpeta)}</code>.` + (d.carpetaPropia ? ''
    : ' <span class="copy-note">Está en el mismo disco que la aplicación: si se estropea, se pierden también las copias. Para usar otro disco o un NAS, pon <code>COPIAS_DIR</code> en el <code>.env</code> y ejecuta <code>./docker-up.sh</code>.</span>');
  q('sched-s3').textContent = d.s3 ? `S3: ${d.s3.bucket}` : 'Configurar S3';
  q('sched-before').innerHTML = `<button class="btn-xs" onclick="toggleScheduleFiles('${BEFORE_RESTORE}')">Copias hechas antes de restaurar</button>${scheduleFilesHtml(BEFORE_RESTORE, 'carpeta')}`;
}

async function toggleScheduleFiles(id) {
  if (sched.files[id]) { delete sched.files[id]; renderSchedules(); return; }
  sched.files[id] = 'loading';
  renderSchedules();
  try {
    const res = await fetch(`/api/copias/programadas/${encodeURIComponent(id)}/ficheros`);
    if (!res.ok) throw new Error(await apiError(res));
    sched.files[id] = await res.json();
  } catch (err) {
    delete sched.files[id];
    toast(`Error: ${err.message}`, 'error');
  }
  renderSchedules();
}

async function runSchedule(id) {
  try {
    await sendJson(`/api/copias/programadas/${encodeURIComponent(id)}/ejecutar`, 'POST');
    toast('Copia en marcha', 'info');
    pollCopy();
  } catch (err) { toast(`Error: ${err.message}`, 'error'); }
}

async function deleteSchedule(id) {
  const p = sched.data.programas.find(x => x.id === id);
  if (!confirm(`¿Borrar la copia programada «${p.nombre}»? Las copias que ya hizo se conservan en ${p.destino === 's3' ? 'S3' : sched.data.carpeta}, en la carpeta ${id}, pero ya no se podrán restaurar desde aquí.`)) return;
  try {
    await sendJson(`/api/copias/programadas/${encodeURIComponent(id)}`, 'DELETE');
    loadSchedules();
  } catch (err) { toast(`Error: ${err.message}`, 'error'); }
}

// ── Formulario ─────────────────────────────────────────────────────────────
function openScheduleForm(id = null) {
  const p = id ? sched.data.programas.find(x => x.id === id) : null;
  const marked = copySelection();
  if (!p && !marked.length) { toast('Marca primero las carpetas que quieres copiar', 'info'); return; }
  sched.editing = p;
  q('sf-title').textContent = p ? 'Editar copia programada' : 'Programar copia';
  q('sf-name').value = p?.nombre ?? marked.map(s => s.contenedor).join(', ').slice(0, 60);
  q('sf-time').value = p?.hora ?? '03:00';
  q('sf-keep').value = p?.conservar ?? 7;
  q('sf-active').checked = p?.activa ?? true;
  q('sf-pause').checked = p?.pausar ?? q('copy-pause').checked;
  q('sf-config').checked = p?.configuracion ?? q('copy-config').checked;
  q('sf-target').innerHTML = `<option value="carpeta">Carpeta del servidor</option>${sched.data?.s3 ? `<option value="s3">S3 (${esc(sched.data.s3.bucket)})</option>` : ''}`;
  q('sf-target').value = p?.destino ?? 'carpeta';
  q('sf-days').innerHTML = DAY_NAMES.map((n, i) =>
    `<label title="${DAY_FULL[i]}"><input type="checkbox" value="${i}" ${!p || p.dias.includes(i) ? 'checked' : ''} aria-label="${DAY_FULL[i]}" />${n}</label>`).join('');
  q('sf-folders').textContent = scheduleFolders(p ? p.seleccion : marked);
  q('sf-replace-wrap').classList.toggle('hidden', !p || !marked.length);
  q('sf-replace').checked = false;
  q('sf-replace-text').textContent = `Cambiarlas por las marcadas ahora: ${scheduleFolders(marked)}`;
  q('sf-error').classList.add('hidden');
  showModal('sched-modal');
}

async function saveSchedule() {
  const p = sched.editing;
  const body = {
    nombre: q('sf-name').value, activa: q('sf-active').checked, hora: q('sf-time').value,
    // Al editar se conserva la zona con la que se creó: es la hora que se está viendo.
    zona: p?.zona ?? Intl.DateTimeFormat().resolvedOptions().timeZone,
    dias: [...document.querySelectorAll('#sf-days input:checked')].map(i => Number(i.value)),
    destino: q('sf-target').value, conservar: Number(q('sf-keep').value),
    pausar: q('sf-pause').checked, configuracion: q('sf-config').checked,
    seleccion: p && !q('sf-replace').checked ? p.seleccion : copySelection(),
  };
  try {
    await sendJson(p ? `/api/copias/programadas/${encodeURIComponent(p.id)}` : '/api/copias/programadas', p ? 'PUT' : 'POST', body);
    closeModal('sched-modal');
    toast('Copia programada guardada', 'success');
    loadSchedules();
  } catch (err) {
    q('sf-error').textContent = err.message;
    q('sf-error').classList.remove('hidden');
  }
}

// ── S3 ─────────────────────────────────────────────────────────────────────
const S3_FIELDS = { endpoint: 's3-endpoint', region: 's3-region', bucket: 's3-bucket', prefijo: 's3-prefix', claveAcceso: 's3-access', claveSecreta: 's3-secret' };

function openS3Form() {
  const s3 = sched.data?.s3 || {};
  Object.entries(S3_FIELDS).forEach(([key, id]) => { q(id).value = s3[key] || ''; });
  q('s3-secret').placeholder = s3.bucket ? 'Vacía = conservar la guardada' : 'Clave secreta';
  q('s3-delete').classList.toggle('hidden', !s3.bucket);
  q('s3-error').classList.add('hidden');
  showModal('s3-modal');
}

async function saveS3() {
  const btn = q('s3-save');
  btn.disabled = true;
  q('s3-error').classList.add('hidden');
  try {
    await sendJson('/api/ajustes/copias-s3', 'PUT',
      Object.fromEntries(Object.entries(S3_FIELDS).map(([key, id]) => [key, q(id).value.trim()])));
    closeModal('s3-modal');
    toast('S3 funciona y queda guardado', 'success');
    loadSchedules();
  } catch (err) {
    q('s3-error').textContent = err.message;
    q('s3-error').classList.remove('hidden');
  } finally {
    btn.disabled = false;
  }
}

async function deleteS3() {
  if (!confirm('¿Olvidar la conexión con S3? Las copias que haya allí no se borran.')) return;
  try {
    await sendJson('/api/ajustes/copias-s3', 'DELETE');
    closeModal('s3-modal');
    loadSchedules();
  } catch (err) { toast(`Error: ${err.message}`, 'error'); }
}

// ── Restaurar ──────────────────────────────────────────────────────────────
function openRestore(id, file) {
  const p = sched.data.programas.find(x => x.id === id);
  sched.restoring = { id, file };
  const when = sched.files[id].find(f => f.nombre === file).momento;
  q('rs-when').textContent = `Copia del ${fmtDateTime(when)}`;
  q('rs-what').innerHTML = '<option value="">Todos los contenedores de la copia</option>'
    + (p ? p.seleccion.map(s => `<option value="${esc(s.contenedor)}">Solo ${esc(s.contenedor)}</option>`).join('') : '');
  q('rs-sure').checked = false;
  q('rs-go').disabled = true;
  showModal('restore-modal');
}

async function doRestore() {
  const { id, file } = sched.restoring;
  const only = q('rs-what').value;
  q('rs-go').disabled = true;
  try {
    const { copia } = await sendJson(`/api/copias/programadas/${encodeURIComponent(id)}/restaurar`, 'POST',
      { fichero: file, contenedores: only ? [only] : null });
    closeModal('restore-modal');
    paintCopyJob(copia);
    scheduleCopyPoll();
    window.scrollTo(0, 0);
  } catch (err) {
    toast(`Error: ${err.message}`, 'error');
    q('rs-go').disabled = !q('rs-sure').checked;
  }
}
