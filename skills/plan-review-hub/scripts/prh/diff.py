"""Pure diff engine for review mode: markdown blocks, words and code lines.

Standard library only, no HTML and no I/O. A renderer turns the plain data
these functions return into a page.

Entry points:

    parse_frontmatter(md)          -> (pairs, body)
    parse_blocks(md)               -> [block, ...]
    align(before_blocks, after_blocks) -> [op, ...]
    word_diff(a, b)                -> [(tag, text), ...]
    code_diff(before, after, context=3) -> {...}
    diff_markdown(before, after)   -> {...}  (parse + align + word diffs)

Every function is deterministic and never raises on odd input: markdown it
does not recognise becomes a paragraph, and YAML it does not recognise comes
back as raw text.
"""

import bisect
import collections
import difflib
import json
import re

__all__ = [
    "RawText", "parse_frontmatter", "parse_blocks", "align", "word_diff",
    "code_diff", "diff_markdown", "MAX_CHANGED_LINES", "SIMILARITY",
]

# Above this many changed lines (removed + added), code_diff and diff_markdown
# return a plain unified diff with "too_large": True instead of structured data.
MAX_CHANGED_LINES = 5000

# Two blocks of the same type whose word-level similarity (difflib ratio) is at
# least this are treated as one edited block rather than a delete plus insert.
SIMILARITY = 0.5

# Inside a changed region, at most this many before x after pairs are scored.
# Bigger regions fall back to plain deletes and inserts, which keeps the cost
# bounded on pathological input.
_MAX_PAIRS = 40000

# A file's matching is metered, in units of work: the meter counts work, not
# time, so a file gets the same result on every machine. A unit is about a
# nanosecond of CPython 3.9 on the bench machine: measured matching takes 1.0
# to 1.25 times the meter's count. Each costly step is charged before it runs,
# and a step the balance can't pay for does not run:
#   - setting up a matcher (difflib's SequenceMatcher, no autojunk): _CALL, and
#     _ITEM per item of its two sequences (lines, block keys, words or
#     characters), and _QUICK per item for its quick_ratio;
#   - each search for a longest matching run: _SEARCH, then, before each before
#     item it scans, _SCAN and _OCC per occurrence of the item in the after
#     range searched;
#   - pairing blocks or lines in order: _CELL per pair it weighs.
# Line matching (and, in Markdown, block matching) may spend at most
# _FALLBACK_WORK; when it would spend more, the file falls back to the plain
# unified diff, so a fallback stays under half a second. What follows (scoring
# pairs of blocks or lines for similarity, and word diffs) shares the rest of
# _MAX_WORK: a pair it can't score stays a plain delete and insert, and an
# edited block or line it can't word-diff is one whole replace. _MAX_WORK is a
# little over 600 ms of matching, so the meter doesn't change the diff of a file
# whose matching takes less, unless its line matching alone takes more than
# about 400 ms (a 5,000-line resume with 15% of its lines edited does): such a
# file falls back, as keeping it would let a fallback take over half a second.
_MAX_WORK = 620000000
_FALLBACK_WORK = 380000000
_CALL, _ITEM, _QUICK, _SEARCH, _SCAN, _OCC, _CELL = 3000, 100, 50, 3000, 300, 90, 500

# A text block or code line longer than this many characters gets no word
# diff: an edited one is one whole replace, and it is paired with its old
# version by its counts of words or characters alone (difflib's quick_ratio).
# The longest Markdown block in this repository is about 1,100 characters and
# its longest code line about 400; at 2,000 a word diff costs about 15 ms and a
# code line's character match about 60 ms (a tenth of the budget), and at
# 4,000, 60 ms and 210 ms.
_MAX_CHARS = 2000

_MAX_LINE_PAIRS = 2500


# ─── frontmatter ──────────────────────────────────────────────────────────────

class RawText(str):
    """A frontmatter value the simple YAML reader did not understand.

    It is a str (the construct's exact source lines, joined with newlines), so
    it can be shown as is; isinstance(value, RawText) tells it apart from a
    parsed scalar.
    """


_FM_KEY = re.compile(r"^([A-Za-z0-9_][\w .-]*?)\s*:(?:\s+(.*?))?\s*$")
_FM_ITEM = re.compile(r"^\s*-(?:\s+(.*?))?\s*$")


def _fm_scalar(raw):
    """Unquote a YAML scalar. Plain scalars stay strings (no type coercion)."""
    v = raw.strip()
    if len(v) >= 2 and v[0] == v[-1] == '"':
        try:
            out = json.loads(v)
            if isinstance(out, str):
                return out
        except ValueError:
            pass
        return v[1:-1]
    if len(v) >= 2 and v[0] == v[-1] == "'":
        return v[1:-1].replace("''", "'")
    if v.startswith(("'", '"', "|", ">", "{", "&", "*", "!")):
        return None  # unterminated quote, block scalar, flow map, anchor, tag
    # Plain scalar: drop a trailing " # comment".
    return re.sub(r"\s+#.*$", "", v)


def _fm_inline_list(raw):
    """Parse "[a, 'b, c', "d"]" into a list of strings, or None."""
    v = raw.strip()
    if not (v.startswith("[") and v.endswith("]")):
        return None
    inner = v[1:-1]
    if not inner.strip():
        return []
    items, buf, quote = [], "", None
    i = 0
    while i < len(inner):
        ch = inner[i]
        if quote:
            buf += ch
            if ch == quote:
                if quote == "'" and inner[i + 1:i + 2] == "'":
                    buf += "'"
                    i += 1
                elif not (quote == '"' and buf.endswith('\\"') and not buf.endswith('\\\\"')):
                    quote = None
        elif ch in "'\"":
            quote = ch
            buf += ch
        elif ch in "[]{}":
            return None  # nested flow collection
        elif ch == ",":
            items.append(buf)
            buf = ""
        else:
            buf += ch
        i += 1
    if quote:
        return None
    items.append(buf)
    out = []
    for item in items:
        s = _fm_scalar(item)
        if s is None:
            return None
        out.append(s)
    return out


