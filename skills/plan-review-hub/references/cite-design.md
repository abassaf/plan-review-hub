# Cite (plan 03), attempt 2

Phase A design for review against main at `324bf8966857c21be607ceff5a8763d37c96860c`.
The owner approved the unified toolbar, inline chips, last-focused notes and legacy
migration. The design uses the document structure from #56, the rendering
from #61 and the outbox from #59 to address the four blockers from the
first attempt. [PR #35's final review](https://github.com/abassaf/plan-review-hub/pull/35#issuecomment-7485107745) · [Outbox design](outbox-design.md)

## Text roots and snapshots

Use the existing Markdown document containers inside `details.spec-section`.
On this base, the outline's read checkbox carries `data-doc="doc-N"` and the
document filename in its value. Use it to associate the existing content div
with its filename. Keep `doc-N` for navigation only. Reuse `slugify` and
`heading_ids` for the outline and heading labels. Leave the page-wide
`data-srckey` container in place for legacy offsets and log ownership.

The anchor's `doc` is an opaque lookup key within the current page.

| Content | Key and existing root |
|---|---|
| Plan Markdown, including a review plan's summary | `md:` plus the outline's exact filename, with the corresponding document content div |
| Review file | `diff:` plus the existing `data-srckey` with its file and side, on the containing Before, After or unified root |
| Research | `research:` plus the existing source key, on its Markdown root |
| Audit | `audit:` plus the existing source key, on its findings root |

Build the lookup from renderer-owned elements. A key with multiple roots or
without a valid revision marker is ineligible. Require one non-empty selection
with both endpoints in the same root.
The audit and research pages have no review form. They offer their existing
annotation actions and Copy link, and the review pages with a form offer Cite.
Research keeps its feedback-only mode.

Each root gets a `data-cite-rev` attribute with the lowercase SHA-256 of the
UTF-8 bytes of the exact rendered inner HTML, generated from the same string
used to emit that root, with the response's lone-surrogate replacement applied.
This is per document or diff side. It excludes the wrapper, other docs, form
state, browser view state and annotations. For diffs, hash the already-joined
side rows or fallback markup in the existing renderer. This needs one stdlib
hash per emitted root and works over plain HTTP without a browser digest,
a second file read or a new endpoint. A renderer change that changes the
fragment counts as a new snapshot. Measure its cost on the existing review
render budget, including the largest plain diff.

Build a text index from DOM text in tree order. Use text-node contents and
structural breaks, independent of layout, wrapping, collapsed details and
review radio state.

- Insert whitespace at block entry and exit for headings, paragraphs, list
  items, blockquotes, code blocks, table cells and rows, and at `br`/rules.
  Treat the existing review row, list, cell and code-line wrappers as the same
  boundaries. Inline formatting, word-diff markup and annotation spans are
  transparent. Generated list markers, line numbers, CSS stand-ins such as
  `data-t`, and UI outside the root contribute no text.
- Collapse runs of Unicode whitespace and structural breaks to one ASCII space
  and trim the index ends. The fixed whitespace set is U+0009–000D, U+0020,
  U+0085, U+00A0, U+1680, U+2000–200A, U+2028–2029, U+202F, U+205F and U+3000.
  Preserve all other code points and case. A list item followed by a nested
  item, a pair of table cells and fields separated by the frontmatter card's
  `br` each get one space. A literal newline in a code block also gives one
  space. The frontmatter card's visible labels and punctuation are indexed.
- Keep the DOM bounds of each text run and of collapsed whitespace. Project the
  selection into that index, trim its outer whitespace, and map back from the
  first to the last selected real character. Intersect the range with real
  text nodes for painting. Synthetic spaces get no highlight. Clip no
  selection through the middle of a surrogate pair. A selection spanning
  hidden real diff text asks the reviewer to expand the fold or choose the
  full side first. Capture and jump use the full, view-independent index.
- Build indexes lazily and keep them per root while the DOM text nodes are
  intact. Splitting or rejoining text nodes for spans invalidates their
  mappings. Selection snapshots retain the anchor and legacy fields, so a
  toolbar focus change or an outbox redraw can leave the native selection
  without changing the passage.

## Anchor v1 and resolution

```json
{
  "v": 1,
  "doc": "md:proposal.md",
  "rev": "2689367b205c16ce32ed4200942b8b8b1e262dfc70d9bc9fbc77c49699a4f1df",
  "section": "Scope › Out of scope",
  "start": 1840,
  "end": 1855,
  "exact": "the quoted text",
  "prefix": "words before ",
  "suffix": " words after",
  "unique": true
}
```

The example's contexts are shortened. Capture records the immediately adjacent
32 UTF-16 units on each side, or as many as are available. Shorten by one unit
when a context boundary splits a surrogate pair. `section` is the breadcrumb
of the headings in effect at the start, using their visible text. It is
display metadata. `unique` says that the full exact quote occurs once in the
capture index, counting overlapping matches and matches anywhere in the root.
For a long anchor it is always false.

**Resolve against exactly one root with the matching key.**

1. Validate the anchor. When the current root has the same `rev`, try the saved
   half-open interval. It must fit the index at scalar boundaries, have the
   expected full quote or long excerpt, and reproduce both adjacent contexts
   using the capture rule. The snapshot identifies the complete ordered
   rendering, so offsets can distinguish identical occurrences there. A failed
   check on this branch returns unresolved.
2. When the revision differs, discard the saved offsets. Resolve only a
   full quote with `unique: true`, exactly one scalar-aligned occurrence in the
   current full index, and both computed contexts equal to what was saved.
   Compare the clips themselves, including empty clips at document edges.
   Search stops once a second occurrence is known. Section names, nearest
   offsets and partial context play no part in this branch.
3. Otherwise keep the saved quote and show **Text changed** with no highlight
   or scroll to a substitute. A missing root is also unresolved.

| Capture and current document | Result | Evidence |
|---|---|---|
| Unchanged, one occurrence | Saved range | Same snapshot and slice checks |
| Unchanged, two occurrences with distinct contexts | Selected occurrence | Same snapshot and checked offset |
| Unchanged, two occurrences with equal contexts | Selected occurrence | Same ordered snapshot and checked offset |
| A unique passage moves with both contexts intact | New range | Full quote was unique at capture and remains unique |
| The selected words change or either context changes | Unresolved | Full quote or context check fails |
| The selected twin is deleted and the equal-context twin slides into its offset | Unresolved | Snapshot changed and capture recorded `unique: false` |
| The selected twin is deleted and the distinct-context twin survives, even if its context is edited to match | Unresolved | Snapshot changed and capture recorded `unique: false` |
| The other twin is deleted, or both twins remain after an unrelated edit | Unresolved | Once captured with a twin, only the original snapshot is sufficient |
| A twin is added, with equal or distinct contexts | Unresolved | Current exact count is at least two |
| Another document is inserted or reordered | Saved range in the original doc | Stable key and unchanged root snapshot |

Deleting either visible, non-empty twin changes the root fragment, even when
the survivor takes the same offset. It fails the only branch that permits
offsets. Capture-time multiplicity then blocks the changed-document branch.
The same applies when two distinct contexts become equal after editing. The
trade-off is that duplicates lose their highlight after even an unrelated
change within their root. For a unique quote, the evidence across versions is
its exact text and both contexts. A replacement that reproduces all that
evidence is indistinguishable from a move, and an identical rendered snapshot
has no edit history. The feature establishes identity in the available rendered
text. It has no way to establish authorship or document lineage.

## Capture and validation

Use one v1 contract in the JS capture/validator and Python validator, with
`scripts/anchor_cases.json` as executable cross-language contract data. Validate
capture output before enabling any anchored action. If a limit makes a selection
ineligible, keep the selection and say why. Never shorten a lookup key, silently
truncate a range, or send an object that the server will refuse for its shape.

| Field | Rule in both languages |
|---|---|
| Object | Exactly the fields above. No unknown keys, arrays or null. `v` is numeric 1, `unique` is a JSON boolean |
| `doc` | Recognised key prefix and a non-empty suffix, at most 4,096 units in all. Match literally in the rendered root map |
| `rev` | Exactly 64 ASCII lowercase hex digits |
| `section` | String, possibly empty, at most 256 units. Collapse whitespace and clip at a scalar boundary with an ellipsis inside the limit. The separate display label, consisting of root label and section, follows the same rule at 320 units |
| `start`, `end` | Integer-valued JSON numbers with `0 ≤ start < end ≤ 100,000,000`. Booleans and strings fail. Accept `1.0` as 1 in both languages |
| `prefix`, `suffix` | Strings with at most 32 units each. Prefix is at most `start` units. Empty and leading or trailing spaces are valid |
| `exact`, full | Non-blank string with no outer whitespace, `end - start` equals its length and is at most 8,000 units |
| `exact`, long | `end - start > 8,000`. Save the first 280 units, or 279 when the next unit is the other half of a pair. It starts with the first selected character and may end with a space. `unique` must be false |

Lengths and offsets are UTF-16 code units. An emoji outside the BMP counts
as two and a BMP ideograph as one. Before measuring, reject unpaired
surrogates in **all** anchor strings and labels. JS checks code-unit pairs
and Python checks strict UTF-16 encoding after JSON decoding. Capture adjusts
clipping to a scalar boundary and declines a text selection containing a lone
surrogate. Python returns a validation error for it rather than throwing during
response encoding. A surrogate pair in escaped JSON and the equivalent
literal supplementary character must decode to the same accepted string.
All checks use full-string semantics, including at a final line terminator.

The shared fixture consists of a valid base anchor, field overrides or removals,
expected validity and, for capture metadata, expected clipped strings. Repetition
descriptors expand to real strings in both runners. Keep escaped lone surrogates
as JSON escapes in the fixture.

| Shared case | Expected |
|---|---|
| Basic full quote, absent and empty optional-looking text fields | Full quote valid with empty section/contexts. Missing fields invalid |
| `1.0`, exponent-form integral numbers, booleans as numbers, fractions, non-finite or huge offsets | Integral values within bounds valid. Other forms invalid |
| Wrong kind, unexpected key, invalid revision, `unique: null`, empty/unknown/over-limit root key | Invalid |
| Heading of 2,001 `字`, label of 400 characters and heading ending at a pair boundary | Captured outputs valid with clipped metadata. Raw over-limit fields invalid |
| Full length 7,999 and 8,000, then intervals 8,001 and 8,500 | Full anchors valid up to 8,000. Long intervals require the excerpt and `unique: false` |
| Long excerpt crossing an emoji at unit 280, trailing excerpt space | Scalar-safe 279-unit excerpt and trailing space valid. Split pair and 278/281-unit excerpts invalid |
| Offset length of `"字😀"`, 32-unit context with a pair at an edge, overlong context | 3-unit quote and clipped context valid. 2-unit interval and 33-unit context invalid |
| Lone high and low surrogate in every text field, and an escaped pair in the same positions | Lone surrogate invalid with a controlled error. Pair valid where that field's grammar admits it |
| Valid `c1` and `c999999`, zero, leading zero, non-ASCII digit, wrong target, trailing newline, escaped bracket and backslash in chip label | Accept only the defined id, target and complete token grammar |

## Long ranges and existing annotations

A cut, comment or chip over 8,000 units has the long form above. For an
unchanged root, paint the **entire** saved interval, including after a reload.
The cut log and comment tray keep the full legacy text as main stores it.
The chip popover identifies its saved text as an excerpt. After any root
revision change a long anchor shows the saved text or excerpt and **Text
changed**. The offset and the excerpt alone give insufficient evidence to
paint its original extent after an edit. A full-root selection stays bounded
by the interval limit, independent of the excerpt length.

An annotation without an `anchor` property goes through main's existing
algorithm and painter. It uses the same root, flat text, offsets when their
substring equals the quote, otherwise the first literal occurrence, otherwise
no highlight. Retain its exact DOM spans, tooltips, order, overlapping
annotations and edit/remove/undo behaviour. Preserve legacy JSONL and state-key
ownership, including generated ids and nested pages. There is no data rewrite
or opportunistic backfill. Old API clients can still omit the field. A record
with a present but invalid or unresolved anchor shows the quote in the tray
without invoking the legacy matcher.

For anchored records use CSS Custom Highlights for comment, cut and pending
treatment, and one separate pulse for jumps. Keep note actions available in the
tray. For hover, combine the already-hit legacy spans with anchored intervals
at the pointer in that root, using range rects only for the relevant root.
Deduplicate by annotation id. Reuse the span painter's text-node segments
for the fallback and keep its CSS rules separate from `::highlight()` rules.
Own the anchored ranges by id, clear them on the same removal and redraw
paths as the tray, and rebuild affected range mappings after span mutations.
Clear a previous pulse before building the next range, including on rapid
overlapping jumps. [CSS Custom Highlight API](https://developer.mozilla.org/en-US/docs/Web/API/CSS_Custom_Highlight_API)

## Queued adds, notes and drafts

**Comments and cuts.** Keep their current endpoints, fields, legacy source
ownership and ids. Add an optional `anchor` form field holding the compact JSON
string. Put it into the existing outbox `b` when storing the add, before the
first send. The no-outbox path uses the same field. Retry the stored endpoint,
page, body and cid verbatim. The restored optimistic note reads that field
through the same validator as listed notes, whose `anchor` is an object.
A pre-Cite queue entry has no field and retains its existing send and paint path.

Check wrong-hub first. Cap the decoded form field at 96 KiB of UTF-8 before
parsing the JSON, above the worst-case escaped size of a captured anchor.
Validate any supplied anchor before writing and return a generic 400 on
invalid data. Store it in the comment record or cut add event,
and include it in both list routes and cut replay. An edit changes only the
comment or reason. Preserve main's cid deduplication, concurrent retries,
same-id settlement, deleted replies and tombstones. If a replay supplies
different valid metadata with a settled cid, keep the stored record and
return its settlement. The annotation lists never settle queued entries.

Keep `prh:<hub>:2:` and its existing entry envelope. These are optional fields
inside existing values. There are no new storage keys, cross-tab dependencies,
retry rules or write paths. Refusals, unknown and lost replies, wrong-hub pause,
same-tab history, no-storage warnings, checked removals and Reload continue
through `sync.js`. Keep a v1 popup's anchor in its existing `s` snapshot. Reopen it
only when the resolver finds the passage, and retain the original anchor on
save. An unresolved popup moves its text
and saved quote into the existing fallback card under the same checked
removal rules. A popup restored from a pre-Cite slot can finish its legacy add
as before. The next fresh selection uses v1.

**Cite.** Creating a chip changes the form draft. It creates no queued add,
annotation row or server request. A chip holds its own anchor. Refusing or
discarding a comment or cut made from the same passage has no effect on it.
A refused review submit retains the chip, quote and notes together. Remove
clears that chip from the draft. Discard draft restores the saved review only
after the outbox confirms the removal. Nothing is published until the existing
one-shot revision-checked `/submit` succeeds.

Keep `notes` and `decisionNotes` as strings. Represent a live chip as a whole
inline token and retain its metadata next to the notes in feedback JSON.
For example, `[Scope · “the quoted text”](#cite=c1)` at the start of Notes
corresponds to `citations.c1 = {anchor, target: "notes", label: "Scope", at: 0}`.
A decision target is
`decisionNotes.<id>`, where the suffix must equal a decision id in this plan.
Cap at 200 active chips and use ASCII ids `c1` through `c999999`. Allocate the
lowest id absent from the metadata, existing token text and the current
editor's undo history. Reserve removed ids for that editor session. Announce
the cap before changing the form. Trim the display quote to at most 280 units
with a scalar-safe ellipsis. Label text escapes `[`, `]` and backslash in the
token. The grammar accepts a complete bracketed label with those escapes and
the literal `(#cite=cN)` suffix, with no line terminators or unescaped brackets
inside the label. `at` is the non-negative UTF-16 offset of the opening bracket
in the stated target. A chip can then sit next to literal token text, even a
pasted copy, without promoting the other text to a chip. Validate the whole
token at that offset. An id belongs to at most one live chip.

Use the existing textareas as canonical form controls. The editor mirrors plain
text and typed chip nodes to them, and exposes the active map in the same
`values()` snapshot used for dirty checks, the draft and submit. Encode saved
metadata as inert JSON with `<` escaped and build DOM using text nodes. Hydrate
chips only where the full token and its valid map entry agree, leaving other
token-looking text as ordinary text. Paste plain text. Serialise only chips
still present, so removal and moving between fields update both the text and
the map before firing one form input event. Restore the same canonical order for
saved values and drafts. Old drafts without `citations` restore as plain notes.

Store chip metadata inside `draft:<plan>.v`, alongside the existing text.
Keep the slot compare, `base`, newer-review choice, failure warnings and
original read-back checks. When a decision is removed, move its draft text and
tokens to Notes using main's existing text salvage and retarget the
corresponding entries with their new token offsets. Lock editor input and chip actions whenever the form
is locked. The stale-page fallback card may show the plain token text for
copying. Preserve the full serialised form draft in that same lost record so
its text and anchor evidence survive together until Dismiss.

The server validates the map and anchor shapes, limits, target and token
association before the existing locked write. Drop an entry if its id
has no complete token in its target. When a token for that id exists, the
stored integer offset must point to a complete instance within that field.
An invalid map, invalid association or overlapping live tokens leaves the
old review intact with a 400. Missing citations remain valid input. The saved
revision covers the map too. Update the Phase B skill instructions and plan
format for the token, evidence fields and unresolved status. An agent with only
the feedback JSON and plan data should use the exact quote and contexts where
the evidence agrees, and ask about an unresolved source when placement matters.

## Toolbar, chips and fragment links

Attach Comment · Cite · Cut · Copy link to the existing popup. Comment expands
the existing draft textarea. Preserve Cmd/Ctrl+Enter and Cmd/Ctrl+Alt+Delete
and feedback-only action visibility. On desktop, position near the selection
after it settles. Tab enters the visible buttons, arrow keys move within them,
and Escape, scroll and focus leaving the toolbar dismiss it. Preserve the
snapshot when toolbar focus or a touch tap collapses the native selection.
A keyboard collapse outside the toolbar or a fresh selection supersedes it.

At phone widths, use the existing bottom bar and safe-area spacing, show
four labelled buttons with at least 44 px targets where all four apply, and
observe settled `selectionchange` so long-press handles work. Keep the keyboard,
toast stack, sheet and expanded Comment field clear of the action buttons.
Cite uses the last-focused editable Notes or decision note and its saved caret,
or the end of Notes if there is none. A small Move citation selector offers the
other current fields. On keyboard invocation, focus it. Chips are atomic,
keyboard-removable, and open a popover with the quote, Go to source and Remove.
On phones Go to source returns to Read. Unresolved chips keep their text and
show the status in the popover.

- `#cite=cN` looks up a validated id in the **saved** review on this page.
  A draft chip's Go to source uses its local anchor directly. A missing
  review, id or token gives a notice. Legacy headings and other hashes
  keep their existing handler.
- `#q=` takes unpadded base64url over UTF-8 JSON `{hub,page,anchor}`.
  Bound the encoded payload at 48,000 ASCII characters before decoding and the
  decoded bytes at 36,000. Reject invalid alphabet, padding, non-canonical
  base64url, invalid UTF-8, malformed JSON, extra keys, mismatched hub or scoped
  page, and invalid anchors. Bind the result to the current page's root map.
  Creation checks the same envelope and encoded size before offering the link.
  For a payload over the link limit, show **Use Cite to save this passage** on
  plans and **This passage is too large for a link** elsewhere.
- Build the URL from the current origin and pathname. It has no query string
  or prior hash. Call clipboard write directly on the user's activation in
  a secure context. If it is absent or refused, and on plain LAN HTTP, show a
  labelled read-only field, focus and select its contents, and let the reviewer
  copy with the OS. Test the HTTP path on a non-loopback origin in a device
  or isolated browser context, since localhost can be a secure context.
  [Clipboard.writeText](https://developer.mozilla.org/en-US/docs/Web/API/Clipboard/writeText)
- A fragment stays in the browser. A token-protected hub still needs the normal
  query-token sign-in or cookie to load the page. The fragment does not confer
  permission, fetch anything, write anything or name an arbitrary URL.
  `#q=` carries the quote or excerpt and surrounding context in the URL
  itself, so whoever receives it can read those strings. Its capture claims
  are unauthenticated and can be fabricated to point at visible text. The
  design gives those claims only the ability to scroll and paint on an
  already-authorised page.
- On a resolved Jump, open ancestor details. For a hidden review side, switch
  to its full Before or After view to expose the text and any folded rows.
  Close the mobile sheet, scroll below the sticky bar (about 120 px from the
  top), and pulse for roughly three seconds. Reduced motion uses a static hold
  and clear. Escape, click, deliberate scroll or the next jump clears the
  pulse. An unresolved fragment and saved chip show text safely without
  setting a range or opening a substitute. Handle first load and hash changes.

## Asset budget

Estimates are uncompressed bytes. The inline theme is already included in
the HTML estimates below. The current figures are measured on the Phase A base.

| File | Current | Estimated | Cap or rule |
|---|---:|---:|---|
| `hub.css` | 22,654 | 22,654 | Shared cap |
| `hub.js` | 25,435 | 25,945 | Shared cap, about 510 B for form and annotation hooks |
| `themes/default.css` | 2,301 | 2,301 | Shared cap, inlined |
| Shared total | 50,390 | 50,900 | Replace 50,400 with measured Phase B total + 1,000 B, at most 60,000 B. Estimate 51,900 B |
| `sync.js` | 15,981 | 15,970 | Retain 16,000 B. Use the existing field builders and move the inline popup range-building logic to the annotation module to pay for the anchor and draft hooks |
| `review.css` | 5,039 | 5,039 | Review pair at most 10,000 B |
| `review.js` | 347 | 347 | Review pair at most 10,000 B |
| `card.css` | 487 | 487 | Retain 600 B |
| `anchors.js`, new | — | 11,300 | 13,000 B, pages with annotation UI |
| `cite-editor.js`, new | — | 6,000 | 7,500 B, plans with a review form |
| `cite.css`, new | — | 2,200 | 3,000 B, pages with annotation UI |

In `anchors.js` allow roughly 3,900 B for the DOM index and range mapping,
1,900 B for validation and resolution, 1,600 B for annotation and popup
integration, 1,700 B for selection toolbar behaviour and 2,200 B for
navigation and Copy link. In `cite-editor.js`, allow 4,200 B for the inline
editor and token handling, 1,200 B for last-focus, caret and target movement,
and 600 B for form and draft wiring. Allocate 900 B of `cite.css` to the
desktop and docked toolbar, 750 B to chips, and 550 B to highlights and
notices. These are allocations to measure in Phase B. Keep runtime sources
readable and within the caps.

Use the existing cache-busted asset URLs. On annotation pages defer
`hub.js`, `anchors.js`, the form-only `cite-editor.js`, then `sync.js`
so saved form state and annotation hooks are installed before draft and queue
restore. Keep `review.js` last where present. A missing form keeps the
review editor script off the page. `cite.css` loads after the existing styles.

| Page | Sample HTML on main → estimate | Linked files beyond `hub.css` and `hub.js` | Estimated linked bytes in all |
|---|---:|---|---:|
| Top and nested indexes | 8,828 → 8,828 | — | 48,599 |
| Plan, including scoped plans | 19,347 → 20,000 | `sync.js`, `anchors.js`, `cite-editor.js`, `cite.css` | 84,069 |
| Review plan with card | 13,291 → 14,100 | Plan files plus `review.css`, `review.js`, `card.css` | 89,942 |
| Research with card | 8,708 → 9,000 | `sync.js`, `anchors.js`, `cite.css`, `card.css` | 78,556 |
| Audit | 8,087 → 8,400 | `sync.js`, `anchors.js`, `cite.css` | 78,069 |
| Style guide | 28,958 → 28,958 | — | 48,599 |
| Authenticated 404 | About 5,200 → 5,200 | — | 48,599 |
| Sign-in error, data routes and sandboxed mockup documents | Content-dependent | No hub bundles or Cite files | — |

Samples use the shipped API versioning plan, a small review with one changed
Markdown file and a summary card, a research card and an empty audit.
The HTML estimates assume no saved chips. Each root's revision attribute
adds about 81 B plus the asset tags and toolbar markup. Saved citation
metadata, authored content, custom themes, images and iframe assets vary
with the hub. A page with a frontmatter card adds 487 B of linked CSS
where the sample has none, and a review or research page without a card
saves those bytes.

Update `test_css_and_js_stay_within_their_budget` with the three new caps,
inventory and the measured shared cap. Keep the outbox, review and card
limits. Assert tags and order on plain and scoped plans, review, audit and
research, with and without a card where supported. Assert absence on index,
style guide, 404 and mockup frames. Extend the text-only DOM guard to the new
files, allowing the secure clipboard call only in the isolated Copy link
path. Keep the existing shared and sync guards.

## Tests and evidence for Phase B

Use synthetic fixtures for committed tests. For historical parity, run main
and the candidate with read-only inputs from the private 3–4 December hub and
separate scratch state. Compare the matched annotation ids, exact text
segments, offsets, overlap, hover and edit/remove/undo on both renderers,
including the overview and résumé. Record only aggregate parity and
synthetic reproductions. Never commit or quote the private fixtures.

- **Pure JS.** Use `node --test scripts/test_anchors.js` for normalisation,
  boundary and index mapping, capture, resolution, token parsing and fragment
  decoding. Register it in the Python test harness with a clean skip when Node
  is missing. Use one shared fixture for the Python and JS validators and keep
  the Node runner a development dependency only.
- **Python.** Cover metadata clipping and validation, per-root revision
  stability and edits, both list endpoints, cut replay, legacy absence,
  scoped page ownership, auth, wrong-hub, unchanged records under edits,
  same-cid concurrency and deletion, submit token pruning and 400/409 leaving
  the old review intact. Assert malformed link-like metadata is inert in
  rendered HTML. Run the existing Python 3.9+ CI matrix. Locally run full
  suites via `t3-verify -- /usr/bin/python3 scripts/run_tests.py` from the skill
  directory and retain the review renderer's existing cold budget.
- **Chromium and WebKit.** Extend the existing Playwright smoke and outbox
  scripts at the repository's pinned 1.65.3. Run both scripts via
  `t3-verify` on the Mac. Use both native highlights and forced span fallback
  at 360 and 1,280 px. Drive mouse and keyboard selection across a nested
  list, table, frontmatter card and code fence. Include review Before and
  After, a closed document, an expanded diff fold, contested/cross-root
  selections, a reordered doc, and successive overlapping jumps. Compare
  actual painted intervals and disposal, including no range after an
  unresolved jump. Exercise labelled actions, chip focus, plain-text paste,
  deletion and caret retention against tray redraw, page restore and submit.
- **Outbox journeys.** Hold and lose a reply after the write, inspect the same
  cid and serialised anchor on retry, release a stale list, refuse and discard
  an add, and exercise wrong-hub pause with a backlog. Verify intact anchors
  on persisted and pending paints, independent chips, draft restore, checked
  Discard, 409 replacement choice, removed-decision salvage, history
  compare, failed storage/read-back, and no draft mutation during submit.
  Preserve main's unanchored queue and legacy popup cases.
- **Links.** Round-trip Unicode and a long excerpt, exercise both encoded and
  decoded bounds, and reject malformed base64url, UTF-8, JSON, shape, ids,
  roots and wrong hub/page. Sign in normally to follow an authorised link,
  and verify the same link on a signed-out context gives no document access.
  Check no query or token in copied links, no request/write on fragment
  processing, secure clipboard success and rejection, and selected field
  copy on HTTP. Ordinary heading links continue to work.
- **Devices.** Start a synthetic authenticated hub on loopback with
  `--port 0` or a port above 18800. Use T3 device tools for iOS Simulator
  Safari and Android Emulator Chrome. On iOS use the host loopback route,
  and on Android use the emulator's host alias. With large text and
  the keyboard open, long-press, drag both handles, Comment, Cut, Cite
  into a decision note, move the chip, reload the draft, then Go to source.
  Follow a changed chip and verify no pulse. Check safe-area docking,
  native handles, short portrait and landscape, the mobile sheets and
  accessibility focus. On Android verify manual HTTP copy from the field.
  Capture synthetic screenshots and record OS/browser versions. The owner's
  physical phone through the tunnel is a separate final acceptance check
  for long-press, Cite and Go to source.

Fail-first runs use the prior broken behaviour or an isolated
implementation stub. Each mutation must fail the named assertion in its
intended path. Require completion records from both browsers and distinguish
an assertion failure from a crash, missing case or timeout.

| Blocker | Fail-first case | Mutation the case must kill |
|---|---|---|
| 1. Deleted twin inherits offset | Save a chip, comment, cut and link on the first of two equal-context paragraphs. Delete it so the survivor occupies the offset. Verify the exact changed state and zero painted ranges in both engines and painters. Add distinct, edited-to-equal contexts and an added twin case | Permit offset matching before the revision test. Separately remove each changed-snapshot uniqueness check |
| 2. Long cut truncates | Cut and cite 8,500 units, including multiple text nodes. Reload, inspect the last 500 units and the trailing endpoint, then edit and check the saved excerpt and no pulse | Use the excerpt length or 8,000 as the range end |
| 3. Capture fails its own validation | Cite under a heading of 2,001 `字`, with an astral clipping edge. Submit the chip, persist a cut, and round-trip Copy link. Run the shared boundary cases for metadata, context and range extent | Drop clipping or change a metadata cap on one side only |
| 4. Lone surrogate disagreement | Use escaped lone high/low surrogates in each shared field and a valid escaped pair. JS rejects malformed capture/link input and Python replies 400 without a traceback or state change | Remove the surrogate check in either validator, or clip in the middle of a pair |

Also mutate legacy dispatch, popup restore, same-cid anchor propagation,
and the copied URL constructor. Require the parity, draft, retry and
no-query assertions respectively. Keep all servers on `127.0.0.1`, port 0
or above 18800. Use temporary synthetic credentials without printing them.
Use the existing harness and timeouts.

## Review gates and fallbacks

Before Phase B, the conductor reviews this design with Opus or Fable and
authorises implementation. Sol builds at medium effort. The Phase B reviewer
is Opus or Fable, eligible by authorship. Run up to three review and fix cycles. Apply these fallbacks
at the third failure, subject to the conductor's approval of the reduced scope.

| Bucket | Gate | Third-cycle fallback |
|---|---|---|
| Legacy migration | Main-equivalent historical paint and ownership, plus anchored comment/cut replay and fallback painter | Restore main's Comment and Cut capture, logs, matcher and popup restore. Drop new anchors for those actions. A passing Cite and Copy link can ship |
| Copy link and `#q=` | Shape and size validation, correct destinations, HTTP copy, no credential or permission transfer | Drop the action and `#q=` handling. Passing saved chips, Go to source and `#cite=` remain |
| Core | Never guesses, long ranges, capture/schema parity, inline chip and target behaviour, form and draft integrity, and regressions in shared outbox guarantees | Keep the PR draft and defer plan 03. Main stays deployed. There is no fallback to a weaker resolver or a Markdown list |
| Phone acceptance for the remaining scope | Native selection and sheet interaction on the simulator and emulator, then the owner phone check | Hold release of the remaining scope for the acceptance result. The owner's rendering and targeting decisions still apply |

## Scope and deferred work

The chip edit pencil, “paragraph now” view and dedicated chip copy handler
stay deferred. The saved quote is the evidence. A current paragraph around
an unresolved match would imply a location that the resolver cannot establish.
Plain-text paste and the saved chip popover cover the initial editor workflow.

The resolver uses exact text, context and a rendered snapshot. Fuzzy matching,
cross-plan insertion, external publishing and citing inside iframe mockups
fall outside that evidence and the current review form. Existing hub auth,
routing, renderers and persistence are reused. Runtime remains stdlib Python
3.9+ and browser code with zero package dependencies. Phase A ships this
design for review. Runtime changes, device runs and the owner phone check
belong to the approved implementation phase.
