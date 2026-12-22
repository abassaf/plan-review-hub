const assert = require('node:assert/strict');
const test = require('node:test');
const A = require('../assets/anchors.js');

const key = 'md:proposal.md';
const take = (s, q, nth = 0) => {
  const start = [...A.matches(s, q)][nth];
  return A.capture(key, s, start, start + q.length, '');
};

test('a remaining list item cannot inherit the deleted first item’s context', () => {
  const intro = 'Intro line that ends here.';
  const item = 'Confirm the rollback plan with the on-call engineer';
  const s = [intro, item, item, item].join(' ');
  const q = 'rollback plan', a = take(s, q);
  assert.equal(a.apart, false);
  assert.deepEqual(A.resolve(s, a), [a.start, a.end]);
  assert.equal(A.resolve([intro, item, item].join(' '), a), null);
});

test('distinct clips on both sides permit relocation and block reused offsets', () => {
  const first = 'a'.repeat(40) + 'quote' + 'b'.repeat(40);
  const second = 'c'.repeat(40) + 'quote' + 'd'.repeat(40);
  const s = first + ' ' + second;
  const a = take(s, 'quote');
  assert.equal(a.apart, true);
  assert.deepEqual(A.resolve('extra ' + s, a), [a.start + 6, a.end + 6]);
  assert.equal(A.resolve(second, a), null);
  assert.equal(A.resolve(s + ' ' + first, a), null);
  assert.equal(A.resolve(s + ' ' + 'a'.repeat(40) + 'quote' + 'z'.repeat(40), a), null);
});

test('anchor contract enforces UTF-16, clipped headings and the full limit', () => {
  const s = '前'.repeat(31) + '😀' + 'quote' + ' after';
  const a = A.capture(key, s, 33, 38, '字'.repeat(2001));
  assert.equal(a.section, '字'.repeat(255) + '…');
  assert.equal(a.prefix.length, 32);
  assert.ok(A.valid(a));
  assert.equal(A.valid({...a, exact: '\ud800uote'}), false);
  assert.ok(take('a'.repeat(8000), 'a'.repeat(8000)));
  assert.equal(take('a'.repeat(8001), 'a'.repeat(8001)), null);
  assert.equal(A.normalise('\u0085a\u001c\ufeff\u200b\u0085'), 'a\u001c\ufeff\u200b');
});

test('clips and a clipped heading never split a surrogate pair', () => {
  const a = A.capture(key, '😀'.repeat(20) + 'aquoteb' + '😀'.repeat(20), 41, 46, '😀'.repeat(200));
  assert.deepEqual([a.prefix, a.suffix], ['😀'.repeat(15) + 'a', 'b' + '😀'.repeat(15)]);
  assert.equal(a.section, '😀'.repeat(127) + '…');
});

test('a token offset counts astral characters and lone surrogates in plain notes', () => {
  const text = '😀\ud800[label\\[a\\]](#cite=c1)';
  assert.deepEqual([...A.tokens(text)].map(x => [x.id, x.at]), [['c1', 3]]);
  for (const sep of ['\r', '\u2028', '\u2029']) assert.equal([...A.tokens('[x' + sep + '](#cite=c1)')].length, 0);
});

test('shared anchor and token contract', () => {
  const fixture = require('./testdata/anchor_cases.json');
  for (const {name, valid, set = {}, drop = []} of fixture.anchors) {
    const a = {...fixture.base};
    for (const [k, v] of Object.entries(set)) a[k] = v && typeof v === 'object' && v.repeat ? v.repeat.repeat(v.count) : v;
    for (const key of drop) delete a[key];
    assert.equal(Boolean(A.valid(a)), valid, name);
  }
  for (const {name, text, expected} of fixture.tokens) {
    assert.deepEqual([...A.tokens(text)].map(x => [x.id, x.at]), expected, name);
  }
});

