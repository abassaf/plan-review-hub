/* Citation anchors: pure text functions, shared by hub.js and scripts/test_anchors.js.
   An anchor is a text-quote selector on one document's rendered text, whitespace-normalised:
   {v: 1, doc, section, exact, prefix, suffix, start, end}. */
(A => {
  const CTX = 32, MAX = 8000;
  // whitespace runs become one space; map[i] is where character i starts in the raw text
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
  // the anchor for raw[s..e], trimmed of whitespace, or null
  A.capture = (raw, s, e) => {
    const {text, map} = A.norm(raw);
    let a = at(map, s), b = at(map, e);
    while (a < b && text[a] === ' ') a++;
    while (b > a && text[b - 1] === ' ') b--;
    if (a === b) return null;
    b = Math.min(b, a + MAX);
    return {exact: text.slice(a, b), prefix: text.slice(Math.max(0, a - CTX), a), suffix: text.slice(b, b + CTX), start: a, end: b};
  };
  // raw [start, end] of the anchored text, or null: never a guess between two places
  A.resolve = (raw, anchor) => {
    const {text, map} = A.norm(raw), {exact, prefix = '', suffix = ''} = anchor || {};
    if (!exact) return null;
    const hit = i => [map[i], map[i + exact.length - 1] + 1];
    const fits = i => text.substring(i - prefix.length, i) === prefix && text.startsWith(suffix, i + exact.length);
    // 1. the saved offsets, while the quote and its context are still there
    if (anchor.start >= 0 && text.startsWith(exact, anchor.start) && fits(anchor.start)) return hit(anchor.start);
    const all = [];
    for (let i = text.indexOf(exact); i >= 0; i = text.indexOf(exact, i + 1)) all.push(i);
    // 2. the one place with the same context, 3. the one place at all
    const same = all.filter(fits);
    return same.length === 1 ? hit(same[0]) : all.length === 1 ? hit(all[0]) : null;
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
  // notes text as strings and {id, label} citation tokens
  A.split = text => {
    const out = [], re = /\[((?:\\.|[^\\[\]\n])*)\]\(#cite=(c\d+)\)/g;
    let last = 0;
    for (let m; (m = re.exec(text));) {
      out.push(text.slice(last, m.index), {id: m[2], label: m[1].replace(/\\(.)/g, '$1')});
      last = re.lastIndex;
    }
    out.push(text.slice(last));
    return out.filter(x => x !== '');
  };
  A.short = (s, n) => s.length > n ? s.slice(0, n - 1).trimEnd() + '…' : s;
})(typeof module === 'object' ? module.exports : (window.Anchors = {}));
