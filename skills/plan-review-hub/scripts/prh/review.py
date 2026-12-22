"""A review plan's changed files as HTML: the Changes, Side by side, After and Before
views of a file's diff, badges, and the plain fallback for a diff too large to show.

prh/diff.py computes the diff; this module reads the snapshots and writes HTML.
Both draw on one budget of work for each file (diff.Budget): a file that would
cost more than it holds is shown as plain text, never half drawn.
Each diffed file has two text roots: the before root holds the before text and
nothing else, the after root the after text. What a view shows of the other side
(a deleted word in the Changes view, a hunk header, a count of hidden lines) is
in a data-t or data-h attribute that assets/review.css draws, so it is never part
of either root's text. The views switch with radio inputs and CSS, without script.
"""
import functools
import html
import os
import re
import stat
import urllib.parse

from . import diff, frontmatter
from .loader import _doc_in_plan, plan_listing
from .markdown import _CHECKBOX, inline_md
from .names import label

_MARKDOWN = (".md", ".markdown")
VIEWS = (("c", "Changes"), ("s", "Side by side"), ("a", "After"), ("b", "Before"))
_SPLIT = re.compile(r"(<[^>]*>)")
_STATUS = {"A": ("badge-success", "New"), "D": ("badge-destructive", "Deleted"),
           "R": ("badge-info", "Renamed"), "binary": ("badge", "Binary")}
_CHANGE = {"A": "added", "M": "modified", "D": "deleted", "R": "renamed"}
MISSING = ("<p class='muted'>This file's snapshot is missing, is not UTF-8 text, or is "
           "outside the plan folder or reached through a link, so it can't be shown.</p>")
_REVIEW_REVISION = re.compile(r"(?:[0-9a-f]{32}|[0-9a-f]{40}|[0-9a-f]{64})")


def valid_revision(value):
    return isinstance(value, str) and _REVIEW_REVISION.fullmatch(value) is not None


def valid_commit(value):
    return valid_revision(value) and len(value) in (40, 64)


def generation(plan):
    review = plan.get("review") if plan.get("kind") == "review" else None
    record = review.get("generation") if isinstance(review, dict) else None
    return record if isinstance(record, dict) else {}


def revision(plan):
    """The generation shown by a review page, or the first run's commit id."""
    review = plan.get("review") if plan.get("kind") == "review" else None
    if isinstance(review, dict):
        value = generation(plan).get("id") or review.get("headSha")
        if valid_revision(value):
            return value
    return None


def revision_fields(plan):
    """Provenance of the document this request loaded, for the review form."""
    fields = {"reviewGeneration": revision(plan)}
    review = plan.get("review")
    if plan.get("kind") == "review" and isinstance(review, dict):
        for field, name in (("headSha", "reviewHeadSha"), ("baseSha", "reviewBaseSha")):
            if valid_commit(review.get(field)):
                fields[name] = review[field]
    return fields


def review_status(plan, saved):
    """Compare the reviewed commits once for the panel, submit reply and dispatch export."""
    if plan.get("kind") != "review":
        return {}
    current = revision_fields(plan)
    matches, notices = True, []
    for name, prefix in (("Head", "Given on head"), ("Base", "Given against base")):
        field = "review" + name + "Sha"
        old, new = saved.get(field), current.get(field)
        if not new or old != new:
            matches = False
            if saved.get("verdict") and new and valid_commit(old):
                # Keep the two revisions distinct even if their short forms match.
                shown = (old, new) if old[:7] == new[:7] else (old[:7], new[:7])
                notices.append(f"{prefix} {shown[0]}; the {name.lower()} is now {shown[1]}.")
    return {"currentReviewGeneration": current["reviewGeneration"],
            "currentReviewHeadSha": current.get("reviewHeadSha"),
            "currentReviewBaseSha": current.get("reviewBaseSha"),
            "reviewMatchesCurrent": matches, "reviewRevisionNotice": " ".join(notices)}


def esc(text, quote=True):
    return html.escape(text, quote)


def _is(value, kind):
    return value is None or isinstance(value, kind) and not isinstance(value, bool)


# each field of a file entry, and whether a value of it is valid; null is as left out
_FIELDS = {
    "status": lambda v: v is None or v in ("A", "M", "D", "R", "binary"),
    "change": lambda v: v is None or v in tuple(_CHANGE),  # a tuple: a list value is not hashable
    "before": lambda v: _is(v, str), "after": lambda v: _is(v, str), "old": lambda v: _is(v, str),
    "oldMode": lambda v: _is(v, str), "newMode": lambda v: _is(v, str),
    "added": lambda v: _is(v, int) and (v is None or v >= 0),
    "removed": lambda v: _is(v, int) and (v is None or v >= 0),
    "generated": lambda v: v is None or isinstance(v, bool),
}


