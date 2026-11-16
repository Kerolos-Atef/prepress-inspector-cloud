'use strict';
/* Core helpers: DOM, API client, toasts, modals, canvas viewer. No inline handlers anywhere
   (the server sends a strict Content-Security-Policy) - everything uses delegation via data-act. */
const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
const S = { me: null, cfg: null };      // session state
let ACT = {};                           // click handlers of the current view (data-act="name")
let CHG = {};                           // change/input handlers (data-chg="name")

const fmtDate = iso => iso ? new Date(iso.endsWith('Z') ? iso : iso + 'Z').toLocaleDateString(undefined, { year: 'numeric', month: 'short', day: 'numeric' }) : '—';
const fmtDateTime = iso => iso ? new Date(iso.endsWith('Z') ? iso : iso + 'Z').toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' }) : '—';
const fmtMoney = (a, c) => { try { return new Intl.NumberFormat(undefined, { style: 'currency', currency: c || 'USD' }).format(a); } catch { return `${a} ${c}`; } };
const has = f => S.me?.entitlements.features.includes(f);
const can = p => S.me?.permissions.includes(p);
const chip = (cls, text) => `<span class="chip ${esc(cls)}">${esc(text ?? cls)}</span>`;
const LOGO = `<svg viewBox="0 0 32 32" aria-hidden="true"><rect width="32" height="32" rx="7" fill="#12161c"/><circle cx="16" cy="16" r="8" fill="none" stroke="#19b5e6" stroke-width="2"/><path d="M16 3v26M3 16h26" stroke="#e8ecf1" stroke-width="1.6"/><circle cx="16" cy="16" r="2.6" fill="#ec3a8c"/></svg>`;

document.addEventListener('click', e => {
  const el = e.target.closest('[data-act]');
  if (el && ACT[el.dataset.act] && !el.disabled) { ACT[el.dataset.act](el, e); }
});
for (const ev of ['change', 'input']) document.addEventListener(ev, e => {
  const el = e.target.closest('[data-chg]');
  if (el && CHG[el.dataset.chg] && (ev === 'change' || el.dataset.live)) CHG[el.dataset.chg](el, e);
});

async function api(path, opt = {}) {
  const o = { method: opt.method || (opt.body !== undefined || opt.form ? 'POST' : 'GET'), headers: { 'X-Requested-With': 'ppi' }, credentials: 'same-origin' };
  if (opt.body !== undefined) { o.headers['Content-Type'] = 'application/json'; o.body = JSON.stringify(opt.body); }
  if (opt.form) o.body = opt.form;
  let r;
  try { r = await fetch('/api' + path, o); } catch { const e = new Error('Cannot reach the server. Check your connection.'); e.status = 0; throw e; }
  if (!r.ok) {
    let msg = `Request failed (${r.status})`;
    try { const j = await r.json(); msg = typeof j.detail === 'string' ? j.detail : (j.detail?.[0]?.msg ? `${j.detail[0].loc?.slice(-1)[0] ?? ''}: ${j.detail[0].msg}` : msg); } catch { /* not json */ }
    const e = new Error(msg); e.status = r.status;
    if (r.status === 401 && S.me && !opt.quiet) { S.me = null; location.hash = ''; window.boot?.(); }
    throw e;
  }
  return opt.blob ? r : r.json();
}

function toast(msg, kind = '') {
  const t = document.createElement('div');
  t.className = 'toast ' + kind; t.textContent = msg;
  $('#toasts').append(t);
  setTimeout(() => t.remove(), kind === 'bad' ? 7000 : 3800);
}

/* Run an async action with busy state + uniform error handling (402 = plan upgrade prompt). */
async function run(fn, btn, busyText) {
  const old = btn?.innerHTML;
  if (btn) { btn.disabled = true; if (busyText) btn.textContent = busyText; }
  try { return await fn(); }
  catch (e) {
    if (e.status === 402) upgradePrompt(e.message);
    else if (e.status !== 401) toast(e.message, 'bad');
  } finally { if (btn && btn.isConnected) { btn.disabled = false; btn.innerHTML = old; } }
}

