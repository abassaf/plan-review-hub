/* The outbox and drafts, per tab: references/outbox-design.md. Runs after hub.js. */
// a page with no hub id queues and keeps nothing
if (/^[0-9a-f]{16}$/.test(HUB)) {
const K = 'prh:' + HUB + ':2:', P = 'pop:' + PAGE, E = 'ed:' + PAGE, D = form && 'draft:' + form.planId.value, ADD = '/anno-feedback-add', CUT = '/anno-removed-add';
const OTHER = 'this page is from a different hub', CANT = 'this browser could not remove it', AUTH = 'Sign in again with the hub link', SAVE = 'The hub could not save';
// kept: the tab's text; mem: keys not read back (1: storage may hold one); done: ids no list speaks for;
// at: draft slots as last seen in storage (a number: a later page's)
const kept = new Map(), mem = new Map(), at = new Map(), q = new Map(), done = new Set(), es = () => [...q.values()];
const tiny = one('.toast small'), stack = one('.toasts') || BODY.appendChild(el('div', 'toasts'));
const forget0 = forget, draw = render, evaluate = evaluateSelection;
let hold, going, ready, stale, fall, sig, drawn, timer, keep, epoch = 0, pass = 0, next = 0, wait = 0, lostN = 0, state = '';

const raw = k => { try { const v = sessionStorage.getItem(k); if (v === null || v.trim) return v; } catch {} };
const parse = k => { try { return JSON.parse(kept.get(k)); } catch {} };
const stamp = () => Date.now() * 100 + lostN++;  // in the order lost
// a draft slot is written only while storage holds what this page last saw (1); unread: 0.
// A later page's: never again, and this page's text is set aside
const own = (k, v) => {
  const cur = at.has(k) ? raw(K + k) : at;
  if (cur === undefined) return 0;
  if (cur === at || cur === at.get(k) || cur === kept.get(k)) return 1;
  at.get(k) > 0 || at.set(k, stamp());
  v ||= kept.get(k);
  kept.delete(k); mem.delete(k); stale = 1;
  if (v) put('lost:' + at.get(k), v);
};
const put = (k, v) => {
  let may = kept.has(k) && mem.get(k) !== 0;
  const o = own(k, v);
  if (o == null) return;
  if (o) try { sessionStorage.setItem(K + k, v); may = 1; } catch {}
  kept.set(k, v);
  const got = raw(K + k);
  got === v ? mem.delete(k) : mem.set(k, got === null ? 0 : +(may || got != null));
  if (got !== undefined && at.has(k)) at.set(k, got);
  banner();
};
const out = k => { try { sessionStorage.removeItem(K + k); } catch {} return raw(K + k); };
// gone only if storage says so, or cannot say and never had it
const del = k => {
  const o = own(k);
  if (o == null) return;
  const got = o ? out(k) : void 0, ok = got === null || got === undefined && mem.get(k) === 0;
  if (ok) kept.delete(k), mem.delete(k), at.has(k) && at.set(k, null), banner();
  return ok;
};
const lose = (quote, t) => put('lost:' + stamp(), JSON.stringify({q: quote, t}));
// and a slot left behind by a closed popup or editor
const lost = () => [...kept.keys()].filter(k => k.startsWith('lost:')
  || ready && (k === P && POP.hidden || k === E && !one('.anno-edit'))).sort();

// the outbox's own redraws leave the caret where it is
const still = (f, x) => {
  const a = doc.activeElement, id = a.matches('.anno-edit') && a.closest('[data-id]').dataset.id;
  f(x);
  const t = id && one(`[data-id="${id}"] .anno-edit`);
  if (t) t.focus(), t.setSelectionRange(a.selectionStart, a.selectionEnd, a.selectionDirection);
  if (one(':focus')) all('.anno-edit').forEach(x => x.focus = x.setSelectionRange = () => {});
};
const entry = (k, v) => {
  try {
    const {u, b, at} = JSON.parse(v), cid = k.slice(18), cut = u === CUT;
    if (/^q:\d{15}-[0-9a-f]{24}$/.test(k) && (cut || u === ADD) && b.cid === cid && b.hub === HUB && b.page && b.page === b.page + ''
        && /^\/(?![/\\])/.test(at) && (!cut || b.id === 'r_' + cid)) return {k, u, b, at, cut, cid, id: cut ? b.id : 'fb_' + cid};
  } catch {}
};
// storage again: a later page may have settled an add
const sync = () => {
  let keys;
  try { keys = Object.keys(sessionStorage).map(k => k.slice()).sort(); } catch {}
  if (hold = !keys) return;
  for (const k of kept.keys()) if (!mem.has(k) && !at.has(k) && !keys.includes(K + k)) kept.delete(k);
  for (const key of keys) {
    // a pause that cannot be read is still a pause
    const k = key.slice(K.length), v = key.startsWith(K) && !mem.has(k) && !at.has(k) && (raw(key) ?? k === 'pause');
    if (v) kept.set(k, v);
  }
  for (const [k, e] of q) if (!kept.has(k)) q.delete(k), done.add(e.id), still(forget0, e.id);
  for (const [k, v] of kept) {
    const e = !q.has(k) && entry(k, v);
    if (!e || done.has(e.id)) continue;
    q.set(k, e);
    if (e.b.page !== PAGE || notes.some(x => x.id === e.id)) continue;
    const {cid, hub, page, comment, ...at} = e.b;
    const it = e.cut ? {...at, _cut: true} : {...at, id: e.id, kind: 'selection', selection: at.text, text: comment};
    notes.push(it); highlight(it);
  }
};

skip = x => done.has(x.id) || es().some(e => e.id === x.id);
// an add is written once: every try sends what is stored
sendAdd = it => {
  const cut = it._cut, cid = it.id.slice(cut ? 2 : 3), {id, srckey, srclabel, gstart, gend, text} = it, e = es().find(e => e.id === id);
  if (e) {
    e.p = next = 0; e.why = del('e:' + cid) ? 0 : 'Not retried: ' + CANT;
  } else {
    const k = 'q:' + (Date.now() + '').padStart(15, 0) + '-' + cid;
    put(k, JSON.stringify({u: cut ? CUT : ADD, at: location.pathname, b: {page: PAGE, hub: HUB, cid, srckey, srclabel, gstart, gend,
      ...annoWire?.(it),
      ...cut ? {id, text, reason: it.reason} : {text: it.selection, comment: text}}}));
    q.set(k, entry(k, kept.get(k)));
    del(P);  // the outbox first, then the popup's text
  }
  drain();
};
// Discard, once the removal is confirmed
forget = id => {
  const e = es().find(e => e.id === id);
  if (!e) return forget0(id);
  if (e.on) return;
  if (del(e.k)) q.delete(e.k), del('e:' + e.cid), done.add(id), forget0(id);
  else e.why = 'Not discarded: ' + CANT;
  paint();
};

const rest = (s, secs) => {
  going = 0; state = s; wait = s ? secs || Math.min(16, wait * 2 || 1) : 0;
  // nothing waiting: no wait is left over
  if (next = s && Date.now() + wait * 1e3) timer = setTimeout(drain, wait * 1e3);
  paint();
};
// whatever goes wrong, the loop is let go
const drain = now => go(now).catch(() => rest(SAVE));
const go = async now => {
  if (now) next = 0;
  if (going) return;
  sync(); clearTimeout(timer);
  const can = e => !kept.has('e:' + e.cid) && !(hold && !mem.has(e.k)), left = next - Date.now(), ep = epoch;
  if (kept.has('pause') || !es().some(can)) return rest('');
  // a wake-up never shortens a wait
  if (left > 0) return timer = setTimeout(drain, left), paint();
  going = 1; pass++;
  if (state && state !== AUTH && !await timed('/healthz', {cache: 'no-store'}, 5e3).then(r => r.ok, () => 0)) return ep === epoch && rest('Offline');
  let bad = '';
  for (let e; ep === epoch && (e = es().find(e => e.p !== pass && can(e)));) {
    e.p = pass; e.on = 1; paint();
    try {
      // a field of the wrong type: unknown
      const [s, r] = await post(e.u, e.b), it = notes.find(x => x.id === e.id);
      // a reload, a pagehide or a later attempt took the entry
      if (ep !== epoch) return;
      e.on = 0;
      if (s === 200 && r.id === e.id && (r.deleted === true || r.ok !== false && (e.cut || r.ok === true))) {
        q.delete(e.k); done.add(e.id); del(e.k);
        // read first: saved by an earlier try, deleted since
        if (r.deleted === true) still(forget0, e.id);
        else if (it) { delete it._sync; delete it._why; annoSettled?.(it, r); }
      } else if (s === 401) return rest(AUTH, 16);
      else if (s === 409 && r.error === OTHER) return put('pause', '1'), rest('');
      else if (r.error && typeof r.error == 'string' && (s === 400 || s === 404 || s === 200 && r.ok === false)) put('e:' + e.cid, r.error);
      else if (s) bad = SAVE;
      // no reply: to the back, so it cannot hold the rest
      else return q.delete(e.k), q.set(e.k, e), rest('Offline');
    } catch {
      // so is an add that throws, or a reply that is no object: on to the next
      e.on = 0; bad = SAVE;
    }
  }
  if (ep === epoch) rest(bad);
};

const paint = () => {
  const stuck = state || kept.has('pause');
  let s = '';
  for (const e of q.values()) {
    const it = notes.find(x => x.id === e.id), no = kept.get('e:' + e.cid);
    if (!it) continue;
    it._why = e.on ? '' : e.why || (no ? 'Not saved: ' + no : stuck ? 'Not saved: waiting for the hub' : '');
    s += e.id + (it._sync = it._why ? 'failed' : 'saving') + it._why;
  }
  if (s !== drawn) drawn = s, still(render);
  banner();
};
const card = (...parts) => { const c = el('div', 'popover toast'); c.role = 'status'; c.append(...parts); return c; };
const says = el('span'), live = card(says);
const banner = () => {
  const n = q.size, bad = es().filter(e => kept.has('e:' + e.cid)).length, far = es().find(e => e.b.page !== PAGE);
  const stop = kept.has('pause'), gone = lost(), ch = x => x + ' change' + (x > 1 ? 's' : '');
  let text = !n ? '' : stop ? ch(n) + ' not sent: ' + OTHER + '. Kept in this tab'
    : state ? state + ' · ' + ch(n) + ' waiting' : bad ? ch(bad) + ' not saved' : '';
  if (mem.size) text += (text && ' · ') + 'Not saved on this device: keep this tab open';
  const now = [text, far?.at, gone.length, gone[0], kept.get(gone[0])] + '';
  if (now === sig) return;
  sig = now;
  says.textContent = text; live.hidden = !text;
  live.replaceChildren(says, far ? Object.assign(el('a', '', 'Open its page'), {href: far.at}) : '',
    n && (stop || state) ? btn('Retry now', 'btn btn-sm', () => { del('pause'); kept.has('pause') ? says.textContent = text + ' · Still paused: ' + CANT : drain(1); }) : '');
  fall?.remove();
  if (gone[0]) {
    const d = parse(gone[0]) || {}, v = d.v, ta = el('textarea'), why = el('small');
    // a draft's, a record's or the editors' text
    ta.readOnly = true;
    ta.value = v ? [v.notes, ...Object.values(v.decisionNotes || {})].filter(x => x).join('\n') : d.t ?? [].concat(d).map(x => x[1]).join('\n');
    live.after(fall = card(el('span', '', 'Unsent text, 1 of ' + gone.length), btn('Dismiss', 'btn btn-sm btn-outline',
      () => del(gone[0]) || (why.textContent = 'Not dismissed: ' + CANT)), el('small', '', d.q ?? d.s?.text), ta, why));
  }
};
stack.prepend(live);
// the stack scrolls in the viewport, above the tab bar and a docked popup
const lift = () => {
  const up = POP.hidden || getComputedStyle(POP).position !== 'fixed' ? 'var(--bar) + 16px' : innerHeight - POP.getBoundingClientRect().top + 8 + 'px';
  stack.style.cssText = `display:grid;gap:8px;overflow:auto;bottom:calc(${up});max-height:min(var(--toast-limit,100dvh),100dvh - (${up}) - 16px)`;
  // a full-width sheet ends above the stack
  const h = innerWidth > 900 ? 0 : stack.offsetHeight;
  all('.sheet').forEach(s => s.style.paddingBottom = (h && h + 24) + 'px');
};
new MutationObserver(() => { lift(); banner(); }).observe(POP, {attributes: true});
new ResizeObserver(lift).observe(stack);

// the popup's text outlives main's resets of its box
COMMENT.addEventListener('input', () => COMMENT.value && snap ? put(P, JSON.stringify({s: snap, t: COMMENT.value})) : del(P));
evaluateSelection = t => {
  evaluate(t);
  const d = parse(P);
  if (!d || t?.closest?.('.toasts')) return;
  if (snap && !POP.hidden && snap.srckey === d.s.srckey && snap.text === d.s.text && snap.gstart === d.s.gstart) {
    COMMENT.value ||= d.t; CitePage.openComment(false);
  }
  // set aside; a slot that cannot be removed is its own card
  else if (del(P) || !POP.hidden) lose(d.s.text, d.t);
};
on('keydown', e => { if (e.key === 'Escape' && !POP.hidden) del(P); }, true);
const stash = () => {
  const s = JSON.stringify(notes.filter(x => x._draft != null).map(x => [x.id, x._draft]));
  s === '[]' ? del(E) || banner() : s !== kept.get(E) && put(E, s);
};
render = () => { draw(); ready && stash(); };
on('input', e => e.target.matches('.anno-edit') && stash());

// the toast's Reload: every slot must read back as shown
stay = () => {
  keep?.(); stash();
  let ok = raw(RELOAD) != null;
  for (const [k, v] of kept) ok &&= raw(K + k) === v;
  if (ok) return void (unsent.length = 0);
  try { sessionStorage.removeItem(RELOAD); } catch {}
  tiny.textContent = 'Not reloaded: this browser could not keep your unsent text.';
  return 1;
};
unsent.push(() => q.size || lost()[0] || kept.has(D));
addEventListener('pagehide', () => { epoch++; going = 0; clearTimeout(timer); for (const e of q.values()) e.on = 0; });
// back from the history cache: reload unless something is in memory only
addEventListener('pageshow', () => {
  [D, P, E].map(k => own(k));
  stale && !mem.size ? (unsent.length = 0, location.reload()) : drain();
});
addEventListener('online', () => drain());
on('visibilitychange', () => doc.hidden || drain());
// the draft slots are read once, at load
for (const k of [D, P, E]) { const v = raw(K + k); at.set(k, v ?? null); if (v) kept.set(k, v); }
drain();

if (form) {
  const submit = form.onsubmit, rec = kept.get(D), d = parse(D);
  const receipt = byId('receipt'), lock = off => { for (const f of form.elements) f.disabled = off; citeLock?.(off); };
  // shown: the saved review's rev; main moves the form's own on a conflict
  let shown = form.rev.value, base = d ? d.base : shown;
  // Back that loads the page again: Chromium puts back the form as it was left, over the draft (#85).
  // Till pageshow, a form not as this page left it waits for a choice, and neither copy is lost
  const shot = () => [...form.elements].filter(f => f.name && f.type !== 'hidden').map(f => f.type === 'radio' ? f.checked :
    f.name.startsWith('decnote__') && !f.value.trim() ? '' : f.value);
  const hm = t => new Date(t).toTimeString().slice(0, 5), first = shot(), J = JSON.stringify;
  let mine = first, early = 1;
  const fill = (...a) => { CiteEditor.fill(...a); mine = shot(); };
  const check = e => {
    if (!early || form.notes.disabled) return;
    const r = kept.get(D), dd = parse(D), now = shot();
    if (J(now) === J(mine) || !dd?.v) return;
    early = 0;
    // what it put back is the saved review's: the draft is newer
    if (now.every((x, i) => x === mine[i] || x === first[i])) return fill(dd.v);
    if (e && form.contains(e.target)) e.preventDefault();
    fill(values()); lock(true);
    const pick = (other, then) => () => { lock(false); put('lost:' + stamp(), other); then(); say(''); };
    say(' err', 'Your browser put back the text this page had when you left it, not your unsent draft from ' + hm(dd.t) + '. ',
      btn('Show my draft', 'btn btn-sm', pick(J({v: values()}), () => fill(dd.v))), ' ',
      btn('Keep the text shown', 'btn btn-sm btn-outline', pick(r, keep)));
  };
  for (const t of ['keydown', 'pointerdown', 'beforeinput']) addEventListener(t, check, true);
  addEventListener('pageshow', () => { check(); early = 0; });
  // base: the saved review the text was written against
  keep = () => {
    mine = shot();
    if (form.notes.disabled) return;
    if (!receipt.matches('.err')) say('');
    const v = values();
    JSON.stringify(v) === saved ? del(D) && (base = shown) : put(D, JSON.stringify({v, base, t: Date.now()}));
  };
  form.addEventListener('input', keep);
  form.onsubmit = e => {
    keep();
    submit(e)?.then(why => { if (!why) base = shown = form.rev.value, del(D); });
  };
  try {
    const at = hm(d.t);
    // only the record the button was drawn for
    const drop = () => kept.get(D) === rec && del(D) ? (base = shown, lock(false), fill(JSON.parse(saved)), say('')) : receipt.append(' Not discarded: ' + CANT);
    if (JSON.stringify(d.v) === saved) del(D);
    else if (base === shown) fill(d.v), say('', 'Unsent draft from ' + at + ' restored. ', btn('Discard draft', 'btn btn-sm btn-outline', drop));
    else {
      lock(true);
      say(' err', 'You have an unsent draft from ' + at + ', written before the review shown here was saved. ',
        btn('Show my draft', 'btn btn-sm', () => {
          lock(false); fill(d.v, true); say('');
          form.querySelector('[type=submit]').textContent = 'Replace the saved review';
        }), ' ', btn('Discard the draft from ' + at, 'btn btn-sm btn-outline', drop));
    }
  } catch {}
}

// once the notes are in: the popup and the editors, as stored
loaded.then(() => {
  const d = parse(P);
  if (d) {
    let passage;
    try { passage = restorePopup(d); } catch {}
    if (passage) {
      const before = kept.get(P);
      d.s = passage;
      if (before !== JSON.stringify(d)) put(P, JSON.stringify(d));
    }
    evaluateSelection();
    if (passage && snap && COMMENT.value) {
      const fresh = JSON.stringify({s: snap, t: COMMENT.value});
      if (fresh !== kept.get(P)) put(P, fresh);
    }
  }
  for (const [id, t] of parse(E) || []) {
    const it = notes.find(x => x.id === id);
    if (it) it._editing = true, it._draft = t, sheet('cut-tray'), showTab(it._cut ? 'removed' : 'feedback');
    else lose('', t);
  }
  ready = 1; render();
});
}