def _is_yaml_block(lines):
    """True when lines read as a key/value block: at least one "key: value"
    line, and every other line blank, a comment or, after a key, an indented
    or "- item" continuation. Prose between two "---" rules is not
    frontmatter, and nor is an empty or comment-only block."""
    seen_key = False
    for l in lines:
        if not l.strip() or l.lstrip().startswith("#"):
            continue
        if l[:1].isspace() or l.startswith("-"):
            if not seen_key:
                return False
        elif _FM_KEY.match(l):
            seen_key = True
        else:
            return False
    return seen_key


def _frontmatter_span(md):
    """Return (yaml_lines, body, n_lines) when md opens with frontmatter: a
    "---" first line, a valid key/value block and a closing "---" or "..."."""
    text = md[1:] if md.startswith("﻿") else md
    if not (text.startswith("---\n") or text.startswith("---\r\n") or text.rstrip("\r\n") == "---"):
        return None
    lines = text.split("\n")
    for i in range(1, len(lines)):
        if lines[i].rstrip("\r") in ("---", "..."):
            yaml = [l.rstrip("\r") for l in lines[1:i]]
            if not _is_yaml_block(yaml):
                return None
            return yaml, "\n".join(lines[i + 1:]), i + 1
    return None


def parse_frontmatter(md):
    """Split simple YAML frontmatter from a markdown document.

    Returns (pairs, body). pairs is a list of (key, value) tuples in source
    order (pass it to dict() if order and duplicates do not matter). body is
    the text after the closing "---" (or "...") line. Without frontmatter,
    pairs is [] and body is md unchanged.

    Values:
      - plain and quoted scalars come back as str (no int/bool coercion);
      - inline lists "[a, 'b', "c"]" and block lists of "- item" lines come
        back as list of str;
      - anything else (nested maps, block scalars "|" and ">", flow maps,
        anchors, multi-line constructs) comes back as RawText holding the
        exact source lines of that entry. Lines that are not "key: value" at
        all (comments, stray text) come back as (None, RawText(line)).
    It never raises.
    """
    span = _frontmatter_span(md)
    if span is None:
        return [], md
    lines, body, _ = span
    pairs = []
    i = 0
    while i < len(lines):
        line = lines[i]
        if not line.strip():
            i += 1
            continue
        m = _FM_KEY.match(line) if not line[:1].isspace() else None
        if not m:
            pairs.append((None, RawText(line)))
            i += 1
            continue
        key, val = m.group(1), m.group(2)
        # Gather the entry's continuation: indented lines and "- item" lines.
        j = i + 1
        while j < len(lines) and (lines[j][:1].isspace() or lines[j].startswith("-") or not lines[j].strip()):
            j += 1
        while j > i + 1 and not lines[j - 1].strip():
            j -= 1  # trailing blank lines belong to nobody
        cont = lines[i + 1:j]
        raw = RawText("\n".join(lines[i:j]))
        value = None
        if val is None or val == "" or val.startswith("#"):
            items = [_FM_ITEM.match(c) for c in cont if c.strip()]
            if cont and all(items):
                value = []
                for it in items:
                    s = _fm_scalar(it.group(1) or "")
                    if s is None:
                        value = None
                        break
                    value.append(s)
            elif not cont:
                value = ""
        elif not cont:
            value = _fm_inline_list(val) if val.startswith("[") else _fm_scalar(val)
        pairs.append((key, raw if value is None else value))
        i = j
    return pairs, body


# ─── blocks ───────────────────────────────────────────────────────────────────

_HEADING = re.compile(r"^ {0,3}(#{1,6})(?:[ \t]+(.*?))?(?:[ \t]+#+)?[ \t]*$")
_FENCE = re.compile(r"^( {0,3})(`{3,}|~{3,})[ \t]*([^`\s]*)[^`]*$")
_LIST = re.compile(r"^([ \t]*)([-*+]|(\d{1,9})[.)])(?:[ \t]+(.*)|[ \t]*$)")
_HR = re.compile(r"^ {0,3}([-*_])(?:[ \t]*\1){2,}[ \t]*$")
_TABLE = re.compile(r"^\s*\|")
_TABLE_SEP = re.compile(r"^\s*\|?\s*:?-{1,}:?\s*(\|\s*:?-{1,}:?\s*)*\|?\s*$")
_QUOTE = re.compile(r"^ {0,3}>")


def _indent_width(s):
    return len(s.expandtabs(4))


def _table_cells(line):
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|") and not s.endswith("\\|"):
        s = s[:-1]
    cells, buf, i = [], "", 0
    while i < len(s):
        if s[i] == "\\" and s[i + 1:i + 2] == "|":
            buf += "\\|"
            i += 2
            continue
        if s[i] == "|":
            cells.append(buf.strip())
            buf = ""
        else:
            buf += s[i]
        i += 1
    cells.append(buf.strip())
    return cells


def _block(btype, lines, first, content, **extra):
    b = {"type": btype, "text": "\n".join(lines), "line": first,
         "end": first + len(lines) - 1, "content": content}
    b.update(extra)
    return b


def _is_table_sep(line):
    return "|" in line and "-" in line and bool(_TABLE_SEP.match(line))


