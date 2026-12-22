// All job text is third-party data: it only ever goes in through textContent, never innerHTML.
const root = document.getElementById('app');
const el = (tag, props = {}, ...kids) => {
  const n = Object.assign(document.createElement(tag), props);
  kids.flat().forEach(k => k != null && n.append(k));
  return n;
};
const api = async (path, opts = {}) => {
  const r = await fetch('/api' + path, {credentials: 'same-origin', headers: {'Content-Type': 'application/json'}, ...opts});
  if (r.status === 401 && path !== '/login') { login(); throw new Error('login'); }
  if (!r.ok) throw Object.assign(new Error(r.status), {body: await r.json().catch(() => ({}))});
  return r.json();
};
const STATE = {ready: 'listo', confirm: 'confirmar', missing: 'falta'};
const HAND = ['bamboohr'];
const STATUS = {ready: 'Para enviar', code: 'Falta el código', captcha: 'Falta el captcha', sending: 'Enviando…', sent: 'Enviada', failed: 'No se envió', unclear: 'Revisar', manual: 'Manual', dropped: 'Descartada'};

function login() {
  const code = el('input', {type: 'password', placeholder: 'Clave', autocomplete: 'current-password'});
  const msg = el('p', {className: 'soft'});
  const go = el('button', {className: 'main', textContent: 'Entrar', onclick: async () => {
    try { await api('/login', {method: 'POST', body: JSON.stringify({passcode: code.value})}); route(); }
    catch { msg.textContent = 'Clave incorrecta'; }
  }});
  root.replaceChildren(el('h1', {textContent: 'Relevo'}), el('div', {className: 'card'}, code, el('p'), go, msg));
}

async function enablePush(btn) {
  const b64 = s => Uint8Array.from(atob((s + '='.repeat((4 - s.length % 4) % 4)).replace(/-/g, '+').replace(/_/g, '/')), c => c.charCodeAt(0));
  if (await Notification.requestPermission() !== 'granted') { btn.textContent = 'Notificaciones bloqueadas'; return; }
  const {vapid} = await api('/me');
  const reg = await navigator.serviceWorker.ready;
  const sub = await reg.pushManager.subscribe({userVisibleOnly: true, applicationServerKey: b64(vapid)});
  await api('/subscribe', {method: 'POST', body: JSON.stringify(sub.toJSON())});
  btn.remove();
}

const home = () => (sessionStorage.getItem('tab') === 'correos' ? 'correos' : '');

function tabs(active) {
  const tab = (key, label) => el('button', {className: 'tabbtn' + (active === key ? ' on' : ''), textContent: label,
    onclick: () => { sessionStorage.setItem('tab', key); location.hash = key; if (key === '') route(); }});
  return el('nav', {className: 'tabs'}, tab('', 'Postulaciones'), tab('correos', 'Correos'));
}

async function list() {
  sessionStorage.setItem('tab', '');
  const items = (await api('/items')).filter(i => i.route !== 'email');
  const open = items.filter(i => ['ready', 'failed', 'unclear', 'sending', 'code', 'captcha'].includes(i.status));
  const rest = items.filter(i => !open.includes(i));
  const row = i => el('div', {className: 'card tap', onclick: () => { location.hash = i.id; }},
    i.warning ? el('div', {className: 'tag confirm', textContent: i.warning.discard ? '⚠️ Posible descarte' : '⚠️ Con duda'}) : null,
    el('div', {textContent: i.job.title || 'Vacante'}),
    el('div', {className: 'soft', textContent: `${i.job.company || ''} · ${i.job.match ?? '-'}/10 · ${STATUS[i.status] || i.status}`}),
    el('div', {className: 'soft', textContent: `${i.origin.channel} · ${i.origin.source} → ${i.origin.exit}`}),
    i.origin.support ? el('div', {className: 'tag sup ' + i.origin.support.level, textContent: `${i.origin.support.icon} ${i.origin.support.label}`}) : null);
  const views = [el('h1', {textContent: 'Relevo'}), tabs('')];
  if ('Notification' in window && Notification.permission !== 'granted') {
    const b = el('button', {className: 'main', textContent: 'Activar notificaciones'});
    b.onclick = () => enablePush(b);
    views.push(b, el('p'));
  }
  views.push(...(open.length ? open.map(row) : [el('p', {className: 'soft', textContent: 'Nada pendiente.'})]));
  if (rest.length) views.push(el('details', {className: 'history'},
    el('summary', {textContent: `Historial (${rest.length})`}), ...rest.map(row)));
  root.replaceChildren(...views);
}

