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
object and `docs` entries that are objects with `before` and `after` snapshots.
`scripts/review_branch.py` writes it, and
[references/review-mode.md](../references/review-mode.md) defines the contract,
including the hand-written `before`/`after` entry.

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

#### Frontmatter

A `---` block at the very start of a document becomes a metadata card:

```markdown
---
title: Dark mode support
date: 2026-01-31
tags: [ui, theming]
owner: Sam
---
```

`title` and `date` are shown first, `tags` as badges and any other key as a row. Values are
shown as written: no Markdown, links or HTML.

The hub reads only `key: value` lines and simple lists (`[a, b]`, or `- a` lines under the
key), not the rest of YAML. A block holding anything else, such as nested keys or `|`
text, is shown as written in a code block. The line after the opening `---` must not be
blank, and the block needs a closing `---`. Otherwise the opening line is a horizontal
rule.

A value or list entry must be plain text or one quoted string. Quote it if it starts with
a character YAML gives a meaning (such as `-`, `?`, `*`, `&` or `@`), holds `: ` or ` #`,
or ends with `:`. A code fence before the closing `---` also means there is no frontmatter.

#### Diffs

A fence that opens with ` ```diff ` shows `+`, `-` and `@@` lines in colour, with the signs
in a gutter. A long line scrolls inside the block. The line counts in `@@ -a,b +c,d @@` say
where a hunk ends: inside one, a line starting `---` or `+++` is a change, and outside it
names a file. The colour is added by the page's
script, so without JavaScript the fence is a plain code block.

#### Lists

An item indented two or more spaces past the item above it is its sub-item, and bullets
and numbers can be mixed. A numbered list starts from its first item's number. A blank
line ends a list, unless an indented item follows it.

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

---

## progress.json (input — updated on verdict submit + as implementation lands)

Location: `<stateDir>/progress.json`

On `POST /submit`, the server mirrors the reviewer's verdict into this file so the hub
index badge updates immediately (`state` / `label` become `approve`, `approve_with_changes`,
`hold`, or `reject`). If the plan is already `in_progress` / `done` / `done_merged`, that
implementation state is preserved and only a `verdict` field is recorded.

```jsonc
{
  "api-versioning": {
    // State — review: "approve" | "approve_with_changes" | "hold" | "reject"
    //         implement: "not_started" | "in_progress" | "done" | "done_merged"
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
is submitted or an agent writes an entry.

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