def _table_row(line, i):
    return _block("table_row", [line], i + 1, line.strip(), cells=_table_cells(line),
                  separator=_is_table_sep(line))


def _starts_block(line):
    """True when line opens a block that ends the current paragraph or item."""
    return bool(_HEADING.match(line) or _FENCE.match(line) or _LIST.match(line)
                or _HR.match(line) or _TABLE.match(line) or _QUOTE.match(line))


def parse_blocks(md):
    """Split markdown into a flat list of diffable blocks.

    Each block is a dict with:
      type     one of frontmatter, heading, paragraph, list_item, table_row,
               fence, quote, hr
      text     the exact source lines of the block, joined with "\\n"
      line     1-based first line in md; end is the last line
      content  the comparable text: heading text, list item text without its
               marker, a paragraph or quote with wrapped lines joined by one
               space; a fence's inner code and the frontmatter's inner YAML
               exactly as in md, each line with its own ending (CRs kept)
    and per type:
      heading    level (1-6)
      list_item  indent (columns, tabs = 4), ordered (bool), start (int for
                 ordered items, else None), marker ("-", "1." ...)
      table_row  cells (list of str), separator (True for |---|---| rows);
                 a row starts with "|", or the table is found by its
                 delimiter row ("Name | Cost" then "--- | ---")
      fence      lang ("" when none), fence (the opening run, e.g. "```"),
                 closed (False when the file ends inside the fence)
      frontmatter pairs (from parse_frontmatter)

    Blank lines separate blocks and are not blocks themselves. Lines that wrap
    a paragraph, list item or quote join that block. A list item's
    continuation lines must not open another block. Nested items are separate
    blocks with a larger indent. Never raises.
    """
    raw = md.split("\n")
    lines = raw[:-1] if raw and raw[-1] == "" else raw[:]
    lines = [l.rstrip("\r") for l in lines]

    def exact(k1, k2):
        # md's lines k1..k2-1 as written: each with its own "\n", CRs kept
        return "".join(raw[k] + "\n" if k < len(raw) - 1 else raw[k] for k in range(k1, k2))

    blocks = []
    i = 0
    span = _frontmatter_span(md)
    if span is not None:
        _, _, n = span
        pairs, _ = parse_frontmatter(md)
        blocks.append(_block("frontmatter", lines[:n], 1, exact(1, n - 1), pairs=pairs))
        i = n
    while i < len(lines):
        line = lines[i]
        if not line.strip():
            i += 1
            continue
        m = _FENCE.match(line)
        if m:
            fence = m.group(2)
            j = i + 1
            closer = re.compile(r"^ {0,3}" + re.escape(fence[0]) + "{" + str(len(fence)) + r",}[ \t]*$")
            while j < len(lines) and not closer.match(lines[j]):
                j += 1
            closed = j < len(lines)
            end = j + 1 if closed else j
            blocks.append(_block("fence", lines[i:end], i + 1, exact(i + 1, j),
                                 lang=m.group(3), fence=fence, closed=closed))
            i = end
            continue
        m = _HEADING.match(line)
        if m:
            blocks.append(_block("heading", [line], i + 1, (m.group(2) or "").strip(),
                                 level=len(m.group(1))))
            i += 1
            continue
        if _HR.match(line):
            blocks.append(_block("hr", [line], i + 1, ""))
            i += 1
            continue
        if _TABLE.match(line):
            blocks.append(_table_row(line, i))
            i += 1
            continue
        if "|" in line and i + 1 < len(lines) and _is_table_sep(lines[i + 1]):
            # a table without leading pipes, found by its delimiter row
            j = i + 2
            while j < len(lines) and lines[j].strip() and "|" in lines[j]:
                j += 1
            blocks.extend(_table_row(lines[k], k) for k in range(i, j))
            i = j
            continue
        m = _LIST.match(line)
        if m:
            j = i + 1
            while j < len(lines) and lines[j].strip() and not _starts_block(lines[j]):
                j += 1
            parts = [m.group(4) or ""] + [l.strip() for l in lines[i + 1:j]]
            num = m.group(3)
            blocks.append(_block("list_item", lines[i:j], i + 1, " ".join(p for p in parts if p),
                                 indent=_indent_width(m.group(1)), ordered=num is not None,
                                 start=int(num) if num is not None else None,
                                 marker=m.group(2)))
            i = j
            continue
        if _QUOTE.match(line):
            j = i + 1
            while j < len(lines) and lines[j].strip() and (
                    _QUOTE.match(lines[j]) or not _starts_block(lines[j])):
                j += 1
            parts = [re.sub(r"^ {0,3}>[ ]?", "", l).strip() for l in lines[i:j]]
            blocks.append(_block("quote", lines[i:j], i + 1, " ".join(p for p in parts if p)))
            i = j
            continue
        j = i + 1
        while j < len(lines) and lines[j].strip() and not _starts_block(lines[j]):
            j += 1
        blocks.append(_block("paragraph", lines[i:j], i + 1,
                             " ".join(l.strip() for l in lines[i:j])))
        i = j
    return blocks


# ─── alignment ────────────────────────────────────────────────────────────────

_TOKEN = re.compile(r"\s+|\w+(?:['’]\w+)*|[^\w\s]+", re.UNICODE)


def _tokens(s):
    return _TOKEN.findall(s)


def _list_openers(blocks):
    """Indexes of ordered list items that open their list, whose number is
    the list's start number. Changing the delimiter ("." or ")") starts a
    new list, as in CommonMark."""
    out = set()
    for idx, b in enumerate(blocks):
        if b["type"] != "list_item" or not b["ordered"]:
            continue
        k = idx - 1
        while k >= 0 and blocks[k]["type"] == "list_item" and blocks[k]["indent"] > b["indent"]:
            k -= 1  # skip the previous item's nested items
        prev = blocks[k] if k >= 0 else None
        if not (prev and prev["type"] == "list_item" and prev["ordered"]
                and prev["indent"] == b["indent"] and prev["marker"][-1] == b["marker"][-1]):
            out.add(idx)
    return out


