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
- The repository is only read: `rev-parse`, `merge-base`, `diff`, `cat-file`
  and `log` on refs and objects that already exist locally. Nothing is
  fetched, checked out, committed or written inside the repository, so fetch
  first if you want the latest remote state.
- **Partial clones.** Every git call runs with `GIT_NO_LAZY_FETCH=1` and with
  `GIT_ALLOW_PROTOCOL` set to an empty value. The first stops a blobless or
  treeless clone fetching a missing object on demand (Git 2.45.1 and later;
  2.45.0 still fetched on one diff path). The second works on any git: a set
  `GIT_ALLOW_PROTOCOL` allows only the transports it lists, so an empty one
  allows none, and any fetch fails. When an object the review needs is
  missing, the run stops and says to fetch it first. No partial-clone
  detection is needed, so there is no git version check.

## Plan folder

```
<plans>/<id>/
├── plan.json                 shared: see Re-running for who owns what
├── summary.md                commits and per-file line counts
├── snapshots/<run>/          one complete snapshot per run, all the generator's
│   ├── .prh-snapshot         manifest: every file this run wrote in the folder
│   ├── before/<path>         each changed text file at the merge-base
│   └── after/<path>          each changed text file at the head
└── <anything else>           yours: never read, moved or deleted
```

`<run>` is a new, unique name for every run, such as
`20261206T093000Z-3f9a1c2e` (the time in UTC and 8 random hex digits).

