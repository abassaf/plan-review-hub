# Nested lists, start numbers and the frontmatter card (#47, third attempt): design

Status: revision 2, for the build. Sol's design check of revision 1 (`f76509c`) gave P1
"approve with changes" and P2 "redesign". The conductor approved the build on the changes made
here, and decided the open questions:
- the 12 px sub-list margin stays (0 B);
- quotes and fences never move into items;
- a blank line ends a run;
- one limit of 8 covers quotes and levels together;
- there is no style guide example;
- the field note's shape is assumed, with a synthetic note in the tests. 04b-3 checks the
  shape against the real PRs.

One rule runs through both parts. A saved note is anchored to the text of the page. `hub.js`
measures a selection with `Range.toString()`, stores a `textContent` slice, and restores it
with a `TreeWalker` and `surroundContents`. So every change here moves tags only, never a
character of text. Where a change could not hold to that, the input renders byte-identical to
main.

## P1: nested lists and the ordered start number

### What changes, and what doesn't

- **A run** is what main renders as consecutive lists. It holds items of either kind and their
  continuation lines, up to a blank line or a line that opens any other block. These are main's
  boundaries, read by main's own rules. Main draws a run as flat `<ul>`/`<ol>` elements, a new
  one at each change of kind.
- **Nesting.** An item indented 2 or more columns past the item above it opens a list inside
  that item. Each level is measured from the item above, with a tab reaching the next multiple
  of 4. Bullets and numbers mix at any level.
- **What an item holds is main's.** A quote, fence, table, heading or rule line ends the run,
  as on main.
  - A line that opens no block is a lazy continuation of the item above, as on main. That
    includes an inline-SVG image line straight after an item, which main draws as an `<img>`
    inside the item.
  - A standalone inline-SVG line (after a blank line) renders its `<figure>` outside any run.
  - So a nested run holds `ul`, `ol` and `li`, and each item's inline HTML. Inline markup goes
    5 elements deep at most (`a > em > strong > code > img`); Sol's
    ``[*`**x**`*](https://example.com)`` makes 4.

### The decision: one per run, before any of its HTML is committed

- **Depth.** A run nests only while the quotes around it plus the levels it would reach come
  to at most 8 (`NEST_MAX`). Adjacent ordered and unordered lists are one run, so they share
  this decision.
  - Chromium's parser holds at most 512 open elements: #54 measured 513 in Chromium and 512 in
    WebKit, and #41 saw Chromium rejoin `node 259` to `tail 258` at 260 list levels.
  - A nested run is at most 16 list elements and 5 inline ones deep. With quotes plus levels at
    most 8, the deepest is 8 levels and no quote. A plan page's doc blocks start at depth 8, so
    that is depth 28 at most.
  - By the CSS's numbers, at 320 px the narrowest nested item keeps 24 px (6 quotes and 2
    levels). Phase B measures it.
- **Markers.** The rule covers every `<ol>` the nested rendering would emit, with an implicit
  start (1) or an explicit one.
  - An explicit start is kept while start + the list's own items − 1 ≤ 99. Otherwise the list
    counts from 1, as on main.
  - If any `<ol>` would then end past 99, the whole run keeps main's bytes. Take
    `1. top\n  - child` repeated 1,000 times: main draws 1,000 one-item lists. Nesting would
    join them into one list reaching `1000.`, which Sol measured at 43.2 px, clipped at 320 px.
  - Long flat lists that main already draws with wide markers are main's, and out of scope.
- **Otherwise the run is main's bytes,** for both kinds and every item: flat, with no `start`.
  The same holds for a run with nothing to nest and no start to keep.

### How it is built

- **The quote depth is passed down** as a new `quotes` argument to `md_to_html`. An argument is
  not a stack frame.
- **The common path is main's.** Main's list loop still renders every run into `out`, which
  buffers the page until it is joined.
  - Behind `quotes < 8`, the loop notes two things: an item line that starts with white space,
    and a numbered list whose first marker is not `1.`.
  - A run with neither can't nest or keep a start, so main's buffered entries stand. Under 8 or
    more quotes, the loop is main's code with one false boolean test per item.
