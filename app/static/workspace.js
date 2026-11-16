'use strict';
/* Inspection workspace: files, barcode grading, alignment, blink comparison, annotations, export. */
let W = null;
const METHODS = [['auto', 'Auto (ORB features + ECC)', 'align_auto'], ['sift', 'SIFT precision', 'align_sift'], ['ecc', 'Edge registration (ECC)', 'align_ecc'], ['manual', 'Manual points', 'align_manual']];
const SEV_COLOR = { good: '#3ecf8e', warn: '#f5a524', bad: '#f0506e' };

function stopPlay() { if (W?.timer) { clearInterval(W.timer); W.timer = null; } }
const pUrl = path => `/api/projects/${S.p.id}${path}`;
const assetUrl = a => pUrl(`/files/${a.id}/image?v=${a.v}`);
const validAssets = () => S.p.assets.filter(a => a.valid);

async function viewProject(id) {
  const p = await api('/projects/' + id);
  if (!W || W.pid !== p.id) W = { pid: p.id, tab: 'overview', sel: null, frame: 0, layer: 'aligned', fps: 1, regions: true, draw: false, color: '#ff0000', width: 4, cands: false, method: 'auto' };
  setProject(p);
}

function setProject(p) {
  S.p = p;
  if (!p.assets.some(a => a.id === W.sel && a.valid)) W.sel = validAssets()[0]?.id ?? null;
  const n = p.alignment?.frames?.length || 0;
  if (W.frame >= n) W.frame = 0;
  renderWS();
}

function verdictChip(v) { return chip(v, { pass: 'Pass', review: 'Review', attention: 'Attention', pending: 'Not analysed' }[v]); }

function renderWS() {
  stopPlay(); W.viewer?.destroy(); W.viewer = null;
  const p = S.p, valid = validAssets(), ref = valid[0];
  const lim = S.me.entitlements.limits;
  const files = p.assets.map(a => `
    <div class="fitem ${a.id === W.sel ? 'sel' : ''}" data-act="sel" data-id="${a.id}" title="${esc(a.valid ? a.name : a.error)}">
      ${a.valid ? `<img src="${assetUrl(a)}&thumb=1" alt="" loading="lazy">` : `<div class="ph">!</div>`}
      <div class="grow"><div class="nm">${esc(a.name)}</div>
        <div class="small muted">${a.valid ? `${a.width}×${a.height}px` : esc(a.error)}
          ${a === ref ? chip('ref', 'Reference') : ''}${a.overprint ? chip('', 'OP') : ''}${a.barcodes?.length ? chip('', a.barcodes.length + ' code' + (a.barcodes.length > 1 ? 's' : '')) : ''}</div></div>
      <div class="acts">${a.valid && a !== ref ? `<button class="ghost sm" data-act="makeref" data-id="${a.id}" title="Use as reference">★</button>` : ''}
        <button class="ghost sm" data-act="delfile" data-id="${a.id}" title="Remove file">✕</button></div>
    </div>`).join('');
  const tabs = [['overview', 'Overview'], ['barcodes', 'Barcodes'], ['compare', 'Align & compare']];
  $('#main').innerHTML = `
    <div class="page-head"><div><a href="#/projects" class="small">← All projects</a>
      <div class="row" style="margin-top:4px"><h1>${esc(p.name)}</h1>${verdictChip(p.insights.verdict)}
      <button class="ghost sm" data-act="rename" title="Rename project">✎</button></div></div>
      <button class="primary" data-act="fullrun" ${valid.length ? '' : 'disabled'} title="Scan barcodes and align every file in one step">⚡ Run full inspection</button></div>
    <div class="ws">
      <aside class="card files">
        <div class="drop" data-act="pick" id="drop"><b>Drop files here</b> or click to browse<br><span class="small">PNG, JPG, TIFF, BMP, WebP, PDF${lim.max_file_mb > 0 ? ` · up to ${lim.max_file_mb} MB` : ''}</span></div>
        <input type="file" id="file-input" class="hidden" multiple accept=".pdf,.png,.jpg,.jpeg,.tif,.tiff,.bmp,.gif,.webp,.jp2">
        <div class="row sp small" style="margin-bottom:8px"><span class="muted">${p.assets.length} file${p.assets.length === 1 ? '' : 's'}${lim.max_files_per_project > 0 ? ` / ${lim.max_files_per_project}` : ''}</span>
          <label class="chk" title="Simulate overprint when rendering PDF pages, so overprinting inks combine the way they print instead of knocking out."><input type="checkbox" data-chg="overprint" ${p.overprint ? 'checked' : ''}> Overprint preview${has('overprint') ? '' : ' 🔒'}</label></div>
        <div class="flist">${files || '<div class="empty small">No files yet. The first valid file becomes the reference.</div>'}</div>
      </aside>
      <section class="grow"><div class="tabs">${tabs.map(([k, l]) => `<button class="${W.tab === k ? 'active' : ''}" data-act="tab" data-tab="${k}">${l}</button>`).join('')}</div>
        <div id="tab-body"></div></section>
    </div>`;
  const drop = $('#drop');
  drop.addEventListener('dragover', e => { e.preventDefault(); drop.classList.add('over'); });
  drop.addEventListener('dragleave', () => drop.classList.remove('over'));
  drop.addEventListener('drop', e => { e.preventDefault(); drop.classList.remove('over'); uploadFiles(e.dataTransfer.files); });
  $('#file-input').addEventListener('change', e => uploadFiles(e.target.files));
  ({ overview: tabOverview, barcodes: tabBarcodes, compare: tabCompare })[W.tab]();
}