def _key(b, opener=False):
    """Identity of a block for exact matching. Whitespace is normalised. An
    ordered item's number is ignored so renumbering is not a change, except
    on the item that opens the list, where it is the list's start number. A
    fence's opening run is part of it, so ``` to ~~~ is a change."""
    t = b["type"]
    if t == "heading":
        extra = b["level"]
    elif t == "list_item":
        extra = (b["indent"], b["ordered"], b["start"] if opener else None)
    elif t == "fence":
        return (t, b["fence"], b["lang"], b["closed"], b["content"])
    elif t == "frontmatter":
        return (t, b["content"])
    else:
        extra = None
    return (t, extra, " ".join(b["content"].split()))


def _similarity(a, b, words, meter):
    """Word-level difflib ratio of two blocks, 0.0 for different types.
    words(block) returns the block's word tokens; meter is charged the work."""
    if a["type"] != b["type"]:
        return 0.0
    if a["type"] in ("hr", "frontmatter"):
        return 1.0
    if a["type"] == "table_row" and a.get("separator") != b.get("separator"):
        return 0.0
    wa, wb = words(a), words(b)
    if not wa and not wb:
        return 1.0
    return _ratio(wa, wb, meter, max(len(a["content"]), len(b["content"])) > _MAX_CHARS)


def _ratio(a, b, meter, rough=False):
    """difflib's ratio of two sequences, charged to meter; 0.0 when it is plainly
    below SIMILARITY, or when the meter can't pay for it (the pair is not
    scored). rough gives the quick_ratio, from the items' counts alone."""
    if 2.0 * min(len(a), len(b)) < SIMILARITY * (len(a) + len(b)):  # real_quick_ratio
        return 0.0
    try:
        sm = _MeteredMatcher(a, b, meter)
        meter.charge(_QUICK * (len(a) + len(b)))
        quick = sm.quick_ratio()
        if quick < SIMILARITY or rough:
            return quick if quick >= SIMILARITY else 0.0
        return sm.ratio()
    except _TooCostly:
        return 0.0


def _pair_in_order(n, m, score, meter):
    """Best order-preserving pairing of n old and m new items.

    A small DP maximises the summed similarity of pairs at or above
    SIMILARITY, so pairs never cross and unrelated items stay unpaired.
    score(x, y) rates item x against item y. Returns [(x, y, score)] in order.
    Raises _TooCostly, having done nothing, when meter can't pay for the DP.
    """
    meter.charge(_CELL * n * m)
    sim = [[score(x, y) for y in range(m)] for x in range(n)]
    best = [[0.0] * (m + 1) for _ in range(n + 1)]
    for x in range(n - 1, -1, -1):
        row, nxt = best[x], best[x + 1]
        for y in range(m - 1, -1, -1):
            v = max(nxt[y], row[y + 1])
            s = sim[x][y]
            if s >= SIMILARITY and s + nxt[y + 1] > v:
                v = s + nxt[y + 1]
            row[y] = v
    pairs, x, y = [], 0, 0
    while x < n and y < m:
        s = sim[x][y]
        if s >= SIMILARITY and best[x][y] == s + best[x + 1][y + 1]:
            pairs.append((x, y, s))
            x += 1
            y += 1
        elif best[x][y] == best[x + 1][y]:
            x += 1
        else:
            y += 1
    return pairs


