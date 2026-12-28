# Plan format reference

This document defines the schemas for all JSON files read and written by plan-review-hub.

---

## plan.json (input — one per plan)

Location: `<plansDir>/<id>/plan.json`

```jsonc
{
  // Required
  "id":      "api-versioning",         // unique slug; used in URLs and filenames
  "num":     "01",                     // display number (string; "01", "02", …)
  "title":   "API versioning strategy",
  "tagline": "One-line summary shown on the hub index.",

  // Optional metadata
  "branch":  "feat/api-versioning",    // git branch this plan will be built on
  "effort":  "M — 3 files, ~200 LOC", // free-form effort estimate
  "risk":    "Low (additive only)",    // free-form risk level
  "headline": "Inline HTML shown in the Overview box on the plan page (see Inline HTML below).",

  // Markdown files to render (relative paths inside the plan folder)
  // Rendered in order; each appears in a named collapsible section.
  // One that resolves outside the folder is left out (see Linked files below).
  "docs": ["proposal.md", "tasks.md"],

  // UI mockups — self-contained HTML files inside the plan folder, rendered in a
  // "Proposed UI" card as sandboxed iframes. Use for screens the plan introduces
  // or redraws when there is no fork to choose between. Omit for non-UI plans.
  "mockups": [
    {
      "file":    "mockups/orders-screen.html", // relative to the plan folder
      "title":   "Orders screen",              // optional heading above the frame
      "caption": "After phase 2."              // optional line under the frame
    }
  ],

  // Structured decision questions shown in the feedback form
  "decisions": [
    {
      "id":      "compat_strategy",          // unique within this plan
      "q":       "Backward-compatibility approach",
      "help":    "Hint text shown under the question.",
      "options": [
        {
          "v":           "redirect",          // the value stored in feedback JSON
          "label":       "301-redirect for 6 months, then drop",
          "recommended": true,                // optional: shows a "recommended" hint
          // Optional UI mockup for this option. If ANY option in a question has
          // one, the whole question renders as a side-by-side grid of frames so
          // the reviewer compares the designs instead of reading about them.
          "preview":     "mockups/redirect.html"
        },
        { "v": "parallel", "label": "Keep both routes indefinitely" },
        { "v": "gone",     "label": "Return 410 immediately (breaking)" }
      ],
      "default": "redirect"                  // pre-selected value on first load
    }
  ]
}
```

