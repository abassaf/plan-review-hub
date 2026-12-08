# Nested lists, start numbers and the frontmatter card (#47, third attempt): design

Status: Phase A, for the conductor's design check. No product code yet. Base `c4d3993`.

One rule runs through both parts. A saved note is anchored to the text of the page: `hub.js`
reads the `textContent` of the `[data-srckey]` container and stores `gstart`/`gend` into it.
So every change here moves tags only, never a character of text, in the server's HTML and in
both browsers. Any input where a change could not hold to that renders byte-identical to main.

## P1: nested lists and the ordered start number

### What changes, and what doesn't

- **A run** is what main renders as consecutive lists: items of either kind and their
  continuation lines, up to a blank line or any other block. These are main's own boundaries,
  unchanged. Main draws a run as flat `<ul>`/`<ol>` elements, a new one at each change of kind.
- **Nesting.** An item indented 2 or more columns past the item above it opens a list inside
  that item. Each level is measured from the item above, with a tab reaching the next multiple
  of 4 (#41's cycle 2 rule). Bullets and numbers mix at any level.
- **Start numbers.** An `<ol>` takes its first number as `start` only while its last number
  (start + its own items − 1) is at most 99.
- **Only items move into an item.** A quote, fence, table, heading or rule line ends the run
  exactly as on main, and so does a blank line. So a nested run holds `ul`, `ol` and `li`,
  and each item's inline HTML: `a`, `strong`, `em`, `code`, `img` and `span.chk`, at most 3
  deep. A doc's own HTML is escaped. An inline-SVG image line inside a run is a continuation
  line, and main draws it as an `<img>` too.
- **This is narrower than #54 on purpose:** both of #54's final blockers came from moving
  quotes into items. A numbered step broken by a fence still counts on: the list after the
  fence takes its number as `start` (`1. a`, a fence, `2. b` → `<ol start='2'>`). So does a
  numbered list whose items have blank lines between them.

### The depth rule: one decision per run

- **`NEST_MAX = 8`.** A run nests only while the quotes around it plus the levels it would
  reach come to at most 8. Otherwise the whole run renders byte-identical to main: both kinds,
  every item, flat, with no `start`. The quotes are `md_to_html`'s recursion depth, passed down
  as a new argument (an argument is not a stack frame). Adjacent ordered and unordered lists
  are one run, so they share one decision.
- **Why 8: depth.**
  - Chromium's parser holds at most 512 open elements; #54 measured 513 in Chromium and 512 in
    WebKit. Chromium rejoined `node 259` to `tail 258` at 260 list levels, which is 520
    elements.
  - A run holds at most 2 elements a level and 3 inline ones, under its quotes. With quotes +
    levels ≤ 8, the most is 8 levels and no quote: 19 elements. On a plan page the doc's blocks
    start at depth 8, so that is depth 26 at most, about 20 times below the limit.
  - Nesting adds at most 14 levels to main's DOM. Nothing under 8 or more quotes is touched, so
    main's own behaviour past the limit (deep quotes, an SVG past 512) stays byte for byte.
- **Why 8: width,** by the CSS's own numbers (Phase B measures them in both browsers).
  - At 320 px a doc's text column is 254 px. A list level takes 22 px and a quote 31 px.
  - At the cap, the narrowest nested item keeps 24 px (6 quotes and 2 levels), and an 8-level
    list keeps 78 px. Main already leaves 15 px for a flat list under 7 quotes.
  - Every marker stays inside the card. #47's "14 quotes around an eight-level list" is 22
    against the cap of 8, so it stays flat.
- **Why 8: real documents.** The deepest list in the repo's 14 Markdown files nests 2 levels.

### How it is built: the common path is main's code

- **Main's list loop stays.** It is still the only code a list under 8 or more quotes passes
  through. It gains two checks, each a boolean test: an item line that starts with white space,
  and a numbered list whose first marker is not `1.`. Without either, nothing can nest or keep a
  start, so the run is main's HTML because main's code made it.
- **Only a run that trips a check is read again.** When such a run ends under fewer than 8
  quotes, `_list_run` reads it again from its first line. It counts the levels and starts of the
  whole run, then decides, before it builds any HTML: nest the whole run, or keep main's. If it
  nests, its HTML replaces main's for that run, all of it.
- **Text.** Between two items' text there are as many newlines as main's flat tags had: 1
  within a list, 3 across a change of kind. They go one per gap between tags, from the right,
  with any extra before the first tag (`_spaced`, #41 cycle 2 and #54).
- **Start value.** It is read from digits of any script, with leading zeros of any script
  stripped. More than 2 significant digits is over 99, so `int()` never sees a long string.
  This replaces the 10-digit guard. `start` is written in ASCII digits.
- **Two scratch prototypes, measured against `c4d3993`** (not committed):
  - The shape above: 20,000 fuzzed documents gave no text difference from main, and all were
    well nested. Every byte difference was a nested list, a start or a card.
  - The first prototype decided again on each change of kind. When a whole run was too deep,
    it nested the run's later lists. Its text still matched, so only a per-run check finds this:
    the fuzz below has a single-run property for it.
  - Rendering the lines after a card's closing `---` on their own, then joining, gave main's
    whole rendering for all 5,386 card-shaped documents tried (used in P2).

### No new stack frame on the quote path

- **Under 8 or more quotes, every block renders through main's code.** The new checks are inline
  in `md_to_html`, with no call. `_list_run` runs only under fewer than 8 quotes, and P2 adds
  nothing to `md_to_html`.
- **`test_no_block_renders_less_deep_than_on_main`.** For each kind, the deepest quote depth
  that still renders is found by bisection, for main's pinned renderer and for head's. Each
  search runs in a fresh subprocess with caches warmed at depth 3. The two must be equal.
  - The kinds: fence, diff fence, paragraph, heading, table, rule, an item with a link, an item
    with a checkbox, a numbered item with a start, and a nested list.
  - In one shared process, the bisection's own failed probes moved one result by a level (a
    cold `re` template compile is the deepest call), hence a fresh process for each search.
  - The prototype: equal for all ten kinds on 3.9.6 and 3.14.3 (a fence 995 and 996 deep,
    called directly).
- **Through a request.** Sol's case is a fence 980 quotes deep, 982 on 3.14. Served by a hub,
  it must return 200 with its code block. On other Pythons the depth is main's, measured through
  the same render path with the pinned renderer swapped in.

### The review path

- **Review pages never call `md_to_html`.** `prh/diff.py` parses a file into blocks.
  - A nested item is already its own `list_item` block, with `indent`, `ordered` and `start`.
    `_key` holds the indent, and `_list_openers` gives an ordered list's start to alignment.
  - `review._wrap` draws an item as `<div class='li dN' data-m='…'>`, with the marker as written
    and the indent as `d0` to `d4`. Frontmatter is a block of its own, drawn as a code block.
- **So nothing is added there.** Nested lists, start numbers and frontmatter already pass
  through block alignment and the views. `diff.py` and `review.py` don't change, and nothing new
  is charged to #56's budget.
- **A review plan's own docs** (`summary.md`) are plan docs. They render through
  `md_file_to_html` as on any plan page, outside the per-file budget, as on main.
- **Guards.**
  - The review views render with `md_to_html` and `md_file_to_html` patched to raise.
  - The bench resume's review HTML, and the total charged to its budget, are pinned to main's.

### CSS: 0 B

- Nested lists use main's `.md-ul`/`.md-ol` rules: 22 px a level, and the browser's own nested
  bullets.
- One difference from #54: a sub-list keeps main's 12 px bottom margin. Making it 0 needs
  `:not(li)>` in the existing rule, +16 B, which does not fit beside #59 without a deletion.
- I found no dead CSS to delete: the classes that look unused (`ci-*`, `fi-*`, `line-*`) are
  built in `hub.js` and `pages.py`.
- **Conductor:** accept the 12 px, or approve +16 B and say what pays for it.

## P2: the frontmatter card, under text identity

### What main renders

A leading `---` block renders on main as a rule, one paragraph and a rule. It is not a setext
heading: `---` is read as a rule before it can end a paragraph. For a field note's shape:

```html
<hr class='md-hr'>
<p>title: &quot;Baton: a relay&quot; date: &quot;2026-06-19&quot; tags: [&quot;a a&quot;, &quot;b&quot;]</p>
<hr class='md-hr'>
```

### The card is that HTML, with classes and spans added

```html
<hr class='md-hr fm-hr'>
<p class='fm'><span class='fm-k fm-x'>title:</span> <span class='fm-v fm-title'><span class='fm-x'>&quot;</span>Baton: a relay<span class='fm-x'>&quot;</span></span> <span class='fm-k'>date:</span> <span class='fm-v'><span class='fm-x'>&quot;</span>2026-06-19<span class='fm-x'>&quot;</span></span> <span class='fm-k'>tags:</span> <span class='fm-v'><span class='fm-x'>[&quot;</span><span class='fm-tag'>a a</span><span class='fm-x'>&quot;, &quot;</span><span class='fm-tag'>b</span><span class='fm-x'>&quot;]</span></span></p>
<hr class='md-hr fm-hr'>
```

- **Only tags change.** The elements are main's, in main's order, so `hub.js`'s block list for
  scroll restore is unchanged. Remove the spans and the added classes, and you have main's
  bytes.
- **How it looks.** CSS hides `.fm-x` and `.fm-hr`. `display:none` keeps them in the DOM, so
  `textContent` and saved offsets don't change.
  - `p.fm` is a two-column grid. White space between grid items is not drawn.
  - The title shows large, with its key hidden. Other keys are muted labels.
  - A list's entries are tag badges; its brackets, quotes and commas are hidden.
- **How it is built.** Each source segment is escaped on its own. `html.escape` works one
  character at a time, so the segments join into main's escaped text exactly.
- **Checked as it renders.** If `inline_md` would add any markup to the joined lines, or the
  paragraph with its spans stripped is not `html.escape` of them, there is no card.
- **Where it runs.** `md_file_to_html`, the document entry point, calls `_card` only when the
  text starts with `---`. The rest of the document renders through `md_to_html` as before.
  Main's blocks keep no state from one block to the next, so the result equals main's whole
  rendering, joined.
  - A quote never reaches it.
  - P2 adds nothing to `md_to_html` or its recursion.
  - Either part can be reverted on its own.

### What makes a card; anything else renders byte-identical to main

- **Where.** The first line of the document is exactly `---`, a later line is exactly `---`,
  and there is at least one line between them.
- **Lines.** Every line between is `key: value`, starting at column 0. The key matches
  `[A-Za-z_][A-Za-z0-9_-]*`; after it come a colon and spaces.
- **Values.** A value is one of these:
  - `"double-quoted"`, with no `"` or `\` inside;
  - `'single-quoted'`, with no `'` inside;
  - a flow list `[…]` of one or more non-empty entries, each quoted as above or plain;
  - plain: no YAML indicator first; no quotes, brackets, braces, `#`, `*` or backtick; no `: `;
    not ending in `:`.
- **Markup.** Main's paragraph must hold no inline markup: bold, italic, code, a link and an
  image each mean main's bytes.
- **#47's cases all render as main's bytes:**
  - `---\n**Notice**\n---` has no key;
  - `title:` has no value;
  - `tags: [a,,b]` has an empty entry;
  - a bare `-` is a list on main;
  - `"a\q"` holds a backslash.
- **The field note.** The real field notes make a card. They have a title with a `: ` inside
  quotes, a quoted date and status, and a flow list of quoted tags with spaces.
  - I did not read the 3–4 Dec hub's copy, which is off limits. The golden uses a synthetic
    note of the same shape.
  - **Conductor:** confirm that the field note in the acceptance criterion has this shape.
- **`card.css`.** The card's CSS goes in a new `assets/card.css`. The draft measures 510 B.
  Like `review.css`, it is linked only by a page whose rendered docs hold `<p class='fm'>`: a
  plan page or a research doc page. The three shared files gain 0 B.

**P2 is viable.** Text identity leaves a usable card: a title, labelled rows and tag badges,
drawn by CSS over main's own text.

## Both parts: size, speed, sameness

- **Size.**
  - Shared CSS + JS is 50,209 B on main, and stays 50,209 B (+0).
  - With #59 it is 50,390 B, under the test's strict `< 50,400`, which leaves 9 B.
  - `card.css` is new: about 510 B, held to 600 B by the budget test, which also lists it among
    the assets. #59 adds `sync.js` to that list, a one-line conflict.
- **Speed.** The prototype measured `md_to_html` over plan-00's five docs and its diff doc:

  | Python | Main | Prototype | Change |
  |---|---|---|---|
  | 3.9.6 | 4.94 ms | 5.02 ms | +0.08 ms |
  | 3.14.3 | 3.45 ms | 3.51 ms | +0.06 ms |

  - A first prototype that read every run twice cost +0.7 to +1.0 ms. That is why lists now go
    through main's loop with the two checks.
  - Expected on the cold large plan page: about +0.1 ms, against the 1 ms allowance.
  - The bench's lists are flat and its docs don't start with `---`, so plan-00's page should be
    byte-identical. Its gzipped size should then stay 59.5 KB.
  - The resume review page should be byte-identical, and stay within 150 ms and 48 KB.
- **Sameness.**
  - A plan page with no nested list, no list starting other than at 1, and no card-shaped
    `---` block is byte-identical to main, by construction.
  - Of the repo's 14 Markdown files, 8 are byte-identical. The 6 that differ all nest, and all
    14 are text-identical: `README.md`, `SKILL.md`, `plan-format.md`, `remote-review.md`,
    `review-mode.md` and the dark-mode proposal.

## Phase B tests, against the bar

- **Pinned main.** `scripts/testdata/markdown_c4d3993.py` is a byte copy of `c4d3993`'s
  `prh/markdown.py`. A test checks its git blob id, and it is imported as `prh.markdown_c4d3993`.
- **Server fuzz.** 100,000 inputs or more (4 seeds × 25,000), with 5,000 in the suite.
  - Inputs: runs of both kinds at varied indents (spaces, tabs, NBSP, U+3000) and with start
    numbers (Unicode, zero-padded, 10 digits); 0 to 12 quotes; fences, quotes and inline-SVG
    lines after items; checkboxes; inline Markdown; CRLF.
  - A third of inputs are a single run under 0 to 12 quotes. A sixth start with a
    frontmatter-shaped block.
  - Every output must have main's text (`html.parser`; html5lib too in a throwaway venv for the
    full run) and be well nested. Every byte difference must be a nested list, a start or a card.
  - A single run nests if and only if quotes + levels ≤ 8. Otherwise it is main's bytes; when it
    nests, it equals the uncapped rendering.
  - A card with its spans and classes stripped is main's bytes.
