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
python3 scripts/review_branch.py --repo ~/code/site --base origin/main --head t3/refresh-site \
  --pr https://github.com/o/site/pull/17 --plans review-hub/plans
```

- `--pr URL` gives the PR link for a single `--head`.
- For several heads, repeat `--head REF[=PR_URL]`, or use a `--branches FILE`
  that lists one head per line as `ref`, `ref=PR_URL` or `ref PR_URL`. Blank
  lines and lines starting with `#` are skipped.
- `--id` sets the plan id and needs exactly one head. Use it to review a head
  whose default id is already taken by another head or repository (see
  [Re-running](#re-running)). The title is not an option: edit `title` in
  `plan.json` and later runs keep it.
- The diff runs from the merge-base of `--base` and each head to that head, the
  same changes a pull request shows.
- The repository is only read: `rev-parse`, `merge-base`, `diff`, `cat-file`,
  `config` and `log` on refs and objects that already exist locally. Nothing
  is fetched, checked out, committed or written inside the repository, so
  fetch first if you want the latest remote state.
- **Partial clones.** Every git call runs with `GIT_NO_LAZY_FETCH=1`, so a
  blobless or treeless clone never fetches a missing object on demand. When
  an object the review needs is missing, the run stops and says to fetch it
  first. Git only honours that variable from 2.45, so with an older git the
  generator refuses a partial clone (one with `extensions.partialClone` or a
  `remote.<name>.promisor` set) before reading anything.

## Plan folder

```
<plans>/<id>/
├── plan.json
├── summary.md          commits and per-file line counts
├── before/<path>       each changed text file at the merge-base
└── after/<path>        each changed text file at the head
```

Only text files get snapshots. A file counts as binary when git reports it as
binary (its contents are then never read), when it holds a NUL byte, or when
it is not valid UTF-8. Submodule entries are listed the same way, without
snapshots, even when the repository sets `diff.ignoreSubmodules`. Symbolic
links are written as plain files that hold the link target. Blobs are read by
their full object id, never by path. A path that is not valid UTF-8 is written
and listed with U+FFFD in place of each bad byte.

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
    "repo": "/Users/me/code/site",      // the repository's top level, symlinks resolved
    "base": "origin/main",              // the refs as given
    "baseSha": "…40 hex…",
    "head": "t3/refresh-site",
    "headSha": "…40 hex…",
    "mergeBase": "…40 hex…",            // the diff runs mergeBase → headSha
    "pr": "https://github.com/o/site/pull/17",  // or null
    "written": ["summary.md", "after/content/about.md", "…"]  // every file the generator wrote
  },
  "docs": [
    "summary.md",
    // a modified file
    {"path": "content/about.md", "status": "M",
     "before": "before/content/about.md", "after": "after/content/about.md",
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
     "before": "before/docs/name.md", "after": "after/notes/name.md",
     "added": 1, "removed": 1, "oldMode": "100644", "newMode": "100644", "generated": true},
    // a script made executable: only the mode changed, the snapshots match
    {"path": "bin/run.sh", "status": "M",
     "before": "before/bin/run.sh", "after": "after/bin/run.sh", "added": 0, "removed": 0,
     "oldMode": "100644", "newMode": "100755", "generated": true},
    // a binary file or submodule: listed, never snapshotted; change is A, M, D or R
    {"path": "public/resume.pdf", "status": "binary", "change": "M",
     "before": null, "after": null, "oldMode": "100644", "newMode": "100644", "generated": true}
  ],
  "decisions": []
}
```

- `status` is one of `A`, `M`, `D`, `R` or `binary`. Type changes (for example
  a file that became a symbolic link) are reported as `M`.
- `before` and `after` are paths relative to the plan folder, or `null`.
- `added` and `removed` are line counts from `git diff --numstat`. Binary
  entries leave them out.
- `oldMode` and `newMode` are git's file modes: `100644` a file, `100755` an
  executable, `120000` a symbolic link, `160000` a submodule. A side the file
  does not exist on is `null`. When only the mode changed, the entry is `M`
  and the two snapshots are the same.
- `generated: true` marks an entry the generator owns. Entries without it are
  yours.
- A hand-written entry needs only `path`, `before` and `after`:
  `{"path": "content/about.md", "before": "before/content/about.md", "after": "after/content/about.md"}`.
  A missing `status` is read as `M`, or as `A` or `D` when one side is `null`.
- Plain string entries are ordinary markdown documents, as in any plan.

### Re-running

Re-running for the same head (or the same `--id`) refreshes the plan in place.
The rule is ownership: **the generator changes only what it wrote itself.**

- It owns `summary.md`, the snapshot files listed in `review.written`, the
  `docs` entries marked `"generated": true` and the `"summary.md"` entry, and
  the fields `tagline`, `branch`, `generatedAt` and `review`'s own keys
  (`repo`, `base`, `baseSha`, `head`, `headSha`, `mergeBase`, `pr` and
  `written`).
- A refresh rewrites what it owns and deletes the snapshots it wrote before
  that are no longer needed.
- Everything else is kept: the folder, `id`, `title`, `decisions`, any field
  you added (at the top level or inside `review`), your own `docs` entries
  (strings such as `"notes.md"` or objects such as a hand-written
  `before`/`after` entry), and any file you added, including files under
  `before/` and `after/`. Verdicts and annotations stay attached to the plan.
- If a new snapshot would land on a file the generator did not write, the run
  stops with an error before writing anything. Move or rename your file, or
  give the review another `--id`.
- A plan belongs to one repository and one head. When `review.repo` or
  `review.head` in the existing `plan.json` differs (for example `notes/new`
  and `notes-new`, which both slug to `notes-new`), the run refuses and asks
  for `--id` to make a distinct plan.
- `plan.json` is checked before anything is read from git: it must be valid
  JSON with `kind: "review"`, `docs` and `decisions` lists, a `review` object
  and a `review.written` list that names only `summary.md` and paths under
  `before/` and `after/`. Otherwise the run stops and changes nothing.
- A refresh either completes or leaves the folder as it was. Every new file
  is staged inside the plan folder first, then moved into place, with
  `plan.json` last. If a step fails, the files already moved are taken back
  and the replaced or deleted ones are restored.

The generator refuses to write into a folder whose `plan.json` is not a review
plan, or into a non-empty folder with no `plan.json`.

### Path safety

Every changed path is checked before anything is written. The run stops with
an error, leaving the plan folder as it was, when a path:

- is empty or absolute;
- has an empty, `.` or `..` segment;
- contains a backslash or a NUL byte;
- would name the same file as another snapshot path, or a file and a folder,
  on a case-insensitive or Unicode-normalising file system such as APFS. Paths
  are compared after NFC normalisation and case folding, so `café.md` in its
  NFC and NFD forms, or `Read.md` and `READ.md`, are refused together.

Git does not normally store such paths, but a crafted tree can. `summary.md`
shows control characters in paths and commit subjects as `\xNN` escapes, so a
tab or newline in a file name cannot break its table.

## Diff engine: scripts/prh/diff.py

A pure module: plain data in and out, no HTML and no file or network access.
The renderer (plan 04b) turns its output into the Changes, Side by side, After
and Before views.

| Function | Returns |
| --- | --- |
| `parse_frontmatter(md)` | `(pairs, body)`: `pairs` is an ordered list of `(key, value)` tuples. Values are strings, or lists of strings for `[a, b]` and `- item` lists. Anything else comes back as `RawText`, a `str` subclass that holds the entry's source lines. It never raises. |
| `parse_blocks(md)` | Blocks: `frontmatter`, `heading` (with `level`), `paragraph`, `list_item` (with `indent`, `ordered`, `start` and `marker`), `table_row` (with `cells` and `separator`), `fence` (with `lang` and `closed`), `quote` and `hr`. Each block has `text` (its exact source), `content` (the comparable text, with wrapped lines joined), `line` and `end`. Frontmatter counts only when the file opens with `---`, a key/value block and a closing `---` or `...`; otherwise the `---` lines are rules. A table row starts with `|`, or belongs to a table found by its delimiter row (`Name \| Cost` then `--- \| ---`). |
| `align(before_blocks, after_blocks)` | Ops in after order: `equal`, `replace` (an edit, with `score`), `insert`, `delete` and `move` (with the old index `a`, the new index `b` and a `score` of 1.0 when the block was not edited). It does not change the blocks it is given. |
| `word_diff(a, b)` | `[(tag, text)]` tokens, where `tag` is `equal`, `del` or `ins`. Joining the `equal` and `del` text gives `a` exactly; joining the `equal` and `ins` text gives `b` exactly. |
| `code_diff(before, after, context=3)` | `{too_large, added, removed, hunks, hidden_after}`. Each hunk has the `header` (`@@ -a,b +c,d @@`, as difflib writes it), its starts and counts, and `hidden_before`. Each line has `tag`, `old`, `new`, `text`, `words` (changed character ranges) and `noeol`. Within a changed run, removed and added lines pair in order: lines equal apart from indentation first, then lines whose character similarity is at least 0.5. Unpaired lines, and every line of a run with more than 2,500 possible pairs, get `words: null`. |
| `diff_markdown(before, after)` | Runs `parse_blocks`, `align` and the word diffs in one call. Each `replace`, and each edited `move`, carries `words`, or `code` for fences and frontmatter. The code diff keeps each inner line's terminator, so only a real missing newline at the end of the file sets `noeol`. |

Rules:

- **Matching.** Blocks match exactly on type plus whitespace-normalised
  content. An ordered item's number is ignored, so renumbering a list is not a
  change, except on the item that opens the list: its number is the list's
  start, so `1.` to `7.` there is a `replace`. A fence also matches on whether
  it is closed, so removing a closing fence is a `replace`. Exact twins left over in different places become moves. Within a
  changed region, blocks of the same type pair up in order when their
  word-level similarity (difflib ratio) is at least 0.5. So one edited bullet
  in a 12-bullet list is one `replace`, and the other 11 stay `equal`. Similar
  blocks left over in different places become edited moves.
- **Large files.** Above 5,000 changed lines (`MAX_CHANGED_LINES`, counting
  removed plus added), `code_diff` and `diff_markdown` return
  `"too_large": true` and a plain unified diff in `unified` instead of
  structured data. The same happens when matching the lines would cost too
  much, which only highly repetitive files reach. The shared prefix and
  suffix are trimmed first, a count of lines that differ settles most large
  diffs before any matching, and the line matcher is metered by work done
  (not time), so the result is the same on every machine. A 6,600-line
  repetitive file falls back in about 0.35 s on Python 3.9, where it used to
  take seconds. `too_large` results still report `added` and `removed`,
  counted from the unified diff.
- **Budget.** A 1,000-line resume diff takes about 28 ms through the whole
  `diff_markdown` on Python 3.9 (about 19 ms on 3.15). The budget is 150 ms,
  and `test_review.py` asserts it on the full `diff_markdown`.
