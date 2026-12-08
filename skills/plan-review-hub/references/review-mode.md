# Review mode

Review mode lets a reviewer read a branch's changes in the hub the way they read
a plan: one plan folder per branch, the changed files as documents shown as
diffs, and the usual verdict, decisions and notes. This file covers how
`scripts/review_branch.py` writes that folder. The folder's contract, and how
the hub shows it, is in
[docs/plan-format.md](../docs/plan-format.md#review-plans).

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

`plan.json` and its `docs` entries, including the hand-written
`before`/`after` entry, are defined in
[docs/plan-format.md](../docs/plan-format.md#review-plans).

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

## Diff engine

`scripts/prh/diff.py` turns a `before`/`after` pair into the blocks and line
diffs the review page shows (see
[How the hub shows a review plan](../docs/plan-format.md#how-the-hub-shows-a-review-plan)).
It is pure: no HTML and no file or git access. A block that is moved and
edited, including a fence whose only change is a line ending, a blank line or
its fence marker (` ``` ` to `~~~`), scores below 1.0 and carries its diff;
only an exact move scores 1.0. Word diffs compare the text a reader sees: the
renderer passes `shown` to `diff_markdown` and draws the result, so it never
diffs on its own.

Showing a file draws on one budget of work: `diff.Budget`, with `MAX_WORK`
units for each file. Every step that costs more than a pass over the text is
charged before it runs, in one place (`Budget.charge`):

- the engine's parsing, word splitting and matching, each search step
  included, and making a file's equal lines and words one object (see the
  comment at `MAX_WORK` in `prh/diff.py`);
- the renderer's inline Markdown, table cells (short and empty ones
  included), rows, word marks and the HTML it writes for the views (see the
  comment above `_BLOCK` in `prh/review.py`).

A unit is about a nanosecond of CPython 3.9 on the bench machine, and each
charge is at least what its step was measured to take on the input that makes
it slowest. The budget counts work, not time, so a file shows the same way on
every machine. A charge the balance can't pay raises `diff.Spent` and takes
nothing.

The charges for matching are per item, so no step's cost may follow an
item's length. Two equal strings that are different objects are compared by
reading both, and a long word or line that was weighed against many
candidates was read again for each one. So every list a matcher is given
goes through `diff._shared` first: each distinct line, word, block text and
block key becomes one object for the file. That pass reads each item once and
is charged by length before it runs (`_EACH` an item, `_SAME` a character).
After it, two equal items are the same object, and comparing them or looking
one up costs the same whatever their length. A line that is weighed by its
characters is not shared: its items are single characters, and it is charged
for each.

`Spent` is caught in five places, and each ends with the whole file shown
plain: its unified diff, or a new file's escaped text. No catch leaves part of
a file drawn as views.

| Where | What ran out | What it gives |
|---|---|---|
| `diff._opcodes` | matching two sequences | one coarse replace for the part that differs, and `coarse` set. For a file's lines, `code_diff` and `diff_markdown` then give the plain diff with that one replace. For a file's blocks (`align`) or a fence's lines, the caller raises `Spent` again, so nothing is paired or drawn against a guess |
| `diff.code_diff` | a code file's hunks: stripping, pairing or word marks | `too_large` and the plain diff of the lines as matched |
| `diff.diff_markdown` | parsing, aligning, or an edited block's words or lines | `too_large` and the plain diff of the lines as matched |
| `review._views` | drawing a changed file's rows or writing its HTML | the plain diff, laid out from the lines the engine matched (`diff.unified`) |
| `review._new` | parsing or drawing a new Markdown file | a notice and the file's text |

Nothing on the plain path is parsed as Markdown, matched or charged, so its
cost is a pass over text the size limit bounds. The same holds for work that
no charge names, on either path: a text's line scans and counts, putting
opcodes together, looking up a moved block, escaping text, joining rows and a
root's attributes, the outline, assembling the page, its ETag and the socket
writes. Each is a pass or two over the file's text or its HTML, so the size
limits bound it, not the budget. A new Markdown file is drawn by the review
renderer on this budget, never by the plan pages' `md_to_html`.

A fallback is not free when it is large: a file of 2,000,000 bytes of `&` on
each side makes 20 MB of HTML to draw, compress and send. So a file's work and
its fallback share one allowance (`_WHOLE` in `prh/review.py`, 350,000,000
units). The fallback's cost follows from its size, so it is estimated and
set aside before any work is done: `_PLAIN` units for each byte the two
snapshots' text takes once escaped (an `&` is five bytes, a control
character's picture three). It is an estimate, made from the snapshots
alone: the page also carries the unified diff's own lines (its headers and
signs) and the page around it, and what compression costs varies with the
text. `_PLAIN` is the most a byte was measured to cost over a whole request.
The views get what is left, `MAX_WORK` at most. Only a file whose texts make over
3.3 MB of HTML gets less than `MAX_WORK`; one that makes over 7.7 MB gets
nothing, and is shown plain without its lines being matched. The server
compresses a reply over 1 MiB at gzip level 1 (`_gzipped` in
`prh/handler.py`; smaller replies stay at level 6 and are cached): level 6
took four to ten times as long on a large plain diff. On the bench the
slowest whole request for a fallback, gzip included, takes about 355 ms on
Python 3.9: two files of 2,000,000 bytes, nearly all `&`, `<` and `>`, with
one emoji (Python then keeps every character of the text in four bytes). That
is just over the 350 ms target; the bench fails at 500 ms.

The renderer (`prh/review.py`) bounds the rest by size. A file over 20,000
lines or 2,000,000 bytes on either side never reaches the engine: its size is
checked first, and it gets only a notice with its line counts. Each block's
inline Markdown is rendered once, for both the engine's comparison and the
views. In the review renderer only, a text over 2,000 characters is shown as
literal text and gets no word marks. The rule applies to each string that is
rendered: a block's content, or each cell of a table row. So a paragraph of
1,999 characters keeps its formatting and one of 2,001 does not, while a
table row of 2,401 characters in 400 short cells keeps the formatting of
every cell. (An edited block over 2,000 characters, a table row included, is
still paired with its old version by its word counts alone.) Plan pages are
rendered as before.

Every control character except TAB and LF is shown as its Unicode control
picture (U+2400 plus its code, and U+2421 for DEL), by one helper
(`_pictures`) that the views and both fallbacks share: a browser drops a NUL,
reads a CR as a line break and draws nothing for the rest.

Only the CR of a CR LF is a line ending. Any other CR is text and shows as
`␍`: one inside a line, one before a CR LF, and one that ends a file with no
final newline (before the "No newline at end of file" marker in a plain
diff). Where the CR of a CR LF itself shows:

| Where | The CR of a CR LF |
|---|---|
| A plain diff, and a file shown as plain text | not shown |
| A Markdown file's blocks | not shown |
| A code file's unchanged and hidden lines, and an unchanged line of an edited fence or frontmatter | not shown |
| A code file's removed, added and edited lines, and those of an edited fence or frontmatter | shown as `␍`, on both sides when both lines end in CR LF, so that a change of line ending shows |

In a Markdown file the parser (`parse_blocks`) trims spaces and tabs from a
line and nothing else, and a line of control characters alone is not blank:
it is a paragraph. A line that is not drawn can't hold a control character.
With one, a line is not a fence's opening line, a table's delimiter row or
the line that closes the frontmatter, and it is drawn as text. So each root
shows every control character of its side, in every view. What is not shown:

- the CR of a CR LF, as in the table above;
- the destination of a link, and the destination and alternative text of an
  image: they go into the element's attributes (as pictures), and are not text
  that is drawn;
- in a plain diff, a line away from every change: a unified diff holds the
  changed lines and three lines around them.

Blocks are compared with their white space normalised, and VT, FF, CR and FS
to US count as white space there. Two blocks that differ only in white space
are unchanged, and each root draws its own side's text.

## Known limits

- **A deleted file's text is not shown.** Its section has the Deleted badge
  and the line "This file was deleted.", whatever the file's type. Showing the
  deleted text is left to a later change (04c).
- **Refresh is deferred.** Re-running for an existing `--id` refuses. Until
  then, move the old folder out of the plans folder (or delete it) and run
  again with the same `--id`: notes attach again where the same path and side
  still render a text root, as their keys are the plan id, the side and each
  file's path. A changed file that is now shown plain has only its unified
  diff's root, and one too large to review has none: a note without its root
  stays in the Notes panel, with no highlight (see "Notes on a review plan" in
  [plan-format.md](../docs/plan-format.md)). Hand edits to the old folder are
  not carried over. Plan 04's refresh behaviour (re-running keeps verdicts and
  annotations) moves to a follow-up change, "04c refresh". Its design must answer every refresh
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
- **Non-UTF-8 paths are refused** until renamed, both changed files and the
  repository path. So is a repository path that contains a line feed.
- **Any warning from git refuses a name.** A broken ref that shares a short
  name (a malformed `refs/tags/main`, say) makes git warn, so `main` is
  refused even though git could resolve the branch. The message shows git's
  warning; give the full ref, such as `refs/heads/main`.
- **A failed clean-up is reported as a failed run.** If the temp name
  cannot be removed after `plan.json` is published, the error says the run
  left no `plan.json`, though `plan.json` is in place.
- **Verified on macOS only.** Windows and Linux behaviour rests on the
  Python and git docs, and on tests that run the Windows path rules through
  `ntpath`.
