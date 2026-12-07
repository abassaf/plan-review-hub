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
  return A.capture(raw, s, s + exact.length);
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