def file_entries(plan):
    """A review plan's file entries (its object docs with a path), each given a status:
    A, M, D, R or binary, from its sides when it has none, as written by hand. An entry
    with a field of the wrong type keeps its path and lists the fields in "invalid"."""
    out = []
    for d in plan.get("docs", []):
        if not isinstance(d, dict) or not isinstance(d.get("path"), str) or not d["path"]:
            continue
        bad = [f for f, ok in _FIELDS.items() if not ok(d.get(f))]
        if bad:
            out.append({"path": d["path"], "status": None, "invalid": bad})
            continue
        status = d.get("status")
        if status != "binary":
            status = ("A" if d.get("before") is None else "D" if d.get("after") is None
                      else status if status in ("M", "R") else "M")
        out.append(dict(d, status=status))
    return out


# Without dir_fd (Windows), each part of the path is checked, then the file opened
# and compared with what was checked; a folder swapped for a link between the check
# and the open is not caught there.
_WALK = hasattr(os, "O_NOFOLLOW") and hasattr(os, "O_DIRECTORY") and os.open in os.supports_dir_fd


def _parts(rel):
    """rel's parts after normalising, or None when rel is absolute or empty, or
    leaves the folder it is read from."""
    if not isinstance(rel, str) or not rel or "\0" in rel or os.path.isabs(rel) or os.path.splitdrive(rel)[0]:
        return None
    norm = os.path.normpath(rel)
    parts = norm.split(os.sep)
    return None if norm == os.curdir or parts[0] == os.pardir else parts


def _read_walk(listing, parts, take):
    """take(file) of the file, opened part by part from the trusted listing folder
    (the plan folder's own parts first) without following a link at any part, or
    None when it is not a regular file."""
    fd = os.open(listing, os.O_RDONLY | os.O_DIRECTORY)
    try:
        for part in parts[:-1]:
            fd, parent = os.open(part, os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY, dir_fd=fd), fd
            os.close(parent)
        # non-blocking, so a FIFO opens at once, and is then refused as not a file
        f = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    finally:
        os.close(fd)
    try:  # f is closed on every path: a folder, a FIFO, or a failure to wrap it
        fh = open(f, "rb") if stat.S_ISREG(os.fstat(f).st_mode) else None
    except BaseException:
        os.close(f)
        raise
    if fh is None:
        os.close(f)
        return None
    with fh:
        return take(fh)


def _read_checked(listing, parts, take, pdir):
    """_read_walk without dir_fd: no part may be a link (or junction), the file must
    resolve inside the plan folder pdir, and the file opened must be the one checked."""
    path = listing
    for part in parts:
        path = os.path.join(path, part)
        st = os.lstat(path)
        if stat.S_ISLNK(st.st_mode) or getattr(st, "st_file_attributes", 0) & 0x400:  # a reparse point
            return None
    if not stat.S_ISREG(st.st_mode) or not _doc_in_plan(pdir, path):
        return None
    with open(path, "rb") as fh:
        now = os.fstat(fh.fileno())
        return take(fh) if (now.st_dev, now.st_ino) == (st.st_dev, st.st_ino) else None


# A file over either limit on either side is not diffed: its section gives its line
# counts. Its size is checked before it is read, so a huge snapshot costs one count.
MAX_LINES = 20000
MAX_BYTES = 2000000
_COUNT_MAX = 64 << 20  # a count reads this and one byte more; a longer file has "more than"
DELETED_PAGE_BYTES = 2_250_000
_DELETION_LIMIT = object()


def _take(fh):
    """A snapshot's bytes, or (line count, whether the count stopped early) when it
    is over MAX_BYTES or MAX_LINES."""
    small = os.fstat(fh.fileno()).st_size <= MAX_BYTES
    head = fh.read(MAX_BYTES + 1) if small else b""
    if small and len(head) <= MAX_BYTES:  # (a file that grew while read is counted)
        lines = head.count(b"\n") + (bool(head) and not head.endswith(b"\n"))
        return head if lines <= MAX_LINES else (lines, False)
    count, read, last = head.count(b"\n"), len(head), head[-1:]
    while True:
        chunk = fh.read(min(1 << 20, max(_COUNT_MAX - read, 1)))  # at the cap, one byte: is this the end?
        if not chunk:
            return count + (last not in (b"", b"\n")), False
        if read >= _COUNT_MAX:
            return count, True
        count, read, last = count + chunk.count(b"\n"), read + len(chunk), chunk[-1:]


class DeletedTextBudget:
    """Bound the original bytes read and rendered for deleted files on one page."""

    def __init__(self):
        self.remaining = DELETED_PAGE_BYTES

    def take(self, fh):
        size = os.fstat(fh.fileno()).st_size
        if size > self.remaining:
            return _DELETION_LIMIT
        data = _take(fh)
        used = len(data) if isinstance(data, bytes) else size
        if used > self.remaining:
            return _DELETION_LIMIT
        self.remaining -= used
        return data