function modal({ title, body, footer = '', wide = false, onClose }) {
  const bg = document.createElement('div');
  bg.className = 'modal-bg';
  bg.innerHTML = `<div class="modal ${wide ? 'wide' : ''}" role="dialog" aria-modal="true"><header><h2>${esc(title)}</h2><button class="ghost" data-x aria-label="Close">✕</button></header><div class="body">${body}</div>${footer ? `<footer>${footer}</footer>` : ''}</div>`;
  const close = () => { bg.remove(); document.removeEventListener('keydown', key); onClose?.(); };
  const key = e => { if (e.key === 'Escape') close(); };
  bg.addEventListener('mousedown', e => { if (e.target === bg) close(); });
  bg.addEventListener('click', e => { if (e.target.closest('[data-x]')) close(); });
  document.addEventListener('keydown', key);
  $('#modal-root').append(bg);
  setTimeout(() => $('input,select,textarea,button.primary', $('.body', bg))?.focus(), 30);
  return { el: bg, close };
}

function confirmBox(title, text, okLabel = 'Confirm', danger = false) {
  return new Promise(res => {
    let done = false;
    const m = modal({ title, body: `<p style="margin:0">${esc(text)}</p>`, footer: `<button data-x>Cancel</button><button class="primary ${danger ? '' : ''}" data-ok>${esc(okLabel)}</button>`, onClose: () => { if (!done) res(false); } });
    $('[data-ok]', m.el).addEventListener('click', () => { done = true; m.close(); res(true); });
  });
}

/* Declarative form modal. fields: {name,label,type,value,options,hint,min,max,step,required,half}
   types: text,email,password,number,select,textarea,checkbox,checks(multi) */
function formModal({ title, fields, submit = 'Save', intro = '', wide = false, onSubmit }) {
  const fieldHtml = f => {
    const a = `name="${f.name}" ${f.required ? 'required' : ''}`;
    if (f.type === 'checks') return `<div><span class="small muted">${esc(f.label)}</span><div class="checks">${f.options.map(o => `<label class="chk"><input type="checkbox" data-multi="${f.name}" value="${esc(o.value)}" ${(f.value || []).includes(o.value) ? 'checked' : ''}><span>${esc(o.label)}</span></label>`).join('')}</div></div>`;
    if (f.type === 'checkbox') return `<label class="chk" style="margin-bottom:12px"><input type="checkbox" ${a} ${f.value ? 'checked' : ''}><span>${esc(f.label)}${f.hint ? `<br><span class="small muted">${esc(f.hint)}</span>` : ''}</span></label>`;
    let inp;
    if (f.type === 'select') inp = `<select ${a}>${f.options.map(o => `<option value="${esc(o.value)}" ${String(o.value) === String(f.value ?? '') ? 'selected' : ''}>${esc(o.label)}</option>`).join('')}</select>`;
    else if (f.type === 'textarea') inp = `<textarea ${a} rows="3">${esc(f.value ?? '')}</textarea>`;
    else inp = `<input ${a} type="${f.type || 'text'}" value="${esc(f.value ?? '')}" ${f.min !== undefined ? `min="${f.min}"` : ''} ${f.max !== undefined ? `max="${f.max}"` : ''} ${f.step ? `step="${f.step}"` : ''} ${f.readonly ? 'readonly' : ''} ${f.type === 'password' ? 'autocomplete="new-password"' : ''}>`;
    return `<label class="f"><span>${esc(f.label)}</span>${inp}${f.hint ? `<span class="small" style="margin-top:4px">${esc(f.hint)}</span>` : ''}</label>`;
  };
  let html = '', buf = [];
  const flush = () => { if (buf.length) { html += `<div class="cols2">${buf.join('')}</div>`; buf = []; } };
  for (const f of fields) { if (f.half) buf.push(fieldHtml(f)); else { flush(); html += fieldHtml(f); } }
  flush();
  const m = modal({ title, wide, body: `<form>${intro ? `<p class="muted" style="margin-top:0">${intro}</p>` : ''}${html}<div class="err"></div><button type="submit" class="hidden"></button></form>`, footer: `<button data-x>Cancel</button><button class="primary" data-ok>${esc(submit)}</button>` });
  const form = $('form', m.el), ok = $('[data-ok]', m.el);
  const go = async e => {
    e?.preventDefault();
    if (!form.reportValidity()) return;
    const v = {};
    for (const f of fields) {
      if (f.type === 'checks') v[f.name] = $$(`[data-multi="${f.name}"]:checked`, form).map(i => i.value);
      else if (f.type === 'checkbox') v[f.name] = form.elements[f.name].checked;
      else if (f.type === 'number') v[f.name] = form.elements[f.name].value === '' ? null : Number(form.elements[f.name].value);
      else v[f.name] = form.elements[f.name].value;
    }
    ok.disabled = true;
    try { await onSubmit(v); m.close(); }
    catch (err) { $('.err', form).textContent = err.message; }
    finally { ok.disabled = false; }
  };
  form.addEventListener('submit', go); ok.addEventListener('click', go);
  return m;
}