- **A run that trips a check is replayed.** At the run's end, `_list_run` takes main's buffered
  entries for the run and the lines between the run's first line and the line main stopped at.
  - Main's own entries give each item's HTML (each `<li>…</li>`), so item content, lazy
    continuations and the run's boundaries are main's by construction.
  - Main's item patterns (`_BULLET_ITEM` and `_OLIST_ITEM`, as one pattern) pick out the item
    lines, for each item's indent, kind and number. A test checks the two give the same answer.
  - It first works out the whole run's structure: levels, each `<ol>`'s items and starts. Then
    it decides, as above. Only if the run nests does it build the nested HTML, which replaces
    the run's buffered entries.
- **Text.** Between two items' text there are as many newlines as main's flat tags had: 1
  within a list, 3 across a change of kind. They go one per gap between tags, from the right,
  with any extra before the first tag.
- **Start value.** It is read from digits of any script, with zeros of any script stripped
  (`٠0７.` is 7). More than 2 significant digits is over 99, so `int()` never sees a long string.
  `start` is written in ASCII digits.

### No new stack frame on the quote path

- **The direct limit.** `test_no_block_renders_less_deep_than_on_main` covers ten block kinds:
  fence, diff fence, paragraph, heading, table, rule, an item with a link, an item with a
  checkbox, a numbered item with a start, and a nested list.
  - For each kind, main's pinned renderer finds its deepest quote depth by bisection, in a
    fresh subprocess with caches warmed at depth 3.
  - Head must then render at that depth and fail one level deeper, again in a fresh process.
  - In one shared process, a bisection's failed probes moved a result by a level, hence fresh
    processes.
  - Sol's probe: a fence 995 deep on 3.9.6 and 996 on 3.14.3; a `fence()` helper lowered both
    by one.
- **The served limit,** a separate guard. A fence at main's served limit (980 quotes on 3.9,
  982 on 3.14) is served cold by a fresh hub process and must return 200 with its code block.
  The limit is found the same way, with main's renderer swapped into a fresh hub process.

### The review path

- **Changed-file views never call `md_to_html`.** They use `diff.parse_blocks`, the budgeted
  `inline_md` and `review._wrap`.
  - A nested item is already its own `list_item` block with `indent`, `ordered` and `start`.
  - The views draw it as `.li .dN`, with the marker as written. Frontmatter is a code block.
- **So nothing is added to #56's budget,** and `diff.py` and `review.py` don't change.
- **Guard.** Cold per-file views of a fixture with nested lists, starts and frontmatter render
  with `md_to_html` and `md_file_to_html` patched to raise. Their HTML and the total charged to
  their budget are pinned to main's values.
- **A review plan's own docs** (`summary.md`) render through the plan renderer, so they can
  change, as any plan doc can. That stays within #56's budgets; the PR says so.

### CSS: 0 B

Nested lists use main's `.md-ul`/`.md-ol` rules. A sub-list keeps main's 12 px bottom margin.

## P2: the frontmatter card, under a stricter rule

### What Sol found in revision 1

Sol tested `hub.js`'s real anchoring in Chromium and WebKit. Hidden characters broke it:
- a saved note on `title:` restored with no visible highlight;
- a native selection left out the hidden characters;
- a note across fields wrapped spaces in spans that became grid items, which moved the date row.

### The rule now

- Every character of main's text stays visible and selectable. No text is hidden, and nothing
  hides a highlight.
- No grid or flex container holds anything an annotation span could wrap.
- Rules carry no text, so they may be hidden.
- Labels and tags only restyle visible text. Tag badges are dropped: they needed hidden quotes
  and brackets.

### The card that fits the rule

Main renders a leading `---` block as a rule, one paragraph and a rule. The card is that HTML
with classes, spans and line breaks added:

```html
<hr class='md-hr fm-hr'>
<p class='fm'><span class='fm-k'>title:</span> <span class='fm-v fm-title'>&quot;Baton: a relay&quot;</span> <br><span class='fm-k'>date:</span> <span class='fm-v'>&quot;2026-06-19&quot;</span> <br><span class='fm-k'>tags:</span> <span class='fm-v'>[&quot;a a&quot;, &quot;b&quot;]</span></p>
<hr class='md-hr fm-hr'>
```

- **Text.** The text nodes, joined, are main's paragraph exactly. Strip the spans, the `<br>`s
  and the added classes, and you have main's bytes. `<br>` has no text, and `Range.toString()`
  and the `TreeWalker` skip it.