const hhmm = iso => new Date(iso).toLocaleTimeString('es-EC', {hour: '2-digit', minute: '2-digit', timeZone: 'America/Guayaquil'});
const dayName = d => new Date(d + 'T12:00:00').toLocaleDateString('es-EC', {weekday: 'short', day: 'numeric', month: 'short'});

function decide(c) {
  const act = (label, cls, path) => el('button', {className: cls, textContent: label, onclick: async ev => {
    ev.stopPropagation();
    ev.target.disabled = true;
    try { await api(path, {method: 'POST'}); } catch { ev.target.disabled = false; return; }
    emails();
  }});
  if (c.status === 'unclear') return null;  // may have gone out: open it and say whether it arrived
  return el('div', {className: 'actions'}, act('Enviar', 'main', `/emails/${c.id}/approve`),
    act('No enviar', '', `/items/${c.id}/discard`));
}

function mailRow(c, opts = {}) {
  const blocked = c.why.some(w => w.startsWith('🛑'));
  const pick = opts.pick && c.status !== 'unclear' && !blocked ? el('input', {type: 'checkbox', className: 'pick',
    onclick: ev => { ev.stopPropagation(); opts.pick(c.id, ev.target.checked); }}) : null;
  return el('div', {className: 'card tap' + (blocked ? ' stop' : c.why.length ? ' warn' : ''), onclick: () => { location.hash = c.id; }},
    pick,
    el('div', {textContent: c.title || c.subject || 'Correo'}),
    el('div', {className: 'soft', textContent: `${c.company || ''} · ${c.match ?? '-'}/10 · ${c.to || ''}`}),
    opts.time ? el('div', {className: 'soft', textContent: `${hhmm(c.at)} · ${c.auto ? 'automático' : 'a mano'}`}) : null,
    opts.age ? el('div', {className: 'soft', textContent: `aviso de hace ${c.age} días`}) : null,
    ...c.why.map(w => el('div', {className: 'tag ' + (w.startsWith('🛑') ? 'missing' : 'confirm'), textContent: w.startsWith('🛑') ? w : '⚠️ ' + w})),
    !c.why.length && c.doubt && opts.doubt ? el('div', {className: 'soft', textContent: 'Nota: ' + c.doubt}) : null,
    opts.decide && !blocked ? decide(c) : null,
    opts.decide && blocked ? el('div', {className: 'soft', textContent: 'Abrilo, corregí el texto y tocá Enviar ahí.'}) : null,
    opts.restore ? el('div', {className: 'actions'}, el('button', {textContent: 'Restaurar', onclick: async ev => {
      ev.stopPropagation(); ev.target.disabled = true;
      await api(`/emails/${c.id}/restore`, {method: 'POST'}).catch(() => null); emails(); }})) : null);
}