def align(before_blocks, after_blocks, meter=None):
    """Align two block lists (from parse_blocks) into display-ordered ops.

    Each op is a dict {"op", "a", "b"} where a and b are indexes into
    before_blocks and after_blocks (None when absent):
      equal    a and b match exactly (whitespace-normalised content)
      replace  b is an edit of a (same type, similarity >= SIMILARITY);
               "score" is the word-level difflib ratio
      delete   a was removed (b is None)
      insert   b was added (a is None)
      move     a block that changed position: placed where it now sits (b),
               with a pointing at where it was. "score" is 1.0 for an exact
               move and the similarity for a moved and edited block.

    A score is 1.0 only when the two blocks' exact keys match. Blocks whose
    words match but whose keys differ (a fence's line ending or blank line,
    the spacing of punctuation, frontmatter) score 0.9999, so they are edits.

    Ops come in after order; deletes sit where the removed block used to be.
    Matching runs in three passes: exact LCS (difflib, no autojunk, after the
    shared first and last blocks); exact twins left over across regions
    become moves; then within each changed region similar blocks pair up in
    order as replaces (so one edited bullet in a list is one replace and its
    neighbours stay equal); finally similar blocks left across regions become
    moves.

    meter, when given, is charged all of this work: when it can't pay for the
    exact LCS, align raises _TooCostly, and a pairing it can't pay for is not
    made (those blocks stay deletes and inserts). Without one the work is not
    bounded.
    """
    meter = meter or _Meter()
    cache = {}  # id(block) -> word tokens; never stored on the caller's blocks

    def words(b):
        w = cache.get(id(b))
        if w is None:
            w = cache[id(b)] = [t for t in _tokens(b["content"]) if not t.isspace()]
        return w

    def movable(b):
        return b["type"] not in ("hr", "frontmatter") and not b.get("separator") and words(b)

    open_a, open_b = _list_openers(before_blocks), _list_openers(after_blocks)
    keys_a = [_key(b, i in open_a) for i, b in enumerate(before_blocks)]
    keys_b = [_key(b, j in open_b) for j, b in enumerate(after_blocks)]
    opcodes, coarse = _opcodes(keys_a, keys_b, meter)
    if coarse:
        raise _TooCostly()
    regions = [(i1, i2, j1, j2) for tag, i1, i2, j1, j2 in opcodes if tag != "equal"]

    left_a = [i for r in regions for i in range(r[0], r[1])]
    left_b = [j for r in regions for j in range(r[2], r[3])]
    moved_to = {}   # b index -> (a index, score)
    used_a = set()

    # Pass 1: exact twins anywhere among the leftovers are moves.
    by_key = {}
    for i in left_a:
        if movable(before_blocks[i]):
            by_key.setdefault(keys_a[i], []).append(i)
    for j in left_b:
        cands = by_key.get(keys_b[j])
        if cands:
            i = cands.pop(0)
            moved_to[j] = (i, 1.0)
            used_a.add(i)

    # Pass 2: similar blocks within the same region are edits.
    replaced = {}   # a index -> (b index, score)
    used_b = set(moved_to)
    for i1, i2, j1, j2 in regions:
        ra = [i for i in range(i1, i2) if i not in used_a]
        rb = [j for j in range(j1, j2) if j not in used_b]
        if ra and rb and len(ra) * len(rb) <= _MAX_PAIRS:
            sim = lambda x, y: _similarity(before_blocks[ra[x]], after_blocks[rb[y]], words, meter)
            try:
                for x, y, s in _pair_in_order(len(ra), len(rb), sim, meter):
                    replaced[ra[x]] = (rb[y], s)
            except _TooCostly:
                pass
    used_a.update(replaced)
    used_b.update(j for j, _ in replaced.values())

    # Pass 3: similar blocks across regions are moved and edited.
    rest_a = [i for i in left_a if i not in used_a and movable(before_blocks[i])]
    rest_b = [j for j in left_b if j not in used_b and movable(after_blocks[j])]
    if rest_a and rest_b and len(rest_a) * len(rest_b) <= _MAX_PAIRS and meter.afford(
            _CELL * len(rest_a) * len(rest_b)):
        cands = []
        for i in rest_a:
            for j in rest_b:
                s = _similarity(before_blocks[i], after_blocks[j], words, meter)
                if s >= SIMILARITY:
                    cands.append((-s, i, j))
        cands.sort()
        for neg, i, j in cands:
            if i not in used_a and j not in used_b:
                moved_to[j] = (i, -neg)
                used_a.add(i)
                used_b.add(j)

    def score(i, j, s):
        # an edit the words cannot see is still an edit: 1.0 needs the exact key
        return 1.0 if keys_a[i] == keys_b[j] else min(round(s, 4), 0.9999)

    pair_of_b = {j: i for i, (j, _) in replaced.items()}
    ops = []
    for tag, i1, i2, j1, j2 in opcodes:
        if tag == "equal":
            for k in range(i2 - i1):
                ops.append({"op": "equal", "a": i1 + k, "b": j1 + k})
            continue
        i = i1
        for j in range(j1, j2):
            if j in pair_of_b:
                pi = pair_of_b[j]
                while i < pi:
                    if i not in used_a:
                        ops.append({"op": "delete", "a": i, "b": None})
                    i += 1
                i = pi + 1
                ops.append({"op": "replace", "a": pi, "b": j, "score": score(pi, j, replaced[pi][1])})
            elif j in moved_to:
                src, s = moved_to[j]
                ops.append({"op": "move", "a": src, "b": j, "score": score(src, j, s)})
            else:
                ops.append({"op": "insert", "a": None, "b": j})
        while i < i2:
            if i not in used_a:
                ops.append({"op": "delete", "a": i, "b": None})
            i += 1
    return ops


# ─── words ────────────────────────────────────────────────────────────────────

def word_diff(a, b):
    """Word-level diff of two strings as a list of (tag, text) tokens.

    tag is "equal", "del" or "ins". Text is split into words, runs of
    punctuation and runs of whitespace, and nothing is dropped, so:
        "".join(t for tag, t in out if tag != "ins") == a
        "".join(t for tag, t in out if tag != "del") == b
    Whitespace that only separates two changes is folded into both sides, so
    "the quick fox" -> "a slow fox" reads as del "the quick", ins "a slow"
    rather than a ragged alternation. Within a change, del comes before ins.
    Adjacent tokens with the same tag are merged.
    """
    return _word_diff(a, b, _Meter())


def _word_diff(a, b, meter):
    """word_diff with its matching charged to meter (raises _TooCostly)."""
    ta, tb = _tokens(a), _tokens(b)
    sm = _MeteredMatcher(ta, tb, meter)
    raw = []  # (tag, a_text, b_text)
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            raw.append(("equal", "".join(ta[i1:i2]), ""))
        else:
            raw.append(("change", "".join(ta[i1:i2]), "".join(tb[j1:j2])))
    out = []
    k = 0
    while k < len(raw):
        tag, x, y = raw[k]
        if tag == "equal":
            out.append(("equal", x))
            k += 1
            continue
        dels, inss = [x], [y]
        k += 1
        while (k + 1 < len(raw) and raw[k][0] == "equal" and raw[k][1].isspace()
               and raw[k + 1][0] == "change"):
            dels += [raw[k][1], raw[k + 1][1]]
            inss += [raw[k][1], raw[k + 1][2]]
            k += 2
        d, s = "".join(dels), "".join(inss)
        if d:
            out.append(("del", d))
        if s:
            out.append(("ins", s))
    merged = []
    for tag, text in out:
        if merged and merged[-1][0] == tag:
            merged[-1] = (tag, merged[-1][1] + text)
        elif text:
            merged.append((tag, text))
    return merged


