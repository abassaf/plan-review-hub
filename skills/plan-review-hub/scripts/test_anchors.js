// Unit tests for assets/anchors.js. Node is a dev-time tool only: `node --test scripts/test_anchors.js`.
// test_hub.py runs this file when node is installed and skips it otherwise.
'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const A = require('../assets/anchors.js');

const quote = (raw, r) => r && raw.slice(r[0], r[1]);
const cite = (raw, exact, nth = 0) => {
  let s = -1;
  for (let i = 0; i <= nth; i++) s = raw.indexOf(exact, s + 1);
  const a = A.capture(raw, s, s + exact.length);
  return a && {v: 1, doc: 'd.md', section: '', ...a};
};

test('whitespace runs count as one space, and map back to the raw text', () => {
  const {text, map} = A.norm('a \n\t b  c ');
  assert.equal(text, 'a b c ');
  assert.deepEqual(map, [0, 1, 5, 6, 8, 9, 10]);
});

test('a capture is trimmed, normalised and carries 32 characters of context', () => {
  const raw = 'x'.repeat(40) + '  the   quoted\ntext  ' + 'y'.repeat(40);
  const a = A.capture(raw, 40, raw.length - 40);
  assert.equal(a.exact, 'the quoted text');
  assert.equal(a.prefix, 'x'.repeat(31) + ' ');
  assert.equal(a.suffix, ' ' + 'y'.repeat(31));
  assert.equal(a.end - a.start, a.exact.length);
  assert.equal(A.capture(raw, 40, 42), null);  // only whitespace
  assert.equal(A.capture('ab', 0, 2).prefix, '');  // the start of a document
});

test('a long quote is cut at 8,000 characters', () => {
  const raw = 'z'.repeat(9000);
  assert.equal(A.capture(raw, 0, 9000).exact.length, 8000);
});

test('an unchanged document resolves to the cited text', () => {
  const raw = 'Intro.\n\n  The second   sentence is here.  End.';
  const a = cite(raw, 'second   sentence');
  assert.equal(quote(raw, A.resolve(raw, a)), 'second   sentence');
});

test('survives edits: text added above and unrelated edits still find the passage', () => {
  const before = 'Para one.\nCited sentence in doc two.\nPara three.';
  const a = cite(before, 'Cited sentence');
  const after = 'A whole new paragraph above it.\n\nPara one.\nCited sentence in doc two.\nPara three, now longer.';
  assert.equal(quote(after, A.resolve(after, a)), 'Cited sentence');
});

test('never guesses: an edited quote is unresolved', () => {
  const raw = 'Keep the server on port 8781 for now.';
  const a = cite(raw, 'port 8781');
  assert.equal(A.resolve(raw.replace('8781', '8790'), a), null);
  assert.equal(A.resolve(raw, {...a, exact: ''}), null);
  assert.equal(A.resolve(raw, null), null);
});

test('duplicates: the context picks the cited one', () => {
  const raw = 'Alpha says: do it now. Beta says: do it now. Gamma.';
  const second = cite(raw, 'do it now', 1);
  // moved, so the saved offsets no longer fit
  const moved = 'Preface. ' + raw;
  assert.equal(A.resolve(moved, second)[0], moved.lastIndexOf('do it now'));
  const first = cite(raw, 'do it now', 0);
  assert.equal(A.resolve(moved, first)[0], moved.indexOf('do it now'));
});

test('duplicates: with the same context too, a moved quote is unresolved', () => {
  const block = 'x'.repeat(40) + ' Same quote ' + 'y'.repeat(40) + '\n';
  const raw = 'Top.\n' + block + 'Middle.\n' + block;
  const a = cite(raw, 'Same quote');
  // in place, the saved offsets name the cited one, so it is not a guess
  assert.equal(A.resolve(raw, a)[0], raw.indexOf('Same quote'));
  // once it moves, two places fit equally well
  assert.equal(A.resolve('New line.\n' + raw, a), null);
});

test('a unique quote is found even when its context changed', () => {
  const raw = 'Old context. The unique phrase. Old tail.';
  const a = cite(raw, 'The unique phrase');
  const edited = 'Rewritten intro! The unique phrase. Rewritten tail!';
  assert.equal(quote(edited, A.resolve(edited, a)), 'The unique phrase');
});