- **Browsers.** The smoke serves the same plans from two hubs: one renders with the pinned main
  renderer, one with head's. Chromium and WebKit each load them at 320, 360 and 1,280 px.
  - Each doc's text must equal the main hub's.
  - **Saved notes:** offsets are taken from the main hub's page and written to the head hub's
    state. Each note must highlight exactly its text.
  - **Markers:** every `ol[start]` marker has 8 px inside the `details` clip box. A list going on
    to `100.` is the control, and must be found clipped.
  - **The cap:** no nested `li` sits under more than 8 lists and quotes.
- **Controls.**
  - `--stub` works as now.
  - `--mutant nocap` serves the head hub from a temporary copy with `NEST_MAX = 10**6`.
    `--mutant cardtext` serves one whose card drops a hidden character.
  - `--check-mutant` passes only when the list or card pages fail in both browsers: by text in
    Chromium, and by the cap check or text in WebKit.
- **The browser corpus:**
  - #41's 260-level staircase;
  - #54's leaf, inner, outer and tail case (489 quotes in an eighth-level item);
  - #54's inline SVG past the limit inside a quote after an item;
  - the 980-quote fence;
  - quotes + levels at 8 and at 9, for every split;
  - a sample of #54's 224 shapes;
  - `98.`, `99.`, `٧.`, `007.` and 10-digit markers;
  - lists of both kinds side by side;
  - the five card fallbacks and the field-note card, each followed by `repeat` twice, with a
    note on the second;
  - a later doc on the same plan page, with a note.