async function uploadFiles(list) {
  if (!list?.length) return;
  const fd = new FormData();
  for (const f of list) fd.append('files', f);
  toast(`Uploading ${list.length} file${list.length > 1 ? 's' : ''}…`);
  await run(async () => {
    const r = await api(pUrl('/files').slice(4), { form: fd });
    r.skipped.forEach(s => toast(s, 'bad'));
    setProject(r.project);
  });
}

/* ------------------------------------------------------------------ overview */
function insightsHtml(ins) {
  const icon = { bad: '✕', warn: '!', ok: '✓', info: 'i' };
  return ins.items.map(i => `<div class="ins ${i.level}"><b>${icon[i.level]}</b><div><b>${esc(i.title)}</b>${i.detail ? `<div class="small muted">${esc(i.detail)}</div>` : ''}</div></div>`).join('')
    || '<p class="muted">No findings yet. Add files, then run a full inspection.</p>';
}

function tabOverview() {
  const p = S.p, al = p.alignment, codes = p.assets.reduce((n, a) => n + (a.barcodes?.length || 0), 0);
  const scanned = p.assets.filter(a => a.barcodes).length;
  const vt = { pass: 'PASS', review: 'REVIEW', attention: 'ATTENTION REQUIRED', pending: 'NOT ANALYSED' }[p.insights.verdict];
  const lock = f => has(f) ? '' : 'locked';
  $('#tab-body').innerHTML = `
    <div class="grid g4" style="margin-bottom:14px">
      <div class="card stat"><span>Verdict</span><div class="verdict ${p.insights.verdict}">${vt}</div></div>
      <div class="card stat"><b>${validAssets().length}<small class="muted" style="font-size:14px"> / ${p.assets.length}</small></b><span>valid files</span></div>
      <div class="card stat"><b>${scanned ? codes : '—'}</b><span>barcodes found</span></div>
      <div class="card stat"><b>${al?.finalised ? al.frames.slice(1).reduce((n, f) => n + f.region_count, 0) : '—'}</b><span>changed regions</span></div>
    </div>
    <div class="grid g2">
      <div class="card"><h2>Findings</h2>${insightsHtml(p.insights)}</div>
      <div class="card"><h2>Reports & exports</h2>
        <p class="muted small" style="margin-top:0">Reports include the verdict, findings, barcode table, alignment summary and difference previews.</p>
        <div class="row"><button data-act="report" data-fmt="html" class="${lock('report_html')}">HTML report</button>
          <button data-act="report" data-fmt="pdf" class="${lock('report_pdf')}">PDF report</button>
          <button data-act="stack" class="${lock('export_png')}" ${al?.finalised ? '' : 'disabled'}>Aligned stack (ZIP)</button>
          <button data-act="export" ${al?.finalised ? '' : 'disabled'}>Export animation…</button></div>
        <h2 style="margin-top:18px">Project</h2>
        <div class="small muted">Created ${fmtDateTime(p.created_at)} · updated ${fmtDateTime(p.updated_at)}</div>
        <div class="row" style="margin-top:10px"><button class="danger" data-act="delproject">Delete project</button></div>
      </div>
    </div>`;
}