def _load(pdir, rel, take=None):
    """A snapshot's exact text (no newline translation), or (line count, stopped
    early) when it is too large to diff; None when rel is not a regular file inside
    the plan folder reached without a link, or is not UTF-8."""
    if take is None:
        take = _take
    parts = _parts(rel)
    if parts is None or not pdir:
        return None
    try:
        # the walk starts at the listing folder, which the hub trusts, so the plan
        # folder itself is opened without following a link too
        listing = os.path.abspath(plan_listing(pdir))
        folder = os.path.relpath(os.path.abspath(pdir), listing).split(os.sep)  # (another drive: ValueError)
        if folder[0] in (os.curdir, os.pardir):
            return None
        if _WALK:
            data = _read_walk(listing, folder + parts, take)
        else:
            data = _read_checked(listing, folder + parts, take, pdir)
        return data.decode("utf-8") if isinstance(data, bytes) else data
    except (OSError, ValueError):  # a path the file system can't take; not UTF-8
        return None


def snapshot_versions(pdir, entry):
    """Stats for the snapshots the review section reads."""
    if entry.get("invalid") or entry["status"] == "binary":
        return ()
    versions = []
    sides = {"A": ("after",), "D": ("before",)}.get(entry["status"], ("after", "before"))
    for side in sides:
        st = _load(pdir, entry.get(side), lambda fh: os.fstat(fh.fileno()))
        if st is None:
            return ()
        versions.append((side, st))
    return versions


def snapshot(pdir, rel):
    """A snapshot's text, or None when _load can't give it (too large included)."""
    data = _load(pdir, rel)
    return data if isinstance(data, str) else None


def _lines_of(side):
    """A side's line count for the notice, counted as _take does; 0 for no side."""
    if isinstance(side, tuple):
        return f"{'more than ' if side[1] else ''}{side[0]:,}"
    return f"{side.count(chr(10)) + (bool(side) and not side.endswith(chr(10))) if side else 0:,}"


def _too_large(before, after):
    return (f"<p class='alert alert-warning'>Too large to review here: {_lines_of(before)} lines before, "
            f"{_lines_of(after)} after. Review it with git.</p>")


_SIDE = {"a": "", "b": " (before)", "u": " (diff)"}


def root(key, side, path):
    """The attributes that make an element a text root: notes anchor to its text. Its
    key is the page's, then "#", the side (a after, b before, u a fallback's diff) and
    the file's path, so a note stays with its file and side whatever else changes."""
    srckey = f"{key}#{side}:{_quoted(path)}"
    return f" data-srckey='{esc(srckey)}' data-srclabel='{esc(label(path) + _SIDE[side])}'"


def _quoted(path):
    """path URL-encoded, "/" kept; a lone surrogate, which JSON allows, as its bytes."""
    return urllib.parse.quote(path, safe="/", errors="surrogatepass")


def tick(entry):
    """A changed file's read tick value: "#f:" and its path, as in a note key, so it
    never matches a document's, which is its file name."""
    return "#f:" + _quoted(entry["path"])


def _count(value):
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def badges(entry):
    """The section header's badges: status, rename, mode change and line counts."""
    s, out = entry["status"], []
    if entry.get("invalid"):
        return "<span class='badge badge-destructive'>Invalid</span>"
    if s in _STATUS:
        cls, word = _STATUS[s]
        out.append(f"<span class='badge {cls}'>{word}</span>")
    if s == "binary" and entry.get("change") in _CHANGE:
        out.append(f"<span class='badge'>{_CHANGE[entry['change']]}</span>")
    if s == "R" and isinstance(entry.get("old"), str):
        out.append(f"<span class='xs muted'>from {esc(label(entry['old']))}</span>")
    old, new = entry.get("oldMode"), entry.get("newMode")
    if isinstance(old, str) and isinstance(new, str) and old != new:
        out.append(f"<span class='badge badge-warning'>mode {esc(label(old))} &rarr; {esc(label(new))}</span>")
    added, removed = _count(entry.get("added")), _count(entry.get("removed"))
    if added is not None and removed is not None:
        out.append(f"<span class='rc'><ins>+{added}</ins> <del>&minus;{removed}</del></span>")
    return " ".join(out)


