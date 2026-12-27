/* Plan review hub page script. Plain http on a LAN: no secure-context APIs (crypto.randomUUID). */

const doc = document, ROOT = doc.documentElement, BODY = doc.body, {hub: HUB, page: PAGE} = BODY.dataset;
const all = q => doc.querySelectorAll(q), one = q => doc.querySelector(q), byId = id => doc.getElementById(id);
const on = (type, fn, opts) => doc.addEventListener(type, fn, opts);
// the hub applies an id once, so a resend is harmless
const newId = () => [...crypto.getRandomValues(new Uint8Array(12))].map(b => (b + 256).toString(16).slice(1)).join('');
const el = (tag, cls, text) => Object.assign(doc.createElement(tag), {className: cls || ''}, text && {textContent: text});
const box = e => e.getBoundingClientRect();
const near = e => e?.scrollIntoView({block: 'nearest'});
const btn = (text, cls, fn) => Object.assign(el('button', cls, text), {type: 'button', onclick: fn});
// drops text, so it ignores a press begun before it had shown for 500 ms
let down, own, shown = 0;
on('pointerdown', e => { down = e.timeStamp; });
on('pointerup', e => { own = e.timeStamp + 500; });
const aim = (text, cls, fn, made = performance.now()) => btn(text, cls, e => {
  if (!e.detail || (e.timeStamp < own ? down : e.timeStamp) - Math.max(made, shown) > 500) fn(e);
});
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

// diff fences are coloured here, text unchanged; data-names: the lines that only name a file
all('pre.diff code').forEach(code => {
  const {names = '', pad = 0} = code.parentNode.dataset, files = new Set(names.split(' ')), out = new DocumentFragment();
  code.textContent.split('\n').forEach((row, i, rows) => {
    // a fence's own indent stays, before the sign
    const lead = Math.min(pad, row.search(/[^ \t]|$/));
    const sign = !files.has('' + i) && /[-+ ]/.test(row[lead]) ? row[lead] : '', at = lead + sign.length;
    const line = el({'+': 'ins', '-': 'del'}[sign] || 'span', row.startsWith('@@', lead) && 'hunk');
    line.append(el('b', '', row.slice(0, at)), row.slice(at) + (i < rows.length - 1 ? '\n' : ''));
    out.append(line);
  });
  code.replaceChildren(out);
  code.parentNode.classList.add('lines');
});

let opener, skip, stay;  // set by sync.js
function sheet(id) {
  let open = null;
  all('.sheet').forEach(s => { if (s.classList.toggle('open', !!id && s.id === id)) open = s; });
  BODY.classList.toggle('sheet-open', !!open);
  all('[data-sheet][aria-pressed]').forEach(b => b.ariaPressed = b.dataset.sheet === (open ? id : ''));
  near(open?.querySelector('.receipt.err'));
  shown = performance.now();
  return open;
}
on('keydown', e => {
  // an open popup, editor or dialog takes Escape first
  if (e.key !== 'Escape' || e.defaultPrevented || one('#keep-pop:not([hidden]), dialog[open]')) return;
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
    // a.hash would percent-encode a non-ASCII id
    const to = byId(a.getAttribute('href').slice(1)), d = to.closest('details');
    if (d) d.open = true;
    opener = sheet(''); to.focus(); to.scrollIntoView();
    // a document's summary, once the link is followed (which focuses the page), unless focus moved on
    if (to == d) setTimeout(() => { const f = doc.activeElement; if (location.hash == '#' + d.id && (!f || f == BODY || f == a)) d.firstChild.focus(); });
  } else if (f && search) {
    status = f.dataset.f;
    all('.filter').forEach(x => x.ariaPressed = x === f);
    show();
  } else if (t.closest('.keys-open')) {
    byId('keys').showModal();
  }
});

// a link to a heading in a closed document opens it
function reveal() {
  let to;
  try { to = byId(decodeURIComponent(location.hash.slice(1))); } catch {}
  const d = to?.closest('details');
  if (d && !d.open) { d.open = true; to.scrollIntoView(); }
}
addEventListener('hashchange', reveal);
reveal();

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
      const d = byId(t.dataset.doc), end = !t.checked && d.open && box(d).bottom;
      return end > 0 && end < innerHeight;
    });
    if (seen.length) read.push(...seen.map(t => t.value)), paint();
  }, {passive: true});
  paint();
}