- **Goldens** in `test_hub.py` for nested lists, start numbers and the card. The suite runs on
  3.9 and 3.15 under `-X dev -W always::ResourceWarning`, with `validate_skill.py --smoke
  --bench`.

| Mutation | Caught by |
|---|---|
| No cap (`NEST_MAX = 10**6`) | `test_a_run_nests_only_while_its_quotes_and_levels_come_to_8`; fuzz; smoke staircase (Chromium text, both browsers' cap check); `--mutant nocap` |
| Quotes left out of the count | the same golden (2 levels under 7 quotes is main's bytes); fuzz; smoke: an 8-level list under 500 quotes |
| Levels left out of the count | the same golden (a 9-level run is main's bytes); smoke staircase |
| A quote, fence or inline-SVG line moved into an item | `test_a_quote_fence_or_svg_line_ends_a_run_as_on_main`; fuzz; smoke: #54's SVG case |
| The 99 limit removed | `test_a_start_stays_only_while_the_last_number_is_at_most_99`; smoke marker check |
| A frame added on the quote path (#54's `fence()`) | `test_no_block_renders_less_deep_than_on_main`; the served 980/982 fence |
| A card whose text differs | `test_a_card_is_mains_html_with_spans_and_classes_added`; fuzz; smoke text and note; `--mutant cardtext` |
| A decision per list instead of per run | fuzz single-run property; golden for lists of both kinds side by side |
| A step added to the review views | `test_review_views_never_render_markdown`; the pinned review HTML and budget total |

## Each lesson in #47, and what answers it

| # | From #47 | Design | Test |
|---|---|---|---|
| 1 | Body: the card changed the page's text, so a note moved | The card is main's HTML with spans and classes added | strip-to-main golden; fuzz; smoke note after the card |
| 2 | Body: `---\n**Notice**\n---` fell back to a code block and a note moved | No card: main's bytes, never a code block | golden; smoke note on the second `repeat` |
| 3 | Body: `---\ntitle:\n---` emitted nothing and a note moved | No card: main's bytes | golden; smoke note |
| 4 | Body: Chromium reparses 260 levels | Quotes + levels ≤ 8 | smoke staircase in both browsers; cap check |
| 5 | Body: test text in both browsers, not only on the server | Main hub and head hub in one smoke run | smoke text at 3 widths |
| 6 | Body: reuse cycle 2's fixes | Indent from the item above; start from digit values; newlines between tags | goldens; fuzz |
| 7 | Body, lower risk: `[a,,b]`, a bare `-`, `"a\q"` | Each is main's bytes | golden |
| 8 | Body, lower risk: 55 levels at 360 px | At most 8; the narrowest item keeps 24 px at 320 px | smoke width and marker check at the cap |
| 9 | Comment, blocker: an SVG in a quote moved into an item | Only items move into an item; nothing under 8 quotes is touched | golden; smoke #54 case |
| 10 | Comment, blocker: a fence 980 quotes deep, plus a frame | Main's code under 8 quotes; no new call there | fresh-process depth test; served fence |
| 11 | Comment: decide per top-level list, before emitting | `_list_run` decides for the whole run, then builds; main's HTML is replaced whole or kept | fuzz single-run property |
| 12 | Comment: last number ≤ 99; every marker at 320 px; `details` clips | Start kept only while the last number ≤ 99 | smoke marker check with a `100.` control |
| 13 | Comment: note offsets from main's rendering | Taken from the main hub in the same run | smoke notes |
| 14 | Comment, lower risk: lists of both kinds share one decision | A run spans both kinds | golden; fuzz |
| 15 | Comment, lower risk: 14 quotes around 8 levels | 22 is past 8: flat | smoke at quotes + levels = 8 and 9 |
| 16 | Plan 04: the field note shows as a card | Quoted values, a `: ` in quotes and quoted tag lists make a card | golden; smoke card page |

## Choices worth checking

1. Quotes and fences never move into items, unlike #54.
2. A blank line ends a run, as on main. A sub-item after a blank line starts a new list.
3. One limit for quotes and levels together (8), instead of #54's two (8 and 64).
4. The 12 px margin below a sub-list (0 B), or +16 B to remove it.
5. The card shows every key but the title's as a label. Only `title` is drawn differently, and
   any flow list becomes badges.
6. The card's CSS is in its own file. The style guide gets no card example.

## Fallback, agreed before review (also in the PR body)

- At most three GPT Sol cycles on the build, each with a verdict for P1 and one for P2.
- A part still blocked after cycle 3 is reverted with revert commits, newest first, and the
  other part merges if it passed. If both are blocked, the PR goes back to draft and #47 gets
  the lessons.
- Each part has its own commits. P2 does not touch `md_to_html`. Shared files (`test_hub.py`,
  `plan-format.md`, the smoke script) get each part's additions in separate places, and each
  revert is rehearsed in a throwaway clone before review.
- This design check does not count as a cycle.
