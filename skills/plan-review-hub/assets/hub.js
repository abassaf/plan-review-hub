/* Plan review hub page script. Plain http on a LAN: no secure-context APIs (crypto.randomUUID). */

const doc = document, ROOT = doc.documentElement, BODY = doc.body, {hub: HUB, page: PAGE} = BODY.dataset;
const all = q => doc.querySelectorAll(q), one = q => doc.querySelector(q), byId = id => doc.getElementById(id);
const on = (type, fn, opts) => doc.addEventListener(type, fn, opts);
const AN = window.Anchors;
// the hub applies an id once, so a resend is harmless
const newId = () => [...crypto.getRandomValues(new Uint8Array(12))].map(b => (b + 256).toString(16).slice(1)).join('');
const el = (tag, cls, text) => Object.assign(doc.createElement(tag), {className: cls || ''}, text && {textContent: text});
const btn = (text, cls, fn) => Object.assign(el('button', cls, text), {type: 'button', onclick: fn});
const timed = (url, opts, ms) => fetch(url, {...opts, signal: AbortSignal.timeout(ms)});
// [status, reply]; status 0 if the hub is unreachable
const send = (url, type, body) => timed(url, {method: 'POST', headers: {'Content-Type': type}, body}, 20000)
  .then(r => r.json().catch(() => ({})).then(reply => [r.status, reply]), () => [0, {}]);
// why a save failed, or ''
function problem(status, reply) {
  if (status === 200 && (reply.ok || reply.id) && reply.ok !== false) return '';
  if (status === 401) return 'sign in again with the hub link';
  if (status === 409 && !reply.rev) return 'this page is from a different hub';
  if (reply.error === 'could not save') return 'the hub could not write it';
  if (!status || status === 408 || status >= 500) return 'the hub is unreachable';
  return reply.error || 'refused by the hub';
}
// leaving asks first while any is true
const unsent = [];
addEventListener('beforeunload', e => { if (unsent.some(f => f())) e.preventDefault(), e.returnValue = ''; });

// the head applies a kept theme before first paint
all('input[name=theme]').forEach(r => {
  r.checked = r.value === (ROOT.dataset.theme || '');
  r.onchange = () => {
    try {
      if (r.value) { ROOT.dataset.theme = r.value; localStorage.setItem('prh-theme', r.value); }
      else { delete ROOT.dataset.theme; localStorage.removeItem('prh-theme'); }
    } catch {}
  };
});

let opener;
function sheet(id) {
  let open = null;
  all('.sheet').forEach(s => { if (s.classList.toggle('open', !!id && s.id === id)) open = s; });
  BODY.classList.toggle('sheet-open', !!open);
  all('[data-sheet][aria-pressed]').forEach(b => b.ariaPressed = b.dataset.sheet === (open ? id : ''));
  return open;
}
on('keydown', e => {
  // an open popup, editor or dialog takes Escape first
  if (e.key !== 'Escape' || e.defaultPrevented || one('#keep-pop:not([hidden]), .cite-pop:not([hidden]), dialog[open]')) return;
  sheet('');
  opener?.focus();
  opener = null;
});

const search = one('.search');
let status = '';
function show() {
  const q = search.value.trim().toLowerCase();
  let n = 0;
  for (const r of byId('list').children) {
    n += !(r.hidden = !((!status || r.dataset.s === status) && r.textContent.toLowerCase().includes(q)));
  }
  byId('none').hidden = n > 0;
}
if (search) search.oninput = show;

on('click', e => {
  const t = e.target, b = t.closest('[data-sheet]'), a = t.closest('.sheet a[href^="#"]'), f = t.closest('.filter');
  if (b) {
    const s = sheet(b.ariaPressed === 'true' ? '' : b.dataset.sheet);
    opener = s && b;
    s?.focus();
  } else if (a) {
    // a browser does not scroll to what is hidden
    const to = byId(a.hash.slice(1)), d = to.closest('details');
    if (d) d.open = true;
    opener = sheet(''); to.focus(); to.scrollIntoView();
  } else if (f && search) {
    status = f.dataset.f;
    all('.filter').forEach(x => x.ariaPressed = x === f);
    show();
  } else if (t.closest('.keys-open')) {
    byId('keys').showModal();
  }
});

// read ticks: by hand, or as an open doc's end scrolls into view
const ticks = all('.tick input');
if (ticks.length) {
  const KEY = 'prh-read-' + PAGE;
  let read = [];
  try { read = [].concat(JSON.parse(localStorage.getItem(KEY)) || []); } catch {}
  const paint = () => {
    let n = 0;
    ticks.forEach(t => { n += t.checked = read.includes(t.value); });
    all('.read-count').forEach(c => { c.textContent = n + ' of ' + ticks.length + ' docs read'; });
    one('.read-bar').value = n;
    try { localStorage.setItem(KEY, JSON.stringify(read)); } catch {}
  };
  ticks.forEach(t => t.onchange = () => {
    read = read.filter(v => v !== t.value).concat(t.checked ? [t.value] : []);
    paint();
  });
  addEventListener('scroll', () => {
    const seen = [...ticks].filter(t => {
      const d = byId(t.dataset.sec), end = !t.checked && d.open && d.getBoundingClientRect().bottom;
      return end > 0 && end < innerHeight;
    });
    if (seen.length) read.push(...seen.map(t => t.value)), paint();
  }, {passive: true});
  paint();
}