Only text files get snapshots. A file counts as binary when git reports it as
binary (its contents are then never read), when it holds a NUL byte, or when
it is not valid UTF-8. Submodule entries are listed the same way, without
snapshots, even when the repository sets `diff.ignoreSubmodules`. Symbolic
links are written as plain files that hold the link target. Blobs are read by
their full object id, never by path. A changed path that is not valid UTF-8 is
refused (see [Path safety](#path-safety)).

## plan.json

```jsonc
{
  "id": "t3-refresh-site",              // the head ref, slugged, or --id
  "kind": "review",
  "title": "Review: t3/refresh-site",   // a re-run keeps an edited title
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
    "snapshot": "snapshots/20261206T093000Z-3f9a1c2e"  // this run's folder
  },
  "docs": [
    "summary.md",
    // a modified file
    {"path": "content/about.md", "status": "M",
     "before": "snapshots/<run>/before/content/about.md",
     "after": "snapshots/<run>/after/content/about.md",
     "added": 12, "removed": 4, "oldMode": "100644", "newMode": "100644", "generated": true},
    // an added file: no before
    {"path": "content/new.md", "status": "A",
     "before": null, "after": "snapshots/<run>/after/content/new.md", "added": 30, "removed": 0,
     "oldMode": null, "newMode": "100644", "generated": true},
    // a deleted file: no after
    {"path": "content/old.md", "status": "D",
     "before": "snapshots/<run>/before/content/old.md", "after": null, "added": 0, "removed": 9,
     "oldMode": "100644", "newMode": null, "generated": true},
    // a rename (git diff -M): before uses the old path, after the new one
    {"path": "notes/name.md", "status": "R", "old": "docs/name.md",
     "before": "snapshots/<run>/before/docs/name.md",
     "after": "snapshots/<run>/after/notes/name.md",
     "added": 1, "removed": 1, "oldMode": "100644", "newMode": "100644", "generated": true},
    // a script made executable: only the mode changed, the snapshots match
    {"path": "bin/run.sh", "status": "M",
     "before": "snapshots/<run>/before/bin/run.sh",
     "after": "snapshots/<run>/after/bin/run.sh", "added": 0, "removed": 0,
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
- `path` is the file's path in the repository. It stays the same from run to
  run, while `before` and `after` move to each run's snapshot folder.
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

Re-running for the same head (or the same `--id`) refreshes the plan. Each
run writes a complete new snapshot folder, switches `plan.json` to it, then
removes the snapshot folders `plan.json` no longer uses. No file the run did
not create is ever opened for writing.

**Who owns what.**

- `snapshots/` holds only the generator's run folders. Don't put your own
  files there.
- `summary.md` is the generator's.
- `plan.json` is shared. The generator owns `tagline`, `branch`,
  `generatedAt`, the `"summary.md"` entry, the `docs` entries marked
  `"generated": true`, and `review`'s own keys (`repo`, `base`, `baseSha`,
  `head`, `headSha`, `mergeBase`, `pr` and `snapshot`). Everything else is
  yours and is kept: `id`, `title`, `decisions`, any field you added (at the
  top level or inside `review`), and your own `docs` entries (strings such as
  `"notes.md"`, or objects such as a hand-written `before`/`after` entry).
  Verdicts and annotations stay attached to the plan.
- Every other file and folder in the plan folder is yours, including
  `before/` and `after/` at the top level. The generator never reads, moves
  or deletes them, whatever names the branch adds.

**A run, in order.**

1. **Lock.** The run creates `.review-lock` (holding its process id and
   start time) and fails if the file already exists. The lock is removed at
   the end, even when the run fails. A run that is killed leaves it behind;
   the next run then refuses with the holder's process id. If no run is
   active, delete `.review-lock` and run again. The generator never decides
   by itself that a lock is stale.
2. **Check.** `plan.json` must be valid JSON with `kind: "review"`, `docs`
   and `decisions` lists, and a `review` object with string `repo`, `head`
   and `snapshot` fields. Otherwise the run stops and changes nothing. A
   folder without a `plan.json` is used only when it is empty apart from
   `snapshots/`.
3. **Write the snapshot.** The run makes a new folder `snapshots/<run>/` and
   writes its manifest `.prh-snapshot` first, then every snapshot file,
   creating each one new. The new `plan.json` and `summary.md` are written
   there too, as temporary files.
4. **Switch.** `summary.md`, then `plan.json`, are moved into place with an
   atomic rename. Until `plan.json` is renamed, it still points at the old
   snapshot, which is untouched.
5. **Clean up.** Every folder in `snapshots/` that the new `plan.json` does
   not reference is removed if it has a manifest. Only the regular files its
   manifest lists are unlinked, and only through real folders inside it (by
   real path, so never through a symbolic link). Its folders are then
   removed when empty, and the manifest goes last. Anything else in
   `snapshots/` (a folder without a manifest, a loose file, a link, or a
   file a manifest does not list) is left alone and named in a warning. An
   empty folder is removed: it holds nothing.

A snapshot folder counts as referenced when `review.snapshot` names it, or
when any `docs` entry's `before` or `after` points inside it. So a
hand-written entry that points at an old snapshot keeps that snapshot.

**Crashes.** At every point `plan.json` points at a complete snapshot, old
or new. If a run stops part way (a crash, a full disk, a kill), the error
says to run the same command again. The next run writes a fresh snapshot
and removes the leftover run folders. There is no journal, no staging
folder and no rollback. A killed run leaves `.review-lock`, which you
delete as above.

**Identity.** A plan belongs to one repository and one head. When
`review.repo` or `review.head` in the existing `plan.json` differs (for
example `notes/new` and `notes-new`, which both slug to `notes-new`), the run
refuses and asks for `--id` to make a distinct plan. The comparison is
exact: only git's trailing newline is dropped, so `repo` and `repo ` (with a
trailing space) are different repositories. A repository path that is not
valid UTF-8 is refused, since two such paths could read as the same text.
A plan whose `review.repo` or `review.head` is missing is refused.

**Earlier layouts.** Plan folders from earlier versions of this
(unreleased) generator kept snapshots in `before/` and `after/` at the top
level and have no `review.snapshot`. The run refuses them: delete the
folder or use a new `--id`.

The generator refuses to write into a folder whose `plan.json` is not a review
plan, or into a non-empty folder with no `plan.json`.

### Path safety

Every changed path is checked before anything is written. The run stops with
an error, leaving the plan folder as it was, when a path:

- is empty or absolute;
- has an empty, `.` or `..` segment;
- contains a backslash or a NUL byte;
- is not valid UTF-8. Two different such names could read as the same text,
  so the whole run is refused; rename the file in the branch;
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
| `parse_blocks(md)` | Blocks: `frontmatter`, `heading` (with `level`), `paragraph`, `list_item` (with `indent`, `ordered`, `start` and `marker`), `table_row` (with `cells` and `separator`), `fence` (with `lang` and `closed`), `quote` and `hr`. Each block has `text` (its exact source), `content` (the comparable text, with wrapped lines joined), `line` and `end`. Frontmatter counts only when the file opens with `---`, a key/value block with at least one key (an empty or comment-only block does not count) and a closing `---` or `...`; otherwise the `---` lines are rules. A table row starts with `|`, or belongs to a table found by its delimiter row (`Name \| Cost` then `--- \| ---`). |
| `align(before_blocks, after_blocks)` | Ops in after order: `equal`, `replace` (an edit, with `score`), `insert`, `delete` and `move` (with the old index `a`, the new index `b` and a `score` of 1.0 when the block was not edited). It does not change the blocks it is given. |
| `word_diff(a, b)` | `[(tag, text)]` tokens, where `tag` is `equal`, `del` or `ins`. Joining the `equal` and `del` text gives `a` exactly; joining the `equal` and `ins` text gives `b` exactly. |
| `code_diff(before, after, context=3)` | `{too_large, added, removed, hunks, hidden_after}`. Each hunk has the `header` (`@@ -a,b +c,d @@`, as difflib writes it), its starts and counts, and `hidden_before`. Each line has `tag`, `old`, `new`, `text`, `words` (changed character ranges) and `noeol`. Within a changed run, removed and added lines pair in order: lines equal apart from indentation first, then lines whose character similarity is at least 0.5. Unpaired lines get `words: null`. The 2,500-pair cap applies only to the similarity pairing: lines equal apart from indentation are matched first and always get highlights, and only the other lines of a sub-run with more than 2,500 possible removed × added pairs get `words: null`. Hunks are grouped as `difflib.unified_diff` groups them, with the anchoring rule below. |
| `diff_markdown(before, after)` | Runs `parse_blocks`, `align` and the word diffs in one call. Each `replace`, and each edited `move`, carries `words`, or `code` for fences and frontmatter. The code diff keeps each inner line's terminator, so only a real missing newline at the end of the file sets `noeol`. |

Rules:

- **Matching.** Blocks match exactly on type plus whitespace-normalised
  content. An ordered item's number is ignored, so renumbering a list is not a
  change, except on the item that opens the list: its number is the list's
  start, so `1.` to `7.` there is a `replace`. A change of delimiter (`.` or `)`)
  starts a new list, as in CommonMark, so `1. a` then `7) b` is two lists and
  `7)` to `8)` there is a `replace`. A fence also matches on whether
  it is closed, so removing a closing fence is a `replace`. Exact twins left over in different places become moves. Within a
  changed region, blocks of the same type pair up in order when their
  word-level similarity (difflib ratio) is at least 0.5. So one edited bullet
  in a 12-bullet list is one `replace`, and the other 11 stay `equal`. Similar
  blocks left over in different places become edited moves.
- **Large files.** Above 5,000 changed lines (`MAX_CHANGED_LINES`, counting
  removed plus added), `code_diff` and `diff_markdown` return
  `"too_large": true` and a plain unified diff in `unified` instead of
  structured data. The same happens when matching the lines would cost too
  much, which only highly repetitive files reach. A count of lines that
  differ settles most large diffs before any matching, and the line matcher
  is metered by work done (not time), so the result is the same on every
  machine. When either gives up, the lines between the shared prefix and
  suffix become one coarse replace hunk in `unified`: no unmetered difflib
  call ever runs. A 12,000-line repetitive file falls back in about 0.4 s on
  Python 3.9, where it took 30 s. `code_diff`'s fallback is
  `{too_large, unified, added, removed, hunks: [], hidden_after: 0}`.
  `diff_markdown`'s is `{too_large, unified, before: [], after: [], ops: []}`,
  with no line counts: the `plan.json` entry already has them.
- **Lines.** Text is split into lines on `\n` only, as git and a unified
  diff do. `\r`, form feeds, U+2028 and the other characters that Python's
  `splitlines` treats as line ends stay inside their line, and only an
  unterminated last line gets the `\ No newline at end of file` marker
  (`noeol` in hunks).
- **Anchoring.** The shared prefix and suffix are matched before anything
  else. Next to repeated lines this can place a change differently from
  `difflib`: with no context, `x` → `y x x` is one hunk adding `y x` at the
  top, where `difflib` keeps the first `x` and gives two hunks. The lines
  added and removed are the same; only where they sit differs. Everywhere
  else the hunks match `difflib.unified_diff` exactly.
- **Budget.** A 1,000-line resume diff takes about 28 ms through the whole
  `diff_markdown` on Python 3.9 (about 19 ms on 3.15). The budget is 150 ms,
  and `test_review.py` asserts it on the full `diff_markdown`.