A review plan (`"kind": "review"`, one per branch under review) adds a `review`
object and `docs` entries that are objects with `before` and `after` snapshots. See
[Review plans](#review-plans) below.

### Wrong-shaped fields

A field that holds the wrong type is handled so the rest of the plan still shows:

- **Text fields** (`id`, `num`, `title`, `tagline`, `branch`, `effort`, `risk`,
  `headline`): `null` counts as left out. Any other value that is not a string makes
  `plan.json` invalid. A plan in the plans folder is then not listed, while an OpenSpec
  change or a sub-hub takes its defaults, as when it has no `plan.json`.
- **Lists and objects** (`docs`, `mockups`, `decisions`, a decision's `options`):
  one of the wrong type, such as `"docs": 5` or an object where a list goes, counts as
  left out, as `null` does. An item of the wrong type in a list is skipped on its own.
  A `docs` item is a file name or a review entry (an object), and a `mockups` item a
  file name or an object.
- **An item's own fields** follow the same rules one level down. Its text fields
  (`id`, `q`, `question`, `help` and `notePlaceholder` for a decision; `v`, `value`,
  `label` and `preview` for an option; `file`, `title` and `caption` for a mockup) may
  be `null`; any other non-string skips the item, and so does a decision with no `id`
  or an option with no `label`. A decision whose `options` is not a list has none.

A findings audit (below) follows the same rules: its `findings` and `pattern`, and a
finding's `before` and `after`, are lists and objects, and its text fields are `id`,
`title`, `planId`, `why` and `summary` (`file`, `explanation`, `verdict` and `ref` for a
finding; `buggy` and `correct` for the pattern; `text` and `kind` for a line). An audit
whose own text field is not a string is not listed. A finding's `status` shows as
written, but a finding whose `status` is a list or an object is skipped.

### Linked files

The hub does not show documents linked in from outside the folder it lists them from. Links
are resolved first (symlinks, and junctions on Windows), then:

- A plan's documents must be inside its plan folder, and that folder inside the plans
  directory (`openspec/changes` for OpenSpec plans). Otherwise the page leaves the document
  out. This covers a link to another plan's file, and a `docs` entry with `..` or an
  absolute path that leaves the folder.
- A findings audit must be inside the audits directory, and a research document
  (`research/*.md` beside the plans directory, else in the state directory) inside that
  `research` folder. Otherwise it is not listed, and its URL returns 404.

A link that stays inside its folder works, and the audits or research folder may itself be
a link. To share a document between plans, copy it into each plan folder.

### Mockup files

Served at `/mock/<plan-key>/-/<path>` from the plan folder only — paths that escape it,
and extensions outside `.html .css .svg .png .jpg .jpeg .webp .gif`, return 404. So do
absolute paths, `..` segments, backslashes, and a plan folder that is a symlink to somewhere
outside the plans directory.

Frames are sandboxed with scripts allowed and no same-origin access: mockup JS may drive a
toggle or tab, but runs in an opaque origin with no access to the hub's cookies, state, or
parent page. Never add `allow-same-origin` alongside `allow-scripts`. Subresources are
limited to inline and `data:` content, so mockups must be self-contained. HTML mockups
opened directly get the same limits from a `Content-Security-Policy` header, and SVG files
opened directly run no scripts. This limits subresources only: a script can still navigate
its own frame to another URL. See `SKILL.md` §"UI mockups" for authoring rules.

### Inline HTML

A plan's `headline` and an audit's `why` may contain a little HTML. The hub rebuilds it
from an allowlist before it shows it, because plan text can come from somewhere you do not
trust, such as a branch, an issue or a pasted brief.

- Allowed tags: `<p> <br> <strong> <b> <em> <i> <code> <ul> <ol> <li> <a>`.
- The only attribute kept is `href` on `<a>`, and only for the link schemes Markdown
  documents allow (below). A link to another scheme keeps its text and loses its `href`.
  Every other attribute, including `id`, `class`, `style` and `on…` handlers, is dropped.
- Another tag is dropped and its text kept. These are dropped with everything inside them:
  `script style template iframe object noscript textarea title svg math xmp noembed
  noframes plaintext select`. Comments, doctypes, processing instructions and CDATA
  sections are dropped too.
- Character references such as `&amp;` and `&lt;` are decoded once and escaped again, so
  they show as written. A link is decoded as a browser decodes it, so `?a=1&copy=2` keeps
  its `&copy`. Unclosed tags are closed and stray end tags dropped.

### Markdown documents

Write `plan.json` and Markdown files in UTF-8. (A file in the system's own encoding, as
older hubs read on Windows, still loads.) Links may be `http:`, `https:`, `mailto:`,
relative or `#fragment`; a link to any other scheme, such as `javascript:` or `file:`,
shows as plain text.

#### Diagrams

An SVG drawn inline takes the page's text colour through `currentColor`, so it reads in light
and dark themes. Two kinds of line draw one, each on a line of its own:

- `![alt](/hub-assets/name.svg?inline)`, a file in the shared `assets/` folder.
- Raw HTML: `<svg …>…</svg>`, or `<figure>` holding one and, after it, an optional
  `<figcaption>`. The figure's own attributes are dropped and the caption keeps only the
  tags allowed in inline HTML (above).

An inline SVG figure must be on a single line, a bare `<svg>` or a `<figure>` alike.

The SVG is rebuilt from an allowlist of shape, text and presentation elements and
attributes. Scripts, event handlers, `<foreignObject>`, links and images go, ids are
prefixed so they cannot clash with the page's, and `url()` may point only inside the SVG.
`var(--name, fallback)` in a presentation attribute is kept.

A `<style>` element never reaches the page, because its CSS could restyle the hub around
it. A file from `assets/` that has one is shown as an image instead, which keeps its look
but not the theme's colour. A raw HTML diagram has no file to show that way, so its
`<style>` is dropped and the rest drawn: write its colours as attributes, such as
`fill="currentColor"` or `fill="var(--accent, #7c3aed)"`. An attribute whose value would
load something, such as `url()` to outside the SVG, is dropped and the rest drawn. An SVG
with a `class` attribute, a `style` attribute that sets more than presentation properties, a
DTD, or anything that is not well-formed XML is not drawn. A raw HTML line that is not one
clean figure, or spans several lines, renders as it always has: an ordinary paragraph, its
HTML escaped and any Markdown in it, such as an image, rendered. In a code fence, a diff, or
a reviewed file's views it is always text.

#### Diffs

A fence that opens with ` ```diff ` shows `+`, `-` and `@@` lines in colour, with the signs
in a gutter. A long line scrolls inside the block. The line counts in `@@ -a,b +c,d @@` say
where a hunk ends: inside one, a line starting `---` or `+++` is a change, and outside it
names a file. The colour is added by the page's
script, so without JavaScript the fence is a plain code block.

#### Lists

- An item indented 2 or more columns past the item above it starts a list inside that item.
  A tab reaches the next multiple of 4. Bullets and numbers mix at any level.
- A numbered list starts at its first number, such as `3.`, while its last number is 99
  or less. Otherwise it counts from 1.
- A run of lists ends at a blank line or at a line that starts another block (a quote,
  fence, table, heading or rule). Such a block never moves into an item.
- Nesting is limited. A run reaches at most 8 levels together with any quotes around it.
  A run that would go deeper, or would number a list past 99, shows each list flat, as
  hubs before #47 did. Its text stays the same either way, so notes keep their place.

#### Heading links

Every heading has an id, so you can link to a section, as in
`/plan/api-versioning#proposal--rollout`, or `[the rollout](#proposal--rollout)` in a
document of the same plan. The link opens the document if it is closed.

An id is `<document>--<heading>`:

- `<heading>` is the heading's text in lower case, with punctuation and symbols dropped and
  spaces and underscores turned into hyphens. Letters of any script are kept, and the text
  is cut at 64 characters. A heading with nothing left is `section`.
- A repeated heading in one document gets `-1`, `-2` and so on.
- `<document>` is the file name without `.md`. A name that is not already in the form
  above plus `.md` (it has capitals or spaces, say) is turned into that form and gets `_`
  and six characters of a hash of the name, so that two documents never share ids. For a
  research document, at `/docs/<name>`, there is no hash.

An id depends on the heading's words and its document's name, so it does not move when
other documents are added, removed or renamed, with two exceptions. The same file listed
twice repeats its ids, and a link goes to the first. Two names that share both the form
above and the six characters of the hash are told apart by `-2` on the later one, so
adding or removing one can move the other's links. Renaming a heading or a file changes
its ids.

#### Frontmatter

A document that opens with simple frontmatter shows it as a card, one field a line:

```
---
title: "Baton: a relay"
date: "2026-06-19"
tags: ["a a", "b"]
---
```

A block makes a card only when all of these hold:

- **Where it is.** The file's first line is exactly `---`, with nothing before it, not even a
  space or a byte order mark. The block ends at the next line that is exactly `---`, which may
  be the file's last line.
- **Its lines.** At least one line comes between, and each is one field at the start of the
  line: a key, a colon, one or more spaces and a value. A key is a letter or `_`, then any
  letters, digits, `_` or `-`. A tab after the colon, or a space at the end of the line, means
  no card.
- **Its values.** Each value is one of these:
  - quoted with `"`, with no `"` or `\` inside, or quoted with `'`, with no `'` inside;
  - a list in brackets, split at every comma. Each entry, trimmed, is quoted as above or plain
    with no comma, and none is empty. So a quoted entry can't hold a comma: `tags: ["a,b"]`
    makes no card;
  - plain. It doesn't start with any of `-?:,[]{}#&*!|>'"%@` or a backtick. It holds no quote,
    bracket, brace, `#`, asterisk or backtick, and no colon followed by a space, and it doesn't
    end with a colon. So `note: word:` makes no card.
- **No inline Markdown.** The lines are read together, as one paragraph, and must format
  nothing: bold, italics, code, a link or an image sends the block to the fallback, quoted or
  not. So `title: "**bold**"` makes no card. One backtick inside quotes formats nothing, but
  two quoted values that each hold one make code together, so they make no card.

The card shows the text as written, quotes and brackets included, so notes keep their place.

Any other block renders as ordinary Markdown, exactly as it did before #47, and what that shows
depends on the lines. Often each `---` is a rule and the lines between are one paragraph, but a
`---` inside a code fence is code, and an empty block (`---` and then `---`) is two rules.

### Review plans

A review plan shows one branch's changes for review: the changed files are its documents,
shown as diffs, and it takes a verdict, decisions and notes like any plan.
`scripts/review_branch.py` writes one per branch;
[references/review-mode.md](../references/review-mode.md) covers what the generator reads,
what it refuses and how it writes the folder. This section is what the hub reads.

```
<plans>/<id>/
├── plan.json         the plan
├── summary.md        commits and per-file line counts
├── before/<path>     each changed text file at the merge-base
└── after/<path>      each changed text file at the head
```

```jsonc
{
  "id": "t3-refresh-site",              // the head ref, slugged, or --id
  "kind": "review",
  "title": "Review: t3/refresh-site",   // edit it by hand if you like; names are escaped (below)
  "tagline": "11 files changed, +103 −51, t3/refresh-site against origin/main.",
  "branch": "t3/refresh-site",
  "generatedAt": "2026-12-06T09:30:00Z",
  "review": {
    "repo": "/Users/me/code/site",      // the repository's top level, symlinks resolved
    "commonDir": "/Users/me/code/site/.git", // shared across linked worktrees
    "base": "origin/main",              // the refs as given
    "baseSha": "…40 hex…",
    "head": "t3/refresh-site",
    "headSha": "…40 hex…",
    "mergeBase": "…40 hex…",            // the diff runs mergeBase → headSha
    "pr": "https://github.com/o/site/pull/17"   // or null
  },
  "docs": [
    "summary.md",
    // a modified file
    {"path": "content/about.md", "status": "M",
     "before": "before/content/about.md",
     "after": "after/content/about.md",
     "added": 12, "removed": 4, "oldMode": "100644", "newMode": "100644", "generated": true},
    // an added file: no before
    {"path": "content/new.md", "status": "A",
     "before": null, "after": "after/content/new.md", "added": 30, "removed": 0,
     "oldMode": null, "newMode": "100644", "generated": true},
    // a deleted file: no after
    {"path": "content/old.md", "status": "D",
     "before": "before/content/old.md", "after": null, "added": 0, "removed": 9,
     "oldMode": "100644", "newMode": null, "generated": true},
    // a rename (git diff -M): before uses the old path, after the new one
    {"path": "notes/name.md", "status": "R", "old": "docs/name.md",
     "before": "before/docs/name.md",
     "after": "after/notes/name.md",
     "added": 1, "removed": 1, "oldMode": "100644", "newMode": "100644", "generated": true},
    // a script made executable: only the mode changed, the snapshots match
    {"path": "bin/run.sh", "status": "M",
     "before": "before/bin/run.sh",
     "after": "after/bin/run.sh", "added": 0, "removed": 0,
     "oldMode": "100644", "newMode": "100755", "generated": true},
    // a binary file or submodule: listed, never snapshotted; change is A, M, D or R
    {"path": "public/resume.pdf", "status": "binary", "change": "M",
     "before": null, "after": null, "oldMode": "100644", "newMode": "100644", "generated": true}
  ],
  "decisions": []
}
```

- `title`, `tagline` and `branch` name the head and base escaped as in
  `summary.md`: every character outside printable ASCII, and every space, is
  written as `\xNN`, `\uNNNN` or `\UNNNNNNNN`. That's because the hub shows
  them as HTML text. `review.head` and `review.base` keep the refs exactly
  as given.
- `status` is one of `A`, `M`, `D`, `R` or `binary`. Type changes (for example
  a file that became a symbolic link) are reported as `M`.
- `path` is the file's path in the repository.
- `before` and `after` are paths relative to the plan folder, or `null`.
- `added` and `removed` are line counts from `git diff --numstat`. Binary
  entries leave them out.
- `oldMode` and `newMode` are git's file modes: `100644` a file, `100755` an
  executable, `120000` a symbolic link, `160000` a submodule. A side the file
  does not exist on is `null`. When only the mode changed, the entry is `M`
  and the two snapshots are the same.
- `generated: true` marks an entry the generator wrote. Omit it on hand-written
  entries.
- `review` records the source and, after refresh, the generation in use. Its
  `generation.summary` names the ordinary Markdown document shown as Branch summary.
  Existing paths stay readable when a refresh publishes new ones.
- A hand-written entry needs only `path`, `before` and `after`:
  `{"path": "content/about.md", "before": "before/content/about.md", "after": "after/content/about.md"}`.
  A missing `status` is read as `M`, or as `A` or `D` when one side is `null`.
- Plain string entries are ordinary markdown documents, as in any plan.
- An object entry with a field of the wrong type (a `change` of `[]`, a `before` of `3`, a
  negative count), or a `status` or `change` not listed above, shows as an Invalid section
  that names the field. `null` counts as left out. An object without a non-empty string
  `path` is skipped.

#### How the hub shows a review plan

The page reads only the plan folder: it never runs git.

- **Verdicts** use pull request wording: Approve, Approve with changes, Request changes and
  Close. They are stored as `approve`, `approve_with_changes`, `hold` and `reject`, as on
  any plan, so feedback and `progress.json` read the same.
- **Each object entry is a section**, titled by its path, with badges: New, Deleted,
  Renamed (with the old path), Binary (with its change), a mode change such as
  `mode 100644 → 100755`, and the `added` and `removed` counts. Sections for `A`, `M` and
  `R` entries start open. String entries, such as `summary.md`, show as documents.
- **A changed Markdown file** (`.md` or `.markdown`) has four views. Changes is the default;
  the others are a tap away, and switching needs no script.
  - **Changes**: the after text, with deleted words struck through and inserted words
    marked where they changed. A changed block has a bar beside it; a moved block says
    "moved", and its old place shows struck through.
  - **Side by side**: before and after in two columns, block by block. Below 640 px wide
    the columns stack.
  - **After**: the after text, with a bar beside each changed block.
  - **Before**: the before text, with deleted words marked.

  The diff compares blocks: headings, paragraphs, list items, table rows, fenced code,
  quotes, rules and frontmatter. An edited block is paired with its old version when at
  least half their words match (list items pair this way, in order), and then its words
  are compared. Simple frontmatter in a new or unchanged block shows as a card.
  An edited fence or frontmatter block shows its line diff.
- **Any other text file** has the same four views of a line diff. Changes is a unified
  diff with old and new line numbers, `@@` hunk headers and the changed characters of an
  edited line highlighted. Runs of unchanged lines fold behind "N hidden lines". Side by
  side stacks below 1,100 px wide. Code scrolls inside its own box.
- **A new file** shows as a document (Markdown) or a code block, under a New badge. A new
  Markdown file is drawn by the review renderer, on the same budget as a changed file (see
  below), not by the renderer of plan pages.
- **A deleted file** starts collapsed with a Deleted badge. Opening it shows the
  before text in one column with the same Markdown and code limits as a new file.
  Each page has a 2,250,000-byte allowance for deleted snapshots in document order.
  A deleted snapshot that does not fit keeps its badge and shows the page-limit notice.
  Binary files are listed without text, and a mode-only change says there is no
  change to the text.
- **A file too large to review is not diffed.** A file over 20,000 lines or 2,000,000 bytes
  on either side (including a new or deleted file's one side) shows "Too large to review here: N
  lines before, M after. Review it with git." Its size is checked before anything is
  diffed; a side over the byte limit is only counted, a chunk at a time. A count reads up
  to 64 MiB: a file that ends by then gets its exact count (a last line with no newline
  counts), and a longer one says "more than" the lines counted. The section has no text
  root, so no note can be made on it.
- **One budget bounds each file, and a file that spends it is shown plain.** Every step of
  showing a file draws on one budget of work for that file:
  - matching its lines, blocks and words (equal ones are first made one object, so a
    long line or word costs its length once, not once for each one it is compared with);
  - parsing inline Markdown (links, bold and code);
  - drawing table rows, charged per row and per cell, short and empty cells included;
  - drawing a new Markdown file;
  - the HTML written for its views.

  Each step is charged before it runs, in units of work, not time, so a file shows the same
  way on every machine. When a step can't be paid for, the whole file is shown plain:
  - a changed file as a notice and a plain unified diff, folded. A file with more than
    5,000 changed lines (removed plus added) is shown the same way;
  - a new Markdown file as a notice and its text, with no formatting.

  A plain file is not parsed as Markdown or matched any further, so its cost depends only
  on its size, which the size limit bounds. A file is never partly simplified: it shows all
  four views, or it is plain.

  A large plain diff takes time too: text that is mostly `&`, `<`, `>` or control
  characters can make 20 MB of HTML. So that cost is estimated from the size of the two
  snapshots, once escaped, and set aside from the file's budget first. It is an estimate:
  the page holds a little more than the snapshots' text, and compression time varies with
  the text. A file whose two texts make over 3.3 MB of HTML gets a smaller budget for its
  views, and one that makes over 7.7 MB is shown plain at once. Other files are not
  affected. The hub compresses a reply over 1 MiB lightly (gzip level 1), so a large
  plain diff is not held up by compression.

  On the bench (Python 3.9) the slowest file shown as views is drawn in under 700 ms.
  The slowest plain file takes about 355 ms as a whole request (drawn, compressed and
  sent), just over the 350 ms target. The bench fails at 1,000 ms and 500 ms. The
  costliest of the bench's 64 generated resumes (4,000 lines, 15% of them changed)
  spends about five sixths of the budget. A file near the size limit can spend it all:
  19,990 list items with one changed, or a table of 400 rows by 1,000 cells, is shown plain.
- **In review views, a long text gets no word marks and no formatting.** The limit is 2,000
  characters, and it applies to each text that is drawn: a block's content, a code line,
  or each cell of a table row.
  - An edited text over the limit is struck through whole and shown again whole, with no
    word marks.
  - A text over the limit is shown as literal text: its links, bold and code are not
    parsed. So a paragraph of 1,999 characters keeps its formatting and one of 2,001
    does not, and the two sides of one edit can differ this way.
  - A table row is judged cell by cell. A row of 2,401 characters in 400 short cells
    keeps the formatting and the word marks of every cell.

  The budget never causes such a mix, as a file that spends it is plain as a whole.
  Shorter texts have their inline Markdown rendered once, and the same render is compared
  and drawn. This rule is the review renderer's only: `summary.md` and the documents of
  every other plan are rendered as before, whatever their length.
- **Snapshots are read as UTF-8 bytes**, with no newline translation, so a line-ending
  change shows.
- **Control characters show as symbols.** Every control character except TAB and LF shows
  as its Unicode control picture, in every view and in a plain file: `␀` for NUL, `␛` for
  ESC, `␡` for DEL. A browser would drop a NUL and draw nothing for most of the others.
  - **Carriage returns.** Only the CR of a CR LF is a line ending. Any other CR shows as
    `␍`: one inside a line, one before a CR LF, and one that ends a file with no final
    newline (before the "No newline at end of file" marker of a plain diff). The CR of a
    CR LF is not shown in Markdown text, in a plain file or on an unchanged code line. A
    removed, added or edited code line does show it, on both sides when both lines end in
    CR LF, so that a change of line ending is visible.
  - **Markdown.** A control character at the start or end of a line, or alone on a line,
    is text: only spaces and tabs are trimmed. A line with a control character is never
    a fence's opening line, a table's delimiter row or the line that closes the
    frontmatter, because those lines are not drawn; it is drawn as text.
  - **What is still not shown:** the destination of a link, and the destination and
    alternative text of an image (they are in the element's attributes, not text on the
    page); and, in a plain diff, lines away from every change (it holds the changed
    lines and three lines around them).
- **A snapshot must stay inside the plan folder, and no link may lead to it.** `before` and
  `after` must be relative paths. Each is normalised first: a `..` that stays inside is
  fine, but an absolute path (even one inside the plan folder), an empty one, or one that
  still starts with `..` is refused. The file is then opened one folder at a time, starting
  from the folder the plan is listed from: the configured plans folder (`plansDir`), or
  OpenSpec's `changes`. That folder is the trust anchor. The hub uses it as configured, so
  it may itself be a link. Every folder below it is opened without following a link: a
  sub-hub's folder and its `plans` folder, the plan folder, then the snapshot's own
  folders. A symbolic link at any of those levels is refused, even one that points inside
  the plan folder. So a plan folder that is itself a link, or a plan in a sub-hub whose
  folder or `plans` folder is a link, still renders its page, and its files say their
  snapshots can't be shown. Only a regular file is read, so a folder, a FIFO or a device is
  refused too, and each descriptor opened is closed on every path. The generator writes
  plan folders and snapshots as plain files, so none of this costs it anything. A refused,
  missing or non-UTF-8 snapshot is not shown: the section says why.
  - On POSIX the walk opens each folder with `O_NOFOLLOW` relative to the one before it,
    so a folder swapped for a link while the page is drawn, the plan folder included,
    can't redirect it.
  - Windows has no such relative open. There, each part of the path from the listing
    folder is checked for a link or junction, the file must resolve inside its plan folder
    (an OpenSpec change's folder included), and the file opened must be the same file
    (device and inode) that was checked. A folder above the file swapped for a junction
    between the check and the open is not caught.
- **Everything is shown as text.** Paths, titles, badges and snapshot contents are escaped
  as HTML text. A file's path (in its section title, the outline, a rename's old path and a
  note's label) is escaped as the generator escapes names in `title`: every character
  outside printable ASCII, and every space, as `\xNN`, `\uNNNN` or `\UNNNNNNNN`. So a
  leading, trailing or doubled space, a zero-width space or a right-to-left mark shows, and
  two different paths never look the same. Note keys keep the exact path.

#### Notes on a review plan

Notes work as on any page: select text, then leave feedback or mark it removed. Each side of
a changed file is its own text root, with the key `<plan id>#<side>:<path>`, where `<side>`
is `a` (after), `b` (before) or `u` (a fallback's unified diff), and `<path>` is the file's
path URL-encoded (`/` kept). So:

- A note made in Changes, After or the after column of Side by side anchors to the after
  text.
- **A note on a deleted word is made in Before or in the before column of Side by side**,
  and anchors to the before text. In Changes, deleted text is drawn by the stylesheet, so
  it can't be selected there. The note's highlight shows only where the before text does:
  in Before and Side by side. Changes and After hide the before text, and its highlights
  with it.
- A note's highlight shows again after a reload, as long as the same path and side still
  render a text root. When its root is gone, the note is kept and stays listed in the Notes
  panel, under its file's label; only its highlight is hidden, as no text on the page
  carries it:
  - a changed file that is now shown plain (over the changed-line threshold, or its budget
    spent) has only its `#u:` root, the unified diff, so a note made before on `#a:` or
    `#b:` has no root;
  - a file too large to review has no root at all;
  - a binary or invalid file has no root. A deleted text file has only its `#b:` root.

  A new Markdown file that is shown plain keeps its `#a:` root, so its notes show wherever
  their quoted words are found.
- **Refreshing a review.** Re-run `review_branch.py` with the same head and id.
  The hub keeps feedback and notes attached to the scoped plan key. Reload
  shows the new generation and highlights notes whose quotes still match in
  the same roots. The panel names any head or base commit changed since the
  saved verdict. [Refresh and recovery](../references/review-mode.md#creating-and-refreshing)
- The page owns the keys that start with its plan id, then `#a:`, `#b:` or `#u:`, then a
  path. In a log shared with other pages (a top-level plan whose id is a plain name keeps
  its notes in one shared file), another plan's page doesn't show these notes and can't
  change them, and the page refuses a note on any other key after its id and `#`. A page
  with a log of its own (a plan in a sub-hub, such as `team/rev`, or an id with other
  characters) accepts any source key into that log, as it did before review pages; only
  that page reads it.

`assets/review.css` and `assets/review.js` load only on review pages. The script sends
review provenance with feedback and keeps the two copies of a fold in sync.

**Minimal plan.json** (only `id`, `title`, and one markdown file required):

```jsonc
{
  "id":    "quick-fix",
  "title": "Quick fix",
  "docs":  ["proposal.md"]
}
```

---

## feedback/<id>.json (output — written by POST /submit)

Location: `<stateDir>/feedback/<id>.json`

```jsonc
{
  "planId":      "api-versioning",
  "title":       "API versioning strategy",

  // Verdict — one of:
  //   "approve" | "approve_with_changes" | "hold" | "reject"
  "verdict":     "approve_with_changes",

  // Decision answers — keys are decision IDs from plan.json
  "decisions": {
    "compat_strategy": "redirect",
    "version_header":  "header"
  },

  "notes":       "Proceed with redirect; set Sunset to 2026-12-31.",
  "priority":    "high",       // free text or a number; whatever the reviewer enters
  "assignee":    "alice",      // free text

  "submittedAt": "2026-06-06T10:30:00.000Z",
  "ua":          "Mozilla/5.0 …"   // user-agent string (diagnostic only)
}
```

### Review feedback

For a review plan, `/submit` stores the `reviewGeneration`, `reviewHeadSha` and
`reviewBaseSha` from the page the reviewer saw. The first run uses its head
commit as the generation. An open tab keeps the commits it originally loaded.

`/feedback` returns the saved fields and adds `currentReviewGeneration`,
`currentReviewHeadSha` and `currentReviewBaseSha` from the current plan. The
export's `reviewMatchesCurrent` is true only when both saved commit IDs match
the current ones. `reviewRevisionNotice` names any known commit differences and
is empty where there are none to show. A review with older feedback that lacks
commit IDs needs re-review before dispatch. A plan with no feedback still returns
`null`.

---

### Citations

Notes and decision notes are strings. A citation is a complete inline token
such as `[Proposal · “Keep the first deadline.”](#cite=c1)`. The optional
`citations` map associates `c1` with its `anchor`, display `label`, `target`
(`notes` or `decisionNotes.<id>`) and the opening bracket's UTF-16 offset `at`.
`citationSeq` is the highest issued id number, including retired ids.
With saved citations the hub includes `citationRules` for readers of the JSON.

The v1 anchor names the document or review side in `doc` and gives the
heading breadcrumb in `section`. After normalising the rendered document
text, `exact` is the selected text, `start` and `end` are its UTF-16 offsets
and `prefix` and `suffix` are the adjacent clips of up to 32 units each.
`exact` comes from rendered text, and `rev`, `start` and `end` refer to the browser's normalised text index, independent of Markdown source offsets.
`rev` combines normalised length and a fingerprint. `apart` records whether
every other occurrence differed on both sides at capture.

Use offsets only on the matching snapshot, after checking the quote and
clips. On a changed snapshot, require `apart: true`, one occurrence matching
both clips and every other occurrence differing on both sides. When
the evidence cannot establish a passage, keep the saved quote as context
and leave the location unresolved. See [the v1 index and resolver](../references/cite-design.md#anchor-v1-and-resolution).

A table cell shows `\|` as a pipe, and an empty first or last cell (`||`) keeps
its place, as in GFM. Notes from before that were saved against the text with
the cells split at every pipe. So on a page whose table has such a row, a new
anchor has `"v": 2` (the cells as shown), and a `"v": 1` anchor is resolved in
the old cells and then shown only where its quote is once in the same row now
(see [anchor v2](../references/cite-design.md#anchor-v2-table-cells-86)). The
review diff views keep a cell's `\|` as typed.

`#cite=` names a saved review citation on that plan. A `#q=` link carries
the quote and context in the fragment and uses the regular hub sign-in.
Share it with people who may read that passage.

---

## progress.json (input — updated on verdict submit + as implementation lands)

Location: `<stateDir>/progress.json`

On `POST /submit`, the server mirrors the reviewer's verdict into this file so the hub
index badge updates immediately (`state` / `label` become `approve`, `approve_with_changes`,
`hold`, or `reject`). If the plan is already `in_progress` / `ready_to_ship` / `blocked` /
`done` / `done_merged`, that implementation state is preserved and only a `verdict` field is
recorded.

```jsonc
{
  "api-versioning": {
    // State — review: "approve" | "approve_with_changes" | "hold" | "reject"
    //         implement: "not_started" | "in_progress" | "ready_to_ship" | "blocked"
    //                    | "done" | "done_merged"
    "state":  "in_progress",
    "label":  "In progress",            // display label shown on the hub
    "branch": "feat/api-versioning",    // the worktree branch
    "verdict": "approve",               // last submitted verdict (optional)

    // Completed items (rendered as ☑ in the progress card)
    "done": [
      "Version middleware wired up and unit-tested",
      "301 redirect handler added"
    ],

    // Remaining items (rendered as ☐ in the progress card)
    "remaining": [
      "OpenAPI spec update",
      "Integration tests",
      "Review and merge"
    ]
  },

  "dark-mode": {
    "state":     "approve",
    "label":     "Approve",
    "verdict":   "approve",
    "branch":    "feat/dark-mode",
    "done":      [],
    "remaining": []
  }
}
```

If `progress.json` does not exist, every plan is treated as "not started" until a verdict
is submitted or an agent writes an entry. If it exists but cannot be read, or is not a
JSON object, a submitted review is still saved and the file is left as it was; repair it,
and the verdict is mirrored again at that plan's next submit.

---

## audit/<id>.json (input — one per findings audit)

Location: `<auditsDir>/<id>.json` (default `<stateDir>/audits/<id>.json`). A file that is a
link to somewhere outside that directory is not listed (see Linked files above).

A **findings audit** is a sibling artefact to a plan. Where a plan answers "what should
we build?", an audit answers "where does this problem already exist, what does the fix look
like, and which instances are done?". The hub renders it at `/audit/<id>` as a before/after
report with a status badge per finding and headline counts.

```jsonc
{
  // Required
  "id":    "operator-precedence-sweep",   // url-safe slug; used in the /audit/<id> URL
  "title": "Operator-precedence guard sweep",

  // Optional — link this audit to a plan (shown on that plan's page, and vice versa)
  "planId": "some-plan",                  // or null / omitted for a standalone audit

  // Optional — the pattern, shown as inline code in the header
  "pattern": {
    "buggy":   "loading || (ready && view())",
    "correct": "(loading || ready) && view()"
  },

  // Optional — the "why this is a bug" info box. Inline HTML, as for a plan's headline.
  "why": "When loading is truthy, || short-circuits and the guarded block never renders…",

  // Optional — footer summary line (falls back to derived counts)
  "summary": "4 instances: 2 fixed, 1 open, 1 confirmed fine.",

  // The findings themselves
  "findings": [
    {
      "file":   "path/to/file",           // repo-relative path (shown in monospace)
      "line":   84,                        // optional line reference

      // Status drives the badge, the section it lands in, and the verdict pill:
      //   "bug"   → ⚠️ Needs fixing
      //   "fixed" → ✅ Fixed
      //   "fine"  → 👀 Reviewed — confirmed fine (false positive)
      "status": "fixed",

      // Code for the two diff panes. Each entry is either a plain string or an object
      // {"text": "...", "kind": "removed"|"added"|"neutral"}. Plain strings default to
      // "removed" in the Before pane and "added" in the After pane.
      "before": ["loading || (ready && (", "  panel(items)", "))"],
      "after":  ["(loading || ready) && (", "  panel(items)", ")"],

      "explanation": "Plain-English reason THIS instance is wrong, in its own terms.",

      // Optional. For fixed findings, commit fills the verdict pill ("Fixed in <sha>").
      // An explicit verdict string overrides the derived text.
      "commit":  "a1b2c3d",
      "verdict": null,
      "ref":     "https://…"               // optional link rendered in the card header
    }
  ]
}
```

The three stat cards (Fixed / Needs fixing / Total scanned) are **derived** from the
`findings` array on every request — they are never stored, so they cannot drift. To update
an audit as fixes land, edit the relevant finding's `status` (`bug` → `fixed`) and add its
`commit`; the card moves sections and the counts recompute automatically.

---

## Directory layout summary

```
<workdir>/
├── plans/                          # or custom --plans path
│   ├── api-versioning/
│   │   ├── plan.json
│   │   ├── proposal.md
│   │   └── tasks.md
│   └── dark-mode/
│       ├── plan.json
│       ├── proposal.md
│       └── tasks.md
│
├── .planning-hub/                  # gitignored state dir (--state)
│   ├── .gitignore                  # created with a token when missing: ignores it
│   ├── feedback/
│   │   ├── api-versioning.json
│   │   └── dark-mode.json
│   ├── audits/                     # findings audits (--audits); default <state>/audits
│   │   └── operator-precedence-sweep.json
│   └── progress.json
│
└── assets/themes/
    └── default.css
```