def body(pdir, entry, key, n, deleted_budget=None):
    """What a file's section shows: the diff views, a new file's text, or a line."""
    s, path = entry["status"], entry["path"]
    if entry.get("invalid"):
        return (f"<p class='alert alert-warning'>This entry in plan.json is not valid ({', '.join(entry['invalid'])} "
                "has the wrong type or value), so its file can't be shown.</p>")
    if s == "binary":
        return "<p class='muted'>A binary file or a submodule: it has no text to show.</p>"
    if s in ("A", "D"):
        deleted = s == "D"
        notice = "<p class='muted'>This file was deleted.</p>" if deleted else ""
        take = deleted_budget.take if deleted and deleted_budget is not None else None
        text = _load(pdir, entry.get("before" if deleted else "after"), take)
        if text is _DELETION_LIMIT:
            return "<p class='muted'>Deleted text is hidden because the page limit was reached.</p>"
        if text is None:
            return notice + MISSING
        if isinstance(text, tuple):
            return notice + (_too_large(text, None) if deleted else _too_large(None, text))
        draw = _new if len(text) <= 1 << 20 else _new.__wrapped__
        return notice + draw(path, text, key, "b" if deleted else "a")
    after = _load(pdir, entry.get("after"))
    if after is None:
        return MISSING
    before = _load(pdir, entry.get("before"))
    if before is None:
        return MISSING
    if isinstance(before, tuple) or isinstance(after, tuple):
        return _too_large(before, after)
    if before == after:
        return "<p class='muted'>No change to the text.</p>"
    if len(before) + len(after) <= 1 << 20:  # what the cache holds stays bounded
        return _views(path, before, after, key, n)
    return _views.__wrapped__(path, before, after, key, n)


# What drawing a file charges its budget (diff.Budget), in the engine's units, on
# top of the engine's own charges; each is charged before the work it pays for:
#   - a text block's inline HTML: _BLOCK, and _TEXT per character; for a table
#     row, _CELL per cell too, short and empty ones included;
#   - inline Markdown with a "[", "`" or "*" to parse: _PARSE, _SPAN per "`" and
#     "*", and per character of its escaped text _INLINE, and _OPEN for each "[":
#     every "[" starts a scan of the text for a link;
#   - reading HTML back as text (an edited block's words, its marks, a deleted
#     block's stand-in): _MARK per tag and per entity, and _TEXT per character;
#     an edited text's marks, _MARK per run of its words on each side;
#   - a code line, or a line of an edited fence: _LINE for each line of either
#     side, the hidden ones too;
#   - a row of a Markdown file: _ROW;
#   - the HTML itself: _OUT per character that either root is given. The four
#     views are drawn from the two roots, so that is all the HTML a file sends.
# A step the budget can't pay for raises diff.Spent, and the file is shown plain:
# its unified diff, or a new file's text. Nothing on that path is charged, parsed
# as Markdown or matched: its cost is a pass over text the size limit bounds.
# The same holds for the work no charge names, on either path: it is a pass or
# two over the file's text or its HTML (a text's lines and their counts, the
# opcodes put together, a moved block looked up, text escaped, rows joined), so
# the size limits bound it, not the budget.
_BLOCK, _TEXT, _CELL, _PARSE, _INLINE, _SPAN, _OPEN = 1500, 16, 900, 4000, 25, 300, 28
_MARK, _LINE, _ROW, _OUT = 400, 1500, 3300, 10

# A file whose budget runs out has taken that work and then its plain fallback,
# and the fallback of a large file is not small: up to 20 MB of HTML to draw, pack
# and send, when its text is all "&" or control characters. What the fallback
# costs follows from its size, so it is estimated before any work is done, from
# the snapshots alone: _PLAIN units for each byte their text takes once escaped
# (the most a byte was measured to cost over a whole request, gzip included).
# It is an estimate: the page also holds the diff's own lines (its headers and
# signs) and the page around it, and what packing costs varies with the text.
# A file's work and its fallback together get _WHOLE units; the fallback's share
# is set aside, and the views get the rest, MAX_WORK at most. Only a file whose
# fallback is over 3.3 MB of HTML gets less than MAX_WORK; one over 7.7 MB gets
# none, and is shown plain.
_WHOLE, _PLAIN = 350000000, 45
_CONTROLS = bytes(c for c in range(32) if c not in (9, 10)) + b"\x7f"


def _budget(*texts):
    """The budget of a file with these texts (see _WHOLE)."""
    sent = 0
    for text in texts:
        raw = text.encode("utf-8", "surrogatepass")
        sent += (len(raw) + 4 * raw.count(b"&") + 3 * (raw.count(b"<") + raw.count(b">"))
                 + 2 * (len(raw) - len(raw.translate(None, _CONTROLS))))  # (a control's picture is three bytes)
    return diff.Budget(max(0, min(diff.MAX_WORK, _WHOLE - _PLAIN * sent)))


def _keep(rows, budget, before, after):
    """Add a row, (before HTML, after HTML), to a file's rows, charged first."""
    budget.charge(_OUT * (len(before) + len(after)))
    rows.append((before, after))


