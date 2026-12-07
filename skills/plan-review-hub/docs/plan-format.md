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

  // Optional notes on single decisions — keys are decision IDs
  "decisionNotes": {
    "compat_strategy": "Redirect, as [Proposal › Risks: “clients pin v1”](#cite=c2) says."
  },

  "notes":       "Proceed with redirect; [Proposal › Rollout: “Sunset header on v1”](#cite=c1) should say 2026-12-31.",
  "priority":    "high",       // free text or a number; whatever the reviewer enters
  "assignee":    "alice",      // free text

  // Optional: the passages cited in notes and decisionNotes (see Citations below)
  "citations": {
    "c1": {
      "target": "notes",
      "label":  "Proposal › Rollout",
      "anchor": {"v": 1, "doc": "proposal.md", "section": "proposal/rollout",
                 "exact": "Sunset header on v1", "prefix": "Send a ", "suffix": " responses.",
                 "start": 812, "end": 831}
    },
    "c2": {"target": "decisionNotes.compat_strategy", "label": "Proposal › Risks", "anchor": {"v": 1, "…": "…"}}
  },

  "submittedAt": "2026-06-06T10:30:00.000Z",
  "ua":          "Mozilla/5.0 …"   // user-agent string (diagnostic only)
}
```

### Citations

A reviewer cites a passage by selecting it and pressing Cite. The notes field then holds a
chip, stored in the text as a markdown link to `#cite=<id>`:

```text
[<document> › <heading path>: “<quote, up to 280 characters>”](#cite=c1)
```

`[`, `]` and `\` in the link text are escaped with `\`, so the text reads on its own
even without the `citations` map. `citations` keeps an entry only while its link is
still in its `target` field: a chip the reviewer deleted is dropped when they submit.

An `anchor` is a text-quote selector on one document's rendered text, with each run of
whitespace counted as one space:

| Field | Meaning |
|---|---|
| `v` | Anchor format version, `1` |
| `doc` | The document's file name from `plan.json` `docs` |
| `section` | The heading part of each heading id (below), from the top heading down, joined with `/` |
| `exact` | The cited text, up to 8,000 UTF-16 code units |
| `prefix`, `suffix` | Up to 32 UTF-16 code units before and after it |
| `start`, `end` | Its offsets in the document's whitespace-normalised text when cited, in UTF-16 code units as the browser counts them (an emoji counts two) |
| `unique` | Optional: `true` when `exact` occurred only once in the document when cited |
| `uniqueContext` | Optional: `true` when `prefix` + `exact` + `suffix` occurred only once then |

Every field except the two flags must be present. A flag is either left out or a boolean;
`null` is refused. `v` and the offsets are integers (`1.0` counts as `1`, as JSON allows),
with `0 ≤ start < end ≤ 100,000,000`. The hub and the server apply the same rules
(`scripts/anchor_cases.json` holds both to them).

The document's text is its rendered text, with a break between blocks such as paragraphs,
list items and table cells, and each run of whitespace as one space. Clipping never splits
a character: `exact`, `prefix` and `suffix` end on whole characters. To find the passage:

1. If `exact`, `prefix` and `suffix` are all still at `start`, that is it.
2. Otherwise, if `uniqueContext` is `true` and exactly one place has `exact` with
   `prefix` before it and `suffix` after it, that is it.
3. Otherwise, if `unique` is `true` and `exact` occurs exactly once, that is it.

   Steps 2 and 3 need their flag because a single match now proves nothing on its own:
   when the cited copy of a repeated passage is rewritten, the copy left over is the
   only match, but it is not the one cited.
4. Otherwise the passage is unresolved: treat it as changed. The hub marks such a chip
   "text changed", highlights nothing and never guesses; an agent must not guess either.
   Use the quote as context, and ask the reviewer if the edit depends on the exact place.

Comments and cuts made on a plan page save the same `anchor` beside their older fields.
Older records without one are found by their saved text.

**Heading ids.** Each document's headings get ids of the form `<doc>--<heading>`, where
both parts are lower-case slugs and `<doc>` is the file name without `.md`
(`proposal.md`'s "Risks & rollout" is `proposal--risks-rollout`). A repeated heading
adds `-1`, `-2`. A file name that is not its own slug adds `-` and the first 6 hex
digits of the SHA-1 of the name (`a b.md` is `a-b-bb7ef9`, alone or beside `a-b.md`), so
an id depends only on its own document's name and the heading text: adding, removing or
reordering docs moves none. Should two names still give the same `<doc>` (`a b.md` beside
`a-b-bb7ef9.md`), the hashed name, or else the later name, adds `-2`, `-3` and so on.

`#cite=c1` and `#q=<anchor as URL-encoded JSON>` links open a plan page at the cited
passage. A `#q=` link is an unauthenticated pointer: anyone can write one for any passage,
so its `unique` and `uniqueContext` are hints from when it was made, never proof. The same
goes for a submitted review's anchors.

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

Location: `<auditsDir>/<id>.json` (default `<stateDir>/audits/<id>.json`)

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