/* ------------------------------------------------------------------ barcodes */
function tabBarcodes() {
  const p = S.p;
  const rows = [];
  for (const a of p.assets) for (const [i, b] of (a.barcodes || []).entries()) {
    const m = b.metrics, bar = (v, l) => `<div>${l} ${Math.round(v)}<div class="meter ${v < 50 ? 'bad' : v < 70 ? 'warn' : ''}"><i style="width:${v}%"></i></div></div>`;
    rows.push(`<tr data-act="focusbc" data-id="${a.id}" data-i="${i}" style="cursor:pointer"><td>${esc(a.name)}</td><td>${esc(b.type)}<div class="small muted">${esc(b.kind)}</div></td>
      <td class="mono" style="max-width:260px;word-break:break-all">${esc(b.data)}${b.check ? `<div>${chip(b.check.valid ? 'ok' : 'bad', b.check.valid ? 'check digit ✓' : 'check digit ✕')}</div>` : ''}</td>
      <td class="num">${chip(b.severity, b.quality + ' / 100')}</td>
      <td><div class="bars">${bar(m.contrast, 'Contrast')}${bar(m.quiet_zone, 'Quiet')}${bar(m.decodability, 'Decode')}${bar(m.edge_sharpness, 'Edge')}</div></td><td class="small">${esc(b.note || '')}</td></tr>`);
  }
  const scanned = p.assets.some(a => a.barcodes);
  $('#tab-body').innerHTML = `
    <div class="toolbar"><button class="primary ${has('barcode_scan') ? '' : 'locked'}" data-act="scan">Scan all files</button>
      <button data-act="scan" data-one="1" ${W.sel ? '' : 'disabled'}>Scan selected</button><span class="sep"></span>
      <button data-act="copybc" ${rows.length ? '' : 'disabled'}>Copy data</button><button data-act="csvbc" ${rows.length ? '' : 'disabled'}>Download CSV</button>
      <span class="grow"></span><span class="small muted">Engine: ${esc(S.me.capabilities.barcode_engine)}</span></div>
    <div class="stage" id="stage"><div class="hint">Select a file on the left to preview it.<br>Scroll to zoom · drag to pan · double-click to fit</div>
      <div class="zoom"><button data-act="zin">+</button><button data-act="zout">−</button><button data-act="zfit">Fit</button></div></div>
    <div class="tablewrap" style="margin-top:12px">${rows.length ? `<table><tr><th>File</th><th>Type</th><th>Data</th><th class="num">Quality</th><th>Metrics</th><th>Notes</th></tr>${rows.join('')}</table>`
      : `<div class="empty">${scanned ? 'No barcodes detected in the scanned files.' : 'Run a scan to detect and grade 1D / 2D barcodes (EAN, UPC, Code 128, QR, …).'}</div>`}</div>
    <p class="small muted">Quality (0–100) blends contrast, quiet-zone cleanliness, decodability and edge sharpness. These are heuristic screening values, not certified ISO/IEC 15415/15416 grades.</p>`;
  const a = p.assets.find(x => x.id === W.sel);
  W.viewer = new Viewer($('#stage'), {
    overlay: (x, s) => {
      const cur = S.p.assets.find(q => q.id === W.sel);
      for (const b of cur?.barcodes || []) {
        const [bx, by, bw, bh] = b.rect; x.strokeStyle = SEV_COLOR[b.severity]; x.lineWidth = 3 / s; x.strokeRect(bx, by, bw, bh);
        const label = `${b.type} ${b.quality}`; x.font = `600 ${13 / s}px system-ui`; const tw = x.measureText(label).width + 10 / s;
        x.fillStyle = SEV_COLOR[b.severity]; x.fillRect(bx, by - 20 / s, tw, 20 / s); x.fillStyle = '#000'; x.fillText(label, bx + 5 / s, by - 6 / s);
      }
    }
  });
  if (a?.valid) loadImage(assetUrl(a)).then(img => W.viewer?.setImage(img)).catch(() => { });
}

