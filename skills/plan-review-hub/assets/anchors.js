/* Citation anchors: pure functions shared by hub.js and scripts/test_anchors.js. An anchor is a
   text-quote selector {v: 1, doc, section, exact, prefix, suffix, start, end, unique} on one
   document's whitespace-normalised text; offsets count UTF-16 code units, as the DOM does. */
(A => {
  const CTX = 32, MAX = 8000;
  // whitespace runs become one space; map[i]: where character i is in raw
  A.norm = raw => {
    let text = '';
    const map = [];
    for (let i = 0; i < raw.length; i++) {
      const ws = /\s/.test(raw[i]);
      if (ws && text.endsWith(' ')) continue;
      text += ws ? ' ' : raw[i];
      map.push(i);
    }
    map.push(raw.length);
    return {text, map};
  };
  // the first normalised character at or after raw offset r
  const at = (map, r) => { let i = 0; while (map[i] < r) i++; return i; };
  // i, moved off the middle of a surrogate pair
  const whole = (t, i, up) => /[\ud800-\udbff]/.test(t[i - 1]) && /[\udc00-\udfff]/.test(t[i]) ? i + (up ? 1 : -1) : i;
  // the anchor for raw[s..e], trimmed of whitespace, or null; unique: the quote occurs once
  A.capture = (raw, s, e) => {
    const {text, map} = A.norm(raw);
    let a = at(map, s), b = at(map, e);
    while (a < b && text[a] === ' ') a++;
    while (b > a && text[b - 1] === ' ') b--;
    if (a === b) return null;
    b = whole(text, Math.min(b, a + MAX));
    const exact = text.slice(a, b);
    return {exact, prefix: text.slice(whole(text, Math.max(0, a - CTX), 1), a), suffix: text.slice(b, whole(text, b + CTX)),
            start: a, end: b, unique: text.indexOf(exact) === text.lastIndexOf(exact)};
  };
  const LIM = {doc: 1000, section: 2000, exact: 8000, prefix: 32, suffix: 32};
  // a well-formed anchor, as the hub stores it
  A.valid = a => !!a && a.v === 1 && Object.keys(LIM).every(k => typeof a[k] == 'string' && a[k].length <= LIM[k])
    && !!a.doc && !!a.exact && Number.isInteger(a.start) && Number.isInteger(a.end) && a.start >= 0 && a.start < a.end
    && a.end <= 1e8 && (a.unique == null || typeof a.unique == 'boolean');
  // raw [start, end] of the anchored text, or null: never a guess between two places
  A.resolve = (raw, anchor) => {
    if (!A.valid(anchor)) return null;
    const {text, map} = A.norm(raw), {exact, prefix, suffix, start} = anchor;
    const hit = i => [map[i], map[i + exact.length - 1] + 1];
    const fits = i => text.substring(i - prefix.length, i) === prefix && text.startsWith(suffix, i + exact.length);
    // 1. the saved offsets, while the quote and its context are still there
    if (text.startsWith(exact, start) && fits(start)) return hit(start);
    const all = [];
    for (let i = text.indexOf(exact); i >= 0; i = text.indexOf(exact, i + 1)) all.push(i);
    // 2. the one place with the same context, 3. the one place at all, if it was unique when cited
    const same = all.filter(fits);
    return same.length === 1 ? hit(same[0]) : all.length === 1 && anchor.unique === true ? hit(all[0]) : null;
  };
  // an older note, saved with no anchor: its offsets while they hold its quote, else its first place
  A.legacy = (text, quote, s, e) => {
    if (s == null || e == null || text.substring(s, e) !== quote) s = quote ? text.indexOf(quote) : -1, e = s + quote.length;
    return s >= 0 && e > s ? [s, e] : null;
  };
  // the heading path at raw offset pos; heads are [{level, slug, text, pos}] in document order
  A.section = (heads, pos) => {
    const path = [];
    for (const h of heads) {
      if (h.pos > pos) break;
      while (path.length && path[path.length - 1].level >= h.level) path.pop();
      path.push(h);
    }
    return {section: path.map(h => h.slug).join('/'), names: path.map(h => h.text)};
  };
  // a chip in a notes field is stored as this markdown link
  const esc = s => s.replace(/\s+/g, ' ').replace(/[\\[\]]/g, '\\$&');
  A.token = (id, label) => '[' + esc(label) + '](#cite=' + id + ')';
  // its label and quote, so the token reads on its own
  A.cited = (id, c) => A.token(id, c.label + ': “' + A.short(c.anchor.exact, 280) + '”');
  // notes text as strings and {id, label} citation tokens
  A.split = text => {
    const out = [], re = /\[((?:\\.|[^\\[\]\n])*)\]\(#cite=(c[0-9]{1,6})\)/g;
    let last = 0;
    for (let m; (m = re.exec(text));) {
      out.push(text.slice(last, m.index), {id: m[2], label: m[1].replace(/\\(.)/g, '$1')});
      last = re.lastIndex;
    }
    out.push(text.slice(last));
    return out.filter(x => x !== '');
  };
  A.short = (s, n) => s.length > n ? s.slice(0, n - 1).trimEnd() + '…' : s;
  // a notes editor's text, tok(id) for each chip: a <br> or a block starts a line, and a
  // last <br> only holds its line open (browsers differ in which they insert)
  A.text = (node, tok) => {
    let s = '', block = false;
    const kids = [...node.childNodes];
    kids.forEach((n, i) => {
      const b = /^(DIV|P)$/.test(n.nodeName);
      if (i && (b || block)) s += '\n';
      block = b;
      s += n.nodeType === 3 ? n.nodeValue : n.dataset?.cite ? tok(n.dataset.cite)
        : n.nodeName === 'BR' ? (i < kids.length - 1 ? '\n' : '') : A.text(n, tok);
    });
    return s.replace(/\u00a0/g, ' ');
  };
  // {cite: id} for #cite=cN, {anchor} for #q=<anchor JSON>, {} for a broken one, else null
  A.hash = h => {
    const m = /^#(cite|q)=([^]*)/.exec(h);
    if (!m) return null;
    if (m[1] === 'cite') return /^c[0-9]{1,6}$/.test(m[2]) ? {cite: m[2]} : {};
    try {
      const a = m[2].length <= 1e5 && JSON.parse(decodeURIComponent(m[2]));
      return A.valid(a) ? {anchor: a} : {};
    } catch { return {}; }
  };
  // a root's text, sep: with a break around each block, so a table cell or list item reads
  // apart from the next, as a browser copies it; list: [start, text node]
  const BLOCK = /^(BLOCKQUOTE|BR|D[DLT]|DIV|FIG\w+|H[1-6R]|LI|[OU]L|P|PRE|SUMMARY|T(ABLE|BODY|[DHR]|FOOT|HEAD))$/;
  A.index = (root, sep) => {
    let raw = '';
    const list = [], span = new Map(), walk = n => {
      const s = raw.length;
      if (n.nodeType === 3) list.push([s, n]), raw += n.nodeValue;
      else for (const c of n.childNodes) {
        const b = sep && c.nodeType === 1 && BLOCK.test(c.nodeName);
        raw += b ? '\n' : '';
        walk(c);
        raw += b ? '\n' : '';
      }
      span.set(n, [s, raw.length]);
    };
    walk(root);
    return {raw, list, span};
  };
  // the index offset of a DOM boundary point (node, off)
  A.pos = ({span}, node, off) => {
    const [s, e] = span.get(node) || [0, 0];
    return node.nodeType === 3 ? s + off : off < node.childNodes.length ? (span.get(node.childNodes[off]) || [e])[0] : e;
  };
  // [text node, from, to] for each node in [s, e)
  A.segs = ({list}, s, e) => list.flatMap(([at, n]) => {
    const a = Math.max(s, at), b = Math.min(e, at + n.nodeValue.length);
    return b > a ? [[n, a - at, b - at]] : [];
  });
})(typeof module === 'object' ? module.exports : (window.Anchors = {}));

// For hub.js on note-taking pages, which alone load this file: they use its names; never run in Node
function notice(a, id, label) {
  toast(0, el('strong', '', a ? '⚠ Text changed since it was cited' : 'This link names no passage here'),
    ...a ? [el('small', '', (id ? '[' + id + '] · ' : '') + (label || a.doc)), el('blockquote', '', '“' + a.exact + '”'),
            el('small', '', 'Nothing is highlighted: the hub never guesses.')] : []);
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
