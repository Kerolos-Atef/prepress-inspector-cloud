'use strict';
/* Sign-in screens: sign in, create account, confirm e-mail, forgot / reset password.
   Loaded after core.js and before app.js. E-mailed links look like  /#/verify/<token>  and
   /#/reset/<token>; the token stays in the browser (the part after # is never sent to the server). */

function authLink() {
  const m = location.hash.match(/^#\/(verify|reset)\/([\w-]{10,200})$/);
  return m ? { mode: m[1], token: m[2] } : null;
}

function renderAuth(mode, ctx = {}) {
  const link = authLink();
  mode = mode || (link ? link.mode : 'login');
  if (mode === 'register' && !S.cfg.allow_registration) mode = 'login';
  if ((mode === 'verify' || mode === 'reset') && !link) mode = 'login';
  const token = link?.token;
  // leaving a link screen drops the token from the address bar
  const go = (m, c) => { if (authLink()) history.replaceState(null, '', location.pathname + location.search); renderAuth(m, c); };
  const enter = async () => { await refreshMe(); location.hash = '#/dashboard'; route(); };

  const field = (label, name, type, auto, extra = '') => `<label class="f"><span>${label}</span><input name="${name}" type="${type}" required autocomplete="${auto}" ${extra}></label>`;
  const pwHint = '<span class="small" style="margin-top:4px">At least 10 characters, with letters and digits.</span>';
  const newPw = label => `<label class="f"><span>${label}</span><input name="password" type="password" required autocomplete="new-password">${pwHint}</label>`;
  const title = (h, p) => `<h2 style="margin:0 0 8px">${esc(h)}</h2><p class="muted" style="margin:0 0 16px">${esc(p)}</p>`;
  const submit = label => `<div class="err"></div><button class="primary" style="width:100%;justify-content:center" type="submit">${label}</button>`;
  const linkBtn = (m, label) => `<button type="button" class="ghost sm" data-act="authmode" data-m="${m}">${label}</button>`;
  const tabs = `<div class="tabs"><button type="button" class="${mode === 'login' ? 'active' : ''}" data-act="authmode" data-m="login">Sign in</button>
    ${S.cfg.allow_registration ? `<button type="button" class="${mode === 'register' ? 'active' : ''}" data-act="authmode" data-m="register">Create account</button>` : ''}</div>`;
  const emailField = field('Email', 'email', 'email', 'username', `value="${esc(ctx.email || '')}"`);

  const body = {
    login: () => tabs + emailField + field('Password', 'password', 'password', 'current-password')
      + submit('Sign in') + `<p class="small" style="text-align:center;margin-top:14px">${linkBtn('forgot', 'Forgot password?')}</p>`,
    register: () => tabs + field('Full name', 'name', 'text', 'name')
      + '<label class="f"><span>Company (optional)</span><input name="company" autocomplete="organization"></label>'
      + emailField + newPw('Password')
      + submit(S.cfg.trial_days > 0 ? `Start ${S.cfg.trial_days}-day free trial` : 'Create account')
      + '<p class="small muted" style="text-align:center;margin-top:14px">We will email you a link to confirm your address.</p>',
    forgot: () => title('Forgot your password?', 'Enter your email and we will send you a link to choose a new one.')
      + emailField + submit('Send reset link'),
    sent: () => title(ctx.title || 'Check your inbox', ctx.msg)
      + `<div class="err"></div>${ctx.resend ? '<button type="button" style="width:100%;justify-content:center" data-act="resend">Send the link again</button>' : ''}`
      + '<p class="small muted" style="margin-top:14px">Nothing after a few minutes? Check the spam folder.</p>',
    verify: () => title('Confirm your email', 'Almost there. Enter the password you chose when you signed up to activate your account.')
      + field('Password', 'password', 'password', 'current-password') + submit('Confirm and sign in'),
    reset: () => title('Choose a new password', 'You will be signed out on your other devices.')
      + newPw('New password') + field('Repeat new password', 'repeat', 'password', 'new-password')
      + submit('Save password') + `<p class="small" style="text-align:center;margin-top:14px">${linkBtn('forgot', 'Request a new link')}</p>`,
    done: () => title(ctx.title, ctx.msg),
  }[mode]();

  ACT = {
    authmode: el => go(el.dataset.m, { email: $('#authform [name=email]')?.value || ctx.email }),
    theme: toggleTheme,
    resend: async el => {
      const note = $('#authform .err');
      el.disabled = true; note.style.color = ''; note.textContent = '';
      try {
        await api('/auth/resend-verification', { body: { email: ctx.email }, quiet: true });
        note.style.color = 'var(--ok)'; note.textContent = 'Sent. The newest link is the one that works.';
      } catch (ex) { note.textContent = ex.message; }
      setTimeout(() => { if (el.isConnected) el.disabled = false; }, 60000);   // the server allows one per minute
    },
  };
  CHG = {};

  $('#app').innerHTML = `<div class="auth"><div class="hero"><div class="brand" style="padding:0">${LOGO}<div>${esc(S.cfg.app_name)}<small>Artwork QA</small></div></div>
    <h1>Catch every artwork change before it reaches the press.</h1>
    <ul><li>Grade 1D / 2D barcodes for contrast, quiet zone and sharpness</li><li>Register revisions to a reference and blink-compare them</li>
    <li>Changed regions are located and ranked for you automatically</li><li>Share a verdict report as HTML or PDF</li></ul></div>
    <div class="panel"><form id="authform" novalidate>${body}
      <p class="small muted" style="text-align:center;margin-top:16px">${mode === 'login' || mode === 'register' ? '' : linkBtn('login', '← Back to sign in')}
        <button type="button" class="ghost sm" data-act="theme">Toggle light / dark</button></p></form></div></div>`;

  const submitters = {
    login: async v => {
      try { await api('/auth/login', { body: v, quiet: true }); }
      catch (ex) {
        if (ex.status === 403 && /confirm your email/i.test(ex.message)) {
          return go('sent', { email: v.email, resend: true, title: 'Confirm your email first', msg: `Your address is not confirmed yet. Open the link we sent to ${v.email}, or ask for a new one.` });
        }
        throw ex;
      }
      await enter();
    },
    register: async v => {
      await api('/auth/register', { body: v, quiet: true });
      go('sent', { email: v.email, resend: true, msg: `We sent a confirmation link to ${v.email}. Open it to activate your account.` });
    },
    forgot: async v => {
      await api('/auth/forgot-password', { body: { email: v.email }, quiet: true });
      go('sent', { email: v.email, msg: `If there is an account for ${v.email}, a link to choose a new password is on its way.` });
    },
    verify: async v => {
      const r = await api('/auth/verify', { body: { token, password: v.password }, quiet: true });
      if (r.status === 'active') return enter();
      go('done', { title: 'Email confirmed', msg: 'An administrator must approve your account before you can sign in. You will be able to sign in as soon as it is approved.' });
    },
    reset: async v => {
      if (v.password !== v.repeat) throw new Error('The two passwords do not match.');
      const r = await api('/auth/reset-password', { body: { token, password: v.password }, quiet: true });
      if (r.status === 'active') { toast('Password updated.', 'ok'); return enter(); }
      go('done', { title: 'Password updated', msg: 'Your new password is saved. An administrator must approve your account before you can sign in.' });
    },
  };
  $('#authform').addEventListener('submit', async e => {
    e.preventDefault();
    const f = e.target, err = $('.err', f), btn = $('button[type=submit]', f);
    if (!submitters[mode] || !btn) return;
    btn.disabled = true; err.style.color = ''; err.textContent = '';
    try { await submitters[mode](Object.fromEntries(new FormData(f))); }
    catch (ex) { if (err.isConnected) err.textContent = ex.message; }
    finally { if (btn.isConnected) btn.disabled = false; }
  });
}