/* ------------------------------------------------------------------- compare */
function tabCompare() {
  const p = S.p, al = p.alignment, ok = al?.finalised;
  const methodSel = `<select class="inline" data-chg="method" aria-label="Alignment method">${METHODS.map(([k, l, f]) => `<option value="${k}" ${W.method === k ? 'selected' : ''}>${l}${has(f) ? '' : ' 🔒'}</option>`).join('')}</select>`;
  const candHtml = !ok ? '' : al.items.map(it => `<h3 style="margin-top:10px">${esc(it.name)}</h3><div class="cands">${it.candidates.map((c, i) => `
      <div class="cand ${i === it.selected ? 'sel' : ''}" data-act="cand" data-aid="${it.asset_id}" data-i="${i}"><img src="${pUrl(`/cands/${it.asset_id}/${i}?v=${al.stamp}`)}" alt="Difference preview">
      <div class="small"><b>${esc(c.name)}</b><br><span class="muted">Diff score ${c.score.toFixed(2)}${c.score === Math.min(...it.candidates.map(q => q.score)) ? ' · best' : ''}</span></div></div>`).join('')}</div>`).join('');
  $('#tab-body').innerHTML = `
    <div class="toolbar">${methodSel}<button class="primary" data-act="align" ${validAssets().length >= 2 ? '' : 'disabled'}>${W.method === 'manual' ? 'Pick points…' : 'Align & compare'}</button>
      ${ok ? `<button data-act="togglecands" class="${W.cands ? 'on' : ''}">Review candidates</button><span class="small muted">${esc(al.method_label)} · ${al.frames.length} frames</span>` : ''}
      <span class="grow"></span><span class="small muted" title="Every file is registered to the first valid file">Reference: ${esc(validAssets()[0]?.name || '—')}</span></div>
    ${ok && W.cands ? `<div class="card" style="margin-bottom:12px"><div class="small muted">Each tile shows a candidate in difference mode — red marks where it still differs from the reference. Less red is better; the lowest score is picked automatically. Click a tile to override.</div>${candHtml}</div>` : ''}
    <div class="${ok ? 'split' : ''}">
      <div><div class="stage" id="stage"><div class="hint">${validAssets().length < 2 ? 'Add at least two files: a reference and one or more revisions.' : 'Choose a method and press <b>&nbsp;Align & compare&nbsp;</b> to register the stack to the reference.'}</div>
        ${ok ? `<div class="tag" id="ftag"></div><div class="zoom"><button data-act="zin">+</button><button data-act="zout">−</button><button data-act="zfit">Fit</button></div>` : ''}</div>
        ${ok ? `<div class="toolbar">
          <button data-act="play" id="playbtn" class="primary">▶ Play</button><button data-act="step" data-d="-1" title="Previous frame">◀</button><button data-act="step" data-d="1" title="Next frame">▶</button>
          <select class="inline" data-chg="fps" title="Blink speed">${[0.5, 1, 2, 4].map(f => `<option value="${f}" ${W.fps === f ? 'selected' : ''}>${f} fps</option>`).join('')}</select>
          <span class="sep"></span><div class="seg">${[['aligned', 'Aligned'], ['diff', 'Difference'], ['heat', 'Heatmap' + (has('diff_regions') ? '' : ' 🔒')]].map(([k, l]) => `<button data-act="layer" data-l="${k}" class="${W.layer === k ? 'on' : ''}">${l}</button>`).join('')}</div>
          <button data-act="regions" class="${W.regions ? 'on' : ''}" title="Outline detected changes">Regions${has('diff_regions') ? '' : ' 🔒'}</button>
          <span class="sep"></span><button data-act="draw" class="${W.draw ? 'on' : ''}" title="Drag on the image to mark regions; marks appear on every frame and in exports">✎ Mark</button>
          <input type="color" value="${W.color}" data-chg="color" title="Stroke colour"><input class="inline" type="number" min="1" max="40" value="${W.width}" data-chg="width" style="width:64px" title="Stroke thickness (px)">
          <button data-act="undo" title="Remove last mark">Undo</button><button data-act="clearann">Clear</button>
          <span class="grow"></span><button data-act="export">Export…</button></div>` : ''}</div>
      ${ok ? `<aside class="card regions"><h2>Changes</h2><div id="regions"></div></aside>` : ''}
    </div>`;
  if (!ok) return;
  W.viewer = new Viewer($('#stage'), {
    penColor: () => W.color, penWidth: () => W.width,
    onRect: r => { S.p.annotations.push({ ...r, color: W.color, width: W.width }); saveAnn(); },
    overlay: (x, s) => {
      for (const a of S.p.annotations) { x.strokeStyle = a.color; x.lineWidth = a.width; x.strokeRect(a.x, a.y, a.w, a.h); }
      if (W.regions) regionsOf().forEach((r, i) => {
        x.setLineDash([6 / s, 4 / s]); x.strokeStyle = '#ffd400'; x.lineWidth = 2 / s; x.strokeRect(r.x, r.y, r.w, r.h); x.setLineDash([]);
        x.font = `700 ${12 / s}px system-ui`; x.fillStyle = '#ffd400'; x.fillRect(r.x, r.y - 17 / s, 20 / s, 17 / s); x.fillStyle = '#000'; x.fillText(i + 1, r.x + 5 / s, r.y - 4 / s);
      });
    }
  });
  W.viewer.setMode(W.draw ? 'draw' : 'pan');
  showFrame(false);
}