test('every short single splice avoids other untouched capture-time occurrences', () => {
  let level = [''];
  const words = [...level];
  for (let n = 1; n <= 6; n++) {
    level = level.flatMap(s => [s + 'a', s + 'b']);
    words.push(...level);
  }
  for (const word of words.slice(1)) {
    const v = A.rev(word);
    for (let start = 0; start < word.length; start++) for (let end = start + 1; end <= word.length; end++) {
      const a = A.capture(key, word, start, end, '', v);
      const other = [...A.matches(word, a.exact)].filter(i => i !== start);
      if (!other.length) continue;
      for (let lo = 0; lo <= word.length; lo++) for (let hi = lo; hi <= word.length; hi++) {
        for (const put of words.slice(0, 7)) {
          const after = word.slice(0, lo) + put + word.slice(hi), hit = A.resolve(after, a);
          if (!hit || after === word) continue;
          for (const i of other) {
            if (i + a.exact.length <= lo) assert.notEqual(hit[0], i);
            if (i >= hi) assert.notEqual(hit[0], i + put.length - hi + lo);
          }
        }
      }
    }
  }
});

test('single splices cannot transfer a clipped anchor onto a surviving twin', () => {
  for (const [left, right] of [['c', 'd'], ['a', 'd'], ['c', 'b'], ['a', 'b']]) {
    const word = 'a'.repeat(34) + '#' + 'b'.repeat(34) + left.repeat(34) + '#' + right.repeat(34);
    const a = take(word, '#'), twin = word.lastIndexOf('#');
    assert.equal(a.prefix.length, 32);
    assert.equal(a.suffix.length, 32);
    assert.equal(a.apart, left !== 'a' && right !== 'b');
    let shifted = 0;
    for (let lo = 0; lo <= word.length; lo++) for (let hi = lo; hi <= word.length; hi++) {
      for (const put of ['', 'a', '#']) {
        const after = word.slice(0, lo) + put + word.slice(hi);
        if (after === word) continue;
        const hit = A.resolve(after, a);
        if (!hit) continue;
        if (hit[0] !== a.start) shifted++;
        if (twin < lo) assert.notEqual(hit[0], twin);
        if (twin >= hi) assert.notEqual(hit[0], twin + put.length - hi + lo);
      }
    }
    assert.equal(shifted > 0, a.apart);
  }
});

test('quote links are bounded UTF-8 hints scoped to the page and hub', () => {
  const L = require('../assets/cite-link.js'), hub = '0123456789abcdef', page = 'sub/leaf';
  const anchor = take('open 字😀 here', '字😀'), hash = L.encode(hub, page, anchor);
  assert.deepEqual(L.decode(hash, hub, page), anchor);
  for (const invalid of [hash + '=', '#q=_', '#q=____', '#q=' + 'a'.repeat(48001), '#q=!!', '#q=ew']) {
    assert.equal(L.decode(invalid, hub, page), null);
  }
  assert.equal(L.decode(hash, 'fedcba9876543210', page), null);
  assert.equal(L.decode(hash, hub, 'leaf'), null);
  assert.equal(L.encode(hub, page, {...anchor, exact: '\ud800'}), null);
  assert.equal(L.encode(hub, page, take('\u0001'.repeat(8000), '\u0001'.repeat(8000))), null);
  assert.ok(L.encode(hub, page, take('字'.repeat(8000), '字'.repeat(8000))));
});

test('quote links reject noncanonical padding bits and copy only origin and pathname', () => {
  const L = require('../assets/cite-link.js'), hub = '0123456789abcdef';
  const anchor = take('first quoted words here', 'quoted words');
  const alphabet = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_';
  const [page, hash] = ['sub/leaf', 'sub/leaf2'].map(p => [p, L.encode(hub, p, anchor)])
    .find(([, h]) => (h.length - 3) % 4 !== 0);
  const alias = hash.slice(0, -1) + alphabet[alphabet.indexOf(hash.at(-1)) ^ 1];
  assert.deepEqual(Buffer.from(alias.slice(3), 'base64url'), Buffer.from(hash.slice(3), 'base64url'));
  assert.deepEqual(L.decode(hash, hub, page), anchor);
  assert.equal(L.decode(alias, hub, page), null);
  const location = new URL('http://test:ignored@127.0.0.1:18801/hub/sub/plan/a%20b?source=query#old');
  assert.equal(L.forLocation(location, hash), 'http://127.0.0.1:18801/hub/sub/plan/a%20b' + hash);
});