- **One field a line.** The space main put between two fields stays in the DOM. It falls at the
  end of a line, where white space collapses as it does anywhere. A highlight that wraps it
  draws nothing, and the highlights around it still do.
- **The look.**
  - `p.fm` is an ordinary block: border, padding and radius. It is not a grid or flex box.
  - Keys are muted, and the title's value is larger.
  - Quotes and brackets show as written.
  - The rules are hidden.
- **Highlights can't move a field.** An annotation span is inline, in an inline context. `.anno`
  has no padding or margin (an inset shadow and, while syncing, a bottom border), so wrapping
  text moves nothing.
- **When it renders.**
  - It is built by escaping each source segment on its own, so the segments join into main's
    escaped text.
  - If `inline_md` would add markup, or the stripped paragraph isn't `html.escape` of the
    joined lines, there is no card.
  - It runs in `md_file_to_html`, the document entry point. The rest of the document (the
    text after the closing `---`, as written, never split and rejoined) renders through
    `md_to_html` and is joined on. P2 adds nothing to `md_to_html`, so either part can
    be reverted alone.
  - A prototype gave main's whole rendering this way for all 5,386 card-shaped documents tried.
- **What makes a card.** The rules are unchanged from revision 1:
  - the document's first line is `---`, and a later line is `---`;
  - every line between is `key: value` at column 0;
  - the value is double-quoted with no `"` or `\` inside; single-quoted with no `'` inside; a
    flow list of non-empty plain or quoted entries, split at every comma (so a quoted entry
    holding one makes no card); or plain, with no YAML indicator first and none of `"'[]{}#*`
    or a backtick, no `: `, and not ending in `:`;
  - main's paragraph holds no inline markup.

  Anything else is main's bytes: ordinary Markdown, where each `---` line is a rule. Exact bytes
  are pinned for: #47's five cases, a `---` inside a fence, a flow mapping, a value with markup,
  quoted or not, a comma inside a quoted list entry, and the synthetic field note's card.
- **`assets/card.css`** holds the card's CSS (487 B, held to 600 B by a test). A plan or
  research page that shows a card links it once; any other page, fallbacks included, never
  does. The shared files gain 0 B.

**P2 survives the rule.** The card is a bordered box with one field a line, muted keys and a
larger title, drawn over main's own visible text. The tag badges are gone.

## Tests (Phase B)

- **Pinned main.** `scripts/testdata/markdown_c4d3993.py` is a byte copy of `c4d3993`'s
  `prh/markdown.py`. A test checks its git blob id, and it is imported as
  `prh.markdown_c4d3993`.
- **Server fuzz.** 100,000 inputs or more (4 seeds × 25,000) offline, and 5,000 in the suite.
  - Every output has main's text, both from `html.parser` and, for the full run, from html5lib
    in a throwaway venv. Every output is well nested.
  - Every byte difference is a nested list, a start or a card.
  - **An independent oracle.** For single runs under 0 to 12 quotes, a separate tree builder
    (parent links, not a stack) gives the exact expected bytes. It decides depth, markers and
    starts on its own, and falls back to the pinned main.
  - With spans, `<br>`s and classes stripped, a card is main's bytes.
- **Goldens.**
  - Nesting and starts, at 7 quotes:
    - a flat run that keeps a safe start;
    - a two-level run of both kinds, which keeps main's bytes.
  - Lists under 8 and 9 quotes, and the 14-quote fixture: each compared directly with main.
  - Lexical and depth edges:
    - `1. a\n- b\n٧. c`;
    - spaces and tabs mixed after a quote's mark is stripped;
    - NBSP;
    - lazy continuations;
    - the two SVG cases, as separate tests;
    - `٠0７.`;
    - escaped HTML;
    - composed inline markup;
    - the implicit-start merge;
    - the 99 boundary.
  - The card's fallbacks and the card itself.
  - `card.css` linked once on card pages, and never on others.
