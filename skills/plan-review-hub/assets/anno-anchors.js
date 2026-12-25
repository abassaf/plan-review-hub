/* The anchored path sits beside the flat-text painter for legacy records. */
(() => {
  const legacyHighlight = highlight, legacyForget = forget, legacyRender = render, legacyItem = buildItem, legacyTip = tip;
  const legacySelection = evaluateSelection, anchored = item => Object.hasOwn(item, 'anchor');
  const anchorOf = item => {
    try { return typeof item.anchor === 'string' ? JSON.parse(item.anchor) : item.anchor; } catch { return null; }
  };
  const {native, locate, invalidate, wrap, unwrap} = CitePage;
  const ranges = new Map();
  let marks = [], queued = false, hit = '';
  const names = ['prh-comment', 'prh-cut', 'prh-pending'];
  const narrow = matchMedia('(max-width:900px)');
  function paintNative() {
    if (!native) return;
    if (narrow.matches && BODY.classList.contains('sheet-open')) {
      names.forEach(name => CSS.highlights.delete(name));
      return;
    }
    const [comments, cuts, pending] = names.map(() => new Highlight());
    for (const {item, range} of ranges.values()) {
      (item._cut ? cuts : comments).add(range);
      if (item._sync) pending.add(range);
    }
    [comments, cuts, pending].forEach((mark, i) => {
      if (mark.size) CSS.highlights.set(names[i], mark);
      else CSS.highlights.delete(names[i]);
    });
  }
  if (native) {
    new MutationObserver(paintNative).observe(BODY, {attributeFilter: ['class']});
    narrow.addEventListener('change', paintNative);
  }
  function repaint() {
    queued = false;
    unwrap(marks);
    marks = [];
    ranges.clear();
    for (const item of notes) {
      if (!anchored(item)) continue;
      const found = locate(anchorOf(item));
      if (!found) continue;
      if (native) ranges.set(item.id, {...found, item});
      else marks.push(...wrap(found.range, () => {
        const span = el('span', 'anno ' + (item._cut ? 'anno-cut' : 'anno-fb'));
        Object.assign(span.dataset, {annoId: item.id, annoKind: item._cut ? 'Removed/Cut' : 'Feedback',
          annoNote: (item._cut ? item.reason : item.text) || ''}, item._sync && {sync: item._sync});
        return span;
      }));
    }
    paintNative();
  }
  function rebuild() {
    invalidate();
    if (!queued) { queued = true; queueMicrotask(repaint); }
  }
  // A note with no anchor saved before #86 holds offsets in main's text, whose rows had
  // main's cells: read it there first, then move it to the row's text now (null: not shown)
  const flat = item => {
    const c = item.srckey && one('[data-srckey="' + CSS.escape(item.srckey) + '"]'), q = (item._cut ? item.text : item.selection) || '';
    const rows = c ? [...c.querySelectorAll('tr > template[data-v1]')] : [], txt = c && textOf(c);
    let old = '', last = 0, gs = item.gstart, ge = item.gend, shift = 0;
    if (!rows.length) return item;
    const parts = rows.map(t => {
      const tr = t.parentElement, ns = offsetOf(c, tr, 0), ne = ns + tr.textContent.length;
      old += txt.slice(last, ns);
      last = ne;
      return [old.length, (old += t.content.textContent).length, ns, ne, tr.textContent];
    });
    old += txt.slice(last);
    if (gs == null || old.substring(gs, ge) !== q) {
      // saved as shown now, or edited since
      if (gs != null && txt.substring(gs, ge) === q) return item;
      ge = (gs = q ? old.indexOf(q) : -1) + q.length;
    }
    if (gs < 0) return item;
    for (const [os, oe, ns, ne, now] of parts) {
      const i = now.indexOf(q);
      if (gs < oe && ge > os) return os <= gs && ge <= oe && i >= 0 && now.indexOf(q, i + 1) < 0 ? {...item, gstart: ns + i, gend: ns + i + q.length} : null;
      if (oe <= gs) shift = ne - oe;
    }
    return {...item, gstart: gs + shift, gend: ge + shift};
  };
  highlight = item => {
    const at = !anchored(item) && flat(item);
    if (at) legacyHighlight(at);
    rebuild();
  };
  forget = id => { legacyForget(id); rebuild(); };
  render = () => { legacyRender(); paintNative(); };
  buildItem = item => {
    const row = legacyItem(item);
    if (anchored(item) && !locate(anchorOf(item))) row.append(el('div', 'anno-why', 'Text changed'));
    return row;
  };
  // hub.js may have painted them in the text now, if the notes came first
  if (one('tr > template[data-v1]')) for (const item of notes) if (!anchored(item)) { unwrap([...spans(item.id)]); highlight(item); }
  if (notes.some(anchored)) { rebuild(); render(); }
  CitePage.afterSpanPulse(rebuild);
  tip = e => {
    const root = e.target.closest?.('[data-cite]');
    const at = [...ranges.values()].filter(x => x.root === root && [...x.range.getClientRects()].some(r =>
      e.clientX >= r.left && e.clientX <= r.right && e.clientY >= r.top && e.clientY <= r.bottom));
    if (!at.length) {
      if (hit) { hit = ''; tipFor = null; }
      return legacyTip(e);
    }
    const signature = at.map(x => x.item.id).join();
    if (hit === signature && tipFor === e.target) return;
    hit = signature;
    tipFor = e.target;
    const rows = new Map();
    for (let node = e.target.closest('.anno'); node; node = node.parentElement.closest('.anno')) {
      rows.set(node.dataset.annoId, [node.dataset.annoKind, node.dataset.annoNote]);
    }
    for (const {item} of at) rows.set(item.id, [item._cut ? 'Removed/Cut' : 'Feedback', item._cut ? item.reason : item.text]);
    TIP.replaceChildren(...[...rows.values()].map(([kind, note]) => {
      const row = el('div', 'anno-tip-row');
      row.append(el('span', 'anno-tip-kind', kind), el('span', 'anno-tip-note', note || '(no note)'));
      return row;
    }));
    TIP.hidden = false;
    under(TIP, {left: e.clientX, bottom: e.clientY}, 6);
  };
  if (native) on('mousemove', tip);

  evaluateSelection = target => {
    const before = snap;
    legacySelection(target);
    if (snap && before !== snap) {
      const anchor = CitePage.selectedAnchor();
      if (anchor) snap.anchor = anchor;
    }
  };
  annoWire = item => anchored(item) ? {anchor: JSON.stringify(anchorOf(item))} : {};
  annoSettled = (item, reply) => {
    if (!anchored(item) && !anchored(reply)) return;
    if (anchored(reply)) {
      if (!anchored(item)) unwrap([...spans(item.id)]);
      item.anchor = reply.anchor;
    } else {
      delete item.anchor;
      unwrap([...spans(item.id)]);
    }
    highlight(item);
  };
  restorePopup = d => {
    const old = d.s;
    let range;
    if (anchored(old)) {
      const found = locate(anchorOf(old));
      if (!found) return;
      CitePage.reveal(found);
      range = found.range;
    } else {
      const root = one('[data-srckey="' + CSS.escape(old.srckey) + '"]');
      if (!root) return;
      const txt = textOf(root), len = old.text.length;
      const a = txt.substr(old.gstart, len) === old.text ? old.gstart : txt.indexOf(old.text);
      if (a < 0 || !len) return;
      const at = n => {
        const w = doc.createTreeWalker(root, NodeFilter.SHOW_TEXT);
        let node;
        while ((node = w.nextNode()).length < n) n -= node.length;
        return [node, n];
      };
      range = doc.createRange();
      range.setStart(...at(a));
      range.setEnd(...at(a + len));
      CitePage.reveal({root, range});
    }
    const source = container(range.commonAncestorContainer);
    if (!source) return;
    const start = offsetOf(source, range.startContainer, range.startOffset);
    const end = offsetOf(source, range.endContainer, range.endOffset);
    const selection = getSelection();
    selection.removeAllRanges();
    selection.addRange(range);
    return {...old, srckey: source.dataset.srckey, gstart: start, gend: end, text: textOf(source).slice(start, end)};
  };
})();
