'use strict';
/* App shell, auth, dashboard, billing, account and the admin console. */
const ADMIN_TABS = [['overview', 'Overview', 'admin.dashboard'], ['users', 'Users', 'admin.users'], ['subscriptions', 'Subscriptions', 'admin.subscriptions'],
  ['payments', 'Payments', 'admin.payments'], ['plans', 'Plans', 'admin.plans'], ['roles', 'Roles & permissions', 'admin.roles'], ['audit', 'Audit log', 'admin.audit'], ['settings', 'Settings', 'admin.settings']];
const PAY_METHODS = [{ value: 'bank_transfer', label: 'Bank transfer' }, { value: 'card_offline', label: 'Card (processed offline)' }, { value: 'cash', label: 'Cash' }, { value: 'purchase_order', label: 'Purchase order' }, { value: 'other', label: 'Other' }];

function setTheme(t) { document.documentElement.dataset.theme = t; try { localStorage.setItem('ppi-theme', t); } catch { /* storage unavailable */ } }
try { const t = localStorage.getItem('ppi-theme'); if (t) document.documentElement.dataset.theme = t; } catch { /* ignore */ }

async function refreshMe() { S.me = await api('/auth/me', { quiet: true }); return S.me; }

async function boot() {
  try { S.cfg = await api('/public/config'); } catch { S.cfg = { app_name: 'Prepress Inspector Cloud', allow_registration: false, trial_days: 0 }; }
  document.title = S.cfg.app_name;
  try { await refreshMe(); } catch { S.me = null; }
  route();
}
window.boot = boot;
window.addEventListener('hashchange', route);

/* ----------------------------------------------------------------------- auth */
function renderAuth(mode = 'login') {
  ACT = { authmode: el => renderAuth(el.dataset.m), theme: toggleTheme }; CHG = {};
  const reg = mode === 'register' && S.cfg.allow_registration;
  $('#app').innerHTML = `<div class="auth"><div class="hero"><div class="brand" style="padding:0">${LOGO}<div>${esc(S.cfg.app_name)}<small>Artwork QA</small></div></div>
    <h1>Catch every artwork change before it reaches the press.</h1>
    <ul><li>Grade 1D / 2D barcodes for contrast, quiet zone and sharpness</li><li>Register revisions to a reference and blink-compare them</li>
    <li>Changed regions are located and ranked for you automatically</li><li>Share a verdict report as HTML or PDF</li></ul></div>
    <div class="panel"><form id="authform" novalidate>
      <div class="tabs"><button type="button" class="${reg ? '' : 'active'}" data-act="authmode" data-m="login">Sign in</button>
      ${S.cfg.allow_registration ? `<button type="button" class="${reg ? 'active' : ''}" data-act="authmode" data-m="register">Create account</button>` : ''}</div>
      ${reg ? `<label class="f"><span>Full name</span><input name="name" required autocomplete="name"></label><label class="f"><span>Company (optional)</span><input name="company" autocomplete="organization"></label>` : ''}
      <label class="f"><span>Email</span><input name="email" type="email" required autocomplete="username"></label>
      <label class="f"><span>Password</span><input name="password" type="password" required autocomplete="${reg ? 'new-password' : 'current-password'}">${reg ? '<span class="small" style="margin-top:4px">At least 10 characters, with letters and digits.</span>' : ''}</label>
      <div class="err"></div>
      <button class="primary" style="width:100%;justify-content:center" type="submit">${reg ? (S.cfg.trial_days > 0 ? `Start ${S.cfg.trial_days}-day free trial` : 'Create account') : 'Sign in'}</button>
      <p class="small muted" style="text-align:center;margin-top:16px"><button type="button" class="ghost sm" data-act="theme">Toggle light / dark</button></p></form></div></div>`;
  $('#authform').addEventListener('submit', async e => {
    e.preventDefault();
    const f = e.target, err = $('.err', f), btn = $('button[type=submit]', f);
    const body = Object.fromEntries(new FormData(f));
    btn.disabled = true; err.textContent = '';
    try {
      const r = await api(reg ? '/auth/register' : '/auth/login', { body, quiet: true });
      if (reg && r.status === 'pending') { err.style.color = 'var(--ok)'; err.textContent = 'Account created. An administrator must approve it before you can sign in.'; return; }
      await refreshMe(); location.hash = '#/dashboard'; route();
    } catch (ex) { err.textContent = ex.message; } finally { btn.disabled = false; }
  });
}

function renderForcePassword() {
  ACT = { logout }; CHG = {};
  $('#app').innerHTML = `<div class="auth" style="grid-template-columns:1fr"><div class="panel"><form id="pwform"><div class="brand" style="padding:0 0 16px">${LOGO}<div>${esc(S.cfg.app_name)}</div></div>
    <h1>Set a new password</h1><p class="muted">Your account uses a temporary password. Choose your own to continue.</p>
    <label class="f"><span>Temporary / current password</span><input name="current" type="password" required autocomplete="current-password"></label>
    <label class="f"><span>New password</span><input name="new" type="password" required autocomplete="new-password"><span class="small" style="margin-top:4px">At least 10 characters, with letters and digits.</span></label>
    <div class="err"></div><div class="row"><button class="primary" type="submit">Save and continue</button><button type="button" data-act="logout">Sign out</button></div></form></div></div>`;
  $('#pwform').addEventListener('submit', async e => {
    e.preventDefault();
    try { await api('/auth/change-password', { body: Object.fromEntries(new FormData(e.target)) }); await refreshMe(); toast('Password updated.', 'ok'); route(); }
    catch (ex) { $('.err', e.target).textContent = ex.message; }
  });
}