# ─── code ─────────────────────────────────────────────────────────────────────

def _range(start, length):
    """difflib's unified range format: "3,4", "3" for one line, "2,0" empty."""
    beginning = start + 1
    if length == 1:
        return str(beginning)
    if not length:
        beginning -= 1
    return "%d,%d" % (beginning, length)


class _Opcodes(difflib.SequenceMatcher):
    """get_grouped_opcodes() over opcodes computed elsewhere."""

    def __init__(self, opcodes):  # pylint: disable=super-init-not-called
        self._ops = opcodes

    def get_opcodes(self):
        return self._ops


class _TooCostly(Exception):
    pass


class _Meter:
    """A file's work budget (see _MAX_WORK). Work is charged before it is done:
    charge refuses work the balance can't pay for by raising _TooCostly, and
    takes nothing then. Work in the fallback stage (line and block matching)
    is also refused when it would bring all the work spent so far past
    fallback. Without arguments the meter never refuses."""

    def __init__(self, budget=float("inf"), fallback=float("inf")):
        self.left, self.fallback, self.spent = budget, fallback, 0

    def room(self, stage=False):
        """The most that charge would take now."""
        return min(self.left, self.fallback - self.spent) if stage else self.left

    def charge(self, work, stage=False):
        if work > self.room(stage):
            raise _TooCostly()
        self.left -= work
        self.spent += work

    def afford(self, work):
        """charge, as a bool."""
        try:
            self.charge(work)
        except _TooCostly:
            return False
        return True


def _meter():
    return _Meter(_MAX_WORK, _FALLBACK_WORK)


class _MeteredMatcher(difflib.SequenceMatcher):
    """A SequenceMatcher (no autojunk) whose work is charged to meter before it
    is done: the set-up, then each longest-match search (see _MAX_WORK). stage
    marks work in the fallback stage."""

    def __init__(self, a, b, meter, stage=False):
        meter.charge(_CALL + _ITEM * (len(a) + len(b)), stage)
        super().__init__(None, a, b, autojunk=False)
        self._meter, self._stage = meter, stage

    def find_longest_match(self, alo=0, ahi=None, blo=0, bhi=None):
        """difflib's search for the longest matching run of a[alo:ahi] and
        b[blo:bhi], with the same result (with no junk, the run its loop finds
        can't be extended), charged as it goes: _SEARCH, then before each
        before item it scans, _SCAN and _OCC per occurrence of the item inside
        b[blo:bhi]. When the meter can't pay for the next item, it is charged
        the work done and refuses the item (_TooCostly)."""
        ahi = len(self.a) if ahi is None else ahi
        bhi = len(self.b) if bhi is None else bhi
        meter, stage = self._meter, self._stage
        meter.charge(_SEARCH, stage)
        room, used = meter.room(stage), 0
        a, b2j, nothing, whole = self.a, self.b2j, (), blo == 0 and bhi == len(self.b)
        besti, bestj, bestsize, j2len = alo, blo, 0, {}
        for i in range(alo, ahi):
            js = b2j.get(a[i], nothing)
            if not whole:
                js = js[bisect.bisect_left(js, blo):bisect.bisect_left(js, bhi)]
            cost = _SCAN + _OCC * len(js)
            if used + cost > room:
                meter.charge(used, stage)
                meter.charge(cost, stage)  # more than is left: raises _TooCostly
            used += cost
            j2lenget, newj2len = j2len.get, {}
            for j in js:
                k = newj2len[j] = j2lenget(j - 1, 0) + 1
                if k > bestsize:
                    besti, bestj, bestsize = i - k + 1, j - k + 1, k
            j2len = newj2len
        meter.charge(used, stage)
        return difflib.Match(besti, bestj, bestsize)


def _opcodes(a, b, meter, max_changed=None, stage=True):
    """(opcodes, coarse) of sequence a against b, matched with meter.

    The shared prefix and suffix are taken as unchanged first, so an edit
    next to repeated items is anchored before the repeated run (difflib can
    place it elsewhere), and only the middle is matched. When its items
    whose counts differ already make more than max_changed changes, or the
    meter can't pay for matching it, the middle becomes one coarse replace
    and coarse is True: no unmetered matching ever runs. stage marks the
    matching as the fallback stage.
    """
    n, m = len(a), len(b)
    p = 0
    while p < n and p < m and a[p] == b[p]:
        p += 1
    q = 0
    while q < n - p and q < m - p and a[n - 1 - q] == b[m - 1 - q]:
        q += 1
    ma, mb = a[p:n - q], b[p:m - q]
    mid = None
    if not ma or not mb:
        mid = [("delete" if ma else "insert", 0, len(ma), 0, len(mb))] if ma or mb else []
    elif max_changed is None or sum(((collections.Counter(ma) - collections.Counter(mb))
                                     + (collections.Counter(mb) - collections.Counter(ma))).values()) <= max_changed:
        try:
            mid = _MeteredMatcher(ma, mb, meter, stage).get_opcodes()
        except _TooCostly:
            pass
    coarse = mid is None
    if coarse:
        mid = [("replace", 0, len(ma), 0, len(mb))]
    ops = [("equal", 0, p, 0, p)] if p else []
    for tag, i1, i2, j1, j2 in mid:
        if tag == "equal" and ops and ops[-1][0] == "equal":
            ops[-1] = ("equal", ops[-1][1], i2 + p, ops[-1][3], j2 + p)
        else:
            ops.append((tag, i1 + p, i2 + p, j1 + p, j2 + p))
    if q:
        if ops and ops[-1][0] == "equal":
            ops[-1] = ("equal", ops[-1][1], n, ops[-1][3], m)
        else:
            ops.append(("equal", n - q, n, m - q, m))
    return ops, coarse