const regionFrame = () => { const n = S.p.alignment.frames.length; return W.frame > 0 ? W.frame : (n > 1 ? 1 : 0); };
const regionsOf = () => S.p.alignment.frames[regionFrame()]?.regions || [];
const frameUrl = (i, layer) => pUrl(`/frames/${i}/${layer}?v=${S.p.alignment.stamp}`);

async function showFrame(keep = true) {
  const al = S.p.alignment, i = W.frame, f = al.frames[i];
  try {
    const img = await loadImage(frameUrl(i, W.layer));
    if (!W.viewer || W.frame !== i || W.tab !== 'compare') return;
    W.viewer.setImage(img, keep);
  } catch (e) { toast(e.message, 'bad'); }
  const tag = $('#ftag');
  if (tag) tag.textContent = `${i + 1} / ${al.frames.length} · ${i === 0 ? 'REFERENCE' : f.name}${W.layer !== 'aligned' ? ' · ' + W.layer.toUpperCase() : ''}`;
  renderRegions();
}

function renderRegions() {
  const el = $('#regions'); if (!el) return;
  const f = S.p.alignment.frames[regionFrame()];
  if (!f || regionFrame() === 0) { el.innerHTML = '<p class="muted small">Nothing to compare.</p>'; return; }
  const head = `<div class="small muted" style="margin-bottom:8px"><b style="color:var(--text)">${esc(f.name)}</b><br>${esc(f.method)}<br>${f.changed_pct.toFixed(2)}% of page changed · residual ${f.score.toFixed(2)}</div>`;
  if (!has('diff_regions')) { el.innerHTML = head + `<p class="small">${f.region_count} changed region${f.region_count === 1 ? '' : 's'} detected.</p><button class="sm locked" data-act="needregions">Locate changes</button>`; return; }
  el.innerHTML = head + (f.regions.length ? f.regions.map((r, i) => `<div class="reg" data-act="gotoreg" data-i="${i}"><span><b>#${i + 1}</b> <span class="small muted">${r.w}×${r.h}px</span></span>${chip(r.severity === 'minor' ? '' : r.severity, r.severity)}</div>`).join('')
    : '<div class="ins ok"><b>✓</b><div>No differences beyond tolerance.</div></div>');
}

function saveAnn() { W.viewer?.draw(); api(pUrl('/annotations').slice(4), { method: 'PUT', body: { annotations: S.p.annotations } }).catch(e => toast(e.message, 'bad')); }

function preloadFrames() { S.p.alignment.frames.forEach((_, i) => loadImage(frameUrl(i, W.layer)).catch(() => { })); }