async function logout() { try { await api('/auth/logout', { method: 'POST', quiet: true }); } catch { /* ignore */ } S.me = null; W = null; location.hash = ''; renderAuth(); }
function toggleTheme() { setTheme(document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark'); W?.viewer?.draw(); }

/* ---------------------------------------------------------------------- shell */
function shell(active) {
  const isAdmin = ADMIN_TABS.some(t => can(t[2]));
  const ent = S.me.entitlements, sub = ent.subscription;
  const link = (href, label, key) => `<a href="${href}" class="${active === key ? 'active' : ''}">${label}</a>`;
  $('#app').innerHTML = `<div class="shell"><nav class="side" id="side"><div class="brand">${LOGO}<div>${esc(S.cfg.app_name)}<small>Artwork QA</small></div></div>
    <div class="nav">${link('#/dashboard', 'Dashboard', 'dashboard')}${link('#/projects', 'Projects', 'projects')}${link('#/billing', 'Plans & billing', 'billing')}${link('#/account', 'Account', 'account')}
    ${isAdmin ? `<div class="grp">Administration</div>${ADMIN_TABS.filter(t => can(t[2])).map(t => link('#/admin/' + t[0], t[1], 'admin/' + t[0])).join('')}` : ''}</div>
    <div class="foot"><div class="who"><b>${esc(S.me.user.name)}</b><div class="small muted">${esc(S.me.user.email)}</div>
      <div style="margin-top:6px">${chip('ref', ent.unlimited ? 'Unlimited access' : ent.plan.name)}${sub?.is_trial ? chip('trial', 'Trial') : ''}</div></div>
      <div class="row"><button class="ghost sm" data-act="theme" title="Toggle light / dark theme">◐ Theme</button><button class="ghost sm" data-act="logout">Sign out</button></div></div></nav>
    <div><div class="topbar"><button class="ghost" data-act="menu" aria-label="Menu">☰</button><b>${esc(S.cfg.app_name)}</b></div><main class="main" id="main"><div class="empty">Loading…</div></main></div></div>`;
}

const VIEWS = {};
async function route() {
  stopPlay(); W?.viewer?.destroy(); if (W) W.viewer = null;
  $('#modal-root').innerHTML = '';
  if (!S.me) return renderAuth();
  if (S.me.user.must_change_password) return renderForcePassword();
  const parts = (location.hash.replace(/^#\/?/, '') || 'dashboard').split('/');
  let key = parts[0];
  if (key === 'admin') { const t = ADMIN_TABS.find(x => x[0] === (parts[1] || 'overview') && can(x[2])) || ADMIN_TABS.find(x => can(x[2])); if (!t) { location.hash = '#/dashboard'; return; } parts[1] = t[0]; key = 'admin/' + t[0]; }
  if (!VIEWS[parts[0]]) { location.hash = '#/dashboard'; return; }
  ACT = { theme: toggleTheme, logout, menu: () => $('#side').classList.toggle('open') }; CHG = {};
  shell(key === 'project' ? 'projects' : key);
  try { await VIEWS[parts[0]](parts.slice(1)); }
  catch (e) { if (S.me) $('#main').innerHTML = `<div class="banner bad"><b>Could not load this page.</b><br>${esc(e.message)}</div><a href="#/dashboard">Back to dashboard</a>`; }
}

/* ------------------------------------------------------------------ dashboard */
function meter(used, limit) {
  if (limit === -1) return `<div class="small muted">${used} used · unlimited</div>`;
  const pct = limit ? clamp(used / limit * 100, 0, 100) : 100;
  return `<div class="meter ${pct >= 100 ? 'bad' : pct >= 80 ? 'warn' : ''}"><i style="width:${pct}%"></i></div><div class="small muted" style="margin-top:4px">${used} of ${limit} used</div>`;
}

function subscriptionBanner() {
  const ent = S.me.entitlements, sub = ent.subscription, warn = S.me.expiry_warning_days;
  if (ent.unlimited) return '';
  if (!sub && ent.plan.code) return '';
  if (sub.days_left !== null && sub.days_left <= warn) return `<div class="banner ${sub.days_left <= 2 ? 'bad' : 'warn'}"><b>Your ${esc(ent.plan.name)} ${sub.is_trial ? 'trial' : 'subscription'} ends in ${sub.days_left} day${sub.days_left === 1 ? '' : 's'}.</b> After that your account moves to the free plan and premium features lock. <a href="#/billing">${sub.is_trial ? 'Choose a plan' : 'Renew now'} →</a></div>`;
  return '';
}

VIEWS.dashboard = async () => {
  await refreshMe();
  const projects = await api('/projects');
  const ent = S.me.entitlements, sub = ent.subscription, cat = S.me.catalog;
  const status = ent.unlimited ? chip('active', 'Staff access') : sub ? (sub.is_trial ? chip('trial', 'Trial') : chip('active', 'Active')) : chip('', 'Free tier');
  $('#main').innerHTML = `<div class="page-head"><div><h1>Welcome back, ${esc(S.me.user.name.split(' ')[0])}</h1><p>Your subscription, usage and recent inspections at a glance.</p></div>
      <button class="primary" data-act="newproject">＋ New inspection</button></div>${subscriptionBanner()}
    <div class="grid g3" style="margin-bottom:14px">
      <div class="card"><div class="row sp"><h2 style="margin:0">Subscription</h2>${status}</div>
        <div style="font-size:24px;font-weight:750;margin:8px 0 2px">${esc(ent.unlimited ? 'Unlimited' : ent.plan.name)}</div>
        <div class="small muted">${ent.unlimited ? 'Your role bypasses plan limits.' : sub ? (sub.expires_at ? `${sub.is_trial ? 'Trial ends' : 'Renews / expires'} ${fmtDate(sub.expires_at)} · ${sub.days_left} day${sub.days_left === 1 ? '' : 's'} left` : 'No expiry') : 'No paid subscription'}</div>
        <div class="row" style="margin-top:12px"><a class="btn" href="#/billing">${sub && !sub.is_trial ? 'Manage plan' : 'Upgrade'}</a></div></div>
      <div class="card"><h2>Inspections this month</h2>${meter(ent.usage.monthly_inspections, ent.limits.monthly_inspections)}<p class="small muted" style="margin-bottom:0">Each barcode scan or alignment run counts as one inspection.</p></div>
      <div class="card"><h2>Projects</h2>${meter(ent.usage.projects, ent.limits.max_projects)}<p class="small muted" style="margin-bottom:0">Up to ${ent.limits.max_files_per_project === -1 ? 'unlimited' : ent.limits.max_files_per_project} files per project · PDF pages at ${ent.limits.pdf_dpi} DPI</p></div>
    </div>
    <div class="grid g2"><div class="card"><div class="row sp"><h2 style="margin:0">Recent projects</h2><a href="#/projects" class="small">View all</a></div>
        ${projects.length ? `<table style="margin-top:8px">${projects.slice(0, 6).map(p => `<tr><td><a href="#/project/${p.id}"><b>${esc(p.name)}</b></a><div class="small muted">${p.file_count} file${p.file_count === 1 ? '' : 's'} · ${fmtDateTime(p.updated_at)}</div></td><td class="right">${verdictChip(p.verdict)}</td></tr>`).join('')}</table>`
      : '<div class="empty">No projects yet.<br>Create one, drop in a reference and a revision, and run a full inspection.</div>'}</div>
      <div class="card"><h2>Features in your plan</h2><div class="plan"><ul>${Object.entries(cat.features).map(([k, l]) => `<li class="${has(k) ? '' : 'no'}">${esc(l)}</li>`).join('')}</ul></div>
        ${Object.keys(cat.features).some(k => !has(k)) ? '<p class="small" style="margin-bottom:0"><a href="#/billing">Unlock the struck-through features →</a></p>' : ''}</div></div>`;
  ACT.newproject = newProject;
};

function newProject() {
  formModal({ title: 'New inspection project', submit: 'Create', fields: [{ name: 'name', label: 'Project name', value: '', required: true, hint: 'For example: “Orange Juice 330 ml label — rev C vs approved”' }],
    onSubmit: async v => { try { const p = await api('/projects', { body: v }); location.hash = '#/project/' + p.id; } catch (e) { if (e.status === 402) { upgradePrompt(e.message); return; } throw e; } } });
}

VIEWS.projects = async () => {
  const projects = await api('/projects');
  $('#main').innerHTML = `<div class="page-head"><div><h1>Projects</h1><p>Each project holds a reference and the revisions you compare against it.</p></div><button class="primary" data-act="newproject">＋ New inspection</button></div>
    ${projects.length ? `<div class="grid g3">${projects.map(p => `<a class="card proj" href="#/project/${p.id}" style="color:inherit;text-decoration:none">
      <div class="cover" ${p.cover ? `style="background-image:url('/api/projects/${p.id}/files/${p.cover}/image?thumb=1')"` : ''}></div>
      <div class="meta"><div class="row sp"><b>${esc(p.name)}</b>${verdictChip(p.verdict)}</div><div class="small muted">${p.file_count} file${p.file_count === 1 ? '' : 's'} · updated ${fmtDate(p.updated_at)}</div></div></a>`).join('')}</div>`
    : '<div class="card empty">No projects yet. Create your first inspection to get started.</div>'}`;
  ACT.newproject = newProject;
};

VIEWS.project = async ([id]) => { Object.assign(ACT, WS_ACT); Object.assign(CHG, WS_CHG); await viewProject(+id); };

/* -------------------------------------------------------------------- billing */
VIEWS.billing = async () => {
  await refreshMe();
  const [plans, bill] = await Promise.all([api('/plans'), api('/account/billing')]);
  const ent = S.me.entitlements, cat = S.me.catalog, pending = bill.payments.find(p => p.status === 'pending');
  const limText = l => Object.entries(cat.limits).map(([k, label]) => `<li>${esc(label)}: <b>${l[k] === -1 || l[k] === undefined ? 'Unlimited' : l[k]}</b></li>`).join('');
  const card = p => {
    const cur = !ent.unlimited && ent.plan.id === p.id;
    return `<div class="card plan ${cur ? 'cur' : ''}"><div class="row sp"><h2 style="margin:0">${esc(p.name)}</h2>${cur ? chip('ref', 'Current') : ''}</div>
      <div class="price">${p.price > 0 ? fmtMoney(p.price, p.currency) : 'Free'}${p.price > 0 ? `<small> / ${p.interval_days} days</small>` : ''}</div>
      <div class="small muted">${esc(p.description)}</div><ul>${limText(p.limits)}</ul>
      <ul>${Object.entries(cat.features).map(([k, l]) => `<li class="${p.features.includes(k) ? '' : 'no'}">${esc(l)}</li>`).join('')}</ul>
      <button class="${cur && p.price <= 0 ? '' : 'primary'}" data-act="choose" data-id="${p.id}" ${(cur && p.price <= 0) || pending ? 'disabled' : ''} style="margin-top:auto;justify-content:center">${cur ? (p.price > 0 ? 'Renew / extend' : 'Current plan') : p.price > 0 ? 'Choose ' + esc(p.name) : 'Switch to ' + esc(p.name)}</button></div>`;
  };
  $('#main').innerHTML = `<div class="page-head"><div><h1>Plans & billing</h1><p>Pick the plan that matches your workload. Paid plans activate once your payment is confirmed.</p></div></div>${subscriptionBanner()}
    ${pending ? `<div class="banner warn"><div class="row sp"><div><b>Payment ${esc(pending.invoice_no)} is awaiting confirmation</b><div class="small muted">${esc(pending.plan)} · ${fmtMoney(pending.amount, pending.currency)} · submitted ${fmtDateTime(pending.created_at)}</div></div><button data-act="cancelpay" data-id="${pending.id}">Cancel request</button></div></div>` : ''}
    <div class="grid g3">${plans.map(card).join('')}</div>
    <h2 style="margin-top:26px">Payment history</h2><div class="tablewrap">${bill.payments.length ? `<table><tr><th>Invoice</th><th>Date</th><th>Plan</th><th>Method</th><th>Reference</th><th class="num">Amount</th><th>Status</th></tr>
      ${bill.payments.map(p => `<tr><td class="mono">${esc(p.invoice_no)}</td><td>${fmtDate(p.created_at)}</td><td>${esc(p.plan)}${p.periods > 1 ? ` ×${p.periods}` : ''}</td><td>${esc(p.method.replace('_', ' '))}</td><td class="mono">${esc(p.reference || '—')}</td><td class="num">${fmtMoney(p.amount, p.currency)}</td><td>${chip(p.status)}</td></tr>`).join('')}</table>` : '<div class="empty">No payments yet.</div>'}</div>`;
  ACT.cancelpay = el => run(async () => { await api(`/account/payments/${el.dataset.id}/cancel`, { method: 'POST' }); toast('Payment request cancelled.'); route(); });
  ACT.choose = async el => {
    const p = plans.find(x => x.id === +el.dataset.id);
    if (p.price <= 0) { if (await confirmBox(`Switch to ${p.name}?`, 'Your current subscription ends immediately and features outside this plan will lock.', 'Switch plan')) run(async () => { await api('/account/checkout', { body: { plan_id: p.id } }); toast(`You are now on ${p.name}.`, 'ok'); route(); }); return; }
    formModal({ title: `Subscribe to ${p.name}`, submit: 'Submit payment request', intro: esc(bill.payment_instructions),
      fields: [{ name: 'periods', label: `Billing periods (${p.interval_days} days each)`, type: 'select', half: true, value: 1, options: [1, 3, 6, 12].map(n => ({ value: n, label: `${n} × — ${fmtMoney(p.price * n, p.currency)}` })) },
        { name: 'method', label: 'Payment method', type: 'select', half: true, value: 'bank_transfer', options: PAY_METHODS },
        { name: 'reference', label: 'Payment reference / transfer number', value: '', hint: 'Helps the administrator match your payment faster.' }],
      onSubmit: async v => { await api('/account/checkout', { body: { plan_id: p.id, periods: +v.periods, method: v.method, reference: v.reference } }); toast('Request sent. Your plan activates once the payment is confirmed.', 'ok'); route(); } });
  };
};

/* -------------------------------------------------------------------- account */
VIEWS.account = async () => {
  const u = S.me.user;
  $('#main').innerHTML = `<div class="page-head"><div><h1>Account</h1><p>Profile and sign-in security.</p></div></div>
    <div class="grid g2"><form class="card" id="prof"><h2>Profile</h2><label class="f"><span>Full name</span><input name="name" required value="${esc(u.name)}"></label>
      <label class="f"><span>Company</span><input name="company" value="${esc(u.company)}"></label><label class="f"><span>Email</span><input value="${esc(u.email)}" disabled></label>
      <div class="small muted" style="margin-bottom:12px">Role: ${esc(S.me.role_label)} · member since ${fmtDate(u.created_at)}</div><button class="primary" type="submit">Save profile</button></form>
    <form class="card" id="pw"><h2>Change password</h2><label class="f"><span>Current password</span><input name="current" type="password" required autocomplete="current-password"></label>
      <label class="f"><span>New password</span><input name="new" type="password" required autocomplete="new-password"><span class="small" style="margin-top:4px">At least 10 characters, with letters and digits. Other devices are signed out.</span></label>
      <div class="err"></div><button class="primary" type="submit">Update password</button></form></div>`;
  $('#prof').addEventListener('submit', e => { e.preventDefault(); run(async () => { await api('/auth/profile', { method: 'PATCH', body: Object.fromEntries(new FormData(e.target)) }); await refreshMe(); toast('Profile saved.', 'ok'); route(); }); });
  $('#pw').addEventListener('submit', async e => { e.preventDefault(); try { await api('/auth/change-password', { body: Object.fromEntries(new FormData(e.target)) }); e.target.reset(); $('.err', e.target).textContent = ''; toast('Password updated.', 'ok'); } catch (ex) { $('.err', e.target).textContent = ex.message; } });
};

/* ---------------------------------------------------------------------- admin */
const A = {};
VIEWS.admin = async ([tab]) => A[tab]();
const head = (title, sub, actions = '') => `<div class="page-head"><div><h1>${title}</h1><p>${sub}</p></div><div class="row">${actions}</div></div>`;
const showSecret = (title, text, secret) => modal({ title, body: `<p style="margin-top:0">${esc(text)}</p><div class="secret">${esc(secret)}</div><p class="small muted">This password is shown only once. The user must change it at first sign-in.</p>`, footer: '<button class="primary" data-x>Done</button>' });
const planOptions = async () => (await api('/admin/plans').catch(() => api('/plans'))).map(p => ({ value: p.id, label: `${p.name} — ${p.price > 0 ? fmtMoney(p.price, p.currency) + ' / ' + p.interval_days + 'd' : 'free'}`, plan: p }));
const userOptions = async () => (await api('/admin/users')).map(u => ({ value: u.id, label: `${u.name} <${u.email}>` }));

A.overview = async () => {
  const s = await api('/admin/stats');
  const max = Math.max(1, ...s.revenue_by_month.map(r => r.total)), pmax = Math.max(1, ...s.plan_distribution.map(p => p.count));
  const stat = (v, l, href) => `<a class="card stat" href="${href}" style="color:inherit;text-decoration:none"><b>${v}</b><span>${l}</span></a>`;
  $('#main').innerHTML = head('Admin overview', 'Health of accounts, subscriptions and revenue.') + `
    ${s.pending_payments ? `<div class="banner warn"><b>${s.pending_payments} payment${s.pending_payments > 1 ? 's' : ''} awaiting confirmation.</b> <a href="#/admin/payments">Review now →</a></div>` : ''}
    ${s.users.pending ? `<div class="banner"><b>${s.users.pending} account${s.users.pending > 1 ? 's' : ''} awaiting approval.</b> <a href="#/admin/users">Review →</a></div>` : ''}
    <div class="grid g4" style="margin-bottom:14px">${stat(s.users.total, `users · ${s.users.active} active · ${s.users.suspended} suspended`, '#/admin/users')}${stat(s.active_subscriptions, `active subscriptions · ${s.trials} trial${s.trials === 1 ? '' : 's'}`, '#/admin/subscriptions')}
      ${stat(fmtMoney(s.revenue_month), `revenue this month · ${fmtMoney(s.revenue_total)} all time`, '#/admin/payments')}${stat(s.inspections_month, `inspections this month · ${s.projects} projects`, '#/admin/audit')}</div>
    <div class="grid g2"><div class="card"><h2>Revenue, last 6 months</h2>${s.revenue_by_month.map(r => `<div class="barrow"><span class="muted">${r.month}</span><div class="meter"><i style="width:${r.total / max * 100}%"></i></div><span class="right">${fmtMoney(r.total)}</span></div>`).join('')}</div>
      <div class="card"><h2>Active subscriptions by plan</h2>${s.plan_distribution.length ? s.plan_distribution.map(p => `<div class="barrow"><span>${esc(p.plan)}</span><div class="meter"><i style="width:${p.count / pmax * 100}%"></i></div><span class="right">${p.count}</span></div>`).join('') : '<p class="muted">No active subscriptions.</p>'}
        <p class="small muted" style="margin-bottom:0">Users without a subscription fall back to the free plan. New users this month: ${s.new_users_month}.</p></div></div>
    <h2 style="margin-top:22px">Expiring within ${s.expiry_warning_days} days</h2><div class="tablewrap">${s.expiring.length ? `<table><tr><th>User</th><th>Plan</th><th>Expires</th><th></th></tr>${s.expiring.map(x => `<tr><td>${esc(x.user_name)}<div class="small muted">${esc(x.user_email)}</div></td><td>${esc(x.plan)} ${x.is_trial ? chip('trial', 'Trial') : ''}</td><td>${fmtDate(x.expires_at)} · ${x.days_left}d</td><td class="right"><a href="#/admin/subscriptions">Manage</a></td></tr>`).join('')}</table>` : '<div class="empty">Nothing expiring soon.</div>'}</div>`;
};

A.users = async () => {
  const f = A._uf || (A._uf = { q: '', status: '' });
  const [users, roles] = await Promise.all([api(`/admin/users?q=${encodeURIComponent(f.q)}&status=${f.status}`), api('/admin/roles')]);
  const roleOpts = roles.map(r => ({ value: r.name, label: r.label }));
  $('#main').innerHTML = head('Users', 'Create accounts, assign roles, activate or suspend access.', '<button class="primary" data-act="adduser">＋ Add user</button>') + `
    <div class="toolbar"><input class="inline" style="width:260px" placeholder="Search name, email, company" value="${esc(f.q)}" data-chg="uq">
      <select class="inline" data-chg="ustatus">${['', 'active', 'pending', 'suspended'].map(s => `<option value="${s}" ${f.status === s ? 'selected' : ''}>${s ? s[0].toUpperCase() + s.slice(1) : 'All statuses'}</option>`).join('')}</select><span class="small muted">${users.length} user${users.length === 1 ? '' : 's'}</span></div>
    <div class="tablewrap">${users.length ? `<table><tr><th>User</th><th>Role</th><th>Status</th><th>Plan</th><th>Last sign-in</th><th></th></tr>${users.map(u => `<tr>
      <td><b>${esc(u.name)}</b><div class="small muted">${esc(u.email)}${u.company ? ' · ' + esc(u.company) : ''}</div></td><td>${esc(roles.find(r => r.name === u.role)?.label || u.role)}</td><td>${chip(u.status)}</td>
      <td>${u.subscription ? `${esc(u.subscription.plan)} ${u.subscription.is_trial ? chip('trial', 'Trial') : ''}<div class="small muted">${u.subscription.expires_at ? 'until ' + fmtDate(u.subscription.expires_at) : 'no expiry'}</div>` : '<span class="muted">Free tier</span>'}</td>
      <td class="small">${fmtDateTime(u.last_login_at)}</td><td><div class="row" style="justify-content:flex-end">
        <button class="sm" data-act="edituser" data-id="${u.id}">Edit</button>${can('admin.subscriptions') ? `<button class="sm" data-act="setplan" data-id="${u.id}">Plan</button>` : ''}
        ${u.status === 'active' ? `<button class="sm danger" data-act="ustat" data-id="${u.id}" data-s="suspended">Suspend</button>` : `<button class="sm" data-act="ustat" data-id="${u.id}" data-s="active">${u.status === 'pending' ? 'Approve' : 'Activate'}</button>`}
        <button class="sm" data-act="resetpw" data-id="${u.id}" title="Generate a temporary password">Reset PW</button><button class="sm danger" data-act="deluser" data-id="${u.id}" title="Delete user">✕</button></div></td></tr>`).join('')}</table>` : '<div class="empty">No users match.</div>'}</div>`;
  CHG.uq = el => { f.q = el.value; A.users(); }; CHG.ustatus = el => { f.status = el.value; A.users(); };
  const byId = id => users.find(u => u.id === +id);
  ACT.adduser = async () => { const plans = can('admin.subscriptions') ? await planOptions() : []; formModal({ title: 'Add user', submit: 'Create user', intro: 'A temporary password is generated and shown once. The user sets their own at first sign-in.',
    fields: [{ name: 'name', label: 'Full name', required: true, half: true }, { name: 'email', label: 'Email', type: 'email', required: true, half: true }, { name: 'company', label: 'Company', half: true },
      { name: 'role', label: 'Role', type: 'select', value: 'user', options: can('admin.roles') ? roleOpts : roleOpts.filter(r => r.value === 'user'), half: true },
      ...(plans.length ? [{ name: 'plan_id', label: 'Starting plan', type: 'select', value: '', options: [{ value: '', label: 'Free tier (no subscription)' }, ...plans], half: true }, { name: 'days', label: 'Duration in days (blank = plan default)', type: 'number', min: 0, max: 3650, half: true }] : [])],
    onSubmit: async v => { const r = await api('/admin/users', { body: { ...v, plan_id: v.plan_id ? +v.plan_id : null } }); A.users(); showSecret('User created', `Share this temporary password with ${r.user.email} through a secure channel.`, r.temporary_password); } }); };
  ACT.edituser = el => { const u = byId(el.dataset.id); formModal({ title: 'Edit user', fields: [{ name: 'name', label: 'Full name', value: u.name, required: true, half: true }, { name: 'company', label: 'Company', value: u.company, half: true },
    ...(can('admin.roles') ? [{ name: 'role', label: 'Role', type: 'select', value: u.role, options: roleOpts, half: true }] : []), { name: 'status', label: 'Status', type: 'select', value: u.status, options: ['active', 'pending', 'suspended'].map(s => ({ value: s, label: s })), half: true }],
    onSubmit: async v => { await api('/admin/users/' + u.id, { method: 'PATCH', body: v }); toast('User updated.', 'ok'); A.users(); } }); };
  ACT.ustat = el => run(async () => { await api('/admin/users/' + el.dataset.id, { method: 'PATCH', body: { status: el.dataset.s } }); toast(el.dataset.s === 'active' ? 'Account activated.' : 'Account suspended — active sessions were signed out.', 'ok'); A.users(); });
  ACT.resetpw = async el => { const u = byId(el.dataset.id); if (await confirmBox('Reset password', `Generate a temporary password for ${u.email}? Their current sessions will be signed out.`, 'Reset')) run(async () => { const r = await api(`/admin/users/${u.id}/reset-password`, { method: 'POST' }); showSecret('Temporary password', `Share this with ${u.email} through a secure channel.`, r.temporary_password); }); };
  ACT.deluser = async el => { const u = byId(el.dataset.id); if (await confirmBox('Delete user', `Permanently delete ${u.email} with all projects, files, subscriptions and payment records?`, 'Delete user')) run(async () => { await api('/admin/users/' + u.id, { method: 'DELETE' }); toast('User deleted.'); A.users(); }); };
  ACT.setplan = async el => assignPlan(byId(el.dataset.id).id, A.users);
};

async function assignPlan(userId, after) {
  const [plans, users] = await Promise.all([planOptions(), userId ? null : userOptions()]);
  formModal({ title: 'Assign subscription', submit: 'Assign', intro: 'Starts a new term today and replaces any current subscription. No payment is recorded.',
    fields: [...(userId ? [] : [{ name: 'user_id', label: 'User', type: 'select', options: users }]), { name: 'plan_id', label: 'Plan', type: 'select', options: plans, half: true },
      { name: 'days', label: 'Duration in days (blank = plan default, 0 = never expires)', type: 'number', min: 0, max: 3650, half: true }, { name: 'note', label: 'Internal note' }],
    onSubmit: async v => { await api('/admin/subscriptions', { body: { user_id: userId || +v.user_id, plan_id: +v.plan_id, days: v.days, note: v.note } }); toast('Subscription assigned.', 'ok'); after(); } });
}

A.subscriptions = async () => {
  const st = A._sf || '';
  const subs = await api('/admin/subscriptions?status=' + st);
  $('#main').innerHTML = head('Subscriptions', 'Assign plans, extend or shorten terms, and cancel access.', '<button class="primary" data-act="addsub">＋ Assign subscription</button>') + `
    <div class="toolbar"><div class="seg">${[['', 'All'], ['active', 'Active'], ['expired', 'Expired'], ['cancelled', 'Cancelled']].map(([k, l]) => `<button data-act="sfilter" data-s="${k}" class="${st === k ? 'on' : ''}">${l}</button>`).join('')}</div></div>
    <div class="tablewrap">${subs.length ? `<table><tr><th>User</th><th>Plan</th><th>Status</th><th>Started</th><th>Expires</th><th>Note</th><th></th></tr>${subs.map(s => `<tr><td>${esc(s.user_name)}<div class="small muted">${esc(s.user_email)}</div></td>
      <td>${esc(s.plan)} ${s.is_trial ? chip('trial', 'Trial') : ''}</td><td>${chip(s.status)}</td><td>${fmtDate(s.starts_at)}</td><td>${s.expires_at ? fmtDate(s.expires_at) + (s.days_left !== null ? ` <span class="small muted">· ${s.days_left}d left</span>` : '') : 'Never'}</td><td class="small muted">${esc(s.note)}</td>
      <td><div class="row" style="justify-content:flex-end"><button class="sm" data-act="extend" data-id="${s.id}">${s.status === 'active' ? 'Extend' : 'Reactivate'}</button>${s.status === 'active' ? `<button class="sm danger" data-act="cancelsub" data-id="${s.id}">Cancel</button>` : ''}</div></td></tr>`).join('')}</table>` : '<div class="empty">No subscriptions.</div>'}</div>`;
  ACT.sfilter = el => { A._sf = el.dataset.s; A.subscriptions(); };
  ACT.addsub = () => assignPlan(null, A.subscriptions);
  ACT.extend = el => formModal({ title: 'Extend or shorten term', submit: 'Apply', fields: [{ name: 'days', label: 'Days to add (negative to shorten)', type: 'number', value: 30, min: -3650, max: 3650, required: true, hint: 'Adding days to an expired or cancelled subscription reactivates it.' }],
    onSubmit: async v => { await api(`/admin/subscriptions/${el.dataset.id}/extend`, { body: { days: v.days } }); toast('Subscription updated.', 'ok'); A.subscriptions(); } });
  ACT.cancelsub = async el => { if (await confirmBox('Cancel subscription', 'Access to paid features ends immediately and the user falls back to the free plan.', 'Cancel subscription')) run(async () => { await api(`/admin/subscriptions/${el.dataset.id}/cancel`, { method: 'POST' }); toast('Subscription cancelled.'); A.subscriptions(); }); };
};

A.payments = async () => {
  const st = A._pf || '';
  const pays = await api('/admin/payments?status=' + st);
  $('#main').innerHTML = head('Payments', 'Confirm incoming payments, record offline ones, and issue refunds.', '<button class="primary" data-act="addpay">＋ Record payment</button>') + `
    <div class="toolbar"><div class="seg">${[['', 'All'], ['pending', 'Pending'], ['paid', 'Paid'], ['rejected', 'Rejected'], ['refunded', 'Refunded']].map(([k, l]) => `<button data-act="pfilter" data-s="${k}" class="${st === k ? 'on' : ''}">${l}</button>`).join('')}</div></div>
    <div class="tablewrap">${pays.length ? `<table><tr><th>Invoice</th><th>User</th><th>Plan</th><th>Method / reference</th><th class="num">Amount</th><th>Status</th><th></th></tr>${pays.map(p => `<tr><td class="mono">${esc(p.invoice_no)}<div class="small muted">${fmtDate(p.created_at)}</div></td>
      <td>${esc(p.user_name)}<div class="small muted">${esc(p.user_email)}</div></td><td>${esc(p.plan)}${p.periods > 1 ? ` ×${p.periods}` : ''}</td><td>${esc(p.method.replace('_', ' '))}<div class="small mono muted">${esc(p.reference || '—')}</div></td>
      <td class="num">${fmtMoney(p.amount, p.currency)}</td><td>${chip(p.status)}${p.processed_by ? `<div class="small muted">${esc(p.processed_by)}</div>` : ''}</td>
      <td><div class="row" style="justify-content:flex-end">${p.status === 'pending' ? `<button class="sm primary" data-act="pay" data-a="confirm" data-id="${p.id}">Confirm</button><button class="sm danger" data-act="pay" data-a="reject" data-id="${p.id}">Reject</button>` : p.status === 'paid' ? `<button class="sm danger" data-act="pay" data-a="refund" data-id="${p.id}">Refund</button>` : ''}</div></td></tr>`).join('')}</table>` : '<div class="empty">No payments.</div>'}</div>`;
  ACT.pfilter = el => { A._pf = el.dataset.s; A.payments(); };
  ACT.pay = async el => { const a = el.dataset.a, p = pays.find(x => x.id === +el.dataset.id);
    const text = { confirm: `Confirm ${fmtMoney(p.amount, p.currency)} from ${p.user_email}? Their ${p.plan} plan is activated or extended immediately.`, reject: `Reject payment ${p.invoice_no}? No subscription change is made.`, refund: `Mark ${p.invoice_no} as refunded? The subscription term it paid for is cancelled.` }[a];
    if (await confirmBox(a[0].toUpperCase() + a.slice(1) + ' payment', text, a[0].toUpperCase() + a.slice(1))) run(async () => { await api(`/admin/payments/${p.id}/${a}`, { body: {} }); toast(`Payment ${a === 'confirm' ? 'confirmed — subscription active' : a + 'ed'}.`, 'ok'); A.payments(); }); };
  ACT.addpay = async () => { const [plans, users] = await Promise.all([planOptions(), userOptions()]);
    formModal({ title: 'Record payment', submit: 'Record', fields: [{ name: 'user_id', label: 'User', type: 'select', options: users }, { name: 'plan_id', label: 'Plan', type: 'select', options: plans, half: true }, { name: 'periods', label: 'Billing periods', type: 'number', value: 1, min: 1, max: 24, required: true, half: true },
      { name: 'amount', label: 'Amount (blank = plan price × periods)', type: 'number', min: 0, step: 0.01, half: true }, { name: 'method', label: 'Method', type: 'select', options: PAY_METHODS, half: true }, { name: 'reference', label: 'Reference' }, { name: 'note', label: 'Internal note' },
      { name: 'mark_paid', label: 'Payment received — activate / extend the subscription now', type: 'checkbox', value: true }],
      onSubmit: async v => { await api('/admin/payments', { body: { ...v, user_id: +v.user_id, plan_id: +v.plan_id } }); toast('Payment recorded.', 'ok'); A.payments(); } }); };
};

A.plans = async () => {
  const plans = await api('/admin/plans'), cat = S.me.catalog;
  $('#main').innerHTML = head('Plans', 'Define pricing, billing interval, feature access and usage limits.', '<button class="primary" data-act="addplan">＋ New plan</button>') + `
    <div class="tablewrap"><table><tr><th>Plan</th><th class="num">Price</th><th>Interval</th><th>Features</th><th>Limits</th><th class="num">Subscribers</th><th>Status</th><th></th></tr>${plans.map(p => `<tr>
      <td><b>${esc(p.name)}</b> ${p.is_default ? chip('ref', 'Fallback') : ''}<div class="small mono muted">${esc(p.code)}</div></td><td class="num">${p.price > 0 ? fmtMoney(p.price, p.currency) : 'Free'}</td><td>${p.interval_days ? p.interval_days + ' days' : 'No expiry'}</td>
      <td>${p.features.length} / ${Object.keys(cat.features).length}</td><td class="small muted">${Object.keys(cat.limits).map(k => (p.limits[k] ?? -1) === -1 ? '∞' : p.limits[k]).join(' · ')}</td><td class="num">${p.subscribers}</td><td>${chip(p.is_active ? 'active' : '', p.is_active ? 'Active' : 'Archived')}</td>
      <td><div class="row" style="justify-content:flex-end"><button class="sm" data-act="editplan" data-id="${p.id}">Edit</button>${p.is_default ? '' : `<button class="sm danger" data-act="delplan" data-id="${p.id}">✕</button>`}</div></td></tr>`).join('')}</table></div>
    <p class="small muted">Limits column: ${Object.values(cat.limits).map(esc).join(' · ')}. The fallback plan applies to every user without an active subscription.</p>`;
  const edit = p => formModal({ title: p ? `Edit plan — ${p.name}` : 'New plan', wide: true, fields: [
    { name: 'name', label: 'Name', value: p?.name, required: true, half: true }, { name: 'code', label: 'Code (unique, permanent)', value: p?.code, required: true, half: true, readonly: !!p },
    { name: 'price', label: 'Price per period', type: 'number', value: p?.price ?? 0, min: 0, step: 0.01, required: true, half: true }, { name: 'currency', label: 'Currency (ISO code)', value: p?.currency || 'USD', required: true, half: true },
    { name: 'interval_days', label: 'Period length in days (0 = never expires)', type: 'number', value: p?.interval_days ?? 30, min: 0, max: 3650, required: true, half: true }, { name: 'sort', label: 'Display order', type: 'number', value: p?.sort ?? 10, half: true },
    { name: 'description', label: 'Description', type: 'textarea', value: p?.description },
    { name: 'features', label: 'Included features', type: 'checks', value: p?.features || [], options: Object.entries(cat.features).map(([value, label]) => ({ value, label })) },
    ...Object.entries(cat.limits).map(([k, label]) => ({ name: 'lim_' + k, label: `${label} (-1 = unlimited)`, type: 'number', value: p?.limits?.[k] ?? -1, min: -1, required: true, half: true })),
    { name: 'is_active', label: 'Active — visible to users and available for purchase', type: 'checkbox', value: p ? p.is_active : true },
    { name: 'is_default', label: 'Fallback plan — applied when a user has no active subscription', type: 'checkbox', value: !!p?.is_default }],
    onSubmit: async v => { const limits = {}; Object.keys(cat.limits).forEach(k => { limits[k] = v['lim_' + k]; delete v['lim_' + k]; }); await api(p ? '/admin/plans/' + p.id : '/admin/plans', { method: p ? 'PUT' : 'POST', body: { ...v, sort: v.sort ?? 0, limits } }); toast('Plan saved.', 'ok'); A.plans(); } });
  ACT.addplan = () => edit(null); ACT.editplan = el => edit(plans.find(p => p.id === +el.dataset.id));
  ACT.delplan = async el => { const p = plans.find(x => x.id === +el.dataset.id); if (await confirmBox('Delete plan', `Delete "${p.name}"? Plans with subscription or payment history are archived instead, so records stay intact.`, 'Delete')) run(async () => { const r = await api('/admin/plans/' + p.id, { method: 'DELETE' }); toast(r.archived ? 'Plan archived (it has history).' : 'Plan deleted.'); A.plans(); }); };
};

A.roles = async () => {
  const roles = await api('/admin/roles'), perms = S.me.catalog.permissions;
  $('#main').innerHTML = head('Roles & permissions', 'Control who can use the workspace and which admin areas each role can reach.', '<button class="primary" data-act="addrole">＋ New role</button>') + `
    <div class="grid g2">${roles.map(r => `<div class="card"><div class="row sp"><h2 style="margin:0">${esc(r.label)} ${r.system ? chip('', 'System') : ''}</h2><span class="small muted">${r.users} user${r.users === 1 ? '' : 's'}</span></div>
      <div class="plan" style="margin:10px 0"><ul>${Object.entries(perms).map(([k, l]) => `<li class="${r.permissions.includes(k) ? '' : 'no'}">${esc(l)}</li>`).join('')}</ul></div>
      <div class="row">${r.name === 'admin' ? '<span class="small muted">Always holds every permission (lock-out protection).</span>' : `<button class="sm" data-act="editrole" data-n="${esc(r.name)}">Edit permissions</button>${r.system ? '' : `<button class="sm danger" data-act="delrole" data-n="${esc(r.name)}">Delete</button>`}`}</div></div>`).join('')}</div>`;
  const edit = r => formModal({ title: r ? `Edit role — ${r.label}` : 'New role', wide: true, fields: [...(r ? [] : [{ name: 'name', label: 'Role key (letters, digits, underscore)', required: true, half: true }]), { name: 'label', label: 'Display name', value: r?.label, required: true, half: true },
    { name: 'permissions', label: 'Permissions', type: 'checks', value: r?.permissions || ['app.use'], options: Object.entries(perms).map(([value, label]) => ({ value, label })) }],
    onSubmit: async v => { await api(r ? '/admin/roles/' + r.name : '/admin/roles', { method: r ? 'PUT' : 'POST', body: v }); toast('Role saved.', 'ok'); await refreshMe(); A.roles(); } });
  ACT.addrole = () => edit(null); ACT.editrole = el => edit(roles.find(r => r.name === el.dataset.n));
  ACT.delrole = async el => { if (await confirmBox('Delete role', `Delete the role "${el.dataset.n}"?`, 'Delete')) run(async () => { await api('/admin/roles/' + el.dataset.n, { method: 'DELETE' }); A.roles(); }); };
};

A.audit = async () => {
  const q = A._aq || '';
  const rows = await api('/admin/audit?q=' + encodeURIComponent(q));
  $('#main').innerHTML = head('Audit log', 'Security-relevant activity: sign-ins, account changes, billing and settings.') + `
    <div class="toolbar"><input class="inline" style="width:280px" placeholder="Filter by actor, action or target" value="${esc(q)}" data-chg="aq"><span class="small muted">Latest ${rows.length} entries</span></div>
    <div class="tablewrap">${rows.length ? `<table><tr><th>When</th><th>Actor</th><th>Action</th><th>Target</th><th>Detail</th><th>IP</th></tr>${rows.map(r => `<tr><td class="small" style="white-space:nowrap">${fmtDateTime(r.at)}</td><td class="small">${esc(r.actor)}</td><td class="mono">${esc(r.action)}</td><td class="small">${esc(r.target)}</td><td class="small muted">${esc(r.detail)}</td><td class="mono small">${esc(r.ip)}</td></tr>`).join('')}</table>` : '<div class="empty">No entries.</div>'}</div>`;
  CHG.aq = el => { A._aq = el.value; A.audit(); };
};

A.settings = async () => {
  const [s, plans] = await Promise.all([api('/admin/settings'), api('/admin/plans').catch(() => [])]);
  const cap = S.me.capabilities, yn = v => chip(v ? 'ok' : 'warn', v ? 'available' : 'not installed');
  $('#main').innerHTML = head('Settings', 'Registration policy, trials and payment instructions.') + `<div class="grid g2"><form class="card" id="setform"><h2>Registration & trials</h2>
      <label class="chk"><input type="checkbox" name="allow_registration" ${s.allow_registration ? 'checked' : ''}><span>Allow self-registration<br><span class="small muted">When off, only administrators can create accounts.</span></span></label>
      <label class="chk" style="margin-bottom:12px"><input type="checkbox" name="require_approval" ${s.require_approval ? 'checked' : ''}><span>New accounts need administrator approval<br><span class="small muted">Registrations start as “pending” until activated.</span></span></label>
      <div class="cols2"><label class="f"><span>Free trial length (days, 0 = no trial)</span><input type="number" name="trial_days" min="0" max="365" value="${s.trial_days}"></label>
      <label class="f"><span>Trial plan</span><select name="trial_plan">${plans.map(p => `<option value="${esc(p.code)}" ${p.code === s.trial_plan ? 'selected' : ''}>${esc(p.name)}</option>`).join('')}</select></label></div>
      <label class="f"><span>Expiry warning window (days)</span><input type="number" name="expiry_warning_days" min="0" max="90" value="${s.expiry_warning_days}"></label>
      <h2>Billing</h2><label class="f"><span>Payment instructions shown to users at checkout</span><textarea name="payment_instructions" rows="4">${esc(s.payment_instructions)}</textarea></label>
      <button class="primary" type="submit">Save settings</button></form>
    <div class="card"><h2>Server capabilities</h2><table><tr><td>Barcode engine</td><td>${chip('ok', cap.barcode_engine)}</td></tr><tr><td>PDF rendering (PyMuPDF)</td><td>${yn(cap.pdf)}</td></tr>
      <tr><td>Overprint preview (Ghostscript)</td><td>${yn(cap.ghostscript)}</td></tr><tr><td>SIFT alignment</td><td>${yn(cap.sift)}</td></tr></table>
      <p class="small muted">Install missing system packages on the server (see README) to enable the related features.</p></div></div>`;
  $('#setform').addEventListener('submit', e => { e.preventDefault(); const f = e.target; run(async () => { await api('/admin/settings', { method: 'PUT', body: { allow_registration: f.allow_registration.checked, require_approval: f.require_approval.checked, trial_days: +f.trial_days.value, trial_plan: f.trial_plan.value, expiry_warning_days: +f.expiry_warning_days.value, payment_instructions: f.payment_instructions.value } }); S.cfg = await api('/public/config'); await refreshMe(); toast('Settings saved.', 'ok'); }); });
};

boot();
