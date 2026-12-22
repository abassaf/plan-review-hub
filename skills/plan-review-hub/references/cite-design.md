# Cite (plan 03), attempt 2

Phase A design for review against main at `324bf8966857c21be607ceff5a8763d37c96860c`.
The owner approved the unified toolbar, inline chips, last-focused notes and legacy
migration. The design uses the document structure from #56, the rendering
from #61 and the outbox from #59 to address the four blockers from the
first attempt. [PR #35's final review](https://github.com/abassaf/plan-review-hub/pull/35#issuecomment-7485107745) · [Outbox design](outbox-design.md)

## Text roots and snapshots

Use the existing Markdown document containers inside `details.spec-section`.
The outline's read checkbox keeps `data-doc="doc-N"` for navigation. Reuse
`slugify` and `heading_ids` for the outline and heading labels. Keep the
page-wide `data-srckey` container for legacy offsets and log ownership.

Mark each existing root with `data-cite`, an opaque key scoped to the
current page. Build the lookup from renderer-owned elements. For review
files the page script derives the key from the existing side root.
A key shared by multiple roots is ineligible.

| Content | Key and existing root |
|---|---|
| Plan Markdown, including a review plan's summary | `md:` plus the exact filename, on its document content div |
| Review file | `diff:` plus the existing `data-srckey` with its file and side, on the Before, After or unified root |
| Research | `research:` plus the existing source key, on its Markdown root |
| Audit | `audit:` plus the existing source key, on its findings root |

Audit and research offer their existing annotation actions and Copy link.
Pages with a review form offer Cite. Research keeps its feedback-only mode.

Build a text index from DOM text in tree order. Use text-node contents and
structural breaks, independent of layout, wrapping, collapsed details and
review radio state.

- Insert whitespace at block entry and exit for headings, paragraphs, list
  items, blockquotes, code blocks, table cells and rows, and at `br` and rules.
  Treat the existing review row, list, cell and code-line wrappers as the same
  boundaries. Inline formatting, word-diff markup and annotation spans are
  transparent. Generated list markers, line numbers, CSS stand-ins such as
  `data-t`, and UI outside the root contribute no text.
- Collapse runs of the fixed whitespace set and structural breaks to one
  ASCII space and remove outer whitespace. Preserve all other code points
  and case. A nested list, adjacent table cells, code lines and frontmatter
  fields separated by `br` get the same one-space boundary. The frontmatter
  card's visible labels and punctuation are indexed.
- Keep DOM bounds for real text runs and collapsed whitespace. Intersect the
  selection with the text intervals first. After removing outer whitespace,
  require at least one real character, all selected real characters in one
  eligible root and scalar-aligned bounds. A range endpoint in the next
  document's summary covers no summary text when it sits before its first
  character. Accept a triple-click selection that ends there. Reject a drag
  that actually includes document-title text outside the root or characters
  in a second root. Synthetic whitespace has no painted segment.
- A selection spanning hidden real diff text asks the reviewer to expand the
  fold or choose the full side. Capture and jump use the full index. Build
  indexes lazily per root and invalidate node mappings when spans split or
  rejoin text nodes. The toolbar snapshot retains the evidence and legacy
  fields through focus changes and redraws.

`rev` fingerprints the **normalised index text**. Use its decimal UTF-16
length, a colon and 16 lowercase hex digits of FNV-1a-64. Start at offset basis
`0xcbf29ce484222325`, XOR each UTF-16 unit in order and multiply by
`0x100000001b3` modulo 2⁶⁴. Compute it in the browser once per index on LAN
HTTP as well as HTTPS. Equivalent index text keeps the revision through
renderer changes, doc reordering and annotation wrappers. A change to the
index algorithm bumps `v`. Resolve an older anchor only with its original
algorithm, or show its saved quote unresolved. The fingerprint is for
same-index detection. It holds no authority and, like any fixed-size hash,
can collide. The resolver also checks the saved range's text and clips.

## Anchor v1 and resolution

```json
{
  "v": 1,
  "doc": "md:proposal.md",
  "rev": "2040:2689367b205c16ce",
  "section": "Scope › Out of scope",
  "start": 1840,
  "end": 1855,
  "exact": "the quoted text",
  "prefix": "words before ",
  "suffix": " words after",
  "apart": true,
  "sole": true
}
```

The example's contexts are shortened. Capture records the immediately adjacent
32 UTF-16 units on each side, or as many as are available. Shorten by one unit
when a context boundary splits a surrogate pair. `section` is the breadcrumb
of visible headings in effect at the start, used for display. Enumerate
scalar-aligned full-quote occurrences across the whole root, including
overlaps. `apart` is true exactly when every other occurrence differs from
the selected one in **both** clips. A sole occurrence is apart. Selections
over 8,000 units have no anchor.

`sole` is optional and only ever `true`. Capture adds it when the quote occurs
once in the root and each clip can name the place alone: it occurs once in the
root too and makes at least 32 units with the quote. A clip that is empty at the
root's edge is allowed, but never finds the quote again.
An anchor without it resolves as it did before the flag existed.

**Resolve against exactly one root with the matching key.**

1. Validate the anchor. With the same `rev`, use the saved half-open range if
   it fits at scalar boundaries and reproduces the full quote and both clips.
   A failed check returns unresolved.
2. With a changed `rev`, drop the offsets. Require `apart: true`, exactly one
   current full-quote occurrence with both clips equal to the saved ones, and
   every other current occurrence differing from the saved clips on **both**
   sides. Compare the full clips, including empty ones at the root's ends.
   A second match or another occurrence that shares either clip rules out
   the jump. Heading names play no part.
3. With `sole: true`, also accept the only current full-quote occurrence when
   one of its clips is not empty, equals the saved one and still occurs once in
   the root. A second occurrence of the quote anywhere rules this out.
4. Otherwise show the saved quote and **Text changed**, with an empty
   highlight and no scroll to a substitute. A missing root is unresolved.

| Capture and current document | Result | Evidence |
|---|---|---|
| Same normalised text, one or several copies with equal or distinct clips | Saved range | Same fingerprint and both slice checks |
| A unique passage moves with both clips intact | New range | Capture was apart and one current occurrence matches |
| Apart twins survive an unrelated edit and retain their clips | Selected occurrence | One match and both sides differ at every other occurrence |
| A selected quote changes, or either clip of an anchor without `sole` | Unresolved | Its full quote and both clips no longer match |
| Selected twin deleted, with equal clips or a shared clip at capture | Unresolved | Capture was ineligible for relocation, even if the old offset is reused |
| Selected apart twin deleted by one edit and an untouched twin survives | Unresolved | At least one clip at the survivor still differs |
| The other twin is deleted | Selected occurrence if it was apart and still matches both clips | Capture gate and exactly one current match |
| A twin is added and differs on both sides | Selected occurrence if its clips survive | Only the selected occurrence matches, with both differences at the other |
| A twin is added and shares one or both clips | Unresolved | At least one other occurrence fails the two-sided test |
| Text beside a `sole` quote is edited, deleted or inserted on one side | Its only occurrence | Capture saw one copy, there is one now, and the other clip is intact and still occurs once |
| A `sole` quote is deleted and its words turn up in another passage, or both its neighbours change | Unresolved | Neither clip matches |
| A `sole` quote is rewritten in place, and new text repeats the quote and one clip | Unresolved | That clip now occurs twice |
| Another document is inserted or reordered, or markup changes without changing indexed text | Saved range in the original root | Stable key and unchanged normalised text |

For any other capture-time occurrence that survives a single contiguous edit
untouched, the edit lies wholly before or after that occurrence. One clip
therefore stays as it was. If it differed on both sides at capture, that
unchanged clip still differs and the survivor cannot match both. If it
shared a clip at capture, `apart` already blocks the jump. This argument
applies to a single contiguous edit in the normalised text. Separate edits
on both sides or a replacement that recreates all the evidence can be
indistinguishable from a move. Identical index text has no edit history.

**Deleted, then written again elsewhere.** A quote that occurs once then and
once now is usually the same passage, but a short one such as `prints` can be
deleted and turn up in another sentence. The quote alone therefore never
relocates an anchor. One intact clip is required, and capture withholds `sole`
where that clip would prove little: beside text another row repeats (`… sign-off
by the lead engineer goes to` Ana), or a short value beside the root's edge
(`Contact: Ana.` on the last line). There is no separate minimum quote length.
An edit that leaves the quote alone cannot misdirect it, since any other copy
is a second occurrence. The clip has to be the only copy at resolve time too, or
new text repeating it would take the place of a passage rewritten where it stood.
What stays indistinguishable from a move is new text that repeats both the quote
and its neighbouring clip once the original clip has gone as well.
Replaying this repository's Markdown history, false **Text changed** labels on
text that was still there fell from 28% of labels to 8%. Accepting the quote
alone would have recovered more, and landed on reused words in other sentences.

For example, cite `rollback plan` in the first item below. Its prefix
reaches the intro and its suffix is shared by the other items. Deleting
item 1 makes item 2 the only match for the full saved context, which would
misdirect a resolver that uses unique context alone. Here `apart` is false.

```text
Intro line that ends here.
- Confirm the rollback plan with the on-call engineer
- Confirm the rollback plan with the on-call engineer
- Confirm the rollback plan with the on-call engineer
```

## Capture and validation

Use one v1 contract in JS capture, the JS validator and the Python validator,
with `scripts/anchor_cases.json` as executable cross-language contract data.
Validate capture output before enabling anchored actions. An ineligible
selection stays visible with the reason. Lookup keys and ranges are exact.

Define two named sets in both languages:

- **Whitespace** is U+0009–U+000D, U+0020, U+0085, U+00A0, U+1680,
  U+2000–U+200A, U+2028–U+2029, U+202F, U+205F and U+3000. Outer whitespace
  means membership in this set at either edge. Non-blank means at least one
  character outside it. Collapse replaces each maximal run with one ASCII
  space. Normalised fields enforce that form. Clips may include a single
  ASCII space at either edge.
- **Line terminators** are LF (U+000A), CR (U+000D), U+2028 and U+2029.
  A token label forbids all four, even after a backslash. Use explicit
  membership and full-string matching. Keep `trim()`, `strip()`, regex
  `\s` and wildcard `.` out of these operations.

| Field | Rule in both languages |
|---|---|
| Object | Exactly the fields above, `sole` being optional. No unknown keys, arrays or null. `v` is numeric 1, `apart` is a JSON boolean and `sole` is `true`. The hub checks the flag's type and takes its claim from the browser |
| `doc` | Recognised key prefix and a non-empty suffix, at most 4,096 units in all. Match literally in the rendered root map |
| `rev` | Canonical positive decimal UTF-16 length up to 100,000,000, a colon and exactly 16 ASCII lowercase hex digits. The length is at least `end` |
| `section` | Normalised string without outer whitespace, possibly empty, at most 256 units. Collapse and clip with a scalar-safe ellipsis inside the limit. The root and section display label follows the same rule at 320 units |
| `start`, `end` | Integer-valued JSON numbers with `0 ≤ start < end ≤ 100,000,000`. Booleans and strings fail. Accept `1.0` as 1 in both languages |
| `prefix`, `suffix` | Normalised strings of at most 32 units each. Prefix fits before `start` and suffix fits after `end` in the recorded length. Empty and leading or trailing ASCII spaces are valid |
| `exact` | Normalised non-blank string without outer whitespace. `end - start` equals its length and is at most 8,000 units |

Lengths and offsets use UTF-16 code units. A supplementary character counts
as two and a BMP ideograph as one. Reject unpaired surrogates in all anchor
strings and chip labels before measuring. JS checks code-unit pairs and
Python checks strict UTF-16 encoding after JSON decoding. Capture clips at
scalar boundaries and declines a selection containing a lone surrogate.
Anchor validation returns invalid without an encoding exception. Escaped
JSON pairs and the equivalent literal supplementary character agree.

Notes and decision-note strings retain their existing input rules. For a chip
offset into those strings, Python counts UTF-16 with `surrogatepass` or an
equivalent code-unit walk. An existing lone surrogate counts as one unit
without throwing, just as it does in JS. This offset is independent of
the stricter anchor and label validation.

The shared fixture uses a base anchor, field overrides or removals, expected
validity and any expected capture clips. Both runners expand repetition
descriptors and use JSON escapes for lone surrogates.

| Shared case | Expected |
|---|---|
| Basic full quote, empty or missing section and clips | Empty allowed, missing invalid |
| `1.0`, exponent-form integers, booleans as numbers, fractions, non-finite or huge offsets | Accept only integral numbers within bounds |
| Wrong kind, unexpected key, invalid revision or revision length, `apart: null`, `sole` other than `true`, empty/unknown/oversize root key | Invalid |
| Heading of 2,001 `字`, label of 400 characters, heading with a pair at a clip boundary | Captured metadata clips safely. Over-limit fields are invalid |
| Exact lengths 7,999, 8,000, 8,001 and 8,500 | Accept through 8,000 and reject larger anchors |
| `"字😀"`, a 32-unit clip with a pair at its edge, and an overlong clip | 3-unit quote and scalar-safe clip valid. 2-unit interval and 33-unit clip invalid |
| U+001C, U+0085, U+FEFF and U+200B at each end of `exact`, `prefix`, `suffix` and `section` | U+0085 is whitespace and must be normalised. The other three are ordinary text and are preserved |
| Lone high and low surrogate in each anchor string and label, and an escaped pair in the same positions | Lone surrogate invalid. Pair valid where the field grammar permits it |
| CR, U+2028 or U+2029 inside a token label, plain or after a backslash | Invalid complete token |
| A chip's `at` after an astral character and after an escaped lone surrogate in notes | Offsets count two and one units respectively. Both tokens validate at the same offset in Python and JS |
| `c1`, `c999999`, zero, leading zero, non-ASCII digit, wrong target, trailing newline, escaped brackets and backslashes | Accept only the defined id, target and complete token grammar |

## Long ranges and existing annotations

For a comment or cut over 8,000 units in the normalised index, omit `anchor`
and keep the full legacy quote and offsets. Main's painter can still highlight the entire selection
on reload and after an edit when its legacy matcher finds the text. Cite and
Copy link refuse the same selection with **Select 8,000 characters or fewer**.
The limit is counted in UTF-16 units. Both validators have a single full-quote
format.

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
tray. On `mousemove`, combine the already-hit legacy spans with anchored
intervals under the pointer using range rectangles in the relevant root.
Pointer movement can cross a highlight while staying inside one paragraph.
Deduplicate by annotation id. Reuse the span painter's text-node segments
for the fallback and keep its CSS rules separate from `::highlight()` rules.
Own the anchored ranges by id, clear them on the same removal and redraw
paths as the tray, and rebuild affected range mappings after span mutations,
including removing a legacy span that overlaps an anchored range.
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

Check wrong-hub first. Treat an empty anchor field as absent. Before parsing,
cap a non-empty decoded form field at 96 KiB of UTF-8, above the worst-case
escaped size of a captured anchor. For malformed JSON, oversize input or an
invalid anchor, save the otherwise valid note or cut without the field.
Existing validation for the note itself still applies. Store a valid anchor
in the comment record or cut add event, both list routes and cut replay. An
edit changes only the comment or reason. Preserve cid deduplication,
concurrent retries, same-id settlement, deleted replies and tombstones.
Return the stored anchor on a live add settlement if it has one. Its absence
settles the optimistic record as legacy, with its highlight repainted if
needed. Retries use the first record's outcome even if the payload differs.
The annotation lists never settle queued entries.

Keep `prh:<hub>:2:` and its existing entry envelope. These are optional fields
inside existing values. There are no new storage keys, cross-tab dependencies,
retry rules or write paths. Refusals, unknown and lost replies, wrong-hub pause,
same-tab history, no-storage warnings, checked removals and Reload continue
through `sync.js`. Keep a v1 popup's anchor in its existing `s` snapshot to
locate the saved passage. Reopen it only when the resolver finds the passage.
An unresolved popup moves its text and saved quote into the existing fallback
card under the same checked removal rules. An anchorless slot uses main's
legacy restore. When a popup restores, update its legacy position using the
resolved range, then capture afresh on the current index. `sync.js` matches the
popup on `srckey`, quote and `gstart`, so refresh these together before
rehydrating the text. Apply the usual length limit to the new capture.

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
Cap at 200 active chips and use ASCII ids `c1` through `c999999`. Allocate
the highest id seen plus one. Keep a numeric high-water mark `citationSeq`
in the draft and saved review, covering removed ids. Include live ids and
literal token ids when choosing the next one. A removed published id stays
retired after reload or draft discard, so an old `#cite=` cannot jump to a
different passage. Announce either limit before changing the form. Clip the
display quote to at most 280 units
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

Store the chip metadata and high-water mark inside `draft:<plan>.v`,
alongside the existing text.
Keep the slot compare, `base`, newer-review choice, failure warnings and
original read-back checks. When a decision is removed, move its draft text and
tokens to Notes using main's existing text salvage and retarget the
corresponding entries with their new token offsets. Lock editor input and
chip actions whenever the form is locked or saving. Cite refuses while the
target form is locked or saving, before creating an id or writing the draft.
The stale-page fallback card may show the plain token text for
copying. Preserve the full serialised form draft in that same lost record so
its text and anchor evidence survive together until Dismiss.

The server validates the map and anchor shapes, limits, target and token
association before the existing locked write. Drop an entry if its id
has no complete token in its target. When a token for that id exists, the
stored integer offset must point to a complete instance within that field.
An invalid map, invalid association or overlapping live tokens leaves the
old review intact with a 400. Missing citations remain valid input. Under the
existing revision lock, keep `citationSeq` monotonic and allow published ids
to persist only with their existing anchor. When replacing a newer review,
reconcile against its saved map and high-water mark before resubmitting.
Renumber drafts that would reuse a published or retired id and update the
token offsets together. If a concurrent save makes that evidence stale,
keep the draft and require the newer-review comparison again. The saved
revision covers the map and sequence. Feedback with citations includes a
hub-generated `citationRules` field so readers with only JSON and plan data
can interpret `apart` and understand when offsets are usable. The skill and
plan format point agents to the same rules for unresolved sources.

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
  For a payload over the encoded limit, show **Use Cite to save this passage**
  on plans and **This passage is too large for a link** elsewhere.
  A selection over the 8,000-unit anchor limit instead gets the selection
  limit message on every page.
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
  `#q=` carries the quote and surrounding context in the URL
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

Measured uncompressed bytes on Phase B. The shared files total 50,642 B.
The owner-approved cap is 51,642 B, a 1,000 B margin within the 60,000 B ceiling.

| File | Measured B | Cap or rule |
|---|---:|---|
| `hub.css` | 22,609 | Shared total |
| `hub.js` | 25,732 | Shared total |
| `themes/default.css` | 2,301 | Shared total, inlined |
| `sync.js` | 15,332 | 16,000 B |
| `review.css` | 5,107 | Review pair at most 10,000 B |
| `review.js` | 347 | Review pair at most 10,000 B |
| `card.css` | 487 | 600 B |
| `anchors.js`, new | 16,978 | 17,000 B. DOM index, resolver, selection toolbar and jump |
| `anno-anchors.js`, new | 5,486 | 6,500 B. Annotation painting, replay and popup restoration |
| `cite-editor.js`, new | 8,055 | 9,000 B. Form targeting, plain-token insertion, draft reconciliation and saved links |
| `cite-chips.js`, new | 6,875 | 8,000 B. The inline editor and chip dialogue |
| `cite-link.js`, new | 3,109 | 3,500 B. Copy link, fragment validation and HTTP fallback |
| `cite.css`, new | 2,339 | 3,000 B. Annotation pages and style guide |

The shared cap replaces the former 50,400 B. The Phase A allowances for
`anchors.js` and `cite-editor.js` rose from 13,000 and 7,500 B respectively.
`anchors.js` rose again from 16,500 B for `sole`.
The annotation, chip and Copy link modules get their own caps so their
integration stays local to the pages that use them.

Use cache-busted URLs. Load `hub.js` then `anchors.js`. With a review
form, load `cite-editor.js` and `cite-chips.js` next. Annotation pages
then load `anno-anchors.js`, `cite-link.js` and `sync.js`. `review.js`
runs last on review pages. `cite.css` loads after the existing styles.
The style guide loads that CSS for its static samples.

If `sync.js` reaches its cap, keep slot ownership, queue transitions and storage
checks there. Keep range restoration and settlement painting in `anno-anchors.js`
and citation draft hydration and token reconciliation in `cite-editor.js`.
Reuse the existing hooks to call them. After simplification and moving
page-specific logic, spend headroom in Cite-only caps first. If measured
code needs room, review a Cite-only cap increase first, then use the
owner-approved shared formula for genuinely shared hooks. Discuss an outbox
cap increase with the conductor last. Preserve outbox checks and review and
card caps.

| Page | Sample HTML B | Linked files beyond `hub.css` and `hub.js` | All linked B |
|---|---:|---|---:|
| Top index | 9,167 | — | 48,341 |
| Nested index | 7,004 | — | 48,341 |
| Plan | 19,914 | `cite.css`, `anchors.js`, `cite-editor.js`, `cite-chips.js`, `anno-anchors.js`, `cite-link.js`, `sync.js` | 105,964 |
| Nested plan | 19,529 | Same files as a plan | 105,964 |
| Review plan with a card | 13,833 | Plan files plus `review.css`, `review.js`, `card.css` | 111,905 |
| Research with a card | 8,982 | `card.css`, `cite.css`, `anchors.js`, `anno-anchors.js`, `cite-link.js`, `sync.js` | 91,521 |
| Audit | 8,358 | `cite.css`, `anchors.js`, `anno-anchors.js`, `cite-link.js`, `sync.js` | 91,034 |
| Style guide | 30,245 | `cite.css` | 50,680 |
| Authenticated 404 | 5,247 | — | 48,341 |
| Sign-in error, data routes and sandboxed mockup documents | Content-dependent | No hub bundles | 0 |

Sample HTML includes the default theme and uses the shipped API versioning
plan, a small review with one changed Markdown file and a summary card, a
research card and an empty audit. A card adds 487 B of linked CSS where
present. Review contents, saved citations, theme, images and iframe assets
vary with the hub.

`test_css_and_js_stay_within_their_budget` checks the caps and file inventory.
Page tests check conditional tags and order. The source guard checks the new
files use text and restricts clipboard access to Copy link. It also checks
that span fallback rules share no selector list with `::highlight()` rules.

## Tests and evidence for Phase B

Use synthetic fixtures for committed tests. Pin the verbatim public
`hub.js` at `324bf89` under `scripts/testdata/` for the legacy browser
comparison, following the precedent of `testdata/markdown_c4d3993.py`.
Compare base and candidate on identical fixture roots and records, asserting
matched annotation ids, exact segments and offsets, overlap, hover and
edit/remove/undo. For historical parity, run that comparison locally with
read-only inputs from the private 3–4 December hub and separate scratch
state, including the overview and résumé. Record only aggregate parity
and synthetic reproductions. Keep all private inputs local.

- **Pure JS.** Use `node --test scripts/test_anchors.js` for normalisation,
  boundary and index mapping, capture, resolution, token parsing and fragment
  decoding. Register it in the Python test harness with a clean skip when Node
  is missing. Generate every document over two letters up to six units,
  every selected interval and every single splice with a replacement up to
  two units over that alphabet. Include unchanged cases and longer seeds
  with equal and distinct 32-unit clips. Track untouched capture-time
  occurrences through each splice and require zero resolutions onto another
  one. The shared fixtures cover positive relocation as well.
  Use one shared fixture for the Python and JS validators, and with Node
  present run a seeded differential fuzz of anchor and token/map validation.
  Compare results for the same JSON payloads with mixed types, Unicode,
  offsets, near-limit lengths and malformed shapes. Print the seed and case
  on disagreement. Node stays test-time only.
- **Python.** Cover metadata clipping and validation, literal root keys,
  both list endpoints, cut replay, empty and malformed anchor fields saved
  as legacy, scoped page ownership, auth, wrong-hub, unchanged records under
  edits, same-cid concurrency and deletion, submit token pruning and 400/409
  leaving the old review intact. Assert malformed link-like metadata is inert
  in rendered HTML. Run the existing Python 3.9+ CI matrix. Locally run full
  suites via `t3-verify -- /usr/bin/python3 scripts/run_tests.py` from the skill
  directory and retain the review renderer's existing cold budget.
- **Chromium and WebKit.** Extend the existing Playwright smoke and outbox
  scripts at the repository's pinned 1.65.3. Run both scripts via
  `t3-verify` on the Mac. Use both native highlights and forced span fallback
  at 360 and 1,280 px. Cover revision stability under equivalent renderer
  markup, and mouse and keyboard selection across a nested list, table,
  frontmatter card and code fence. Triple-click the last paragraph of a doc
  with the range end in the next summary and assert it can be cited. Drag
  from a doc title into its body and assert the selection is ineligible.
  Include review Before and After, a closed document, an expanded diff fold,
  a cross-root selection, a reordered doc and successive overlapping jumps.
  Compare actual painted intervals and disposal. Remove a legacy note that
  overlaps an anchored one and assert the latter's exact interval stays put.
  In both engines test Tab into the toolbar, arrow-key wrap in both directions,
  keyboard collapse dismissing it and pointer collapse during toolbar
  interaction retaining its snapshot. Exercise chip focus, plain-text paste,
  deletion and caret retention against tray redraw, page restore and submit.
- **Outbox journeys.** Hold and lose a reply after the write, inspect the same
  cid and serialised anchor on retry, release a stale list, refuse and discard
  an add, and exercise wrong-hub pause with a backlog. Verify intact anchors
  on persisted and pending paints, independent chips, draft restore, checked
  Discard, 409 replacement and id reconciliation, removed-decision salvage,
  history compare, failed storage/read-back, and no draft mutation during
  submit. Test Cite against both a locked form and an in-flight save. Restore
  a popup after its passage moves, verify its current offsets and new
  anchor, and preserve main's unanchored queue and legacy popup cases.
- **Links.** Round-trip an 8,000-unit quote and Unicode, exercise both encoded
  and decoded bounds, and reject malformed base64url, UTF-8, JSON, shape, ids,
  roots and wrong hub/page. Sign in normally to follow an authorised link.
  Verify the same link on a signed-out context yields no document access.
  Check no query or token in copied links, no request/write on fragment
  processing, secure clipboard success and rejection, and selected field
  copy on HTTP. Delete a saved citation, reload, cite a new passage and
  assert the old fragment remains missing. Include competing-tab saves and
  ordinary heading links.
- **Devices.** Start a synthetic authenticated hub on loopback with
  `--port 0` or a port above 18800. Use T3 device tools for iOS Simulator
  Safari and Android Emulator Chrome. On iOS use the host loopback route,
  and on Android use the emulator's host alias. With large text and
  the keyboard open, long-press, drag both handles, Comment, Cut, Cite
  into a decision note, move the citation, reload the draft and follow it
  back to the source. Follow a changed citation and verify no pulse. Check
  safe-area docking, native handles, short portrait and landscape, mobile
  sheets and accessibility focus. On Android verify manual HTTP copy
  from the field. Capture synthetic screenshots and record OS/browser
  versions. After merge, the owner checks long-press, Cite and Go to source
  on their phone through the tunnel. Findings become follow-ups.
- **Evidence.** Give a fresh agent just the saved feedback JSON and synthetic
  plan files. Record whether it finds the intended moved passage and leaves
  the ambiguous one unresolved. Record the acceptance walkthrough from
  `tasks.md` with screenshots for survives edits, never guesses and duplicates.
  With 200 chips loaded, measure 50 plain keystrokes in a note with the draft
  path active. Report median and p95 keystroke-to-next-frame milliseconds,
  browser, machine and viewport. Run the same measurement on a plain note as
  a baseline. Record the measured numbers in the Phase B PR.

Fail-first runs use the prior broken behaviour or an isolated
implementation stub. Each mutation must fail the named assertion in its
intended path. Require completion records from both browsers and distinguish
an assertion failure from a crash, missing case or timeout.

| Blocker | Fail-first case | Mutation the case must kill |
|---|---|---|
| 1. Deleted twin inherits offset | Save a chip, comment, cut and link on the first of two equal-context paragraphs. Delete it so the survivor occupies the offset. Reproduce the three-item rollback list above, and test a twin that differs on both sides after an unrelated edit and after deleting the selected twin. Exercise added twins with a shared or distinct clip | Permit offsets before comparing revisions. Separately use a unique-context gate, accept a shared clip at capture or resolve, or accept multiple exact-context matches |
| 2. Long cut truncates | Cut 8,500 units across text nodes. Reload and edit before the passage. Check its last 500 units, exact trailing endpoint, legacy record and full legacy paint. Comment over the same range, and verify Cite and Copy link both refuse | Clip the cut at 8,000, attach a truncated anchor, or remove the Cite/link selection limit |
| 3. Capture fails its own validation | Cite under a heading of 2,001 `字`, with an astral clipping edge. Submit the chip, persist a cut, and round-trip Copy link. Run the shared boundary cases for metadata, context and range extent | Drop clipping or change a metadata cap on one side only |
| 4. Lone surrogate disagreement | Use escaped lone high and low surrogates in each shared field and a valid escaped pair. JS and Python reject the anchor itself. An annotation add with that field saves as legacy, while invalid citation metadata fails review submission cleanly. Test a chip offset past an existing lone surrogate in notes | Remove either strict anchor check, clip in the middle of a pair, or use strict encoding for the notes offset |

Also mutate legacy dispatch, popup restore, same-cid anchor propagation
and the copied URL constructor. Skip the rebuild after removing an overlapping
legacy span as the mutation for the anchored-interval assertion. Require the
parity, draft, retry and no-query assertions for the other mutations.
Keep all servers on `127.0.0.1`, port 0 or above
18800. Use temporary synthetic credentials without printing them. Use the
existing harness and timeouts.

## Review gates and fallbacks

Fable approved the Phase A design with changes. The conductor checks the
changes and authorises Phase B. Sol stays at high effort for Phase B
because PR #35 failed three review cycles. Opus or Fable reviews the
implementation, eligible by authorship. Run up to three review and fix
cycles, with these third-cycle fallbacks agreed by the conductor as the
owner's delegate.

| Bucket | Gate | Third-cycle fallback |
|---|---|---|
| Legacy migration | Main-equivalent historical paint and ownership, plus anchored comment/cut replay and fallback painter | Restore main's comments and cuts, including capture, logs, matcher and popup restore. They carry no anchors |
| Copy link and `#q=` | Shape and size validation, correct destinations, HTTP copy, no credential or permission transfer | Drop the action and `#q=` handling |
| Core-A | Anchor format, resolver, anchored comments and cuts within the approved legacy scope, the saved `citations` map, and Cite targeting and inserting token text into a plain textarea. Includes form, draft and shared outbox integrity | Return the PR to draft and defer plan 03 |
| Core-B | Inline chip rendering and interaction, caret and editing, keyboard and phone behaviour and editor draft integrity | If Core-A passes, ship it with plain-text citation tokens. The conductor tells the owner |
| Phone acceptance | iOS Simulator and Android Emulator checks for the remaining actions | Hold merge until both pass. The owner's phone check follows merge and carries no release gate |

Build and test Core-A in plain textareas before enabling Core-B so the
fallback is independently exercised. Keep token insertion, targeting and
draft serialisation usable without the rich editor. Validate saved anchors
and `#cite=` on that path. After any fallback, rerun **every**
gate on the reduced tree. Check the specified fallback for removed behaviour
and run the full cases for features still in scope.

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
design for review. Runtime changes and device runs belong to Phase B. The
owner phone check follows merge.