test('the section is the heading path at a position', () => {
  const heads = [{level: 3, slug: 'proposal', text: 'Proposal', pos: 0},
                 {level: 4, slug: 'scope', text: 'Scope', pos: 10},
                 {level: 5, slug: 'out-of-scope', text: 'Out of scope', pos: 20},
                 {level: 4, slug: 'risks', text: 'Risks', pos: 40}];
  assert.deepEqual(A.section(heads, 25), {section: 'proposal/scope/out-of-scope', names: ['Proposal', 'Scope', 'Out of scope']});
  assert.deepEqual(A.section(heads, 45).names, ['Proposal', 'Risks']);
  assert.deepEqual(A.section(heads, 5).section, 'proposal');
  assert.deepEqual(A.section([], 5), {section: '', names: []});
});

test('a chip is stored as a markdown link token and read back', () => {
  const t = A.token('c3', 'Proposal › Why: “a [b] c\\d”\nnext');
  assert.equal(t, '[Proposal › Why: “a \\[b\\] c\\\\d” next](#cite=c3)');
  const parts = A.split('See ' + t + ' and [c9](#cite=c9).\n[not a token](#cite=x)');
  assert.deepEqual(parts, ['See ', {id: 'c3', label: 'Proposal › Why: “a [b] c\\d” next'}, ' and ',
                           {id: 'c9', label: 'c9'}, '.\n[not a token](#cite=x)']);
  // a stray bracket before a token stays text
  assert.deepEqual(A.split('[x ' + A.token('c1', 'y')), ['[x ', {id: 'c1', label: 'y'}]);
  assert.deepEqual(A.split(''), []);
});

test('short labels end with an ellipsis', () => {
  assert.equal(A.short('abcdef', 10), 'abcdef');
  assert.equal(A.short('abc defghij', 5), 'abc…');
});

// a stand-in for the DOM nodes a notes editor holds
const T = value => ({nodeType: 3, nodeName: '#text', nodeValue: value});
const E = (name, ...childNodes) => ({nodeType: 1, nodeName: name, childNodes, dataset: {}});
const CHIP = id => ({nodeType: 1, nodeName: 'SPAN', childNodes: [T('label')], dataset: {cite: id}});
const tok = id => '<' + id + '>';

test('an editor reads as text with a token per chip, however the browser broke its lines', () => {
  assert.equal(A.text(E('DIV', T('See '), CHIP('c1'), T(' now')), tok), 'See <c1> now');
  // Chrome and Safari: a <div> per line, an empty line holding a <br>
  assert.equal(A.text(E('DIV', T('a'), E('DIV', T('b')), E('DIV', E('BR')), E('DIV', T('c'))), tok), 'a\nb\n\nc');
  assert.equal(A.text(E('DIV', T('abc'), E('DIV', E('BR'))), tok), 'abc\n');
  // Firefox: <br> between lines, and one more to hold the last line open
  assert.equal(A.text(E('DIV', T('abc'), E('BR')), tok), 'abc');
  assert.equal(A.text(E('DIV', T('abc'), E('BR'), E('BR')), tok), 'abc\n');
  // saved text put back as text nodes keeps its own newlines
  assert.equal(A.text(E('DIV', T('one\ntwo '), CHIP('c2')), tok), 'one\ntwo <c2>');
  // text after a block starts a line; no-break spaces are spaces
  assert.equal(A.text(E('DIV', E('DIV', T('x')), T('y z')), tok), 'x\ny z');
  assert.equal(A.text(E('DIV'), tok), '');
});