function upgradePrompt(message) {
  const m = modal({ title: 'Upgrade required', body: `<p style="margin-top:0">${esc(message)}</p><p class="muted">Compare plans and switch in a minute from the Billing page.</p>`, footer: `<button data-x>Not now</button><button class="primary" data-go>View plans</button>` });
  $('[data-go]', m.el).addEventListener('click', () => { m.close(); location.hash = '#/billing'; });
}

async function download(path, opt = {}) {
  const r = await api(path, { ...opt, blob: true });
  const cd = r.headers.get('content-disposition') || '';
  const name = (cd.match(/filename="?([^";]+)"?/) || [])[1] || opt.filename || 'download';
  const url = URL.createObjectURL(await r.blob());
  const a = Object.assign(document.createElement('a'), { href: url, download: name });
  document.body.append(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 5000);
}

const _imgCache = new Map();
function loadImage(url) {
  if (_imgCache.has(url)) return _imgCache.get(url);
  const p = new Promise((res, rej) => { const i = new Image(); i.onload = () => res(i); i.onerror = () => rej(new Error('Image failed to load')); i.src = url; });
  _imgCache.set(url, p);
  if (_imgCache.size > 60) _imgCache.delete(_imgCache.keys().next().value);
  p.catch(() => _imgCache.delete(url));
  return p;
}

/* Pan / zoom / draw canvas. Coordinates handed to callbacks are image pixels, so annotations
   can be burned into exports server-side without rescaling. */