// with ms, it closes itself once not in use
let stack;
function toast(ms, ...parts) {
  if (!stack) BODY.append(stack = el('div', 'toasts'));
  const card = el('div', 'popover toast'), shut = () => card.contains(doc.activeElement) ? setTimeout(shut, ms) : card.remove();
  card.role = 'status';
  card.append(...parts, btn('Close', 'btn btn-sm btn-outline', () => card.remove()));
  stack.append(card);
  if (ms) setTimeout(shut, ms);
}

const form = byId('fbform');
// Notes fields: chips in the editor, a token per chip in its textarea
const cites = new Map(Object.entries(JSON.parse(form?.dataset.cites || '{}'))), eds = [];
let lastEd, nextCite = 1;
const plain = node => AN.text(node, id => AN.cited(id, cites.get(id)));
const keep = ed => { ed.previousElementSibling.value = plain(ed); };
function frag(text) {
  const f = new DocumentFragment();
  f.append(...AN.split(text).map(x => !x.id ? x : cites.has(x.id) ? chip(x.id) : AN.token(x.id, x.label)));
  return f;
}
if (form && AN) {
  for (const ta of form.querySelectorAll('#notes, .dec-note')) {
    const ed = el('div', 'ed ' + ta.className);
    Object.assign(ed, {contentEditable: true, role: 'textbox', ariaMultiLine: true, ariaLabel: ta.ariaLabel});
    ed.dataset.placeholder = ta.placeholder;
    ed.dataset.target = ta.id ? 'notes' : 'decisionNotes.' + ta.name.slice(9);
    if (ta.id) ed.setAttribute('aria-labelledby', 'notes-q');
    for (const m of ta.value.matchAll(/#cite=c(\d+)/g)) nextCite = Math.max(nextCite, +m[1] + 1);
    ed.append(frag(ta.value));
    ta.hidden = true; ta.after(ed); eds.push(ed);
  }
  for (const id of cites.keys()) nextCite = Math.max(nextCite, +id.slice(1) + 1);
  form.addEventListener('input', e => { const ed = within(e.target, '.ed'); if (ed) keep(ed); });
  form.addEventListener('focusin', e => { lastEd = within(e.target, '.ed') || lastEd; });
  // pasted as plain text
  form.addEventListener('paste', e => within(e.target, '.ed') && (e.preventDefault(), doc.execCommand('insertText', false, e.clipboardData.getData('text/plain'))));
}
if (form) {
  const receipt = byId('receipt'), button = form.querySelector('button[type=submit]'), label = button.textContent;
  const say = (cls, ...parts) => { receipt.className = 'receipt' + cls; receipt.replaceChildren(...parts); };
  const values = () => {
    const v = {verdict: form.verdict.value || null, decisions: {},
               decisionNotes: {}, notes: form.notes.value, priority: form.priority.value, assignee: form.assignee.value};
    form.querySelectorAll('input[name^="dec__"]:checked').forEach(r => { v.decisions[r.name.slice(5)] = r.value; });
    form.querySelectorAll('textarea[name^="decnote__"]').forEach(t => { if (t.value.trim()) v.decisionNotes[t.name.slice(9)] = t.value; });
    if (eds.length) v.citations = {};
    eds.forEach(ed => AN.split(ed.previousElementSibling.value).forEach(x => {
      if (cites.has(x.id)) v.citations[x.id] = {...cites.get(x.id), target: ed.dataset.target};
    }));
    return v;
  };
  const decs = form.querySelectorAll('.dec'), warn = byId('dec-warn');
  const tally = () => {
    let n = 0;
    decs.forEach(d => { n += !d.classList.toggle('todo', !d.querySelector(':checked')); });
    byId('dec-count').textContent = n + ' of ' + decs.length + ' decisions answered';
    byId('dec-bar').value = n;
    warn.hidden = !(n = decs.length - n);
    warn.textContent = n + ' decision' + (n > 1 ? 's' : '') + ' unanswered. You can still submit.';
  };
  if (decs.length) form.onchange = tally, tally();
  let saved = JSON.stringify(values()), busy = false;
  unsent.push(() => busy || JSON.stringify(values()) !== saved);
  const freeze = on => { busy = on; for (const f of form.elements) f.disabled = on; eds.forEach(ed => { ed.contentEditable = !on; }); };
  form.onsubmit = e => {
    e.preventDefault();
    if (busy) return;
    const v = values();
    freeze(true); say('', 'Saving…');
    send('/submit', 'application/json', JSON.stringify({planId: form.planId.value, title: form.title.value,
      rev: form.rev.value, hub: HUB, ...v, submittedAt: new Date().toISOString(), ua: navigator.userAgent})
    ).then(([status, reply]) => {
      freeze(false);
      const why = problem(status, reply);
      if (!why) {
        form.rev.value = reply.rev;  // what a resubmit replaces
        saved = JSON.stringify(v); button.textContent = label;
        say(' ok', '✓ Saved — verdict: ' + (v.verdict || 'none') + '. You can revise and resubmit anytime.');
        const next = byId('next-plan');
        if (v.verdict && next.dataset.done) next.textContent = next.dataset.done;
        next.hidden = false; next.focus();
      } else if (status === 409 && reply.rev) {
        form.rev.value = reply.rev; button.textContent = 'Replace the saved review';
        say(' err', 'Not saved: a newer review of this plan was saved since this page loaded. ',
            Object.assign(el('a', '', 'Open it in a new tab'), {href: location.pathname, target: '_blank', rel: 'noopener'}),
            ' to compare. Your text is still here; submit again to replace the saved review with it.');
      } else {
        say(' err', 'Not saved: ' + (status === 409
          ? 'this page came from a different hub (perhaps it was restarted with a new state folder). '
            + 'Copy your notes, then open this plan from the hub\'s current link.'
          : status === 401 ? 'you are signed out. Sign in again with the hub link, then submit again. Your text is still here.'
          : why + '. Your text is still here; submit again' + (why === 'the hub is unreachable' ? ' when it\'s back.' : '.')));
      }
    });
  };
  // shipped disabled, so a native submit cannot run first
  button.disabled = false;
}

// "This plan was updated", and a reload that keeps your place
const RELOAD = 'prh-reload';
const BLOCKS = '.hero,.centre>.card>h2,.spec-section>summary,.spec-section>div>*';
const sections = () => [...all('.spec-section')];
function reload() {
  // the first block ending below the top bar (no hit test: a sheet may cover it)
  const blocks = [...all(BLOCKS)], y = (one('.topbar') || BODY).offsetHeight + 4;
  const below = e => e.getBoundingClientRect().bottom > y;
  const block = blocks.find(b => {
    const d = b.closest('details');
    return (!d || below(d) && (d.open || b.parentNode === d)) && below(b);
  });
  const anchor = block && {text: block.textContent.slice(0, 200), n: blocks.indexOf(block), top: block.getBoundingClientRect().top};
  try {
    sessionStorage.setItem(RELOAD, JSON.stringify({path: location.pathname, y: scrollY, anchor,
      open: sections().map(d => [d.firstElementChild.textContent, d.open])}));
    history.scrollRestoration = 'manual';
  } catch {}
  location.reload();
}
addEventListener('load', () => {
  let saved;
  try { saved = JSON.parse(sessionStorage.getItem(RELOAD)); sessionStorage.removeItem(RELOAD); } catch {}
  if (!saved || saved.path !== location.pathname) return;
  saved.open.forEach(([title, open]) => sections().forEach(d => { if (d.firstElementChild.textContent === title) d.open = open; }));
  // by the block at the top, as text may be added above it
  const place = () => {
    const a = saved.anchor, blocks = all(BLOCKS);
    let best = -1;
    for (let i = 0; a && i < blocks.length; i++) {
      if (blocks[i].textContent.slice(0, 200) === a.text && (best < 0 || Math.abs(i - a.n) < Math.abs(best - a.n))) best = i;
    }
    if (best < 0) scrollTo(0, saved.y);
    else scrollBy(0, blocks[best].getBoundingClientRect().top - a.top);
  };
  // again once content-visibility sizes the sections
  place(); requestAnimationFrame(() => requestAnimationFrame(place));
  setTimeout(() => { place(); history.scrollRestoration = 'auto'; }, 300);
});
const version = byId('plan-version');
if (version) {
  const card = el('div', 'popover toast'), acts = el('span', 'spacer');
  card.hidden = true; card.role = 'status';
  acts.append(btn('Reload', 'btn btn-sm', reload), ' ', btn('Later', 'btn btn-sm btn-outline', () => { card.hidden = true; }));
  card.append(el('span', '', 'This plan was updated by the agent'), acts, el('small', '', 'Reload keeps your scroll position.'));
  if (!stack) BODY.append(stack = el('div', 'toasts'));
  stack.append(card);
  const url = '/version?plan=' + encodeURIComponent(form.planId.value);
  let seen = version.value, timer = 0;
  const check = () => timed(url, {cache: 'no-store'}, 4000).then(r => r.ok ? r.json() : null)
    .then(j => { if (j && j.version !== seen) seen = j.version, card.hidden = false; }).catch(() => {});
  // only while the tab is in view
  const poll = () => { clearInterval(timer); timer = doc.hidden ? 0 : setInterval(check, 5000); };
  poll();
  on('visibilitychange', () => { poll(); if (!doc.hidden) check(); });
}

// Notes: a selection in a [data-srckey] container becomes a highlight and a note
const POP = byId('keep-pop'), TIP = byId('anno-tip');
const pop = q => POP?.querySelector(q), FB = pop('.kp-feedback'), RM = pop('.kp-remove'), COMMENT = pop('.kp-comment');
const NOTE = pop('.kp-note'), OPEN = pop('.kp-open'), CITE = pop('.kp-cite'), LINK = pop('.kp-link');
let notes = [], snap, tipFor, selTimer, cpop;  // a cut is a note with _cut

// highlights never change text, so it is read once per container
const texts = new Map();
const textOf = c => texts.get(c) ?? texts.set(c, c.textContent).get(c);
const within = (node, sel) => (node?.nodeType === 3 ? node.parentNode : node)?.closest?.(sel);
const container = node => within(node, '[data-srckey]');
function offsetOf(c, node, off) {
  const r = doc.createRange();
  r.selectNodeContents(c);
  try { r.setEnd(node, off); } catch { return 0; }
  return r.toString().length;
}
function segs(c, s, e) {
  const walker = doc.createTreeWalker(c, NodeFilter.SHOW_TEXT), out = [];
  for (let pos = 0, node; pos < e && (node = walker.nextNode());) {
    const start = pos, a = Math.max(s, start), b = Math.min(e, pos += node.nodeValue.length);
    if (b > a) out.push([node, a - start, b - start]);
  }
  return out;
}
function rangeOf(c, [s, e]) {
  const g = segs(c, s, e), r = doc.createRange(), [last] = g.slice(-1);
  r.setStart(g[0][0], g[0][1]); r.setEnd(last[0], last[2]);
  return r;
}

// Marks: CSS Custom Highlights, or spans in an older browser
const HL = window.Highlight && CSS.highlights && {}, marks = new Map();
if (HL) ['fb', 'cut', 'sync', 'pulse', 'fade'].forEach((k, i) => CSS.highlights.set('prh-' + k, HL[k] = Object.assign(new Highlight(), {priority: i})));
function mark(id, c, at, kind) {
  const m = {kind: ''};
  if (HL) m.range = rangeOf(c, at);
  else m.spans = segs(c, ...at).reverse().map(([node, from, to]) => {
    const r = doc.createRange(), sp = el('span');
    r.setStart(node, from); r.setEnd(node, to); r.surroundContents(sp);
    sp.dataset.mark = id;
    return sp;
  });
  marks.set(id, m); recolour(id, kind);
}
function recolour(id, kind) {
  const m = marks.get(id);
  if (HL) HL[m.kind]?.delete(m.range), HL[kind]?.add(m.range);
  else m.spans.forEach(sp => { sp.className = (id[0] === '_' ? '' : 'anno ') + 'anno-' + kind; });
  m.kind = kind;
}
function unmark(id) {
  const m = marks.get(id);
  if (!m) return;
  marks.delete(id);
  if (HL) [m.kind, 'sync'].forEach(k => HL[k]?.delete(m.range));
  else m.spans.forEach(sp => { const p = sp.parentNode; sp.replaceWith(...sp.childNodes); p.normalize(); });
}

function locate(a) {
  const root = AN && a && one('[data-doc="' + CSS.escape(a.doc) + '"]'), at = root && AN.resolve(root.textContent, a);
  return at && [root, at];
}
function anchorOf(root, range) {
  const off = (node, o) => offsetOf(root, node, o), s = off(range.startContainer, range.startOffset);
  const a = AN.capture(root.textContent, s, off(range.endContainer, range.endOffset));
  if (!a) return;
  const heads = [...root.querySelectorAll('.md-h')].map(h => ({level: +h.tagName[1], slug: h.id.split('--')[1], text: h.textContent, pos: off(h, 0)}));
  const {section, names} = AN.section(heads, s);
  return {anchor: {v: 1, doc: root.dataset.doc, section, ...a}, label: [root.dataset.label, ...names.slice(-1)].join(' › ')};
}
// anchored: in its doc or nowhere; older: by offsets, then text
function highlight(item) {
  const c = item.srckey && one('[data-srckey="' + CSS.escape(item.srckey) + '"]'), cut = item._cut;
  if (!c || marks.has(item.id)) return;
  let hit = item.anchor && locate(item.anchor), at;
  if (item.anchor) item._lost = !hit;
  else if ((at = AN.legacy(textOf(c), (cut ? item.text : item.selection) || '', item.gstart, item.gend))) hit = [c, at];
  if (hit) mark(item.id, ...hit, cut ? 'cut' : 'fb');
}

// Jump back: scroll the passage 120 px from the top and pulse it
let stopPulse = () => {};
function pulse(root, at) {
  stopPulse();
  mark('_p', root, at, 'pulse');
  const steps = [[2700, 'fade'], [3300]];
  if (!matchMedia('(prefers-reduced-motion:reduce)').matches) steps.push([400, ''], [800, 'pulse']);
  const timers = steps.map(([ms, k]) => setTimeout(() => k == null ? stopPulse() : recolour('_p', k), ms));
  const off = e => e.key && e.key !== 'Escape' || stopPulse(), types = ['scroll', 'keydown', 'pointerdown'];
  timers.push(setTimeout(() => types.forEach(t => addEventListener(t, off, true)), 400));
  stopPulse = () => { timers.forEach(clearTimeout); types.forEach(t => removeEventListener(t, off, true)); unmark('_p'); stopPulse = () => {}; };
}
const notice = (a, id, label) => toast(0, el('strong', '', a ? '⚠ Text changed since it was cited' : 'This link names no passage here'),
  ...a ? [el('small', '', (id ? '[' + id + '] · ' : '') + (label || a.doc)), el('blockquote', '', '“' + a.exact + '”'),
          el('small', '', 'Nothing is highlighted: the hub never guesses.')] : []);
function jump(a, id, label) {
  const hit = locate(a);
  if (!hit) return notice(a, id, label);
  const [root, at] = hit, d = root.closest('details'), r = rangeOf(root, at);
  if (d) d.open = true;
  // again once content-visibility sizes docs
  const go = () => scrollTo({top: scrollY + r.getBoundingClientRect().top - 120, behavior: 'instant'});
  go(); requestAnimationFrame(() => requestAnimationFrame(go));
  pulse(root, at);
}
function fromHash() {
  const h = AN?.hash(location.hash), c = cites.get(h?.cite);
  if (h) jump(c?.anchor || h.anchor, c && h.cite, c?.label);
}
addEventListener('load', fromHash);
addEventListener('hashchange', fromHash);

function chip(id) {
  const c = cites.get(id), w = el('span', 'cite' + (locate(c.anchor) ? '' : ' changed'));
  const b = btn(c.label + ' · “' + AN.short(c.anchor.exact, 28) + '”', '', () => chipPop(b, id));
  b.ariaHasPopup = 'dialog';
  w.contentEditable = false; w.dataset.cite = id; w.append(b);
  return w;
}
function chipPop(b, id) {
  const c = cites.get(id), ed = b.closest('.ed'), row = el('div', 'kp-row');
  if (!cpop) BODY.append(cpop = Object.assign(el('div', 'popover cite-pop'), {role: 'dialog', ariaLabel: 'Cited passage'}));
  row.append(el('span', 'xs muted', c.label + ' · [' + id + ']'), ...locate(c.anchor) ? [] : [el('span', 'badge badge-warning', '⚠ text changed')],
    btn('Go to source', 'btn btn-outline btn-sm', () => { cpop.hidden = true; sheet(''); jump(c.anchor, id, c.label); }),
    btn('Remove', 'btn btn-ghost btn-sm', () => { cpop.hidden = true; b.parentNode.remove(); keep(ed); ed.focus(); }));
  cpop.replaceChildren(el('blockquote', '', '“' + c.anchor.exact + '”'), row);
  cpop.hidden = false; cpop.from = b;
  under(cpop, b.getBoundingClientRect(), 6);
  cpop.querySelector('button').focus();
}
const fieldName = ed => ed.dataset.target === 'notes' ? 'Notes' : 'the note on “' + AN.short(ed.closest('.dec').firstChild.textContent, 40) + '”';
function place(ed, node) {
  const r = ed.at && ed.contains(ed.at.endContainer) ? ed.at : doc.createRange();
  if (r !== ed.at) r.selectNodeContents(ed);
  r.collapse(false);
  const f = new DocumentFragment(), before = r.cloneRange();
  before.setStart(ed, 0);
  f.append(...(/\S$/.test(before.toString()) ? [' '] : []), node, ' ');
  r.insertNode(f); r.collapse(false);
  ed.at = r; keep(ed);
}
function cite() {
  const {anchor, label} = snap, id = 'c' + nextCite++, ch = (cites.set(id, {anchor, label}), chip(id));
  let ed = eds.includes(lastEd) ? lastEd : eds.find(x => x.dataset.target === 'notes');
  const keys = POP.contains(doc.activeElement);
  hidePop(); getSelection()?.removeAllRanges();
  place(ed, ch);
  const pick = Object.assign(el('select', 'input'), {ariaLabel: 'Move citation ' + id + ' to'});
  pick.append(...eds.map(x => Object.assign(el('option', '', fieldName(x)), {selected: x === ed})));
  pick.onchange = () => { const from = ed; place(ed = eds[pick.selectedIndex], ch); keep(from); };
  toast(6000, el('span', '', 'Cited into'), pick, el('b', '', '[' + id + ']'));
  if (keys) pick.focus();
}
// the clipboard API needs https
function copyLink() {
  const url = location.origin + location.pathname + '#q=' + encodeURIComponent(JSON.stringify(snap.anchor));
  const field = () => {
    const i = Object.assign(el('input', 'input'), {value: url, readOnly: true, ariaLabel: 'Link to the passage'});
    toast(0, el('span', '', 'Copy this link:'), i);
    i.focus(); i.select();
  };
  hidePop();
  if (isSecureContext && navigator.clipboard) navigator.clipboard.writeText(url).then(() => toast(4000, el('span', '', 'Link copied')), field);
  else field();
}

function under(node, rect, gap) {
  const max = scrollX + ROOT.clientWidth - node.offsetWidth - 10;
  node.style.left = Math.max(scrollX + 8, Math.min(rect.left + scrollX, max)) + 'px';
  node.style.top = rect.bottom + scrollY + gap + 'px';
}
const docked = () => matchMedia('(max-width:640px)').matches;
const hidePop = () => { POP.hidden = true; snap = null; };
function evaluateSelection(target) {
  if (target && (POP.contains(target) || target.closest?.('.toasts, .cite-pop'))) return;
  if (doc.activeElement?.closest?.('#keep-pop, #cut-tray')) return;
  const sel = getSelection();
  if (!sel || sel.isCollapsed || !sel.rangeCount) return hidePop();
  const range = sel.getRangeAt(0), c = container(range.commonAncestorContainer);
  if (!c) return hidePop();
  let a = offsetOf(c, range.startContainer, range.startOffset), b = offsetOf(c, range.endContainer, range.endOffset);
  if (b < a) [a, b] = [b, a];
  const text = textOf(c).substring(a, b), root = AN && within(range.commonAncestorContainer, '[data-doc]');
  if (!text.trim()) return hidePop();
  snap = {srckey: c.dataset.srckey, srclabel: c.dataset.srclabel || c.dataset.srckey, gstart: a, gend: b, text, ...root && anchorOf(root, range)};
  POP.hidden = false; NOTE.hidden = true; OPEN.ariaExpanded = false; COMMENT.value = '';
  CITE.hidden = !(snap.anchor && eds.length); LINK.hidden = !snap.anchor;
  // a phone docks it in CSS
  if (docked()) POP.style.top = POP.style.left = '';
  else under(POP, range.getBoundingClientRect(), 8);
}
function add(cut) {
  if (!snap) return;
  const {text, anchor, label, ...at} = snap, note = COMMENT.value;
  hidePop();
  const item = {id: (cut ? 'r_' : 'fb_') + newId(), ...at, ...anchor && {anchor},
    ...cut ? {_cut: true, text, reason: note} : {kind: 'selection', selection: text, text: note}};
  notes.push(item); highlight(item);
  sheet('cut-tray'); showTab(cut ? 'removed' : 'feedback');
  sendAdd(item); getSelection()?.removeAllRanges();
}

const post = (url, body) => send(url, 'application/x-www-form-urlencoded',
  new URLSearchParams(Object.entries({page: PAGE, hub: HUB, cid: newId(), ...body}).map(([k, v]) => [k, v ?? ''])));
// an add's client id is its record id unprefixed: Retry is harmless
function sendAdd(item) {
  const {_cut: cut, id, srckey, srclabel, gstart, gend, text, anchor} = item;
  item._sync = 'saving'; delete item._why; render();
  post(cut ? '/anno-removed-add' : '/anno-feedback-add', {cid: id.slice(cut ? 2 : 3), srckey, srclabel, gstart, gend,
    anchor: anchor && JSON.stringify(anchor), ...cut ? {id, text, reason: item.reason} : {text: item.selection, comment: text}}
  ).then(([status, reply]) => {
    const why = problem(status, reply);
    // saved by an earlier try, then deleted in another tab
    if (!why && reply.deleted) return forget(id);
    if (why) item._sync = 'failed', item._why = 'Not saved: ' + why;
    else delete item._sync;
    render();
  });
}
// an edit, removal or undo shows once the hub has it
function change(item, url, body, done) {
  delete item._why;
  post(url, {id: item.id, ...body}).then(([status, reply]) => {
    const why = problem(status, reply);
    if (why) item._why = 'Not saved: ' + why;
    else done();
    render();
  });
}
function forget(id) {
  notes = notes.filter(x => x.id !== id);
  unmark(id); render();
}
const stopEditing = item => { delete item._editing; delete item._draft; delete item._why; };
// a failed save keeps the editor open
function editor(item, current) {
  const wrap = el('div', 'anno-editwrap'), ta = el('textarea', 'anno-edit'), row = el('div', 'anno-edit-row');
  const cut = item._cut, cancel = () => { stopEditing(item); render(); };
  const save = () => {
    const val = ta.value;
    change(item, cut ? '/anno-removed-edit' : '/anno-feedback-edit', cut ? {reason: val} : {text: val}, () => {
      item[cut ? 'reason' : 'text'] = val; stopEditing(item);
    });
  };
  ta.value = item._draft ?? (current || '');
  ta.oninput = () => { item._draft = ta.value; };
  ta.onkeydown = e => {
    if ((e.metaKey || e.ctrlKey) && e.key === 'Enter') e.preventDefault(), save();
    else if (e.key === 'Escape') e.preventDefault(), cancel();
  };
  row.append(btn('Save', 'btn btn-sm anno-edit-save', save), btn('Cancel', 'btn btn-outline btn-sm anno-edit-cancel', cancel));
  wrap.append(ta, row);
  setTimeout(() => { ta.focus(); ta.setSelectionRange(ta.value.length, ta.value.length); }, 0);
  return wrap;
}

function buildItem(item) {
  const cut = item._cut, p = cut ? 'ci' : 'fi', it = el('div', cut ? 'cut-item' : 'fb-item');
  const top = el('div', p + '-top'), acts = el('span', p + '-actions');
  const quote = cut ? item.text : item.selection, note = cut ? item.reason : item.text;
  it.dataset.id = item.id;
  if (item._sync === 'failed') {
    acts.append(btn('Retry', 'btn btn-outline btn-sm', () => sendAdd(item)),
                btn('Discard', 'btn btn-outline btn-sm', () => forget(item.id)));
  } else if (!item._sync) {
    acts.append(btn('Edit', 'btn btn-ghost btn-sm ' + p + '-edit', () => { item._editing = true; render(); }),
                btn(cut ? 'Undo' : 'Remove', 'btn btn-ghost btn-sm ' + (cut ? 'ci-undo' : 'fi-remove'),
                    () => change(item, cut ? '/anno-removed-undo' : '/anno-feedback-remove', {}, () => forget(item.id))));
  }
  top.append(el('span', p + '-src', item.srclabel || item.srckey || (cut ? 'source' : 'general')),
             ...item._lost ? [el('span', 'badge badge-warning', '⚠ text changed')] : [], acts);
  it.append(top);
  if (cut || quote) it.append(el('div', cut ? 'ci-text' : 'fi-sel', quote));
  if (item._editing) it.append(editor(item, note));
  else if (!cut || note) it.append(el('div', cut ? 'ci-reason' : 'fi-note', cut ? 'Reason: ' + note : note || '(no note)'));
  if (item._sync) it.dataset.sync = item._sync;
  if (item._why) it.append(el('div', 'anno-why', item._why));
  return it;
}
function render() {
  for (const [name, cut] of [['.fb', false], ['.cut', true]]) {
    const items = notes.filter(x => !x._cut === !cut);
    all(name + '-list').forEach(list => list.replaceChildren(...items.map(buildItem)));
    all(name + '-empty').forEach(e => { e.hidden = items.length > 0; });
    all(name + '-count').forEach(e => { e.textContent = items.length; });
  }
  all('.anno-total').forEach(e => { e.textContent = notes.length; });
  const sync = new Map(notes.map(x => [x.id, x._sync]));
  HL?.sync.clear();
  marks.forEach((m, id) => {
    const s = sync.get(id);
    if (HL) s && HL.sync.add(m.range);
    else m.spans.forEach(sp => { if (s) sp.dataset.sync = s; else delete sp.dataset.sync; });
  });
}
function showTab(name) {
  all('.anno-tab').forEach(t => t.classList.toggle('on', t.dataset.tab === name));
  all('.anno-pane').forEach(p => { p.hidden = p.dataset.pane !== name; });
}
function tip(e) {
  const {clientX: x, clientY: y, target: t} = e, found = [];
  let rect;
  if (t.closest?.('[data-srckey]')) marks.forEach((m, id) => {
    const r = HL ? [...m.range.getClientRects()].find(r => r.left <= x && x <= r.right && r.top <= y && y <= r.bottom)
      : m.spans.some(sp => sp.contains(t)) && t.getBoundingClientRect();
    const item = r && notes.find(n => n.id === id);
    if (item) found.push(item), rect = r;
  });
  const key = found.map(n => n.id).join();
  if (!found.length) {
    TIP.hidden = true; tipFor = null;
  } else if (tipFor !== key) {
    tipFor = key;
    TIP.replaceChildren(...found.map(n => {
      const row = el('div', 'anno-tip-row');
      row.append(el('span', 'anno-tip-kind', n._cut ? 'Removed/Cut' : 'Feedback'), el('span', 'anno-tip-note', (n._cut ? n.reason : n.text) || '(no note)'));
      return row;
    }));
    TIP.hidden = false; under(TIP, rect, 6);
  }
}
const load = (url, cut) => fetch(url + '?page=' + encodeURIComponent(PAGE)).then(r => r.json())
  .then(data => (data?.items || []).map(x => Object.assign(x, cut && {_cut: true}))).catch(() => []);

if (POP) {
  // a double click may still grow
  on('mouseup', e => setTimeout(() => evaluateSelection(e.target), e.detail > 1 ? 500 : 0));
  // a touch selection may not end with a mouseup
  on('touchend', e => setTimeout(() => evaluateSelection(e.target), 60));
  on('selectionchange', () => {
    const sel = getSelection(), ed = sel?.rangeCount && within(sel.anchorNode, '.ed');
    if (ed) ed.at = sel.getRangeAt(0).cloneRange();  // where Cite puts a chip
    clearTimeout(selTimer);
    selTimer = setTimeout(() => {
      const sel = getSelection();
      if (sel && !sel.isCollapsed && sel.rangeCount && container(sel.getRangeAt(0).commonAncestorContainer)) evaluateSelection(null);
    }, 350);
  });
  const away = () => POP.hidden || docked() || POP.contains(doc.activeElement) || hidePop();
  addEventListener('scroll', away, {passive: true});
  addEventListener('blur', away);
  on('keydown', e => {
    const t = e.target, mod = e.metaKey || e.ctrlKey, field = /^(TEXTAREA|INPUT|SELECT)$/.test(t.tagName) || t.isContentEditable;
    if (e.key === 'Escape') {
      if (cpop && !cpop.hidden) return void (cpop.hidden = true, cpop.from.focus());
      return void (POP.hidden || hidePop());
    }
    if (POP.hidden || !snap || t !== COMMENT && field) return;
    // Tab from the selection goes to its toolbar
    if (e.key === 'Tab' && !e.shiftKey && !POP.contains(t)) e.preventDefault(), pop('button:not([hidden])').focus();
    // Cmd+Option+Delete cuts (Cmd+Delete clears a line), unless Cut is hidden
    else if (mod && e.key === 'Enter') e.preventDefault(), FB.click();
    else if (mod && e.altKey && (e.key === 'Delete' || e.key === 'Backspace')) e.preventDefault(), RM.hidden || RM.click();
  });
  FB.onclick = () => add(false);
  RM.onclick = () => add(true);
  OPEN.onclick = () => { OPEN.ariaExpanded = NOTE.hidden = !NOTE.hidden; NOTE.hidden || COMMENT.focus(); };
  CITE.onclick = cite;
  LINK.onclick = copyLink;
  unsent.push(() => snap && !POP.hidden && COMMENT.value || notes.some(x => x._sync || x._draft != null));
  let moved;
  on('mousemove', e => moved || (moved = requestAnimationFrame(() => { moved = 0; tip(e); })));
  on('click', e => {
    const tab = e.target.closest('.anno-tab');
    if (tab) showTab(tab.dataset.tab);
    if (cpop && !cpop.contains(e.target) && !e.target.closest('.cite')) cpop.hidden = true;
    tip(e);
  });
  // the hub's notes, then any made here while they loaded
  Promise.all([load('/anno-feedback'), load('/anno-removed', true)]).then(([feedback, removed]) => {
    const theirs = feedback.concat(removed);
    notes = theirs.concat(notes.filter(x => !theirs.some(y => y.id === x.id)));
    theirs.forEach(highlight); render();
  });
}

// Shortcuts: added last, so the popup and editors take keys first
on('keydown', e => {
  const t = e.target, k = e.key, keys = byId('keys');
  if (e.defaultPrevented || keys.open) return;
  if ((e.metaKey || e.ctrlKey) && k === 'Enter') {
    if (form?.contains(t)) form.querySelector('[type=submit]').click();
    return;
  }
  // not in a field; AltGr (Ctrl+Alt) may type "["
  if (e.metaKey || (e.ctrlKey && !e.altKey) || t.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName)) return;
  const top = h => h.getBoundingClientRect().top;
  if (k === '?') {
    keys.showModal();
  } else if (k === 'r' && form) {
    sheet('review');
    (form.querySelector('[name=verdict]:checked') || form.verdict[0]).focus();
  } else if (k === '[' || k === ']') {
    const plans = [...all('.side-nav a[href*="/plan/"]')];
    const to = plans[plans.findIndex(a => a.matches('.active')) + (k === ']' ? 1 : -1)];
    if (to) location.href = to.href;
  } else if (k === 'j' || k === 'k') {
    // a heading scrolled to sits under the top bar
    const heads = [...all('main .md-h')].filter(h => h.getClientRects().length);
    const to = k === 'j' ? heads.find(h => top(h) > 70) : heads.reverse().find(h => top(h) < 60);
    if (to) to.scrollIntoView();
  }
});
