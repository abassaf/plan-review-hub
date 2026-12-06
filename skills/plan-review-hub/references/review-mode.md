# Review mode

Review mode lets a reviewer read a branch's changes in the hub the way they read
a plan: one plan folder per branch, the changed files as documents, and the
usual verdict, decisions and annotations. This file defines the folder that
`scripts/review_branch.py` writes and the diff engine in `scripts/prh/diff.py`.
A later change folds the contract into `docs/plan-format.md`.

For now the hub shows a review plan's `summary.md` and takes its verdict and
feedback. The changed files (the object entries in `docs`) render from the
next change (plan 04b) onwards.

## Generating a review

```bash
python3 scripts/review_branch.py --repo ~/code/site --base origin/main --head t3/refresh-site \
  --pr https://github.com/o/site/pull/17 --plans review-hub/plans
```

- `--pr URL` gives the PR link for a single `--head`.
- For several heads, repeat `--head REF[=PR_URL]`, or use a `--branches FILE`
  that lists one head per line as `ref`, `ref=PR_URL` or `ref PR_URL`. Blank
  lines and lines starting with `#` are skipped.
- A head is used as given. Only ASCII spaces, tabs and line ends are trimmed
  (and separate a `--branches` line's fields), because a ref name may hold
  any other space, such as U+00A0. A UTF-8 byte-order mark at the start of a
  `--branches` file is dropped. To name a ref that itself starts with
  U+FEFF on the first line, write its full name (`refs/heads/…`).
- **An ambiguous name is refused.** When a short name such as `t3/feature`
  matches more than one ref (a tag and a branch, say), git would pick one
  and only warn. The generator turns git's ambiguity warning on whatever
  the repository's config says, and refuses any head or base that git warns
  about. Give the full ref instead, such as `refs/heads/t3/feature`.
- `--id` sets the plan id and needs exactly one head. Use it when the default
  id's folder already exists (see [First run only](#first-run-only)). The
  title is not an option: edit `title` in `plan.json`.
- The diff runs from the merge-base of `--base` and each head to that head, the
  same changes a pull request shows.
- The repository is only read: `rev-parse`, `merge-base`, `diff`, `cat-file`
  and `log` on refs and objects that already exist locally. Nothing is
  fetched, checked out, committed or written inside the repository, so fetch
  first if you want the latest remote state.
- **Only `--repo` picks the repository.** Git runs with every inherited
  `GIT_*` variable removed (`GIT_DIR`, `GIT_WORK_TREE`, `GIT_INDEX_FILE`,
  `GIT_OBJECT_DIRECTORY`, `GIT_ALTERNATE_OBJECT_DIRECTORIES`,
  `GIT_COMMON_DIR`, `GIT_NAMESPACE`, `GIT_CONFIG*`, `GIT_TRACE*` and the
  rest), then with only the variables below set. Git's own checks, such as
  `safe.directory` ownership, still apply.
- **No trace logs.** `GIT_TRACE2`, `GIT_TRACE2_EVENT` and `GIT_TRACE2_PERF`
  are set to `0`, which switches each trace2 target off and overrides a
  `trace2.*Target` setting in the global or system config (git(1) and
  `config/trace2.txt` at v2.30.0; an empty value would not override it).
  The older `GIT_TRACE*` variables are among those removed.
- **Shallow and grafted history is refused**, before anything is written: a
  shallow repository (`git rev-parse --is-shallow-repository`) or one with a
  grafts file (`git rev-parse --git-path info/grafts`) could give the wrong
  merge-base and `before` files. Run `git fetch --unshallow` first, or review
  from a clone without a grafts file (or remove the grafts file if it is
  yours).
- **Alternates are refused**, before anything is written. A repository
  whose object directory has a non-empty `info/alternates` file borrows
  objects from other repositories (`git clone --shared` or `--reference`
  makes one). The file is not parsed: any content, even a comment, is
  refused. Review from a clone that holds its own objects, such as one made
  with `git clone --no-local`.
- **The plan never goes into git storage.** `--plans` is resolved with
  `os.path.realpath` (symlinks, and junctions on Windows) before anything is
  created, and the run writes only through that resolved path. It is
  refused when it is at or inside the repository's git directory, its common
  directory (linked worktrees) or its object directory.
  Folders are compared by file identity, so a case variant such as `.GIT` on
  a case-insensitive file system is caught too. A folder in the work tree,
  such as `review-hub/plans`, is fine.
- **Partial clones.** Every git call runs with `GIT_NO_LAZY_FETCH=1` and with
  `GIT_ALLOW_PROTOCOL` set to an empty value. The first stops a blobless or
  treeless clone fetching a missing object on demand (Git 2.45.1 and later;
  2.45.0 still fetched on one diff path). The second works on any git: a set
  `GIT_ALLOW_PROTOCOL` allows only the transports it lists, so an empty one
  allows none, and any fetch fails. When an object the review needs is
  missing, the run stops and says to fetch it first. No partial-clone
  detection is needed, so there is no git version check.
- **Repository config can't change the review or run programs.** Git 2.30
  or later is needed (`rev-parse --end-of-options`). Each call pins what a
  repository's config could otherwise change:

  | Config | Neutralised by |
  | --- | --- |
  | `diff.relative` (with `--repo` at a subfolder, it hid every change outside it) | `--no-relative` |
  | `diff.renames`, `diff.renameLimit` | `-M -l1000` |
  | `diff.algorithm` (changes line counts) | `--diff-algorithm=myers` |
  | `diff.orderFile` | `-O/dev/null` |
  | `diff.ignoreSubmodules` | `--ignore-submodules=none` |
  | `diff.external`, `diff.<driver>.command` | `--no-ext-diff` |
  | `diff.<driver>.textconv` | `--no-textconv` |
  | `core.bigFileThreshold` (marks small files binary) | `-c core.bigFileThreshold=512m` (git's default) |
  | `color.ui`, `color.diff` | `--no-color` |
  | `diff.noprefix`, `diff.mnemonicPrefix`, `diff.srcPrefix`, `diff.dstPrefix`, `core.quotePath` | `-z` `--raw` and `--numstat` output has no prefixes and no quoting; also `-c core.quotepath=off` |
  | `log.showSignature` (runs `gpg.program` or the SSH verifier) | `--no-show-signature` |
  | `i18n.logOutputEncoding` | `--encoding=UTF-8` |
  | `core.pager`, `pager.*` | `--no-pager` |
  | replace refs (`git replace`) | `--no-replace-objects` |
  | `core.fsmonitor` | `-c core.fsmonitor=false` |

  Git attributes (`.gitattributes`, `info/attributes`, `core.attributesFile`)
  can still mark a file binary (`-diff`); it is then listed without
  snapshots. Git 2.30 has no way to switch attributes off, and the result is
  safe: a file shown as binary, never wrong text.

## Plan folder

```
<plans>/<id>/
├── plan.json         the plan, written last
├── summary.md        commits and per-file line counts
├── before/<path>     each changed text file at the merge-base
└── after/<path>      each changed text file at the head
```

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
  "title": "Review: t3/refresh-site",   // edit it by hand if you like; names are escaped (below)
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
- `generated: true` marks an entry the generator wrote. A future refresh
  (see [Known limits](#known-limits)) will use it to tell generated entries
  from yours.
- `review` records where the review came from. Nothing reads it back yet; a
  future refresh will need it.
- A hand-written entry needs only `path`, `before` and `after`:
  `{"path": "content/about.md", "before": "before/content/about.md", "after": "after/content/about.md"}`.
  A missing `status` is read as `M`, or as `A` or `D` when one side is `null`.
- Plain string entries are ordinary markdown documents, as in any plan.

### First run only

The generator creates a plan folder once. Refreshing an existing plan is not
supported yet (see [Known limits](#known-limits)).

1. **An existing folder is refused.** If `<plans>/<id>` exists in any form
   (a folder, even an empty one or one left by an interrupted run, a file or
   a link) the run stops with: "`<path>` already exists. Refresh isn't
   supported yet: use a new `--id`, or move the old folder away." It checks
   this before running git, and never reads, moves or deletes anything
   inside the existing folder.
2. **Checks, then the folder.** Git is read and every path is checked (see
   [Path safety](#path-safety)) before anything is created. The folder is
   then made with `os.mkdir`, which fails if anything appeared there in the
   meantime; the run then refuses with the same message.
3. **Write order.** Every snapshot and `summary.md` is created new (a file
   that already exists is never opened for writing). `plan.json` comes last:
   it is written to `plan.json.tmp` in the new folder, then published with a
   hard link to `plan.json`, which never replaces a file, and the temp name
   is removed. If a `plan.json` appeared there during the run, it is left
   untouched, the generated plan stays in `plan.json.tmp`, and the run says
   so: use a new `--id`. Where hard links fail, Windows uses `os.rename`,
   which also refuses an existing file; elsewhere the run stops with an
   error rather than risk replacing one.

**Interrupted runs.** A run that is killed or fails part way leaves a folder
without `plan.json`. The hub lists only folders with a `plan.json`, so it
ignores this one, and the next run for the same id refuses it. Use a new
`--id`, or move the folder aside. A run killed between the hard link and
removing the temp name leaves a complete `plan.json` with an identical
`plan.json.tmp` beside it.

### Path safety

Every changed path is checked before the plan folder is created. The run
stops with an error, creating nothing, when a path:

- is empty or absolute;
- has an empty, `.` or `..` segment;
- contains a backslash or a NUL byte;
- is not valid UTF-8. Two different such names could read as the same text,
  so the whole run is refused; rename the file in the branch;
- would name the same file as another snapshot path, or a file and a folder,
  on a case-insensitive or Unicode-normalising file system such as APFS. Paths
  are compared after NFC normalisation and case folding, so `café.md` in its
  NFC and NFD forms, or `Read.md` and `READ.md`, are refused together;
- on Windows only: has a segment that holds `:` (drive or stream syntax) or
  another character Windows forbids (`<>"|?*` or a control character), is a
  reserved device name (`CON`, `PRN`, `AUX`, `NUL`, `COM1` to `COM9`, `LPT1`
  to `LPT9`, the superscript forms `COM¹` `COM²` `COM³` `LPT¹` `LPT²` `LPT³`,
  in any case, with or without an extension, such as `con.txt`),
  or ends in a dot or a space. These names are legal on macOS and Linux and
  work there.

After joining, every snapshot path must still be inside the plan folder
(compared as normalised absolute paths), on every platform.

Git does not normally store such paths, but a crafted tree can.

**`summary.md` shows branch text literally.** Ref names, the repository
path, the PR link, commit subjects and file paths appear only inside fenced
`text` blocks, one entry per line. Each line starts with a fixed label, a
commit SHA or a file status, so no line can close the fence, and nothing in
the block is read as Markdown (the PR link is not clickable there).

Each value is in double quotes, with a backslash or double quote inside it
backslash-escaped. Other characters are written as `\xNN`, `\uNNNN` or
`\UNNNNNNNN`:
- **Names** (refs, the repository path, the PR link and file paths): every
  character outside printable ASCII, as git shows paths by default
  (`core.quotepath`). So two names that differ never look the same, whether
  by a space, an invisible or combining character, a look-alike letter or
  Unicode normalisation. `café.md` shows as `"caf\xe9.md"`.
- **Commit subjects**: only control and format characters (bidi controls,
  zero-width characters), line and paragraph separators and spaces other
  than U+0020, so a subject stays readable in any language.

So no value can start a new line. Commit records are split on LF only.

## Diff engine: scripts/prh/diff.py

A pure module: plain data in and out, no HTML and no file or network access.
The renderer (plan 04b) turns its output into the Changes, Side by side, After
and Before views.

| Function | Returns |
| --- | --- |
| `parse_frontmatter(md)` | `(pairs, body)`: `pairs` is an ordered list of `(key, value)` tuples. Values are strings, or lists of strings for `[a, b]` and `- item` lists. Anything else comes back as `RawText`, a `str` subclass that holds the entry's source lines. It never raises. |
| `parse_blocks(md)` | Blocks: `frontmatter`, `heading` (with `level`), `paragraph`, `list_item` (with `indent`, `ordered`, `start` and `marker`), `table_row` (with `cells` and `separator`), `fence` (with `lang` and `closed`), `quote` and `hr`. Each block has `text` (its source lines), `content` (the comparable text, with wrapped lines joined; for a fence or frontmatter, the inner lines exactly as written, each with its own line ending and any CR kept), `line` and `end`. Frontmatter counts only when the file opens with `---`, a key/value block with at least one key (an empty or comment-only block does not count) and a closing `---` or `...`; otherwise the `---` lines are rules. A table row starts with `|`, or belongs to a table found by its delimiter row (`Name \| Cost` then `--- \| ---`). |
| `align(before_blocks, after_blocks)` | Ops in after order: `equal`, `replace` (an edit, with `score`), `insert`, `delete` and `move` (with the old index `a`, the new index `b` and a `score` of 1.0 when the block was not edited). It does not change the blocks it is given. |
| `word_diff(a, b)` | `[(tag, text)]` tokens, where `tag` is `equal`, `del` or `ins`. Joining the `equal` and `del` text gives `a` exactly; joining the `equal` and `ins` text gives `b` exactly. |
| `code_diff(before, after, context=3)` | `{too_large, added, removed, hunks, hidden_after}`. Each hunk has the `header` (`@@ -a,b +c,d @@`, as difflib writes it), its starts and counts, and `hidden_before`. Each line has `tag`, `old`, `new`, `text` (the line without its LF; a CR stays, so a CRLF change shows), `words` (changed character ranges) and `noeol`. Within a changed run, removed and added lines pair in order: lines equal apart from indentation first, then lines whose character similarity is at least 0.5. Unpaired lines get `words: null`. The 2,500-pair cap applies only to the similarity pairing: lines equal apart from indentation are matched first and always get highlights, and only the other lines of a sub-run with more than 2,500 possible removed × added pairs get `words: null`. Hunks are grouped as `difflib.unified_diff` groups them, with the anchoring rule below. |
| `diff_markdown(before, after)` | Runs `parse_blocks`, `align` and the word diffs in one call. Each `replace`, and each edited `move`, carries `words`, or `code` for fences and frontmatter. The code diff runs on the blocks' exact `content`, so a changed line ending, a CR, or a blank line added to an empty fence is a change, and only a real missing newline at the end of the file sets `noeol`. |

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

## Known limits

- **Refresh is deferred.** Re-running for an existing `--id` refuses. Plan
  04's refresh behaviour (re-running keeps verdicts and annotations) moves
  to a follow-up change, "04c refresh". Its design must answer every refresh
  finding from the 04a review:
  - files at paths a manifest or ownership list claims, which may be
    hand-written;
  - Windows junctions met during cleanup;
  - hand-written `docs` entries that point into generated snapshot folders
    (`./snapshots/…` and other aliases of the same path);
  - fields you own in `plan.json`, and other writers of `plan.json` (the hub
    saving decisions) during a run;
  - hardlinked hand-written files;
  - pending claims left by an interrupted run;
  - cleanup of a staging folder.
- **An interrupted first run** leaves a folder without `plan.json`. The hub
  ignores it; use a new `--id`, or move the folder aside.
- **No crash guarantee on power loss.** Nothing is `fsync`ed, so the
  write-order guarantee covers a killed process, not a power cut.
- **Repeated Markdown blocks.** The change budget counts changed lines, not
  the work of aligning blocks. A long list of identical items with one
  item replaced took about 1.3 s for 4,000 lines on Python 3.15. The
  result is still correct.
- **Prose ignores whitespace.** Headings, paragraphs, list items, quotes
  and table rows compare with whitespace normalised, so a change to only
  spacing or line endings there is not shown in the structured view.
  The file's line counts, and fences and frontmatter, still show it.
- **The coarse fallback diff** can show matching lines inside the unmatched
  middle as replaced, and repeated lines can move hunk boundaries (see
  Anchoring). The unified diff is still valid.
- **Non-UTF-8 paths are refused** until renamed, both changed files and the
  repository path. So is a repository path that contains a line feed.
- **A failed clean-up is reported as a failed run.** If the temp name
  cannot be removed after `plan.json` is published, the error says the run
  left no `plan.json`, though `plan.json` is in place.
- **Verified on macOS only.** Windows and Linux behaviour rests on the
  Python and git docs, and on tests that run the Windows path rules through
  `ntpath`.