class Viewer {
  constructor(stage, opt = {}) {
    this.stage = stage; this.o = opt; this.c = document.createElement('canvas'); stage.prepend(this.c);
    this.x = this.c.getContext('2d'); this.img = null; this.s = 1; this.tx = 0; this.ty = 0; this.mode = 'pan'; this.w = 0; this.h = 0;
    this.ro = new ResizeObserver(() => this.resize()); this.ro.observe(stage);
    this.c.addEventListener('wheel', e => { e.preventDefault(); const r = this.c.getBoundingClientRect(); this.zoom(e.deltaY < 0 ? 1.2 : 1 / 1.2, e.clientX - r.left, e.clientY - r.top); }, { passive: false });
    this.c.addEventListener('pointerdown', e => this.down(e));
    this.c.addEventListener('pointermove', e => this.move(e));
    this.c.addEventListener('pointerup', e => this.up(e));
    this.c.addEventListener('pointercancel', () => { this.drag = this.tmp = null; this.draw(); });
    this.c.addEventListener('dblclick', () => this.fit());
    this.resize();
  }
  destroy() { this.ro.disconnect(); }
  setMode(m) { this.mode = m; this.c.classList.toggle('cross', m !== 'pan'); }
  resize() {
    const w = this.stage.clientWidth, h = this.stage.clientHeight, d = devicePixelRatio || 1;
    if (!w || !h) return;
    const first = !this.w; this.w = w; this.h = h; this.c.width = w * d; this.c.height = h * d;
    if (this.img && (first || !this.touched)) this.fit(); else this.draw();
  }
  setImage(img, keepView) {
    const sameSize = this.img && this.img.naturalWidth === img.naturalWidth && this.img.naturalHeight === img.naturalHeight;
    this.img = img; $('.hint', this.stage)?.classList.add('hidden');
    if (keepView && sameSize) this.draw(); else this.fit();
  }
  clear() { this.img = null; $('.hint', this.stage)?.classList.remove('hidden'); this.draw(); }
  fit() {
    if (!this.img || !this.w) return;
    const iw = this.img.naturalWidth, ih = this.img.naturalHeight;
    this.s = Math.min(this.w / iw, this.h / ih) * 0.96; this.tx = (this.w - iw * this.s) / 2; this.ty = (this.h - ih * this.s) / 2; this.touched = false; this.draw();
  }
  zoom(f, cx = this.w / 2, cy = this.h / 2) {
    const ns = clamp(this.s * f, 0.02, 40); f = ns / this.s;
    this.tx = cx - (cx - this.tx) * f; this.ty = cy - (cy - this.ty) * f; this.s = ns; this.touched = true; this.draw();
  }
  focus(r) {
    this.s = clamp(Math.min(this.w / (r.w * 2.2), this.h / (r.h * 2.2)), 0.05, 8);
    this.tx = this.w / 2 - (r.x + r.w / 2) * this.s; this.ty = this.h / 2 - (r.y + r.h / 2) * this.s; this.touched = true; this.draw();
  }
  pt(e) { const r = this.c.getBoundingClientRect(); return { x: (e.clientX - r.left - this.tx) / this.s, y: (e.clientY - r.top - this.ty) / this.s }; }
  down(e) {
    if (!this.img || e.button > 0) return;
    this.c.setPointerCapture(e.pointerId);
    if (this.mode === 'draw') { const p = this.pt(e); this.tmp = { x0: p.x, y0: p.y, x: p.x, y: p.y, w: 0, h: 0 }; }
    else this.drag = { x: e.clientX, y: e.clientY, tx: this.tx, ty: this.ty };
  }
  move(e) {
    if (this.tmp) { const p = this.pt(e), t = this.tmp; t.x = Math.min(t.x0, p.x); t.y = Math.min(t.y0, p.y); t.w = Math.abs(p.x - t.x0); t.h = Math.abs(p.y - t.y0); this.draw(); }
    else if (this.drag) { this.tx = this.drag.tx + e.clientX - this.drag.x; this.ty = this.drag.ty + e.clientY - this.drag.y; this.touched = true; this.draw(); }
  }
  up(e) {
    if (this.tmp) { const t = this.tmp; this.tmp = null; if (t.w > 3 && t.h > 3) this.o.onRect?.({ x: t.x, y: t.y, w: t.w, h: t.h }); this.draw(); }
    else if (this.drag) {
      const moved = Math.hypot(e.clientX - this.drag.x, e.clientY - this.drag.y); this.drag = null;
      if (this.mode === 'point' && moved < 5) { const p = this.pt(e); if (p.x >= 0 && p.y >= 0 && p.x <= this.img.naturalWidth && p.y <= this.img.naturalHeight) this.o.onPoint?.(p); }
    }
  }
  draw() {
    const x = this.x, d = devicePixelRatio || 1;
    x.setTransform(1, 0, 0, 1, 0, 0); x.clearRect(0, 0, this.c.width, this.c.height);
    if (!this.img) return;
    x.setTransform(d * this.s, 0, 0, d * this.s, d * this.tx, d * this.ty);
    x.imageSmoothingEnabled = this.s < 3;
    x.drawImage(this.img, 0, 0);
    this.o.overlay?.(x, this.s);
    if (this.tmp) { x.strokeStyle = this.o.penColor?.() || '#ff0000'; x.lineWidth = this.o.penWidth?.() || 3; x.strokeRect(this.tmp.x, this.tmp.y, this.tmp.w, this.tmp.h); }
  }
}