function togglePlay() {
  const btn = $('#playbtn');
  if (W.timer) { stopPlay(); if (btn) btn.textContent = '▶ Play'; return; }
  preloadFrames();
  W.timer = setInterval(() => { W.frame = (W.frame + 1) % S.p.alignment.frames.length; showFrame(); }, 1000 / W.fps);
  if (btn) btn.textContent = '❚❚ Pause';
}

/* Manual alignment: click the same real-world point on both images (4+ pairs). */
function openManual() {
  const valid = validAssets(), ref = valid[0], samples = valid.slice(1);
  let sample = samples.find(a => a.id === W.sel) || samples[0];
  const pts = { r: [], s: [] };
  const m = modal({
    title: 'Manual alignment', wide: true,
    body: `<div class="row sp" style="margin-bottom:10px"><div class="small muted">Click the <b>same</b> point on each image — at least 4 pairs, spread towards the corners. Drag to pan, scroll to zoom.</div>
      <label class="row small">Sample <select class="inline" id="m-sample">${samples.map(a => `<option value="${a.id}" ${a === sample ? 'selected' : ''}>${esc(a.name)}</option>`).join('')}</select></label></div>
      <div class="grid g2"><div><h3>Reference — ${esc(ref.name)}</h3><div class="stage" id="m-ref" style="height:52vh"></div></div>
      <div><h3>Sample</h3><div class="stage" id="m-smp" style="height:52vh"></div></div></div><div class="err" id="m-count"></div>`,
    footer: `<button id="m-undo">Undo point</button><button id="m-clear">Clear</button><span class="grow"></span><button data-x>Cancel</button><button class="primary" id="m-apply">Apply alignment</button>`,
    onClose: () => { vr.destroy(); vs.destroy(); }
  });
  const dots = arr => (x, s) => arr.forEach((p, i) => {
    x.beginPath(); x.arc(p.x, p.y, 7 / s, 0, 7); x.fillStyle = 'rgba(236,58,140,.85)'; x.fill(); x.lineWidth = 2 / s; x.strokeStyle = '#ffd400'; x.stroke();
    x.font = `700 ${14 / s}px system-ui`; x.fillStyle = '#ffd400'; x.fillText(i + 1, p.x + 10 / s, p.y - 8 / s);
  });
  const upd = () => { $('#m-count', m.el).textContent = ''; $('#m-count', m.el).innerHTML = `<span class="muted">Reference points: ${pts.r.length} · Sample points: ${pts.s.length}</span>`; vr.draw(); vs.draw(); };
  const vr = new Viewer($('#m-ref', m.el), { overlay: dots(pts.r), onPoint: p => { pts.r.push(p); upd(); } });
  const vs = new Viewer($('#m-smp', m.el), { overlay: dots(pts.s), onPoint: p => { pts.s.push(p); upd(); } });
  vr.setMode('point'); vs.setMode('point');
  loadImage(assetUrl(ref)).then(i => vr.setImage(i));
  const loadSample = () => loadImage(assetUrl(sample)).then(i => vs.setImage(i));
  loadSample(); upd();
  $('#m-sample', m.el).addEventListener('change', e => { sample = samples.find(a => a.id === +e.target.value); pts.r.length = pts.s.length = 0; loadSample(); upd(); });
  $('#m-clear', m.el).addEventListener('click', () => { pts.r.length = pts.s.length = 0; upd(); });
  $('#m-undo', m.el).addEventListener('click', () => { (pts.s.length >= pts.r.length ? pts.s : pts.r).pop(); upd(); });
  $('#m-apply', m.el).addEventListener('click', e => {
    if (pts.r.length < 4 || pts.r.length !== pts.s.length) { $('#m-count', m.el).textContent = 'Add at least 4 matching pairs (equal count on both images).'; return; }
    run(async () => {
      const p = await api(pUrl('/align/manual').slice(4), { body: { asset_id: sample.id, ref_points: pts.r.map(q => [q.x, q.y]), sample_points: pts.s.map(q => [q.x, q.y]) } });
      m.close(); W.frame = p.alignment.items.findIndex(it => it.asset_id === sample.id) + 1; setProject(p); toast('Manual alignment applied.', 'ok');
    }, e.target, 'Aligning…');
  });
}

