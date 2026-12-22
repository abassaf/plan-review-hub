/* Review citation state and insertion. Textareas own the submitted values. */
const CiteEditor = (() => {
  const fields = [...form.querySelectorAll('textarea')];
  const target = t => t === form.notes ? 'notes' : 'decisionNotes.' + t.name.slice(9);
  const byTarget = new Map(fields.map(t => [target(t), t]));
  const prior = new Map();
  let citations = {}, published = {}, seq = 0, publishedSeq = 0, focused, rich;
  const sameAnchor = (a, b) => b && Object.keys({...a, ...b}).every(k => a[k] === b[k]);
  const validCite = (id, c) => Anchors.id(id) && Anchors.fields(c, ['anchor', 'label', 'target', 'at']) &&
    Anchors.valid(c.anchor) && Anchors.text(c.label, 320) && Anchors.normalise(c.label) === c.label &&
    typeof c.target === 'string' && Number.isSafeInteger(c.at) && c.at >= 0;
  const seqOf = v => Number.isInteger(v) && v >= 0 && v <= 999999 ? v : 0;
  const number = id => Number(id.slice(1));
  function init(v, moved = {}, replace = false) {
    citations = {};
    seq = seqOf(v.citationSeq);
    for (const [id, c] of Object.entries(v.citations || {})) {
      if (!validCite(id, c)) continue;
      if (Object.hasOwn(moved, c.target)) {
        citations[id] = {...c, target: 'notes', at: moved[c.target] + c.at};
      } else if (byTarget.has(c.target)) citations[id] = {...c};
      seq = Math.max(seq, number(id));
    }
    seq = Math.max(seq, publishedSeq);
    for (const [id, c] of Object.entries(citations)) {
      const field = byTarget.get(c.target);
      const token = [...Anchors.tokens(field.value)].find(t => t.id === id && t.at === c.at);
      if (!token) { delete citations[id]; continue; }
      if (!replace || number(id) > publishedSeq || sameAnchor(c.anchor, published[id]?.anchor)) continue;
      const next = nextId();
      if (!next) continue;
      const before = field.value.slice(c.at, token.end), after = before.replace('#cite=' + id + ')', '#cite=' + next + ')');
      delete citations[id];
      for (const other of Object.values(citations)) {
        if (other.target === c.target && other.at >= token.end) other.at += after.length - before.length;
      }
      field.setRangeText(after, c.at, token.end);
      citations[next] = c;
    }
    for (const field of fields) prior.set(field, field.value);
  }
  // A textarea input changes a contiguous interval. Move tokens after it
  // by that interval's delta. A pasted copy elsewhere does not inherit an id.
  function refresh(field) {
    const old = prior.get(field), now = field.value;
    if (old === now) return;
    prior.set(field, now);
    let left = 0, right = 0;
    while (left < Math.min(old.length, now.length) && old[left] === now[left]) left++;
    while (right < Math.min(old.length, now.length) - left &&
           old[old.length - 1 - right] === now[now.length - 1 - right]) right++;
    const live = new Map([...Anchors.tokens(now)].map(t => [t.at, t.id]));
    for (const [id, c] of Object.entries(citations)) {
      if (c.target !== target(field)) continue;
      if (c.at >= old.length - right) c.at += now.length - old.length;
      if (live.get(c.at) !== id) delete citations[id];
    }
  }
  function valuesWithCitations(v) {
    for (const field of fields) refresh(field);
    if (seq) {
      v.citations = Object.fromEntries(Object.entries(citations).sort(([a], [b]) => number(a) - number(b)));
      v.citationSeq = seq;
    }
    return v;
  }
  function fill(v, replace = false) {
    for (const f of form.elements) {
      const n = f.name;
      if (f.type === 'radio') f.checked = f.value === (n === 'verdict' ? v.verdict : v.decisions[n.slice(5)]);
      else if (n.startsWith('decnote__')) f.value = v.decisionNotes[n.slice(9)] || '';
      else if (n && Object.hasOwn(v, n)) f.value = v[n];
    }
    const moved = Object.create(null);
    for (const k in v.decisionNotes) {
      const name = 'decisionNotes.' + k;
      if (byTarget.has(name)) continue;
      moved[name] = form.notes.value.length + 1;
      form.notes.value += '\n' + v.decisionNotes[k];
    }
    init(v, moved, replace);
    for (const f of fields) paint(f);
    form.onchange?.();
  }
  function nextId() {
    let n = seq;
    for (const f of fields) for (const t of Anchors.tokens(f.value)) n = Math.max(n, number(t.id));
    if (n < 999999) return 'c' + (seq = n + 1);
  }
  function put(field, id, c, text) {
    const at = field === focused ? rich?.caret(field) ?? field.selectionStart : field.value.length;
    field.setRangeText(text, at, at, 'end');
    refresh(field);
    citations[id] = {...c, target: target(field), at};
    paint(field, at + text.length);
    field.dispatchEvent(new Event('input', {bubbles: true}));
  }
  function paint(field, caret) {
    rich?.paint(field, Object.entries(citations).filter(([, c]) => c.target === target(field)), caret);
  }
  function focus(field) {
    if (!rich?.focus(field)) field.focus();
  }
  function accept(field, text, positions) {
    field.value = text;
    prior.set(field, field.value);
    for (const [id, c] of Object.entries(citations)) {
      if (c.target !== target(field)) continue;
      if (positions.has(id)) c.at = positions.get(id);
      else delete citations[id];
    }
    field.dispatchEvent(new Event('input', {bubbles: true}));
  }
  function insert({anchor, label}, keyboard) {
    const field = focused || form.notes;
    if (busy || field.disabled) return CitePage.message('Open the draft before citing');
    for (const f of fields) refresh(f);
    if (Object.keys(citations).length >= 200) return CitePage.message('Remove a citation before adding another (limit 200)');
    const id = nextId();
    if (!id) return CitePage.message('This review has reached its citation id limit');
    const text = Anchors.token(id, label, anchor.exact);
    hidePop();
    getSelection().removeAllRanges();
    sheet('review');
    put(field, id, {anchor, label}, text);
    focus(field);
    if (fields.length < 2) { CitePage.message('Citation added'); return; }
    const move = el('select', 'input cite-move');
    move.setAttribute('aria-label', 'Move citation');
    move.append(Object.assign(el('option', '', 'Move citation'), {value: ''}));
    for (const f of fields) {
      if (f === field) continue;
      move.append(Object.assign(el('option', '', f === form.notes ? 'Notes' : f.closest('fieldset').querySelector('legend').textContent),
        {value: target(f)}));
    }
    const notice = CitePage.message('Citation added', move);
    move.onchange = () => {
      const to = byTarget.get(move.value);
      if (!to || to.disabled) return;
      refresh(field);
      const c = citations[id], t = c && [...Anchors.tokens(field.value)].find(t => t.at === c.at && t.id === id);
      if (!t || target(field) !== c.target) return;
      const raw = field.value.slice(t.at, t.end);
      field.setRangeText('', t.at, t.end);
      refresh(field);
      paint(field, t.at);
      put(to, id, c, raw);
      notice.hidden = true;
      focus(to);
    };
    if (keyboard) move.focus();
  }
  function savedReview(v) {
    published = JSON.parse(JSON.stringify(v.citations || {}));
    publishedSeq = seqOf(v.citationSeq);
  }
  const initial = JSON.parse(byId('cite-state').textContent);
  init(initial);
  savedReview({citations, citationSeq: seq});
  citeValues = valuesWithCitations;
  citeSaved = savedReview;
  saved = JSON.stringify(values());
  for (const field of fields) field.onfocus = () => { focused = field; };
  CitePage.setInsert(insert);
  function fragment() {
    if (!location.hash.startsWith('#cite=')) return;
    const id = location.hash.slice(6), citation = Anchors.id(id) && published[id];
    if (citation) CitePage.jump(citation.anchor);
    else CitePage.message('This link names no saved citation here');
  }
  addEventListener('hashchange', fragment);
  if (location.hash.startsWith('#cite=')) setTimeout(fragment, 0);
  return {fill, accept, use(editor) {
    rich = editor;
    citeLock = rich.lock;
    for (const field of fields) {
      rich.attach(field, () => { focused = field; });
      paint(field);
    }
  }};
})();