const form = byId('fbform');
let citeValues, citeSaved, citeLock;
if (form && !form.notes.matches(':disabled')) {
  const receipt = byId('receipt'), button = form.querySelector('button[type=submit]'), label = button.textContent;
  var say = (cls, ...parts) => { receipt.className = 'receipt' + cls; receipt.replaceChildren(...parts); };
  var values = () => {
    const v = {verdict: form.verdict.value || null, decisions: {},
               decisionNotes: {}, notes: form.notes.value, priority: form.priority.value, assignee: form.assignee.value};
    form.querySelectorAll('input[name^="dec__"]:checked').forEach(r => { v.decisions[r.name.slice(5)] = r.value; });
    form.querySelectorAll('textarea[name^="decnote__"]').forEach(t => { if (t.value.trim()) v.decisionNotes[t.name.slice(9)] = t.value; });
    return citeValues?.(v) || v;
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
  var saved = JSON.stringify(values()), busy = false;
  unsent.push(() => busy || JSON.stringify(values()) !== saved);
  const freeze = on => { busy = on; for (const f of form.elements) f.disabled = on; citeLock?.(on); };
  form.onsubmit = e => {
    e.preventDefault();
    if (busy) return;
    const v = values();
    freeze(true); say('', 'Saving…');
    return send('/submit', 'application/json', JSON.stringify({planId: form.planId.value, title: form.title.value,
      ...form.reviewRevision?.(), rev: form.rev.value, hub: HUB, ...v, submittedAt: new Date().toISOString(), ua: navigator.userAgent})
    ).then(([status, reply]) => {
      freeze(false);
      const why = problem(status, reply);
      if (!why) {
        form.rev.value = reply.rev;  // what a resubmit replaces
        form.reviewSaved?.(reply);
        citeSaved?.(v);
        saved = JSON.stringify(v); button.textContent = label;
        say(' ok', '✓ Saved — verdict: ' + (v.verdict || 'none') + '. You can revise and resubmit anytime.');
        const next = byId('next-plan');
        if (v.verdict && next.dataset.done) next.textContent = next.dataset.done;
        next.hidden = false; next.focus();
      } else if (status === 409 && reply.rev) {
        if (!v.citationSeq) {
          form.rev.value = reply.rev; button.textContent = 'Replace the saved review';
        }
        say(' err', 'Not saved: a newer review of this plan was saved since this page loaded. ',
            Object.assign(el('a', '', 'Open it in a new tab'), {href: location.pathname, target: '_blank', rel: 'noopener'}),
            v.citationSeq ? ' to compare. Reload this tab to reconcile your citation draft.' :
              ' to compare. Your text is still here; submit again to replace the saved review with it.');
      } else {
        say(' err', 'Not saved: ' + (status === 409
          ? 'this page came from a different hub (perhaps it was restarted with a new state folder). '
            + 'Copy your notes, then open this plan from the hub\'s current link.'
          : status === 401 ? 'you are signed out. Sign in again with the hub link, then submit again. Your text is still here.'
          : why + '. Your text is still here; submit again' + (why === 'the hub is unreachable' ? ' when it\'s back.' : '.')));
      }
      near(receipt);
      return why;
    });
  };
  // shipped disabled, so a native submit cannot run first
  button.disabled = false;
  // a field in use stays in view above the toasts
  let tall = 0;
  new ResizeObserver(() => {
    const f = doc.activeElement || BODY, r = box(f), h = form.clientHeight,
      low = Math.min(box(form).bottom, box(one('.pb')).bottom);
    if (form.contains(f) && r.bottom > low && r.top < low + tall - h) near(f);
    tall = h;
  }).observe(form);
}

// "This plan was updated", and a reload that keeps your place
const RELOAD = 'prh-reload';
const BLOCKS = '.hero,.centre>.card>h2,.spec-section>summary,.spec-section>div>*';
const sections = () => [...all('.spec-section')];
function reload() {
  // the first block ending below the top bar (no hit test: a sheet may cover it)
  const blocks = [...all(BLOCKS)], y = (one('.topbar') || BODY).offsetHeight + 4;
  const block = blocks.find(b => {
    const d = b.closest('details');
    return (!d || box(d).bottom > y && (d.open || b.parentNode === d)) && box(b).bottom > y;
  });
  const anchor = block && {text: block.textContent.slice(0, 200), n: blocks.indexOf(block), top: box(block).top};
  try {
    sessionStorage.setItem(RELOAD, JSON.stringify({path: location.pathname, y: scrollY, anchor,
      open: sections().map(d => [d.firstElementChild.textContent, d.open])}));
    history.scrollRestoration = 'manual';
  } catch {}
  if (!stay?.()) location.reload();
}
addEventListener('load', () => {
  let saved;
  try { saved = JSON.parse(sessionStorage.getItem(RELOAD)); sessionStorage.removeItem(RELOAD); } catch {}
  if (!saved || saved.path !== location.pathname) return;
  const was = new Map(saved.open);
  sections().forEach(d => { d.open = was.get(d.firstElementChild.textContent) ?? d.open; });
  // by the block at the top, as text may be added above it
  const place = () => {
    const a = saved.anchor, blocks = all(BLOCKS);
    let best = -1;
    for (let i = 0; a && i < blocks.length; i++) {
      if (blocks[i].textContent.slice(0, 200) === a.text && (best < 0 || Math.abs(i - a.n) < Math.abs(best - a.n))) best = i;
    }
    if (best < 0) scrollTo(0, saved.y);
    else scrollBy(0, box(blocks[best]).top - a.top);
  };
  // again once images and frames have their sizes
  place(); requestAnimationFrame(() => requestAnimationFrame(place));
  setTimeout(() => { place(); history.scrollRestoration = 'auto'; }, 300);
});
const version = byId('plan-version');
if (version) {
  const toasts = el('div', 'toasts'), card = el('div', 'popover toast'), acts = el('span', 'spacer');
  card.hidden = true; card.role = 'status';
  acts.append(btn('Reload', 'btn btn-sm', reload), ' ', btn('Later', 'btn btn-sm btn-outline', () => { card.hidden = true; }));
  card.append(el('span', '', 'This plan was updated by the agent'), acts, el('small', '', 'Reload keeps your scroll position.'));
  toasts.append(card); BODY.append(toasts);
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
let notes = [], snap, tipFor, selTimer;  // a cut is a note with _cut
let annoWire, annoSettled, restorePopup;

// highlights never change text, so it is read once per container
const texts = new Map();
const textOf = c => texts.get(c) ?? texts.set(c, c.textContent).get(c);
const container = node => (node?.nodeType === 3 ? node.parentNode : node)?.closest?.('[data-srckey]');
function offsetOf(c, node, off) {
  const r = doc.createRange();
  r.selectNodeContents(c);
  try { r.setEnd(node, off); } catch { return 0; }
  return r.toString().length;
}
const spans = id => all('span.anno[data-anno-id="' + CSS.escape(id) + '"]');
// saved offsets are used while they match the quoted text
function highlight(item) {
  if (Object.hasOwn(item, 'anchor')) return;
  const c = item.srckey && one('[data-srckey="' + CSS.escape(item.srckey) + '"]'), cut = item._cut;
  if (!c || spans(item.id).length) return;
  const txt = textOf(c), sel = (cut ? item.text : item.selection) || '';
  let gs = item.gstart, ge = item.gend;
  if (gs == null || ge == null || txt.substring(gs, ge) !== sel) {
    gs = sel ? txt.indexOf(sel) : -1;
    if (gs < 0) return;
    ge = gs + sel.length;
  }
  if (ge <= gs) return;
  const walker = doc.createTreeWalker(c, NodeFilter.SHOW_TEXT), segs = [];
  for (let pos = 0, node; pos < ge && (node = walker.nextNode());) {
    const start = pos, s = Math.max(gs, start), e = Math.min(ge, pos += node.nodeValue.length);
    if (e > s) segs.push([node, s - start, e - start]);
  }
  segs.reverse().forEach(([node, from, to]) => {
    try {
      const range = doc.createRange(), sp = el('span', 'anno ' + (cut ? 'anno-cut' : 'anno-fb'));
      range.setStart(node, from); range.setEnd(node, to);
      Object.assign(sp.dataset, {annoId: item.id, annoKind: cut ? 'Removed/Cut' : 'Feedback',
                                 annoNote: (cut ? item.reason : item.text) || ''});
      range.surroundContents(sp);
    } catch {}
  });
}

function under(node, rect, gap) {
  const max = scrollX + ROOT.clientWidth - node.offsetWidth - 10;
  node.style.left = Math.max(scrollX + 8, Math.min(rect.left + scrollX, max)) + 'px';
  node.style.top = rect.bottom + scrollY + gap + 'px';
}
const hidePop = () => { POP.hidden = true; snap = null; };
function evaluateSelection(target, clipped) {
  if (target && (POP.contains(target) || target.closest?.('.toasts'))) return;
  if (doc.activeElement?.closest?.('#keep-pop, #cut-tray')) return;
  const sel = getSelection();
  if (!sel || sel.isCollapsed || !sel.rangeCount) return hidePop();
  const range = clipped || sel.getRangeAt(0), c = container(range.commonAncestorContainer);
  if (!c) return hidePop();
  let a = offsetOf(c, range.startContainer, range.startOffset), b = offsetOf(c, range.endContainer, range.endOffset);
  if (b < a) [a, b] = [b, a];
  const text = textOf(c).substring(a, b);
  if (!text.trim()) return hidePop();
  snap = {srckey: c.dataset.srckey, srclabel: c.dataset.srclabel || c.dataset.srckey, gstart: a, gend: b, text};
  POP.hidden = false; COMMENT.value = ''; COMMENT.placeholder = 'Feedback...';
  // a phone docks it in CSS
  if (matchMedia('(max-width:640px)').matches) POP.style.top = POP.style.left = '';
  else under(POP, box(range), 8);
}
function add(cut) {
  if (!snap) return;
  const {text, ...at} = snap, note = COMMENT.value;
  hidePop();
  const item = {id: (cut ? 'r_' : 'fb_') + newId(), ...at,
    ...cut ? {_cut: true, text, reason: note} : {kind: 'selection', selection: text, text: note}};
  notes.push(item); highlight(item);
  sheet('cut-tray'); showTab(cut ? 'removed' : 'feedback');
  sendAdd(item); getSelection()?.removeAllRanges();
}

const post = (url, body) => send(url, 'application/x-www-form-urlencoded',
  new URLSearchParams(Object.entries({page: PAGE, hub: HUB, cid: newId(), ...body}).map(([k, v]) => [k, v ?? ''])));
// an add's client id is its record id unprefixed: Retry is harmless
function sendAdd(item) {
  const {_cut: cut, id, srckey, srclabel, gstart, gend, text} = item;
  item._sync = 'saving'; delete item._why; render();
  post(cut ? '/anno-removed-add' : '/anno-feedback-add', {cid: id.slice(cut ? 2 : 3), srckey, srclabel, gstart, gend,
    ...annoWire?.(item),
    ...cut ? {id, text, reason: item.reason} : {text: item.selection, comment: text}}
  ).then(([status, reply]) => {
    const why = problem(status, reply);
    // saved by an earlier try, then deleted in another tab
    if (!why && reply.deleted) return forget(id);
    if (why) item._sync = 'failed', item._why = 'Not saved: ' + why;
    else { delete item._sync; annoSettled?.(item, reply); }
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
  spans(id).forEach(sp => { const p = sp.parentNode; sp.replaceWith(...sp.childNodes); p.normalize(); });
  render();
}
const stopEditing = item => { delete item._editing; delete item._draft; delete item._why; };
// a failed save keeps the editor open
function editor(item, current) {
  const wrap = el('div', 'anno-editwrap'), ta = el('textarea', 'anno-edit'), row = el('div', 'anno-edit-row');
  const cut = item._cut, cancel = () => { stopEditing(item); render(); };
  const save = () => {
    const val = ta.value;
    change(item, cut ? '/anno-removed-edit' : '/anno-feedback-edit', cut ? {reason: val} : {text: val}, () => {
      item[cut ? 'reason' : 'text'] = val;
      // text typed since then stays
      if ((item._draft ?? val) === val) stopEditing(item);
      spans(item.id).forEach(sp => { sp.dataset.annoNote = val; });
    });
  };
  ta.value = item._draft ?? (current || '');
  ta.oninput = () => { item._draft = ta.value; };
  ta.onkeydown = e => {
    if ((e.metaKey || e.ctrlKey) && e.key === 'Enter') e.preventDefault(), save();
    else if (e.key === 'Escape') e.preventDefault(), cancel();
  };
  row.append(btn('Save', 'btn btn-sm anno-edit-save', save), aim('Cancel', 'btn btn-outline btn-sm anno-edit-cancel', cancel));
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
                aim('Discard', 'btn btn-outline btn-sm', () => forget(item.id)));
  } else if (!item._sync) {
    acts.append(btn('Edit', 'btn btn-ghost btn-sm ' + p + '-edit', () => { item._editing = true; render(); }),
                aim(cut ? 'Undo' : 'Remove', 'btn btn-ghost btn-sm ' + (cut ? 'ci-undo' : 'fi-remove'),
                    () => change(item, cut ? '/anno-removed-undo' : '/anno-feedback-remove', {}, () => forget(item.id))));
  }
  top.append(el('span', p + '-src', item.srclabel || item.srckey || (cut ? 'source' : 'general')), acts);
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
  all('span.anno').forEach(e => {
    const s = sync.get(e.dataset.annoId);
    if (s) e.dataset.sync = s;
    else delete e.dataset.sync;
  });
}
function showTab(name) {
  all('.anno-tab').forEach(t => t.classList.toggle('on', t.dataset.tab === name));
  all('.anno-pane').forEach(p => { p.hidden = p.dataset.pane !== name; });
}
function tip(e) {
  const t = e.target, annos = new Map();
  // a note's spans carry the same data
  for (let n = t.closest?.('.anno'); n; n = n.parentElement.closest('.anno')) annos.set(n.dataset.annoId, n.dataset);
  if (!annos.size) {
    TIP.hidden = true; tipFor = null;
  } else if (tipFor !== t) {
    tipFor = t;
    TIP.replaceChildren(...[...annos.values()].map(d => {
      const row = el('div', 'anno-tip-row');
      row.append(el('span', 'anno-tip-kind', d.annoKind), el('span', 'anno-tip-note', d.annoNote || '(no note)'));
      return row;
    }));
    TIP.hidden = false; under(TIP, box(t), 6);
  }
}
const load = (url, cut) => fetch(url + '?page=' + encodeURIComponent(PAGE)).then(r => r.json())
  .then(data => (data?.items || []).map(x => Object.assign(x, cut && {_cut: true}))).catch(() => []);

if (POP) {
  // a touch selection may not end with a mouseup
  on('mouseup', e => evaluateSelection(e.target));
  on('touchend', e => setTimeout(() => evaluateSelection(e.target), 60));
  on('selectionchange', () => {
    clearTimeout(selTimer);
    selTimer = setTimeout(() => {
      const sel = getSelection();
      if (sel && !sel.isCollapsed && sel.rangeCount) evaluateSelection(null);
    }, 350);
  });
  on('keydown', e => {
    if (e.key === 'Escape') return void (POP.hidden || hidePop());
    const t = e.target, mod = e.metaKey || e.ctrlKey;
    if (POP.hidden || !snap || t !== COMMENT && (/^(TEXTAREA|INPUT)$/.test(t.tagName) || t.isContentEditable)) return;
    // Cmd+Option+Delete cuts (Cmd+Delete clears a line), unless Cut is hidden
    if (mod && e.key === 'Enter') e.preventDefault(), FB.click();
    else if (mod && e.altKey && (e.key === 'Delete' || e.key === 'Backspace')) e.preventDefault(), RM.hidden || RM.click();
  });
  FB.onclick = () => add(false);
  RM.onclick = () => add(true);
  RM.onmouseenter = () => { COMMENT.placeholder = 'Reason (optional)'; };
  RM.onmouseleave = () => { COMMENT.placeholder = 'Feedback...'; };
  unsent.push(() => snap && !POP.hidden && COMMENT.value || notes.some(x => x._sync || x._draft != null));
  on('mouseover', tip);
  on('click', e => {
    const tab = e.target.closest('.anno-tab');
    if (tab) showTab(tab.dataset.tab);
    tip(e);
  });
  // the hub's notes, then any made here while they loaded
  var loaded = Promise.all([load('/anno-feedback'), load('/anno-removed', true)]).then(([feedback, removed]) => {
    const theirs = feedback.concat(removed).filter(x => !skip?.(x));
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
    const to = k === 'j' ? heads.find(h => box(h).top > 70) : heads.reverse().find(h => box(h).top < 60);
    if (to) to.scrollIntoView();
  }
});