function openExport() {
  const lk = f => has(f) ? '' : ' 🔒';
  formModal({
    title: 'Export comparison', submit: 'Export',
    fields: [
      { name: 'format', label: 'Format', type: 'select', half: true, value: 'gif', options: [{ value: 'gif', label: 'Animated GIF' + lk('export_gif') }, { value: 'mp4', label: 'MP4 video' + lk('export_mp4') }, { value: 'png', label: 'PNG sequence (ZIP + metadata)' + lk('export_png') }] },
      { name: 'mode', label: 'Layer', type: 'select', half: true, value: W.layer, options: [{ value: 'aligned', label: 'Aligned frames' }, { value: 'diff', label: 'Difference' }, { value: 'heat', label: 'Heatmap' + lk('diff_regions') }] },
      { name: 'fps', label: 'Frames per second', type: 'number', half: true, value: W.fps, min: 0.2, max: 30, step: 0.1, required: true },
      { name: 'max_res', label: 'Max resolution (long side, px)', type: 'number', half: true, value: 1600, min: 200, max: 8000, step: 100, required: true },
      { name: 'include_annotations', label: 'Include drawn marks', type: 'checkbox', value: true }],
    onSubmit: async v => { try { await download(pUrl('/export').slice(4), { body: v }); toast('Export downloaded.', 'ok'); } catch (e) { if (e.status === 402) { upgradePrompt(e.message); return; } throw e; } }
  });
}

async function doAlign(btn, method) {
  const m = METHODS.find(x => x[0] === method);
  if (!has(m[2])) return upgradePrompt(`${m[1]} is not included in your ${S.me.entitlements.plan.name} plan.`);
  if (method === 'manual') return openManual();
  await run(async () => { const p = await api(pUrl('/align').slice(4), { body: { method } }); W.frame = Math.min(1, p.alignment.frames.length - 1); W.tab = 'compare'; setProject(p); toast('Alignment complete — best candidates selected automatically.', 'ok'); }, btn, 'Aligning…');
}