def _changes(opcodes):
    return sum(i2 - i1 + j2 - j1 for tag, i1, i2, j1, j2 in opcodes if tag != "equal")


def _unified(a, b, opcodes, context):
    """Unified diff text for opcodes, laid out as difflib.unified_diff does;
    a last line without a newline gets git's "\\ No newline at end of file"
    marker instead of running into the next."""
    out = ["--- before\n", "+++ after\n"]
    for group in _Opcodes(opcodes).get_grouped_opcodes(context):
        i1, i2, j1, j2 = group[0][1], group[-1][2], group[0][3], group[-1][4]
        out.append("@@ -%s +%s @@\n" % (_range(i1, i2 - i1), _range(j1, j2 - j1)))
        for tag, x1, x2, y1, y2 in group:
            if tag == "equal":
                out += [" " + l for l in a[x1:x2]]
            else:
                out += ["-" + l for l in a[x1:x2]] + ["+" + l for l in b[y1:y2]]
    return "".join(l if l.endswith("\n") else l + "\n\\ No newline at end of file\n" for l in out)


def _lines(text):
    """Lines with their "\\n", split on "\\n" only. str.splitlines also
    splits on "\\r", U+2028 and other separators, which a unified diff does
    not treat as line ends. Only an unterminated last line lacks "\\n"."""
    lines = [l + "\n" for l in text.split("\n")]
    lines[-1] = lines[-1][:-1]
    return lines if lines[-1] else lines[:-1]


def _too_large(a, b, opcodes, context):
    """The fallback: a plain unified diff and its line counts."""
    return {"too_large": True, "unified": _unified(a, b, opcodes, context), "hunks": [],
            "hidden_after": 0,
            "added": sum(j2 - j1 for tag, i1, i2, j1, j2 in opcodes if tag != "equal"),
            "removed": sum(i2 - i1 for tag, i1, i2, j1, j2 in opcodes if tag != "equal")}


def _line_sim(old, new, meter):
    """Character-level difflib ratio of two lines, ignoring indentation."""
    old, new = old.strip(), new.strip()
    return _ratio(old, new, meter, max(len(old), len(new)) > _MAX_CHARS)


def _line_words(old, new, meter):
    """Changed character ranges for a paired old/new line, or (None, None)
    when the lines share too little for word highlights to help, a line is
    longer than _MAX_CHARS, or the meter can't pay for the word diff."""
    if max(len(old), len(new)) > _MAX_CHARS:
        return None, None
    try:
        tokens = _word_diff(old, new, meter)
    except _TooCostly:
        return None, None
    same = sum(len(t) for tag, t in tokens if tag == "equal" and not t.isspace())
    if same * 3 < max(len(old.strip()), len(new.strip())):
        return None, None
    ro, rn, po, pn = [], [], 0, 0
    for tag, t in tokens:
        if tag == "del":
            ro.append([po, po + len(t)])
            po += len(t)
        elif tag == "ins":
            rn.append([pn, pn + len(t)])
            pn += len(t)
        else:
            po += len(t)
            pn += len(t)
    return ro, rn


def code_diff(before, after, context=3, max_changed=MAX_CHANGED_LINES):
    """Line diff of two texts with line numbers and intra-line word ranges.

    Returns a dict:
      too_large  True when removed + added lines exceed max_changed, or
                 matching the lines would cost too much; then hunks is []
                 and unified holds a plain unified diff, whose unmatched
                 middle may be one coarse replace
      unified    the plain unified diff (only when too_large)
      added, removed   line counts
      hunks      list of hunks, grouped as difflib.unified_diff(n=context)
                 groups them; the shared prefix and suffix are matched
                 first, so next to repeated lines a change can sit in a
                 different place than difflib puts it. Each hunk has:
          header        "@@ -a,b +c,d @@" exactly as difflib writes it
          old_start, old_count, new_start, new_count (1-based starts)
          hidden_before lines of unchanged context collapsed above this hunk
                        (since the file start or the previous hunk)
          lines         [{"tag": " " | "-" | "+", "old": n | None,
                          "new": n | None, "text": str, "words": [[s, e], ...]
                          | None, "noeol": bool}]
                        text is the line without its "\\n" (a "\\r" stays, so a
                        CRLF change shows); words are changed character
                        ranges for a removed line paired with an added line
                        (pairs keep order within one changed run, and
                        lines equal apart from indentation pair first); noeol
                        marks a last line without a trailing newline
      hidden_after  unchanged lines collapsed after the last hunk (the whole
                    file when nothing changed)
    """
    meter = _meter()
    a, b = _lines(before), _lines(after)
    opcodes, coarse = _opcodes(a, b, meter, max_changed)
    if coarse or _changes(opcodes) > max_changed:
        return _too_large(a, b, opcodes, context)
    return _hunks(a, b, opcodes, context, meter)