- **Browsers.** The smoke serves the same plans from a hub running main's pinned renderer and
  one running head's. Chromium and WebKit load both at 320, 360 and 1,280 px.
  - **Lists:**
    - each doc's text equals the main hub's;
    - notes saved at offsets taken from the main hub's page highlight exactly their text;
    - every `ol` marker has 8 px inside the `details` clip box, with explicit (`98.`, `99.`)
      and implicit (the merge case, which must stay main's) controls;
    - no nested `li` sits under more than 8 lists and quotes.
  - **Card:**
    - notes are saved on the main hub and on the head hub: wholly inside the card, on `title:`,
      entering it, leaving it and crossing it, and on the second `repeat` after it;
    - each restores on the head hub with visible highlight rectangles;
    - each field's position is the same before highlighting, after it and after a reload.
- **Controls.** Each must fail the checks it targets in both browsers, through
  `--check-mutant`:
  - `--stub`, as now;
  - `--mutant nocap`, no depth cap;
  - `--mutant cardtext`, a card whose text differs;
  - `--mutant cardhide`, every character kept but the keys hidden, so a highlight vanishes;
  - `--mutant cardmove`, the card laid out as a grid, so a highlight moves a field.
- **Speed.** Paired cold full-page renders of the large plan page against main, within +1 ms,
  and plan-00's gzipped size (main: 60,954 B).

| Mutation | Caught by |
|---|---|
| No cap | depth golden; fuzz oracle; smoke cap check; `--mutant nocap` |
| Quotes or levels left out of the count | depth goldens at 7 and 8 quotes; fuzz oracle; smoke |
| The 99 limit removed, explicit or implicit | marker goldens; fuzz oracle; smoke marker checks |
| An SVG or quote line moved into an item | the two SVG goldens; fuzz |
| A decision per list, not per run | fuzz oracle; golden for both kinds side by side |
| A frame on the quote path | the direct-limit test; the served-limit test |
| A card whose text differs | strip-to-main golden; fuzz; smoke text; `--mutant cardtext` |
| A hidden character or highlight | smoke rectangles; `--mutant cardhide` |
| A field moved by a highlight | smoke positions; `--mutant cardmove` |
| A step added to the review views | the raising-renderer guard; pinned HTML and charges |

## Each lesson in #47, and what answers it

| # | From #47 | Design | Test |
|---|---|---|---|
| 1 | Body: the card changed the page's text, so a note moved | Main's text, all of it visible | strip golden; smoke |
| 2 | Body: `**Notice**` fell back to a code block, and a note moved | Main's bytes | pinned golden; smoke note |
| 3 | Body: `title:` emitted nothing, and a note moved | Main's bytes | pinned golden; smoke note |
| 4 | Body: Chromium reparses 260 levels | Quotes + levels ≤ 8 | smoke staircase; cap check |
| 5 | Body: text in both browsers | A main hub and a head hub in one smoke run | smoke at 3 widths |
| 6 | Body: reuse cycle 2's fixes | Indent from the item above; digit values; newlines between tags | goldens; oracle |
| 7 | Body: `[a,,b]`, a bare `-`, `"a\q"` | Main's bytes | pinned goldens |
| 8 | Body: 55 levels at 360 px | At most 8 | smoke widths |
| 9 | Comment: an SVG in a quote moved into an item | Only main's lazy continuations join an item | two SVG goldens; smoke #54 case |
| 10 | Comment: a fence 980 quotes deep, plus a frame | Main's code under 8 quotes | direct and served limit tests |
| 11 | Comment: decide per list, before emitting | One decision per run, before its HTML is built | oracle |
| 12 | Comment: last number ≤ 99, every marker at 320 px | Every `<ol>`, implicit or explicit | marker goldens; smoke controls |
| 13 | Comment: note offsets from main's rendering | Taken from the main hub | smoke notes |
| 14 | Comment: lists of both kinds share one decision | A run spans both kinds | golden; oracle |
| 15 | Comment: 14 quotes around 8 levels | Past 8, so main's | 14-quote golden; smoke |
| 16 | Plan 04: the field note shows as a card | Card over main's visible text | golden; smoke card page |

## Fallback, agreed before review

- At most three GPT Sol cycles on the build, each with a verdict for P1 and one for P2.
- A part still blocked after cycle 3 is reverted with revert commits, newest first, and the
  other part merges if it passed. If both are blocked, the PR goes back to draft and #47 gets
  the lessons.
- The test scaffolding shared by both parts (the pinned main, the fuzz harness and the smoke's
  main hub) is its own commit, before either part, so each part's commits can be reverted alone.
- The design check does not count as a cycle.