@functools.lru_cache(maxsize=32)
def _views(path, before, after, key, n):
    md = path.lower().endswith(_MARKDOWN)
    budget = _budget(before, after)
    if md:
        res = diff.diff_markdown(before, after, shown=lambda b: _seen(b, budget), budget=budget)
    else:
        res = diff.code_diff(before, after, budget=budget)
    if not res["too_large"]:
        try:
            rows = _md_rows(res, budget) if md else _code_rows(res, before, after, budget)
            radios = "".join(
                f"<input type='radio' name='v{n}' id='v{n}{v}' class='v{v}'{' checked' if v == 'c' else ''}>"
                f"<label for='v{n}{v}'>{label}</label>" for v, label in VIEWS)
            return (f"<div class='rv'>{radios}<div class='rd{'' if md else ' code'}'>"
                    f"<div class='rs rb'{root(key, 'b', path)}><i class='rh' data-h='Before'></i>{''.join(r[0] for r in rows)}</div>"
                    f"<div class='rs ra'{root(key, 'a', path)}><i class='rh' data-h='After'></i>{''.join(r[1] for r in rows)}</div>"
                    "</div></div>")
        except diff.Spent:  # the lines are matched: the plain diff is laid out from them
            res = {"unified": diff.unified(before, after, res["line_ops"])}
    # a CR that ends a last line with no newline is not a line ending: the newline
    # after it is the marker's own
    plain = res["unified"].replace("\r" + diff.NO_EOL, "␍" + diff.NO_EOL)
    return (f"<p class='alert alert-warning'>This file is shown as a plain unified diff: it has more "
            f"than {diff.MAX_CHANGED_LINES:,} changed lines, or its views would take too long to "
            "draw.</p><details class='fb'><summary>Show the unified diff</summary>"
            f"<pre class='code-block'{root(key, 'u', path)}><code>{esc(_shown(plain), False)}"
            "</code></pre></details>")


@functools.lru_cache(maxsize=32)
def _new(path, text, key, side="a"):
    """One side of an added or deleted file. Draw Markdown block by block, as the
    After view of a changed file, on a budget of its own. Draw other files and
    Markdown that exhausts its budget as plain text."""
    notice = ""
    attrs = root(key, side, path)
    if path.lower().endswith(_MARKDOWN):
        budget, rows = _budget(text), []
        try:
            blocks = diff.parse_blocks(text, budget)
            budget.charge(_ROW * len(blocks))
            heads = _headers(blocks)
            for i, b in enumerate(blocks):
                _keep(rows, budget, "", _wrap(b, _inner(b, budget), "", i in heads))
            return f"<div class='rd'><div class='rs r{side}'{attrs}>{''.join(r[1] for r in rows)}</div></div>"
        except diff.Spent:
            notice = ("<p class='alert alert-warning'>This file is shown as plain text: its Markdown would "
                      "take too long to draw.</p>")
    return f"{notice}<pre class='code-block'{attrs}><code>{esc(_shown(text), False)}</code></pre>"


# ─── inline word diffs ─────────────────────────────────────────────────────────

def _mark(pieces, segs, own, other, placeholders):
    """One side's HTML with its changed words wrapped in <own>. pieces are the side's
    rendered tags and text; segs is the engine's word diff of the two sides' text (as
    _seen gives it), so its equal and own runs spell exactly this side's text. With placeholders, the other side's
    runs become empty <del data-t> elements, drawn only in the Changes view."""
    out, k, off = [], 0, 0
    for piece in pieces:
        if piece[0] == "<":
            out.append(piece)
            continue
        text, i = html.unescape(piece), 0
        while i < len(text):
            while segs[k][0] == other:
                if placeholders:
                    out.append(f"<del data-t='{esc(segs[k][1])}'></del>")
                k += 1
            tag, seg = segs[k]
            take = min(len(seg) - off, len(text) - i)
            chunk = esc(text[i:i + take], False)
            out.append(f"<{own}>{chunk}</{own}>" if tag == own else chunk)
            i, off = i + take, off + take
            if off == len(seg):
                k, off = k + 1, 0
    for tag, seg in segs[k:]:
        if tag == other and placeholders:
            out.append(f"<del data-t='{esc(seg)}'></del>")
    return "".join(out)


def _read(rendered, budget, times=1):
    """Charge budget for reading HTML back as text, times over: _MARK for each tag and
    each entity, and _TEXT per character."""
    budget.charge(times * (_MARK * (rendered.count("<") + rendered.count("&") + 4) + _TEXT * len(rendered)))


def _text(rendered, budget):
    """The text a reader sees of inline HTML."""
    _read(rendered, budget)
    return "".join(html.unescape(p) for p in _SPLIT.split(rendered) if p and p[0] != "<")


def _seen(b, budget):
    """What the engine word-diffs of a text block (diff_markdown's shown): the text a
    reader sees of each cell of a table row, or of the block, after markdown."""
    return [_text(h, budget) for h in _html(b, budget)] if _has_text(b) else []


def _pair(before_html, after_html, segs, budget):
    """(before, after) HTML of one edited inline text, given segs, the engine's word
    diff of the two sides' text. Words are compared as the reader sees them, after
    markdown, so each side keeps its own formatting and its text is exactly what that
    side renders, whatever the other side holds."""
    _read(before_html, budget, 2)  # split into its tags and text, then marked
    _read(after_html, budget, 2)
    budget.charge(_MARK * 2 * len(segs))
    pa = [p for p in _SPLIT.split(before_html) if p]
    pb = [p for p in _SPLIT.split(after_html) if p]
    return _mark(pa, segs, "del", "ins", False), _mark(pb, segs, "ins", "del", True)


