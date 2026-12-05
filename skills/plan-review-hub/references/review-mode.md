# Review mode

Review mode lets a reviewer read a branch's changes in the hub the way they read
a plan: one plan folder per branch, the changed files as documents, and the
usual verdict, decisions and annotations. This file defines the folder that
`scripts/review_branch.py` writes and the diff engine in `scripts/prh/diff.py`.
A later change folds the contract into `docs/plan-format.md`.

The hub renders review plans from the next change (plan 04b) onwards. Until
then, do not point a running hub at a review folder: its file entries are
objects, which the current page code does not expect.

## Generating a review

```bash
python3 scripts/review_branch.py --repo ~/code/site --base origin/main \
  --head t3/refresh-site=https://github.com/o/site/pull/17 \
  --plans review-hub/plans
```

- `--head REF[=PR_URL]` can be repeated. A `--branches FILE` lists one head per
  line as `ref`, `ref=PR_URL` or `ref PR_URL`; blank lines and lines starting
  with `#` are skipped.
- `--id` and `--title` set the plan id and title, and need exactly one head.
- The diff runs from the merge-base of `--base` and each head to that head, the
  same changes a pull request shows.
- The repository is only read: `rev-parse`, `merge-base`, `diff`, `show` and
  `log` on refs that already exist locally. Nothing is fetched, checked out,
  committed or written inside the repository, so fetch first if you want the
  latest remote state.

## Plan folder

```
<plans>/<id>/
├── plan.json
├── summary.md          commits and per-file line counts
├── before/<path>       each changed text file at the merge-base
└── after/<path>        each changed text file at the head
```

Only text files get snapshots. A file counts as binary when git reports it as
binary, when it holds a NUL byte, or when it is not valid UTF-8. Submodule
entries are listed the same way, without snapshots. Symbolic links are written
as plain files that hold the link target.

## plan.json

```jsonc
{
  "id": "t3-refresh-site",              // the head ref, slugged, or --id
  "kind": "review",
  "title": "Review: t3/refresh-site",   // or --title; a re-run keeps an edited title
  "tagline": "11 files changed, +103 −51, t3/refresh-site against origin/main.",
  "branch": "t3/refresh-site",
  "generatedAt": "2026-12-06T09:30:00Z",
  "review": {
    "repo": "/Users/me/code/site",      // absolute path as given to --repo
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
     "before": "before/content/about.md", "after": "after/content/about.md",
     "added": 12, "removed": 4},
    // an added file: no before
    {"path": "content/new.md", "status": "A",
     "before": null, "after": "after/content/new.md", "added": 30, "removed": 0},
    // a deleted file: no after
    {"path": "content/old.md", "status": "D",
     "before": "before/content/old.md", "after": null, "added": 0, "removed": 9},
    // a rename (git diff -M): before uses the old path, after the new one
    {"path": "notes/name.md", "status": "R", "old": "docs/name.md",
     "before": "before/docs/name.md", "after": "after/notes/name.md",
     "added": 1, "removed": 1},
    // a binary file: listed, never snapshotted; change is A, M, D or R
    {"path": "public/resume.pdf", "status": "binary", "change": "M",
     "before": null, "after": null}
  ],
  "decisions": []
}
```

- `status` is one of `A`, `M`, `D`, `R` or `binary`. Type changes (for example
  a file that became a symbolic link) are reported as `M`.
- `before` and `after` are paths relative to the plan folder, or `null`.
- `added` and `removed` are line counts from `git diff --numstat`. Binary
  entries leave them out.
- A hand-written entry needs only `path`, `before` and `after`:
  `{"path": "content/about.md", "before": "before/content/about.md", "after": "after/content/about.md"}`.
  A missing `status` is read as `M`, or as `A` or `D` when one side is `null`.
- Plain string entries are ordinary markdown documents, as in any plan.

### Re-running

Re-running for the same head (or the same `--id`) refreshes the plan in place:

- `before/` and `after/` are rebuilt from scratch, so snapshots of files that
  are no longer changed disappear. The new snapshots are built in a staging
  folder and swapped in, so a failed run leaves the old ones untouched.
- `summary.md`, `review`, `tagline`, `generatedAt` and the file entries in
  `docs` are replaced.
- The folder, `id`, `title`, `decisions`, any other fields you added (such as
  `num` or `headline`) and your own string entries in `docs` (such as
  `"notes.md"`) are kept, so verdicts and annotations stay attached to the plan.

The generator refuses to write into a folder whose `plan.json` is not a review
plan, or into a non-empty folder with no `plan.json`.

### Path safety

Every changed path is checked before anything is written. The run stops with
an error, leaving the plan folder as it was, when a path:

- is empty or absolute;
- has an empty, `.` or `..` segment;
- contains a backslash or a NUL byte;
- differs from another snapshot path only by case, which would make one file
  overwrite the other on macOS.

Git does not normally store such paths, but a crafted tree can.

## Diff engine: scripts/prh/diff.py

A pure module: plain data in and out, no HTML and no file or network access.
The renderer (plan 04b) turns its output into the Changes, Side by side, After
and Before views.

| Function | Returns |
| --- | --- |
| `parse_frontmatter(md)` | `(pairs, body)`: `pairs` is an ordered list of `(key, value)` tuples. Values are strings, or lists of strings for `[a, b]` and `- item` lists. Anything else comes back as `RawText`, a `str` subclass that holds the entry's source lines. It never raises. |
| `parse_blocks(md)` | Blocks: `frontmatter`, `heading` (with `level`), `paragraph`, `list_item` (with `indent`, `ordered`, `start` and `marker`), `table_row` (with `cells` and `separator`), `fence` (with `lang` and `closed`), `quote` and `hr`. Each block has `text` (its exact source), `content` (the comparable text, with wrapped lines joined), `line` and `end`. |
| `align(before_blocks, after_blocks)` | Ops in after order: `equal`, `replace` (an edit, with `score`), `insert`, `delete` and `move` (with the old index `a`, the new index `b` and a `score` of 1.0 when the block was not edited). |
| `word_diff(a, b)` | `[(tag, text)]` tokens, where `tag` is `equal`, `del` or `ins`. Joining the `equal` and `del` text gives `a` exactly; joining the `equal` and `ins` text gives `b` exactly. |
| `code_diff(before, after, context=3)` | `{too_large, added, removed, hunks, hidden_after}`. Each hunk has the `header` (`@@ -a,b +c,d @@`, as difflib writes it), its starts and counts, and `hidden_before`. Each line has `tag`, `old`, `new`, `text`, `words` (changed character ranges) and `noeol`. |
| `diff_markdown(before, after)` | Runs `parse_blocks`, `align` and the word diffs in one call. Each `replace`, and each edited `move`, carries `words`, or `code` for fences and frontmatter. |

Rules:

- **Matching.** Blocks match exactly on type plus whitespace-normalised
  content. An ordered item's number is ignored, so renumbering a list is not a
  change. Exact twins left over in different places become moves. Within a
  changed region, blocks of the same type pair up in order when their
  word-level similarity (difflib ratio) is at least 0.5. So one edited bullet
  in a 12-bullet list is one `replace`, and the other 11 stay `equal`. Similar
  blocks left over in different places become edited moves.
- **Large files.** Above 5,000 changed lines (`MAX_CHANGED_LINES`, counting
  removed plus added), `code_diff` and `diff_markdown` return
  `"too_large": true` and a plain unified diff in `unified` instead of
  structured data.
- **Budget.** A 1,000-line resume diff takes about 13 ms through
  `parse_blocks`, `align` and `word_diff` on Python 3.9. The budget is 150 ms.
  `test_review.py` checks it with generous slack.
