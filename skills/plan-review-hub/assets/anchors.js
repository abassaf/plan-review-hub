/* Text quote anchors. See references/cite-design.md for the v1 contract. */
const Anchors = (() => {
  const MAX = 8000, CLIP = 32;
  const whitespace = /[\u0009-\u000d \u0085\u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]+/g;
  const parts = new RegExp('[^' + whitespace.source.slice(1, -2) + ']+', 'g');
  const normalise = s => s.replace(whitespace, ' ').replace(/^ | $/g, '');
  const canonical = s => s.replace(whitespace, ' ') === s;
  const scalar = s => !/[\ud800-\udfff]/u.test(s);
  const boundary = (s, i) => !(s.charCodeAt(i - 1) >> 10 === 54 && s.charCodeAt(i) >> 10 === 55);
  const short = (s, n) => s.length <= n ? s : s.slice(0, n - (boundary(s, n - 1) ? 1 : 2)) + '…';
  const obj = o => o && typeof o === 'object' && !Array.isArray(o);
  const fields = (o, names) => obj(o) && Object.keys(o).length === names.length && names.every(n => Object.hasOwn(o, n));
  const whole = (re, s) => typeof s === 'string' && s.match(re)?.[0] === s;
  const id = s => whole(/^c[1-9][0-9]{0,5}/, s);
  const string = (s, n) => typeof s === 'string' && s.length <= n && scalar(s);
  const text = (s, n) => string(s, n) && canonical(s);
  const rev = s => {
    let h = 0xcbf29ce484222325n;
    for (let i = 0; i < s.length; i++) h = BigInt.asUintN(64, (h ^ BigInt(s.charCodeAt(i))) * 0x100000001b3n);
    return s.length + ':' + h.toString(16).padStart(16, '0');
  };
  const valid = a => {
    if (!fields(a, ['v', 'doc', 'rev', 'section', 'start', 'end', 'exact', 'prefix', 'suffix', 'apart'])) return false;
    const n = typeof a.rev === 'string' && Number(a.rev.split(':', 1)[0]);
    return (a.v === 1 || a.v === 2) && typeof a.apart === 'boolean' && string(a.doc, 4096) &&
      /^(md|diff|audit|research):/.test(a.doc) && a.doc.indexOf(':') < a.doc.length - 1 &&
      whole(/^[1-9][0-9]{0,8}:[0-9a-f]{16}/, a.rev) && n <= 100000000 &&
      Number.isInteger(a.start) && Number.isInteger(a.end) && 0 <= a.start && a.start < a.end && a.end <= n &&
      text(a.exact, MAX) && a.exact.length === a.end - a.start && normalise(a.exact) === a.exact &&
      text(a.section, 256) && normalise(a.section) === a.section &&
      text(a.prefix, CLIP) && a.prefix.length <= a.start &&
      text(a.suffix, CLIP) && a.suffix.length <= n - a.end;
  };
  function* matches(s, q) {
    for (let i = s.indexOf(q); q && i >= 0; i = s.indexOf(q, i + 1)) {
      if (boundary(s, i) && boundary(s, i + q.length)) yield i;
    }
  }
  function clips(s, start, end) {
    const a = Math.max(0, start - CLIP), b = Math.min(s.length, end + CLIP);
    return [s.slice(a + !boundary(s, a), start), s.slice(end, b - !boundary(s, b))];
  }
  function capture(doc, s, start, end, section, revision = rev(s), v = 1) {
    if (end - start > MAX || !boundary(s, start) || !boundary(s, end)) return null;
    const exact = s.slice(start, end), [prefix, suffix] = clips(s, start, end);
    const a = {v, doc, rev: revision, section: short(normalise(section), 256), start, end, exact, prefix, suffix, apart: true};
    if (!valid(a)) return null;
    for (const i of matches(s, exact)) {
      if (i === start) continue;
      const [p, t] = clips(s, i, i + exact.length);
      if (p === prefix || t === suffix) { a.apart = false; break; }
    }
    return a;
  }
  function resolve(s, a, revision = rev(s)) {
    if (!valid(a)) return null;
    const {start, end, exact, prefix, suffix} = a;
    if (revision === a.rev) {
      const [p, t] = clips(s, start, end);
      return s.slice(start, end) === exact && boundary(s, start) && boundary(s, end) && p === prefix && t === suffix ? [start, end] : null;
    }
    if (!a.apart) return null;
    let found = -1;
    for (const i of matches(s, exact)) {
      const [p, t] = clips(s, i, i + exact.length), left = p === prefix, right = t === suffix;
      if (left !== right || left && found >= 0) return null;
      if (left) found = i;
    }
    return found < 0 ? null : [found, found + exact.length];
  }
  function* tokens(s) {
    const pattern = /\[((?:\\[\[\]\\]|[^\[\]\\\r\n\u2028\u2029])+)\]\(#cite=(c[1-9][0-9]{0,5})\)/g;
    for (const m of s.matchAll(pattern)) {
      if (scalar(m[1])) yield {id: m[2], at: m.index, end: m.index + m[0].length};
    }
  }
  const token = (id, label, quote) =>
    '[' + (label + ' · “' + short(quote, 280) + '”').replace(/[\[\]\\]/g, '\\$&') + '](#cite=' + id + ')';
  return {MAX, parts, normalise, scalar, short, obj, fields, string, text, id, rev, valid, matches, capture, resolve, tokens, token};
})();
if (typeof module !== 'undefined') module.exports = Anchors;

const CitePage = typeof document !== 'undefined' && (() => {
  const roots = new Map(), indexes = [new WeakMap(), new WeakMap()];
  for (const root of all('.rf [data-srckey]')) root.dataset.cite = 'diff:' + root.dataset.srckey;
  for (const root of all('[data-cite]')) {
    const key = root.dataset.cite;
    roots.set(key, roots.has(key) ? null : root);
  }
  const block = 'h1,h2,h3,h4,h5,h6,p,li,blockquote,pre,td,th,tr,br,hr,.cl,.li,.tr,.tr>span,.rs>div';
  // v1: a table row whose words GFM cells changed (#86) is read in main's cells, from its template
  function index(root, v1 = 0) {
    if (indexes[v1].has(root)) return indexes[v1].get(root);
    const runs = [], chunks = [], rows = [];
    let length = 0, gap = false;
    function words(node) {
      const raw = node.data;
      for (const m of raw.matchAll(Anchors.parts)) {
        const word = m[0], offset = m.index;
        if (offset) gap ||= Anchors.normalise(raw[offset - 1]) === '';
        if (length && gap) { chunks.push(' '); length++; }
        runs.push({node, offset, start: length, end: length + word.length});
        chunks.push(word);
        length += word.length;
        gap = false;
      }
      if (raw && Anchors.normalise(raw[raw.length - 1]) === '') gap = true;
    }
    function visit(node) {
      if (node.nodeType === 3) return words(node);
      if (node.nodeType !== 1) return;
      const separate = node.matches(block), last = node.lastElementChild, s = length;
      const was = last?.matches('template[data-v1]') && last.content;
      if (separate) gap = true;
      for (const child of (v1 && was || node).childNodes) visit(child);
      if (was) rows.push({node, s, e: length});
      if (separate) gap = true;
    }
    visit(root);
    const text = chunks.join(''), idx = {text, rev: Anchors.rev(text), runs, rows};
    indexes[v1].set(root, idx);
    return idx;
  }
  function* slices(range) {
    const top = range.commonAncestorContainer;
    const walker = doc.createTreeWalker(top, NodeFilter.SHOW_TEXT);
    for (let node = top.nodeType === 3 ? top : walker.nextNode(); node; node = walker.nextNode()) {
      if (!range.intersectsNode(node)) continue;
      const from = node === range.startContainer ? range.startOffset : 0;
      const to = node === range.endContainer ? range.endOffset : node.length;
      if (to > from) yield [node, from, to];
    }
  }
  function section(root, node) {
    const path = [];
    for (const head of root.querySelectorAll('h1,h2,h3,h4,h5,h6')) {
      if (!(head.compareDocumentPosition(node) & Node.DOCUMENT_POSITION_FOLLOWING)) break;
      const level = +head.tagName[1];
      while (path.length && path.at(-1)[0] >= level) path.pop();
      path.push([level, head.textContent]);
    }
    return path.map(([, s]) => s).join(' › ');
  }
  function capture(range) {
    let root, invalid = false;
    const selected = new Map();
    for (const [node, from, to] of slices(range)) {
      if (!Anchors.normalise(node.data.slice(from, to))) continue;
      const parent = node.parentElement, owner = parent.closest('[data-cite]');
      const closed = parent.closest('details:not([open])');
      if (closed && !owner?.matches('.rs') && !closed.querySelector(':scope > summary')?.contains(node)) continue;
      const summary = !owner && parent.closest('summary');
      if (summary && getComputedStyle(summary).userSelect === 'none') continue;
      if (!owner || root && root !== owner) { invalid = true; break; }
      root = owner;
      selected.set(node, [from, to]);
    }
    if (invalid || !root || roots.get(root.dataset.cite) !== root) return {};
    if (root.matches('.rs')) {
      for (const node of selected.keys()) {
        const r = doc.createRange();
        r.selectNodeContents(node);
        if (!r.getClientRects().length) return {};
      }
    }
    const {runs, text, rev, rows} = index(root);
    let first, last, start, end;
    for (const run of runs) {
      const bounds = selected.get(run.node);
      if (!bounds) continue;
      const from = Math.max(run.offset, bounds[0]), to = Math.min(run.offset + run.end - run.start, bounds[1]);
      if (to <= from) continue;
      if (!first) { first = run.node; start = run.start + from - run.offset; }
      last = run.node;
      end = run.start + to - run.offset;
    }
    if (!first) return {};
    // A browser can end a paragraph selection at the following element,
    // outside the legacy container, without selecting any of its characters.
    const clipped = doc.createRange();
    clipped.setStart(first, selected.get(first)[0]);
    clipped.setEnd(last, selected.get(last)[1]);
    if (end - start > Anchors.MAX) return {long: true, clipped};
    const anchor = Anchors.capture(root.dataset.cite, text, start, end, section(root, first), rev, rows.length ? 2 : 1);
    const rootName = root.dataset.srclabel || root.parentElement.querySelector(':scope > summary')?.textContent || root.dataset.cite;
    return {anchor, clipped, label: Anchors.short(Anchors.normalise([rootName, anchor?.section].filter(Boolean).join(' › ')), 320)};
  }
  function locate(anchor) {
    if (!Anchors.valid(anchor)) return null;
    const root = roots.get(anchor.doc);
    if (!root) return null;
    const now = index(root), was = anchor.v < 2 && now.rows.length ? index(root, 1) : now;
    let hit = Anchors.resolve(was.text, anchor, was.rev), {runs} = was;
    const row = hit && was !== now && was.rows.find(r => hit[0] < r.e && hit[1] > r.s);
    if (row) {
      // main's cells are not on the page: the quote must be in that row now, once
      const to = now.rows.find(r => r.node === row.node), at = [...Anchors.matches(now.text.slice(to.s, to.e), anchor.exact)];
      hit = row.s <= hit[0] && hit[1] <= row.e && at.length === 1 && [to.s + at[0], to.s + at[0] + anchor.exact.length];
      runs = now.runs;
    }
    if (!hit) return null;
    const [start, end] = hit;
    const left = runs.find(x => x.end > start), right = runs.find(x => x.end >= end);
    const range = doc.createRange();
    range.setStart(left.node, left.offset + start - left.start);
    range.setEnd(right.node, right.offset + end - right.start);
    return {root, range};
  }
  function invalidate() {
    for (const root of roots.values()) if (root) indexes.forEach(m => m.delete(root));
  }
  new MutationObserver(invalidate).observe(byId('main'), {childList: true, subtree: true, characterData: true});

  function wrap(range, span) {
    const marked = [];
    for (const [node, from, to] of [...slices(range)].reverse()) {
      const r = doc.createRange(), mark = span();
      r.setStart(node, from);
      r.setEnd(node, to);
      r.surroundContents(mark);
      marked.push(mark);
    }
    invalidate();
    return marked;
  }
  function unwrap(marked) {
    for (const mark of marked) {
      const parent = mark.parentNode;
      if (!parent) continue;
      mark.replaceWith(...mark.childNodes);
      parent.normalize();
    }
    if (marked.length) invalidate();
  }
  const native = CSS.highlights && typeof Highlight === 'function';
  let timer, fade, afterPulse, pulse = [];
  function clearPulse() {
    clearTimeout(timer);
    clearTimeout(fade);
    if (native) {
      CSS.highlights.delete('prh-cite');
      CSS.highlights.delete('prh-cite-fade');
    }
    if (pulse.length) { unwrap(pulse); afterPulse?.(); }
    pulse = [];
  }
  function reveal({root, range}) {
    if (root.matches('.rs')) {
      const side = root.closest('.rv')?.querySelector(root.matches('.rb') ? 'input.vb' : 'input.va');
      if (side) side.checked = true;
    }
    for (let node = root; node; node = node.parentElement.closest('details')) {
      if (node.matches('details')) node.open = true;
    }
    for (const fold of root.querySelectorAll('details')) if (range.intersectsNode(fold)) fold.open = true;
  }
  function jump(anchor, detail = anchor?.exact) {
    clearPulse();
    const match = locate(anchor);
    if (!match) {
      message('Text changed', detail);
      return false;
    }
    hidePop();
    sheet('');
    reveal(match);
    const {range} = match;
    const rect = range.getClientRects()[0];
    if (rect) scrollBy(0, rect.top - 120);
    if (native) CSS.highlights.set('prh-cite', new Highlight(range));
    else { pulse = wrap(range, () => el('span', 'cite-pulse')); afterPulse?.(); }
    if (!matchMedia('(prefers-reduced-motion: reduce)').matches) fade = setTimeout(() => {
      if (native) {
        CSS.highlights.set('prh-cite-fade', CSS.highlights.get('prh-cite'));
        CSS.highlights.delete('prh-cite');
      } else for (const span of pulse) span.classList.add('cite-pulse-fade');
    }, 2600);
    timer = setTimeout(clearPulse, 3200);
    return true;
  }
  let card, pause;
  function message(text, detail) {
    const stack = one('.toasts');
    if (!card) {
      card = el('div', 'popover toast cite-notice');
      card.role = 'status';
      (stack || BODY.appendChild(el('div', 'toasts'))).append(card);
    }
    card.replaceChildren(el('span', '', text), typeof detail === 'string' ? el('small', '', detail) : detail || '');
    card.hidden = false;
    clearTimeout(pause);
    if (!detail || typeof detail === 'string') pause = setTimeout(() => card.hidden = true, 4500);
    return card;
  }

  const tools = el('div', 'cite-toolbar');
  tools.setAttribute('role', 'toolbar');
  tools.setAttribute('aria-label', 'Selection actions');
  const comment = btn('Comment', 'btn btn-sm btn-ghost', () => openComment(true));
  const cut = btn('Cut', 'btn btn-sm btn-ghost cite-cut', () => RM.click());
  cut.hidden = RM.hidden;
  let candidate = {}, keyboard = false, insert, openedY;
  const cite = btn('Cite', 'btn btn-sm btn-ghost', e => withAnchor(data => insert?.(data, e.detail === 0)));
  cite.hidden = !form;
  tools.append(comment, cite, cut);
  POP.prepend(tools);
  FB.textContent = 'Save comment';
  function openComment(focus) {
    POP.classList.add('cite-commenting');
    comment.setAttribute('aria-expanded', 'true');
    if (focus) COMMENT.focus();
  }
  function withAnchor(action) {
    if (candidate.anchor && action) action(candidate);
    else message(candidate.long ? 'Select 8,000 characters or fewer' : 'Select text in one document');
  }
  const evaluate = evaluateSelection;
  evaluateSelection = target => {
    if (target && (POP.contains(target) || target.closest?.('.toasts'))) return;
    if (doc.activeElement?.closest?.('#keep-pop, #cut-tray')) return;
    const selection = getSelection();
    if (!selection?.rangeCount || selection.isCollapsed) return hidePop();
    const range = selection.getRangeAt(0), found = capture(range);
    const before = snap;
    evaluate(target, container(range.commonAncestorContainer) ? null : found.clipped);
    if (!snap || snap === before) return;
    POP.classList.remove('cite-commenting');
    comment.setAttribute('aria-expanded', 'false');
    candidate = found;
    openedY = scrollY;
    if (POP.style.top) {
      const visible = [...(found.clipped || range).getClientRects()].filter(r => r.bottom > 0 && r.top < innerHeight).at(-1);
      if (visible) under(POP, {left: visible.left, bottom: Math.min(visible.bottom, innerHeight - POP.offsetHeight - 16)}, 8);
    }
  };
  on('keydown', e => {
    if (e.key === 'Escape') clearPulse();
    if (POP.hidden || !snap || e.defaultPrevented) return;
    const buttons = [...tools.querySelectorAll('button:not([hidden])')], at = buttons.indexOf(doc.activeElement);
    if (e.key === 'Tab' && !e.shiftKey && at < 0 && !POP.contains(e.target)) {
      e.preventDefault();
      buttons[0].focus();
    } else if (at >= 0 && ['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(e.key)) {
      e.preventDefault();
      const next = e.key === 'Home' ? 0 : e.key === 'End' ? buttons.length - 1 :
        (at + buttons.length + (e.key === 'ArrowLeft' ? -1 : 1)) % buttons.length;
      buttons[next].focus();
    }
  });
  on('keydown', e => { keyboard = /^(Arrow|Home|End|Page)/.test(e.key) && !POP.contains(e.target); }, true);
  on('pointerdown', () => { keyboard = false; clearPulse(); });
  on('selectionchange', () => {
    if (keyboard && getSelection()?.isCollapsed && !POP.hidden) evaluateSelection();
  });
  on('focusout', e => {
    if (POP.contains(e.target) && e.relatedTarget && !POP.contains(e.relatedTarget) && !COMMENT.value) hidePop();
  });
  addEventListener('scroll', () => {
    if (!POP.hidden && !POP.matches('.cite-commenting,:focus-within') && scrollY !== openedY) hidePop();
  }, {passive: true});
  on('wheel', clearPulse, {passive: true});
  on('touchmove', clearPulse, {passive: true});
  return {capture, locate, invalidate, wrap, unwrap, native, jump, reveal, message, openComment,
    tools, withAnchor, setInsert: fn => { insert = fn; }, selectedAnchor: () => candidate.anchor,
    afterSpanPulse: fn => { afterPulse = fn; }};
})();