# ─── markdown blocks ───────────────────────────────────────────────────────────

def _md(text, budget):
    """Inline markdown as HTML, charged to the file's budget before it is parsed, or
    plain text when it is longer than the engine word-diffs (diff._MAX_CHARS)."""
    text = _pictures(text)  # (one character for one: the charges hold)
    if len(text) > diff._MAX_CHARS:
        return esc(text, False)
    if "[" in text or "`" in text or "*" in text:  # (else it is only escaped)
        budget.charge(_PARSE + len(esc(text)) * (_INLINE + _OPEN * text.count("["))
                      + _SPAN * (text.count("`") + text.count("*")))
    return inline_md(text)


def _has_text(b):
    return b["type"] not in ("fence", "frontmatter", "hr") and not b.get("separator")


def _html(b, budget):
    """A text block's inline HTML, one string per cell of a table row or one for the
    block. It is rendered once, charged to budget first, and kept on the block: the
    engine compares its text (_seen), then the views draw it."""
    if "_html" not in b:
        row = b["type"] == "table_row"
        budget.charge(_BLOCK + _TEXT * len(b["content"]) + (_CELL * len(b["cells"]) if row else 0))
        # "\|" in a cell is a pipe, as the plan page shows it
        b["_html"] = [_md(c.replace("\\|", "|"), budget) for c in b["cells"]] if row else [_inline(b, budget)]
    return b["_html"]


def _inline(b, budget):
    """A text block's content as inline HTML."""
    rendered = _md(b["content"], budget)
    if b["type"] != "list_item":
        return rendered
    return _CHECKBOX.sub(lambda m: "<span class='chk chk-done'>&#9745;</span> " if m.group(1) in "xX"
                         else "<span class='chk'>&#9744;</span> ", rendered)


_PICTURES = [(chr(c), chr(0x2400 + c)) for c in range(32) if c not in (9, 10)] + [("\x7f", "\u2421")]


def _pictures(text):
    """text with each control character but TAB and LF as its Unicode control picture
    (a NUL as ␀, a CR as ␍, DEL as ␡), one character for one. A browser would drop a
    NUL, read a CR as a line break and draw nothing for the others; a reader sees
    every one, in the views and in a plain fallback alike."""
    if diff._CONTROL.search(text):
        for char, picture in _PICTURES:
            if char in text:
                text = text.replace(char, picture)
    return text


def _shown(text):
    """Code as shown: a line's CR is dropped, and any other control character but
    TAB and LF shows as its picture (_pictures)."""
    return _pictures(text.replace("\r\n", "\n"))


def _cells(cells):
    return "".join(f"<span>{c}</span>" for c in cells)


def _inner(b, budget):
    """A block's inner HTML on its own (not compared with another block)."""
    t = b["type"]
    if t == "frontmatter":
        text = _shown(b["content"])
        budget.charge(_TEXT * len(text))
        fields = frontmatter.fields(text.removesuffix("\n").split("\n"))
        if fields:
            return frontmatter.CARD + frontmatter.spans(fields, "<br>\n") + "\n</p>"
        return esc(text, False)
    if t == "fence":
        return esc(_shown(b["content"]), False)
    if t == "table_row":
        return "" if b["separator"] else _cells(_html(b, budget))
    return "" if t == "hr" else _html(b, budget)[0]


def _inner_pair(x, y, op, budget):
    """(before, after) inner HTML of an edited block."""
    t = x["type"]
    if t in ("fence", "frontmatter"):
        rows = _line_rows(op["code"], x["content"], y["content"], budget)
        return "".join(r[0] for r in rows), "".join(r[1] for r in rows)
    if t == "table_row":
        if x["separator"] or y["separator"]:
            return "", ""
        ca, cb = _html(x, budget), _html(y, budget)
        sides = [_pair(ca[i] if i < len(ca) else "", cb[i] if i < len(cb) else "",
                       op["words"][i], budget) for i in range(max(len(ca), len(cb)))]
        return (_cells((s[0] for i, s in enumerate(sides) if i < len(ca))),
                _cells((s[1] for s in sides)))
    if t == "hr":
        return "", ""
    return _pair(_html(x, budget)[0], _html(y, budget)[0], op["words"][0], budget)


def _wrap(b, inner, cls, header):
    """A block element. cls marks a change: x edited, n new, d deleted, m moved."""
    t, c = b["type"], f" {cls}" if cls else ""
    if t == "heading":
        level = min(b["level"] + 2, 6)
        return f"<h{level} class='md-h{c}'>{inner}</h{level}>"
    if t == "list_item":
        marker = esc(b["marker"]) if b["ordered"] else "&bull;"
        return f"<div class='li d{min(b['indent'] // 2, 4)}{c}' data-m='{marker}'>{inner}</div>"
    if t == "table_row":
        kind = "tr sep" if b["separator"] else "tr th" if header else "tr"
        return f"<div class='{kind}{c}'>{inner}</div>"
    if t == "frontmatter" and inner.startswith(frontmatter.CARD):
        return f"<div class='{cls}'>{inner}</div>" if cls else inner
    if t in ("fence", "frontmatter"):
        return f"<pre class='code-block{c}'><code>{inner}</code></pre>"
    if t == "quote":
        return f"<blockquote class='md-quote{c}'>{inner}</blockquote>"
    if t == "hr":
        return f"<hr class='md-hr{c}'>"
    return f"<p class='{cls}'>{inner}</p>" if cls else f"<p>{inner}</p>"