async function emails() {
  sessionStorage.setItem('tab', 'correos');
  const d = await api('/emails');
  const box = el('input', {type: 'checkbox', checked: d.auto, id: 'auto'});
  const note = el('p', {className: 'soft'});
  const say = () => {
    if (!d.gmail) { note.textContent = 'Gmail no está conectado: no sale nada.'; return; }
    if (!d.auto) { note.textContent = `Apagado. Encendido: uno cada ${d.gap[0]}–${d.gap[1]} min, de ${d.hours[0]}:00 a ${d.hours[1]}:00 (Quito), hasta ${d.cap} al día.`; return; }
    const next = d.next_at && new Date(d.next_at) > new Date() ? ` · próximo ~${hhmm(d.next_at)}` : '';
    note.textContent = `Hoy ${d.sent_today}/${d.cap} · en cola ${d.queue.length}${next} · de ${d.hours[0]}:00 a ${d.hours[1]}:00`;
  };
  box.onchange = async () => {
    box.disabled = true;
    try { d.auto = (await api('/emails/auto', {method: 'PUT', body: JSON.stringify({on: box.checked})})).auto; }
    finally { box.checked = d.auto; box.disabled = false; say(); }
  };
  say();
  const views = [el('h1', {textContent: 'Relevo'}), tabs('correos'),
    el('div', {className: 'card'}, el('label', {className: 'switch', htmlFor: 'auto'}, box, ' Envío automático'), note)];
  if (d.sending.length) views.push(el('h2', {textContent: `Enviando (${d.sending.length})`}), ...d.sending.map(c => mailRow(c)));
  const chosen = new Set();
  const bulkMsg = el('span', {className: 'soft'});
  const bulk = (label, cls, path) => el('button', {className: cls, textContent: label, onclick: async ev => {
    if (!chosen.size) { bulkMsg.textContent = 'Marcá al menos uno'; return; }
    ev.target.disabled = true;
    for (const id of chosen) await api(path(id), {method: 'POST'}).catch(() => null);
    emails();
  }});
  const setAll = on => { root.querySelectorAll('.review input.pick').forEach(b => { b.checked = on; b.onclick({target: b, stopPropagation() {}}); }); };
  const pick = (id, on) => { on ? chosen.add(id) : chosen.delete(id); bulkMsg.textContent = chosen.size ? `${chosen.size} marcados` : ''; };
  views.push(el('h2', {textContent: `Pendientes de revisión (${d.review.length})`}));
  if (d.review.length) views.push(el('div', {className: 'bulk'},
    el('label', {className: 'soft'}, el('input', {type: 'checkbox', onchange: ev => setAll(ev.target.checked)}), ' Todos'),
    bulk('Enviar marcados', 'main', id => `/emails/${id}/approve`), bulk('No enviar marcados', '', id => `/items/${id}/discard`), bulkMsg));
  views.push(el('div', {className: 'review'},
    ...(d.review.length ? d.review.map(c => mailRow(c, {age: true, decide: true, pick})) : [el('p', {className: 'soft', textContent: 'Nada que revisar.'})])));
  views.push(el('details', {className: 'history'}, el('summary', {textContent: `En cola (${d.queue.length})`}),
    ...d.queue.map(c => mailRow(c, {age: true, doubt: true}))));
  views.push(el('details', {className: 'history'}, el('summary', {textContent: `Enviados hoy (${d.today.length})`}),
    ...d.today.map(c => mailRow(c, {time: true}))));
  const hist = el('details', {className: 'history'}, el('summary', {textContent: `Historial (${d.days.reduce((a, x) => a + x.n, 0)})`}));
  d.days.forEach(({day, n}) => {
    const one = el('details', {className: 'day'}, el('summary', {textContent: `${dayName(day)} · ${n}`}));
    one.ontoggle = async () => {
      if (!one.open || one.dataset.done) return;
      one.dataset.done = '1';
      (await api('/emails/day/' + day)).forEach(c => one.append(mailRow(c, {time: true})));
    };
    hist.append(one);
  });
  views.push(hist);
  views.push(el('details', {className: 'history'}, el('summary', {textContent: `Descartados (${d.dropped.length})`}),
    ...d.dropped.map(c => mailRow(c, {restore: true}))));
  root.replaceChildren(...views);
}

function fieldInput(f, changes) {
  const set = v => { changes[f.id] = v; };
  if (f.kind === 'file') return el('div', {className: 'soft', textContent: 'CV adjunto'});
  if (f.kind === 'yes_no' || (f.kind === 'single_choice' && f.options.length && f.options.length <= 6)) {
    const opts = f.kind === 'yes_no' ? ['Yes', 'No'] : f.options;
    return opts.map(o => el('label', {className: 'opt'},
      el('input', {type: 'radio', name: f.id, checked: f.value === o, onchange: () => set(o)}), el('span', {textContent: o})));
  }
  if (f.kind === 'single_choice') {
    const s = el('select', {onchange: () => set(s.value)}, el('option', {value: '', textContent: '—'}),
      f.options.map(o => el('option', {value: o, textContent: o, selected: f.value === o})));
    return s;
  }
  if (f.kind === 'multi_choice') {
    const now = new Set(Array.isArray(f.value) ? f.value : f.value ? [f.value] : []);
    return f.options.map(o => el('label', {className: 'opt'},
      el('input', {type: 'checkbox', checked: now.has(o), onchange: e => { e.target.checked ? now.add(o) : now.delete(o); set([...now]); }}),
      el('span', {textContent: o})));
  }
  if (f.kind === 'long_text') return el('textarea', {value: f.value ?? '', oninput: e => set(e.target.value)});
  return el('input', {type: f.kind === 'number' ? 'number' : 'text', value: f.value ?? '', oninput: e => set(e.target.value)});
}