test('a citation token carries its label and up to 280 characters of quote', () => {
  const c = {label: 'Proposal › Why', anchor: {exact: 'q'.repeat(300)}};
  const t = A.cited('c4', c);
  assert.match(t, /^\[Proposal › Why: “q{279}…”\]\(#cite=c4\)$/);
  assert.deepEqual(A.split(t)[0].id, 'c4');
});

test('deep links: #cite=cN and #q=<anchor>', () => {
  const a = {v: 1, doc: 'p.md', section: '', exact: 'x', prefix: '', suffix: '', start: 0, end: 1};
  assert.deepEqual(A.hash('#cite=c12'), {cite: 'c12'});
  assert.deepEqual(A.hash('#q=' + encodeURIComponent(JSON.stringify(a))), {anchor: a});
  assert.deepEqual(A.hash('#q=%7Bbroken'), {});
  assert.equal(A.hash('#doc-0'), null);
  assert.equal(A.hash(''), null);
});

test('old annotations: saved offsets while they hold the quote, then the first place of it', () => {
  // a synthetic record in the 3–4 Dec format: offsets across all of a plan's documents
  const rec = {kind: 'selection', srckey: 'p1', selection: 'second doc text', gstart: 30, gend: 45};
  const page = 'Proposal first doc body here. second doc text and more.';
  assert.equal(page.slice(...A.legacy(page, rec.selection, rec.gstart, rec.gend)), 'second doc text');
  // a doc added above moves the text: found by the quote
  const moved = 'Intro new doc. ' + page;
  const at = A.legacy(moved, rec.selection, rec.gstart, rec.gend);
  assert.equal(moved.slice(...at), 'second doc text');
  assert.equal(at[0], moved.indexOf('second doc text'));
  // missing offsets, an empty or vanished quote
  assert.deepEqual(A.legacy(page, 'first', null, null), [page.indexOf('first'), page.indexOf('first') + 5]);
  assert.equal(A.legacy(page, '', 0, 0), null);
  assert.equal(A.legacy(page, 'gone', 1, 5), null);
});

test('never guesses: a rewritten quote does not fall back on its twin', () => {
  const raw = 'Alpha says: ship it on Friday. Beta says: ship it on Friday.';
  const a = cite(raw, 'ship it on Friday', 0);
  assert.equal(a.unique, false);
  // the cited copy is rewritten; the one left is the other team's
  assert.equal(A.resolve(raw.replace('Alpha says: ship it on Friday', 'Alpha says: ship it on Monday'), a), null);
  // an anchor that does not say it was unique gets no such fallback either
  const b = cite('Old context. The unique phrase. Old tail.', 'The unique phrase');
  assert.equal(b.unique, true);
  const {unique, ...older} = b;
  assert.equal(A.resolve('New! The unique phrase. New!', older), null);
});

test('never guesses: a lone context match counts only if the context was unique when cited', () => {
  const block = 'x'.repeat(40) + ' ship it on Friday ' + 'y'.repeat(40) + '\n';
  const raw = 'Top.\n' + block + 'Middle.\n' + block;
  const a = cite(raw, 'ship it on Friday', 0);
  assert.deepEqual([a.unique, a.uniqueContext], [false, false]);
  // unchanged: the saved offsets (step 1)
  assert.equal(A.resolve(raw, a)[0], raw.indexOf('ship it on Friday'));
  // the cited copy rewritten: the twin is now the only place with that context, but was not then
  const edited = raw.replace('ship it on Friday', 'ship it on Monday');
  assert.equal(A.resolve(edited, a), null);
  assert.equal(A.resolve('New line.\n' + edited, a), null);
  // distinct contexts, the cited copy rewritten: unresolved too
  const two = 'Alpha says: ship it on Friday. Beta says: ship it on Friday.', b = cite(two, 'ship it on Friday', 0);
  assert.deepEqual([b.unique, b.uniqueContext], [false, true]);
  assert.equal(A.resolve(two.replace('Alpha says: ship it on Friday', 'Alpha says: ship it on Monday'), b), null);
  // a lone passage that only moved still resolves, by its context
  const one = 'Intro. The cited passage, as written. Tail.', c = cite(one, 'The cited passage');
  assert.deepEqual([c.unique, c.uniqueContext], [true, true]);
  const moved = 'A new paragraph.\n\n' + one;
  assert.equal(quote(moved, A.resolve(moved, c)), 'The cited passage');
  // and the step-2 evidence is needed: without it, the same lone context match is refused
  const twin = cite(two, 'ship it on Friday', 1), shifted = 'Preface. ' + two;
  assert.equal(A.resolve(shifted, twin)[0], shifted.lastIndexOf('ship it on Friday'));
  assert.equal(A.resolve(shifted, {...twin, uniqueContext: false}), null);
});

test('a new citation takes the lowest id the server accepts, and none past c999999', () => {
  assert.equal(A.free(new Set()), 'c1');
  assert.equal(A.free(new Set(['c1', 'c2', 'c4'])), 'c3');
  // saved notes that already cite c999999 do not push new ids out of the grammar
  assert.equal(A.free(new Set(['c1', 'c999999'])), 'c2');
  const all = new Set();
  for (let i = 1; i < 1e6; i++) all.add('c' + i);
  assert.equal(A.free(all), undefined);
});

test('the saved offsets count only while the context there still matches', () => {
  const raw = 'Ann says do it now. Bob says do it now.';
  const a = cite(raw, 'do it now', 1);  // Bob's
  const swapped = 'Bob says do it now. Ann says do it now.';
  assert.equal(swapped.lastIndexOf('do it now'), a.start);  // Ann's now sits at Bob's old offsets
  assert.equal(A.resolve(swapped, a), null);
});

test('a broken or hostile anchor is refused, never looped on', () => {
  const ok = {v: 1, doc: 'p.md', section: '', exact: 'x', prefix: '', suffix: '', start: 0, end: 1};
  assert.equal(A.valid(ok), true);
  for (const bad of [null, 'x', [], {...ok, v: true}, {...ok, v: '1'}, {...ok, exact: ''}, {...ok, exact: 5},
                     {...ok, exact: ['x']}, {...ok, exact: {}}, {...ok, prefix: 'p'.repeat(33)}, {...ok, suffix: null},
                     {...ok, start: 1, end: 1}, {...ok, start: -1}, {...ok, end: 1.5}, {...ok, end: 1e9}, {...ok, doc: ''},
                     {...ok, section: 3}, {...ok, unique: 'yes'}, {...ok, exact: 'e'.repeat(8001)}]) {
    assert.equal(A.valid(bad), false, JSON.stringify(bad));
    assert.equal(A.resolve('x x', bad), null);
  }
  const q = a => '#q=' + encodeURIComponent(JSON.stringify(a));
  assert.deepEqual(A.hash(q(ok)), {anchor: ok});
  for (const h of [q({...ok, exact: 7}), q({...ok, v: true}), q([1, 2]), q('x'), '#q=', '#q=%E0%A4%A', '#q=null',
                   '#q=' + '%7B'.repeat(40000), '#cite=', '#cite=c', '#cite=c١', '#cite=c1234567', '#cite=c1%22', '#cite=x1']) {
    assert.deepEqual(A.hash(h), {}, h.slice(0, 40));
  }
  assert.deepEqual(A.hash('#cite=c123456'), {cite: 'c123456'});
});

test('clipping never splits an emoji', () => {
  // offsets are UTF-16 code units, as in the DOM: an emoji is two
  const raw = '😀' + 'z'.repeat(31) + 'Q' + 'z'.repeat(31) + '😀' + 'end';
  const a = A.capture(raw, 33, 34);
  assert.equal(a.exact, 'Q');
  assert.equal(a.prefix, 'z'.repeat(31));
  assert.equal(a.suffix, 'z'.repeat(31));
  const long = 'q'.repeat(7999) + '😀' + 'tail';
  const b = A.capture(long, 0, long.length);
  assert.equal(b.exact, 'q'.repeat(7999));
  assert.equal(b.suffix.slice(0, 2), '😀');
  assert.equal(quote(long, A.resolve(long, {v: 1, doc: 'd', section: '', ...b})), 'q'.repeat(7999));
});

test('a table cell, list item or code line reads apart from the next', () => {
  const cell = T('Cell 😀 漢字'), after = T('after');
  const table = E('DIV', T('Intro'), E('TABLE', E('TBODY', E('TR', E('TD', cell), E('TD', after)))));
  const idx = A.index(table, true);
  // what a browser copies, a tab between the cells, normalised
  const a = A.capture(idx.raw, A.pos(idx, cell, 0), A.pos(idx, after, 5));
  assert.equal(a.exact, 'Cell 😀 漢字 after');
  assert.equal(a.prefix, 'Intro ');
  const at = A.resolve(idx.raw, {v: 1, doc: 't.md', section: '', ...a});
  assert.deepEqual(A.segs(idx, ...at).map(([n, s, e]) => n.nodeValue.slice(s, e)), ['Cell 😀 漢字', 'after']);
  const ul = E('UL', E('LI', T('one')), E('LI', T('two')));
  const list = E('DIV', ul, E('PRE', E('CODE', T('a = 1\nb = 2'))), E('P', T('next')));
  const li = A.index(list, true);
  assert.equal(A.norm(li.raw).text.trim(), 'one two a = 1 b = 2 next');
  // a boundary between elements: before the second item, and after the list
  assert.ok(li.raw.slice(A.pos(li, ul, 1)).startsWith('two'));
  assert.equal(li.raw.slice(0, A.pos(li, ul, 2)).trim(), 'one\n\ntwo');
  // without breaks: the plain text that older notes' offsets count in
  assert.equal(A.index(list).raw, 'onetwoa = 1\nb = 2next');
});

test('the validator and token grammar agree with prh/cite.py on the shared edge cases', () => {
  const cases = require('./anchor_cases.json');
  for (const c of cases.anchors) {
    const a = {...cases.base, ...c.set};
    for (const k of c.drop || []) delete a[k];
    for (const [k, [s, n]] of Object.entries(c.repeat || {})) a[k] = s.repeat(n);
    assert.equal(A.valid(a), c.valid, c.name);
  }
  for (const c of cases.tokens) assert.deepEqual(A.split(c.text).filter(x => x.id).map(x => x.id), c.ids, c.name);
});