_TAGS = re.compile(r"<[^>]*>")


def _gone(b, inner, budget, cls="g"):
    """The after root's stand-in for a block that left this place: its text is drawn
    from data-t in the Changes view and is not part of the root's text."""
    _read(inner, budget)
    if b["type"] == "table_row":
        text = " | ".join(html.unescape(_TAGS.sub("", c)) for c in re.findall(r"<span>(.*?)</span>", inner))
    else:
        text = html.unescape(_TAGS.sub("", inner))
    code = " k" if b["type"] in ("fence", "frontmatter") else ""
    return f"<div class='{cls}{code}' data-t='{esc(text)}'></div>" if text.strip() else f"<div class='{cls}'></div>"


PLACEHOLDER = "<div class='ph'></div>"


def _headers(blocks):
    """Indexes of table rows that head a table: the row before a delimiter row."""
    return {i for i in range(len(blocks) - 1)
            if blocks[i]["type"] == "table_row" and blocks[i + 1].get("separator")}


def _md_rows(res, budget):
    """[(before HTML, after HTML)], one pair per row of the Side by side view: each
    root has one element per row, so rows line up when both are shown in a grid.
    Rows come in after order, with a moved block's old place among them in before
    order, so each root's blocks keep their own file's order."""
    ba, bb, ops = res["before"], res["after"], res["ops"]
    head_a, head_b = _headers(ba), _headers(bb)
    moves = {o["a"]: o for o in ops if o["op"] == "move"}
    budget.charge(_ROW * (len(ops) + len(moves)))
    sources = sorted(moves)
    edited = {}  # before index: (before inner, after inner) of an edited block

    def pair(o):
        if o["a"] not in edited:
            edited[o["a"]] = _inner_pair(ba[o["a"]], bb[o["b"]], o, budget)
        return edited[o["a"]]

    def inner(b):
        return _inner(b, budget)

    def before(a, inner, cls):
        return _wrap(ba[a], inner, cls, a in head_a)

    def after(b, inner, cls):
        return _wrap(bb[b], inner, cls, b in head_b)

    rows, k = [], 0

    def keep(before_html, after_html):
        _keep(rows, budget, before_html, after_html)

    def flush(limit):
        nonlocal k
        while k < len(sources) and (limit is None or sources[k] < limit):
            o = moves[sources[k]]
            edit = o["score"] < 1.0
            old = pair(o)[0] if edit else inner(ba[o["a"]])
            keep(before(o["a"], old, "m x" if edit else "m"), _gone(ba[o["a"]], old, budget, "g f"))
            k += 1

    for o in ops:
        op, a, b = o["op"], o["a"], o["b"]
        if op != "move" and a is not None:
            flush(a)
        if op == "equal":
            keep(before(a, inner(ba[a]), ""), after(b, inner(bb[b]), ""))
        elif op == "replace":
            hb, ha = pair(o)
            keep(before(a, hb, "x"), after(b, ha, "x"))
        elif op == "move":
            edit = o["score"] < 1.0
            keep(PLACEHOLDER, after(b, pair(o)[1] if edit else inner(bb[b]), "m x" if edit else "m"))
        elif op == "insert":
            keep(PLACEHOLDER, after(b, inner(bb[b]), "n"))
        else:
            old = inner(ba[a])
            keep(before(a, old, "d"), _gone(ba[a], old, budget))
    flush(None)
    return rows


# ─── code lines ────────────────────────────────────────────────────────────────

def _lines(text):
    lines = text.split("\n")
    return lines[:-1] if lines[-1] == "" else lines