async function detail(id) {
  const item = await api('/items/' + id);
  const d = item.data, job = d.job || {};
  const changes = {}, mail = {}, accepted = new Set(d.accepted_unknown || []);
  const views = [el('button', {className: 'back', textContent: '‹ Volver', onclick: () => { location.hash = home(); }}),
    el('h1', {textContent: job.title || 'Vacante'}),
    d.warning ? el('div', {className: 'card warn'},
      el('div', {className: 'tag confirm', textContent: d.warning.discard ? '⚠️ Posible descarte' : '⚠️ Con duda'}),
      el('p', {textContent: d.warning.text})) : null,
    el('div', {className: 'card'},
      el('div', {textContent: `${job.company || ''} · ${job.match ?? '-'}/10`}),
      el('p', {className: 'soft', textContent: `Canal: ${item.origin.channel} · Fuente: ${item.origin.source}`}),
      el('p', {className: 'soft', textContent: `Sale por: ${item.origin.exit}`}),
      item.origin.support ? el('div', {className: 'tag sup ' + item.origin.support.level, textContent: `${item.origin.support.icon} ${item.origin.support.label}`}) : null,
      item.origin.location ? el('p', {className: 'soft', textContent: `Ubicación: ${item.origin.location}`}) : null,
      el('p', {className: 'soft', textContent: job.why || ''}),
      job.blockers && job.blockers !== '[]' ? el('p', {className: 'soft', textContent: 'Ojo: ' + job.blockers}) : null,
      d.reread ? el('p', {className: 'soft', textContent: 'Relectura: ' + d.reread.reason}) : null,
      el('a', {href: job.url, target: '_blank', rel: 'noopener', textContent: 'Abrir vacante'}),
      el('details', {}, el('summary', {textContent: 'Texto completo'}), el('pre', {textContent: job.description || ''})))];
  if ((d.history || []).length) views.push(el('details', {className: 'history'},
    el('summary', {textContent: `Historial con esta empresa (${d.history.length})`}),
    el('div', {className: 'card'}, d.history.map(h => el('div', {className: 'soft', textContent: `#${h.number} ${h.title} · ${h.status}`})))));
  if (item.reason && ['manual', 'failed', 'dropped'].includes(item.status)) views.push(el('div', {className: 'card soft', textContent: item.reason}));
  (d.unknown || []).length && views.push(el('h2', {textContent: 'Esto está en la página y no en los datos'}),
    ...d.unknown.map(u => el('label', {className: 'card opt'},
      el('input', {type: 'checkbox', checked: accepted.has(u), onchange: e => { e.target.checked ? accepted.add(u) : accepted.delete(u); }}),
      el('span', {textContent: u}))));
  if (d.email) views.push(el('h2', {textContent: 'Correo'}), el('div', {className: 'card'},
    el('label', {className: 'f', textContent: 'Para'}), el('input', {type: 'email', value: d.email.to, oninput: e => { mail.to = e.target.value; }}),
    el('p'), el('label', {className: 'f', textContent: 'Asunto'}), el('input', {type: 'text', value: d.email.subject, oninput: e => { mail.subject = e.target.value; }}),
    el('p'), el('label', {className: 'f', textContent: 'Mensaje'}), el('textarea', {value: d.email.body, rows: 12, oninput: e => { mail.body = e.target.value; }}),
    el('p', {className: 'soft', textContent: 'Lleva el CV en PDF.'})));
  if (d.fields) views.push(el('h2', {textContent: 'Campos'}), ...d.fields.map(f => el('div', {className: 'card'},
    el('label', {className: 'f', textContent: f.label + (f.required ? ' *' : '')}),
    el('div', {className: 'tag ' + f.state, textContent: STATE[f.state]}), fieldInput(f, changes),
    f.source ? el('div', {className: 'soft', textContent: f.source}) : null)));
  if (item.status === 'manual') {
    const msg = el('div', {className: 'soft'});
    const open = el('a', {href: (d.target && !d.target.includes('linkedin.com') ? d.target : d.job?.url) || '#', target: '_blank', rel: 'noopener', className: 'button', textContent: 'Abrir la vacante'});
    const tryb = el('button', {className: 'main', textContent: 'Intentar llenar en vivo', onclick: async () => {
      working(tryb, 'Llenando…'); msg.className = 'soft'; msg.textContent = 'Siguiendo el link y llenando el formulario…';
      try { await api(`/items/${id}/trylive`, {method: 'POST'}); poll(id, msg); }
      catch (e) { tryb.disabled = false; tryb.textContent = 'Intentar llenar en vivo'; msg.className = 'soft missing'; msg.textContent = e.body?.detail || 'No se pudo'; }
    }});
    views.push(el('div', {className: 'card'},
      el('p', {textContent: item.origin.support?.level === 'hand'
        ? 'Esta es a mano: es LinkedIn sin link externo ni correo (Easy Apply). Ábrela y postula tú.'
        : 'No es un ATS que Relevo conozca, pero la IA puede leer el formulario: abre el link, llena lo que sabe y te avisa para que revises, resuelvas el captcha y envíes.'}),
      el('div', {className: 'bar'}, el('div', {}, msg, el('div', {className: 'actions'}, open, tryb)))));
  }
  const save = () => api('/items/' + id, {method: 'PUT', body: JSON.stringify({fields: changes, email: mail, accepted_unknown: [...accepted]})});
  if (['ready', 'failed'].includes(item.status)) {
    const msg = el('div', {className: 'soft'});
    const send = el('button', {className: 'main', textContent: item.route === 'email' ? 'Enviar correo' : 'Postular', onclick: async () => {
      const label = send.textContent;
      working(send, item.route === 'email' ? 'Enviando…' : 'Postulando…');
      msg.className = 'soft'; msg.textContent = '';
      try {
        await save();
        await api(`/items/${id}/send`, {method: 'POST'});
        drop.remove();
        poll(id, msg);
      } catch (e) {
        send.disabled = false; send.textContent = label;
        const m = e.body?.detail?.missing;
        msg.className = 'soft missing';
        msg.textContent = m ? 'Falta: ' + m.join(' · ') : (typeof e.body?.detail === 'string' ? e.body.detail : 'No se pudo enviar');
      }
    }});
    const drop = el('button', {textContent: 'Descartar', onclick: async () => {
      await api(`/items/${id}/discard`, {method: 'POST'}); location.hash = home();
    }});
    views.push(el('div', {className: 'bar'}, el('div', {}, msg, el('div', {className: 'actions'}, drop, send))));
  } else if (item.status === 'sending') {
    const msg = el('div', {className: 'soft'}), busy = el('button', {className: 'main'});
    working(busy, 'Enviando…');
    views.push(el('div', {className: 'bar'}, el('div', {}, msg, busy)));
    poll(id, msg);
  } else if (item.status === 'captcha') {
    const url = '/live/vnc_lite.html?path=live-ws&autoconnect=true&resize=scale&reconnect=true';
    const frame = el('iframe', {className: 'liveframe', src: url, allow: 'clipboard-read; clipboard-write'});
    const cmd = (c) => api(`/items/${id}/livecmd`, {method: 'POST', body: JSON.stringify({cmd: c})}).catch(() => {});
    const up = el('button', {className: 'livebtn', textContent: '↑', onclick: () => cmd('up')});
    const down = el('button', {className: 'livebtn', textContent: '↓', onclick: () => cmd('down')});
    const msg = el('div', {className: 'soft livemsg'});
    const sendb = el('button', {className: 'main livesend', textContent: 'Enviar', onclick: async () => {
      working(sendb, 'Enviando…'); msg.textContent = 'Enviando. Se cierra solo cuando termine.';
      await cmd('submit');  // the overlay's own watcher below closes it when the status leaves 'captcha'
    }});
    const close = el('button', {className: 'livebtn', textContent: '✕', title: 'Volver', onclick: () => detail(id)});
    const overlay = el('div', {className: 'liveover'}, frame,
      el('div', {className: 'livebar'}, down, up, msg, sendb, close));
    document.body.append(overlay);  // full-screen overlay so nothing above pushes the controls off-screen
    const stop = setInterval(async () => {
      if (location.hash.slice(1) !== String(id)) { overlay.remove(); clearInterval(stop); return; }
      const it = await api('/items/' + id).catch(() => null);
      if (it && it.status !== 'captcha') {
        clearInterval(stop);
        document.querySelectorAll('.liveover').forEach(o => o.remove());  // never leave a stale overlay on top
        detail(id);
      }
    }, 2500);
    return;  // the overlay IS the view; skip the normal detail layout
    (async () => {
      while (location.hash.slice(1) === String(id)) {
        await new Promise(r => setTimeout(r, 2500));
        const it = await api('/items/' + id).catch(() => null);
        if (it && it.status !== 'captcha') return detail(id);
      }
    })();
  } else if (item.status === 'code') {
    const input = el('input', {type: 'text', placeholder: '8 caracteres', autocomplete: 'one-time-code', autocapitalize: 'off', maxLength: 12});
    const msg = el('div', {className: 'soft'});
    const go = el('button', {className: 'main', textContent: 'Enviar código', onclick: async () => {
      working(go, 'Enviando…');
      try { await api(`/items/${id}/code`, {method: 'POST', body: JSON.stringify({code: input.value})}); poll(id, msg); }
      catch (e) { go.disabled = false; go.textContent = 'Enviar código'; msg.className = 'soft missing'; msg.textContent = e.body?.detail || 'No se pudo'; }
    }});
    views.push(el('h2', {textContent: 'Código de verificación'}), el('div', {className: 'card'},
      el('p', {textContent: 'El formulario pide el código que llegó a tu correo. La página sigue abierta unos 15 minutos.'}),
      input), el('div', {className: 'bar'}, el('div', {}, msg, go)));
  } else if (item.status === 'unclear') {
    const answer = sent => async () => {
      await api(`/items/${id}/resolve`, {method: 'POST', body: JSON.stringify({sent})});
      detail(id);
    };
    const img = el('img', {className: 'shot', src: `/api/items/${id}/shot`, alt: 'Pantalla después de enviar', onerror: () => img.remove()});
    views.push(el('h2', {textContent: 'Sin confirmación'}), el('div', {className: 'card'},
      el('p', {textContent: 'Relevo tocó enviar, pero la página no confirmó. Mira si llegó el correo de acuse antes de decidir.'}),
      img, el('details', {}, el('summary', {textContent: 'Lo que respondió la página'}), el('pre', {textContent: item.reason || ''})),
      el('p'), el('button', {textContent: 'Sí se envió', onclick: answer(true)}), ' ',
      el('button', {textContent: 'No se envió', onclick: answer(false)})));
  } else views.push(el('div', {className: 'card', textContent: STATUS[item.status] || item.status}));
  if (['sent', 'unclear'].includes(item.status) && item.route !== 'email') {
    const box = el('div');
    views.push(el('details', {className: 'history', ontoggle: async e => {
      if (!e.target.open || box.childElementCount) return;
      const reqs = await api(`/items/${id}/sent`);
      box.append(...(reqs.length ? reqs.map(r => el('div', {className: 'card'},
        el('div', {className: 'soft', textContent: `${r.method} ${r.url}`}),
        el('div', {className: 'tag', textContent: 'Respuesta: ' + (r.answer || 'ninguna')}),
        el('pre', {className: 'soft', textContent: r.body || '(sin cuerpo)'}))) : [el('p', {className: 'soft', textContent: 'No hay registro de esta postulación.'})]));
    }}, el('summary', {textContent: 'Lo que se envió'}), box));
  }
  if (!['ready', 'code', 'captcha'].includes(item.status)) views.push(el('button', {className: 'back bottom', textContent: '‹ Volver a la lista', onclick: () => { location.hash = home(); }}));
  root.replaceChildren(...views);
}

function working(btn, text) {
  btn.disabled = true;
  btn.replaceChildren(el('span', {className: 'spin'}), text);
}

async function poll(id, msg) {
  msg.textContent = 'Tarda hasta 2 minutos. Sigue aunque cierres la app.';
  for (let i = 0; i < 60; i++) {
    await new Promise(r => setTimeout(r, 3000));
    if (location.hash.slice(1) !== String(id)) return;
    const it = await api('/items/' + id).catch(() => null);
    if (it && it.status !== 'sending') return detail(id);
  }
  msg.textContent = 'Sigue en proceso. Vuelve a abrirla en un momento.';
}

async function route() {
  try {
    const id = location.hash.slice(1);
    id === 'correos' ? await emails() : id ? await detail(id) : await list();
  } catch (e) { if (e.message !== 'login') root.replaceChildren(el('p', {textContent: 'Sin conexión con Relevo.'})); }
}
addEventListener('hashchange', route);
if ('serviceWorker' in navigator) navigator.serviceWorker.register('sw.js');
route();