const WS_ACT = {
  tab: el => { W.tab = el.dataset.tab; renderWS(); },
  sel: (el, e) => { if (e.target.closest('button')) return; W.sel = +el.dataset.id; renderWS(); },
  pick: () => $('#file-input').click(),
  rename: () => formModal({ title: 'Rename project', fields: [{ name: 'name', label: 'Project name', value: S.p.name, required: true }], onSubmit: async v => { await api('/projects/' + S.p.id, { method: 'PATCH', body: v }); S.p.name = v.name; renderWS(); } }),
  delproject: async () => { if (await confirmBox('Delete project', `Delete "${S.p.name}" and all its files? This cannot be undone.`, 'Delete')) run(async () => { await api('/projects/' + S.p.id, { method: 'DELETE' }); W = null; location.hash = '#/projects'; }); },
  delfile: el => run(async () => setProject(await api(pUrl(`/files/${el.dataset.id}`).slice(4), { method: 'DELETE' }))),
  makeref: el => run(async () => { const id = +el.dataset.id; const ids = [id, ...S.p.assets.map(a => a.id).filter(x => x !== id)]; setProject(await api(pUrl('/order').slice(4), { body: { ids } })); toast('Reference changed — alignment was reset.'); }),
  scan: el => run(async () => { const r = await api(pUrl('/scan').slice(4), { body: el.dataset.one ? { asset_ids: [W.sel] } : {} }); setProject(r.project); toast(`Scanned ${r.scanned} file(s) — ${r.found} barcode(s) found.`, 'ok'); await refreshMe(); }, el, 'Scanning…'),
  focusbc: el => { const id = +el.dataset.id, i = +el.dataset.i; const go = () => { const b = S.p.assets.find(a => a.id === id).barcodes[i]; const [x, y, w, h] = b.rect; W.viewer?.focus({ x, y, w, h }); }; if (W.sel !== id) { W.sel = id; renderWS(); setTimeout(go, 400); } else go(); $('#stage')?.scrollIntoView({ block: 'nearest', behavior: 'smooth' }); },
  copybc: async () => { const t = S.p.assets.flatMap(a => (a.barcodes || []).map(b => [a.name, b.type, b.data, b.quality].join('\t'))).join('\n'); try { await navigator.clipboard.writeText(t); toast('Barcode data copied.', 'ok'); } catch { toast('Clipboard is not available in this browser.', 'bad'); } },
  csvbc: () => { const q = s => `"${String(s).replace(/"/g, '""')}"`; const rows = [['file', 'type', 'data', 'quality', 'contrast', 'quiet_zone', 'decodability', 'edge_sharpness', 'note']].concat(S.p.assets.flatMap(a => (a.barcodes || []).map(b => [a.name, b.type, b.data, b.quality, b.metrics.contrast, b.metrics.quiet_zone, b.metrics.decodability, b.metrics.edge_sharpness, b.note]))); const url = URL.createObjectURL(new Blob(['﻿' + rows.map(r => r.map(q).join(',')).join('\r\n')], { type: 'text/csv' })); Object.assign(document.createElement('a'), { href: url, download: 'barcodes.csv' }).click(); },
  zin: () => W.viewer?.zoom(1.25), zout: () => W.viewer?.zoom(0.8), zfit: () => W.viewer?.fit(),
  align: el => doAlign(el, W.method),
  fullrun: el => run(async () => {
    let p = S.p;
    if (has('barcode_scan')) p = (await api(pUrl('/scan').slice(4), { body: {} })).project;
    if (validAssets().length >= 2 && has('align_auto')) p = await api(pUrl('/align').slice(4), { body: { method: has('align_sift') ? 'sift' : 'auto' } });
    W.frame = 0; W.tab = 'overview'; setProject(p); await refreshMe(); toast('Inspection complete.', 'ok');
  }, el, 'Inspecting…'),
  togglecands: () => { W.cands = !W.cands; renderWS(); },
  cand: el => run(async () => setProject(await api(pUrl('/align/select').slice(4), { body: { selection: { [el.dataset.aid]: +el.dataset.i } } }))),
  play: togglePlay,
  step: el => { stopPlay(); const b = $('#playbtn'); if (b) b.textContent = '▶ Play'; const n = S.p.alignment.frames.length; W.frame = (W.frame + +el.dataset.d + n) % n; showFrame(); },
  layer: el => { if (el.dataset.l === 'heat' && !has('diff_regions')) return upgradePrompt('Heatmaps are part of Smart difference regions, which your plan does not include.'); W.layer = el.dataset.l; $$('.seg button').forEach(b => b.classList.toggle('on', b === el)); showFrame(); if (W.timer) preloadFrames(); },
  regions: el => { if (!has('diff_regions')) return upgradePrompt('Smart difference regions are not included in your plan.'); W.regions = !W.regions; el.classList.toggle('on', W.regions); W.viewer?.draw(); },
  needregions: () => upgradePrompt('Smart difference regions are not included in your plan.'),
  gotoreg: el => { const r = regionsOf()[+el.dataset.i]; if (W.frame === 0) { W.frame = regionFrame(); showFrame(); } W.regions = true; W.viewer?.focus(r); },
  draw: el => { W.draw = !W.draw; el.classList.toggle('on', W.draw); W.viewer?.setMode(W.draw ? 'draw' : 'pan'); },
  undo: () => { S.p.annotations.pop(); saveAnn(); },
  clearann: () => { S.p.annotations = []; saveAnn(); },
  export: openExport,
  report: el => run(async () => download(pUrl(`/report?format=${el.dataset.fmt}`).slice(4)), el, 'Building…'),
  stack: el => run(async () => download(pUrl('/stack.zip').slice(4)), el, 'Packing…'),
};
const WS_CHG = {
  method: el => { W.method = el.value; renderWS(); },
  fps: el => { W.fps = +el.value; if (W.timer) { stopPlay(); togglePlay(); } },
  color: el => { W.color = el.value; }, width: el => { W.width = clamp(+el.value || 3, 1, 40); },
  overprint: el => run(async () => { try { setProject(await api(pUrl('/overprint').slice(4), { body: { enabled: el.checked } })); toast(el.checked ? 'Overprint preview on — PDF pages re-rendered.' : 'Overprint preview off.', 'ok'); } catch (e) { el.checked = !el.checked; throw e; } }),
};