def _line_items(res, before, after, budget):
    """A code_diff result as items, hidden context included: ("hide", [(old, new,
    text)]), ("hunk", header), ("eq", old, new, text) and ("chg", old line, new line)
    with either line None; a changed run's removed and added lines pair in order.
    Every line of both sides is charged to budget first, for its item and its row."""
    a, b = _lines(before), _lines(after)
    budget.charge(_LINE * (len(a) + len(b)))
    if after.endswith("\r"):  # a last line with no newline: its CR is not a line ending
        b[-1] = b[-1][:-1] + "␍"
    items, i2, j2 = [], 0, 0
    for h in res["hunks"]:
        i1, j1, hid = h["old_start"] - 1, h["new_start"] - 1, h["hidden_before"]
        if hid:
            items.append(("hide", [(i1 - hid + t + 1, j1 - hid + t + 1, b[j1 - hid + t]) for t in range(hid)]))
        items.append(("hunk", h["header"]))
        olds, news = [], []
        for line in h["lines"] + [None]:
            if line is None or line["tag"] == " ":
                items += [("chg", olds[t] if t < len(olds) else None, news[t] if t < len(news) else None)
                          for t in range(max(len(olds), len(news)))]
                olds, news = [], []
                if line:
                    items.append(("eq", line["old"], line["new"], b[line["new"] - 1]))
            else:
                (olds if line["tag"] == "-" else news).append(line)
        i2, j2 = i1 + h["old_count"], j1 + h["new_count"]
    if res["hidden_after"]:
        items.append(("hide", [(i2 + t + 1, j2 + t + 1, b[j2 + t]) for t in range(res["hidden_after"])]))
    return items


def _words(line, tag):
    """A changed line's text, its changed character ranges wrapped in <tag>."""
    text = _pictures(line["text"])  # one character for one: ranges hold
    out, at = [], 0
    for s, e in line["words"] or ():
        out += [esc(text[at:s], False), f"<{tag}>{esc(text[s:e], False)}</{tag}>"]
        at = e
    out.append(esc(text[at:], False))
    return "".join(out) + ("" if line["noeol"] else "\n")


def _eq(text):
    """An unchanged line: its line-ending CR dropped, as in _shown."""
    return esc(_shown(text[:-1] if text.endswith("\r") else text), False)


def _line_rows(res, before, after, budget):
    """[(before HTML, after HTML)] of an edited fence or frontmatter: its lines in
    order, the context expanded, a removed line drawn from data-t in the after root."""
    rows = []
    for item in _line_items(res, before, after, budget):
        if item[0] == "hide":
            rows += [(_eq(t) + "\n", _eq(t) + "\n") for _, _, t in item[1]]
        elif item[0] == "eq":
            rows.append((_eq(item[3]) + "\n", _eq(item[3]) + "\n"))
        elif item[0] == "chg":
            old, new = item[1], item[2]
            if old:
                rows.append((f"<del class='l'>{_words(old, 'b')}</del>",
                             f"<del class='l' data-t='{esc(_shown(old['text']))}'></del>"))
            if new:
                rows.append(("", f"<ins class='l'>{_words(new, 'b')}</ins>"))
    return rows


def _code_rows(res, before, after, budget):
    """[(before HTML, after HTML)] per row of a code diff: a line, a hunk header or a
    fold of hidden lines. The after root's line holds the new line's number; in the
    Changes view the removed line it replaces is drawn above it from data-t."""
    rows, folds = [], 0

    def eq(o, n, text):
        line = _eq(text)
        return (f"<div class='cl'><i data-o='{o}'></i>{line}\n</div>",
                f"<div class='cl'><i data-o='{o}' data-n='{n}'></i>{line}\n</div>")

    for item in _line_items(res, before, after, budget):
        if item[0] == "hide":
            folds += 1
            label = f"{len(item[1]):,} hidden line{'s' if len(item[1]) != 1 else ''}"
            inner = [eq(o, n, t) for o, n, t in item[1]]
            _keep(rows, budget, *(f"<details class='hid' data-g='{folds}'><summary data-h='{label}'></summary>"
                                  f"{''.join(r[side] for r in inner)}</details>" for side in (0, 1)))
        elif item[0] == "hunk":
            _keep(rows, budget, *(f"<div class='hh' data-h='{esc(item[1])}'></div>",) * 2)
        elif item[0] == "eq":
            _keep(rows, budget, *eq(item[1], item[2], item[3]))
        else:
            old, new = item[1], item[2]
            ne = lambda line: " ne" if line["noeol"] else ""
            gone = old and f" data-t='{old['old']:>5}{'':6}{esc(_shown(old['text']))}'"
            b_row = (f"<div class='cl {'x' if new else 'd'}{ne(old)}'><i data-o='{old['old']}'></i>"
                     f"{_words(old, 'del')}</div>") if old else PLACEHOLDER
            a_row = (f"<div class='cl {'x' if old else 'n'}{ne(new)}'{gone or ''}><i data-n='{new['new']}'></i>"
                     f"{_words(new, 'ins')}</div>") if new else f"<div class='cl g{ne(old)}'{gone}></div>"
            _keep(rows, budget, b_row, a_row)
    return rows


def section(plan, entry, n, key, deleted_budget=None):
    """A changed file's section on the review page, as (label, HTML)."""
    name = esc(label(entry["path"]))
    has_text = entry["status"] in ("A", "M", "R")
    return name, (f"<details class='spec-section card rf' id='doc-{n}'{' open' if has_text else ''}>"
                   f"<summary>{name} {badges(entry)}</summary>"
                   f"<div>{body(plan.get('_dir', ''), entry, key, n, deleted_budget)}</div></details>")