def _hunks(a, b, opcodes, context, meter):
    """code_diff's structured result for line lists a and b and their opcodes;
    pairing lines and their word diffs are charged to meter."""
    added = sum(j2 - j1 for tag, i1, i2, j1, j2 in opcodes if tag in ("insert", "replace"))
    removed = sum(i2 - i1 for tag, i1, i2, j1, j2 in opcodes if tag in ("delete", "replace"))
    result = {"too_large": False, "added": added, "removed": removed, "hunks": [],
              "hidden_after": 0}

    def line(tag, old, new, text, words=None):
        return {"tag": tag, "old": old, "new": new, "text": text[:-1] if text.endswith("\n") else text,
                "words": words, "noeol": not text.endswith("\n")}

    shown_to = 0  # old-side index after the last hunk
    for group in _Opcodes(opcodes).get_grouped_opcodes(context):
        i1, i2, j1, j2 = group[0][1], group[-1][2], group[0][3], group[-1][4]
        hunk = {"header": "@@ -%s +%s @@" % (_range(i1, i2 - i1), _range(j1, j2 - j1)),
                "old_start": i1 + 1, "old_count": i2 - i1,
                "new_start": j1 + 1, "new_count": j2 - j1,
                "hidden_before": i1 - shown_to, "lines": []}
        out = hunk["lines"]
        for tag, x1, x2, y1, y2 in group:
            if tag == "equal":
                for k in range(x2 - x1):
                    out.append(line(" ", x1 + k + 1, y1 + k + 1, a[x1 + k]))
                continue
            olds = [line("-", x + 1, None, a[x]) for x in range(x1, x2)]
            news = [line("+", None, y + 1, b[y]) for y in range(y1, y2)]
            # Pair removed and added lines in order: lines equal apart from
            # indentation first, so a re-indented block pairs line for line,
            # then similar lines, so an unrelated inserted line stays unpaired.
            try:
                runs = _MeteredMatcher([o["text"].strip() for o in olds],
                                       [n["text"].strip() for n in news], meter).get_opcodes()
            except _TooCostly:
                runs = []
            for ptag, p1, p2, q1, q2 in runs:
                pairs = []
                if ptag == "equal":
                    pairs = [(k, k) for k in range(p2 - p1)]
                elif ptag == "replace" and (p2 - p1) * (q2 - q1) <= _MAX_LINE_PAIRS:
                    ro, rn = olds[p1:p2], news[q1:q2]
                    try:
                        pairs = [(x, y) for x, y, _ in _pair_in_order(
                            len(ro), len(rn), lambda x, y: _line_sim(ro[x]["text"], rn[y]["text"], meter),
                            meter)]
                    except _TooCostly:
                        pass
                for x, y in pairs:
                    o, n = olds[p1 + x], news[q1 + y]
                    o["words"], n["words"] = _line_words(o["text"], n["text"], meter)
            out.extend(olds)
            out.extend(news)
        result["hunks"].append(hunk)
        shown_to = i2
    result["hidden_after"] = len(a) - shown_to
    return result


# ─── markdown ─────────────────────────────────────────────────────────────────

def _content(block):
    return block["cells"] if block["type"] == "table_row" else [block["content"]]


def _block_words(sa, sb, meter):
    """Word diffs of two blocks' strings, paired by position (a missing one is
    ""). A pair with a string longer than _MAX_CHARS, or one the meter can't
    pay for, is one whole replace."""
    out = []
    for k in range(max(len(sa), len(sb))):
        x, y = sa[k] if k < len(sa) else "", sb[k] if k < len(sb) else ""
        words = None
        if x == y:
            words = [("equal", x)] if x else []
        elif max(len(x), len(y)) <= _MAX_CHARS:
            try:
                words = _word_diff(x, y, meter)
            except _TooCostly:
                pass
        out.append(words if words is not None else [(t, v) for t, v in (("del", x), ("ins", y)) if v])
    return out


def diff_markdown(before, after, max_changed=MAX_CHANGED_LINES, shown=None):
    """Parse, align and word-diff two markdown texts in one call.

    Returns {"too_large", "before": blocks, "after": blocks, "ops": ops}
    where blocks come from parse_blocks and ops from align. Every replace
    and every edited move (score < 1) also carries:
      words  for a text block, a list of word diffs (word_diff's form), one
             per string that shown(block) gives, compared by position: by
             default a table row's cells, or any other block's content. A
             renderer passes shown to compare the text a reader sees. A
             string longer than _MAX_CHARS, or a word diff the file's meter
             can't pay for, is one whole replace (a "del" and an "ins")
      code   code_diff's structured result for the block's content, for
             fence and frontmatter blocks; when the meter can't pay for
             matching its lines, they are one whole replace
    When more than max_changed lines changed, or matching the lines or the
    blocks would cost too much, the result is instead
      {"too_large": True, "before": [], "after": [], "ops": [], "unified": str}
    where unified is a plain unified diff with 3 lines of context, laid out
    as in code_diff's fallback. Unlike code_diff's, it has no added or
    removed counts: the plan.json entry already carries them.
    """
    shown = shown or _content
    la, lb = _lines(before), _lines(after)
    meter = _meter()
    opcodes, coarse = _opcodes(la, lb, meter, max_changed)
    ops = None
    if not coarse and _changes(opcodes) <= max_changed:
        ba, bb = parse_blocks(before), parse_blocks(after)
        try:
            ops = align(ba, bb, meter)
        except _TooCostly:
            pass
    if ops is None:
        return {"too_large": True, "before": [], "after": [], "ops": [],
                "unified": _unified(la, lb, opcodes, 3)}
    for op in ops:
        if op["op"] == "replace" or (op["op"] == "move" and op["score"] < 1.0):
            x, y = ba[op["a"]], bb[op["b"]]
            if x["type"] in ("fence", "frontmatter"):  # content keeps its line endings
                ca, cb = _lines(x["content"]), _lines(y["content"])
                op["code"] = _hunks(ca, cb, _opcodes(ca, cb, meter, stage=False)[0], 3, meter)
            else:
                op["words"] = _block_words(shown(x), shown(y), meter)
    return {"too_large": False, "before": ba, "after": bb, "ops": ops}
