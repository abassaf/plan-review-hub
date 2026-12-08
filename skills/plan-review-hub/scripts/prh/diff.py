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
    "code_diff", "diff_markdown", "unified", "Budget", "Spent", "MAX_WORK",
    "MAX_CHANGED_LINES", "SIMILARITY",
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

# Showing a file's diff draws on one budget of work (Budget), MAX_WORK units
# for the file: every step here that costs more than a pass over the text, and
# every step the renderer takes with the result (prh/review.py lists its
# charges). It counts work, not time, so a file gets the same result on every
# machine; a unit is about a nanosecond of CPython 3.9 on the bench machine, and
# each charge is at least what its step was measured to take on the input that
# makes it slowest. Each step is charged before it runs. A step the balance
# can't pay for does not run: the charge raises Spent, and the file is shown as
# a plain unified diff, whose cost depends on the file's size alone. The
# engine's steps:
#   - parsing a text's blocks: _LINE per line, _CHAR per character and _BAR per
#     "|" (a table cell), and _FM per character of its frontmatter;
#   - splitting text into words, to pair blocks or to diff them: _WORDS per
#     character;
#   - making each distinct line, word or block text of a file one object, so
#     that equal ones are the same object and comparing or looking one up costs
#     the same whatever its length: _EACH per item and _SAME per character (see
#     _shared);
#   - setting up a matcher (difflib's SequenceMatcher, no autojunk): _CALL, and
#     _ITEM per item of its two sequences (lines, block keys, words or
#     characters), _QUICK per item for its quick_ratio, and, the first time it
#     searches, _GROUPS per item for each size of group it searches by, and for
#     four items more (what grouping costs before its first item);
#   - each search for a longest matching run: _SEARCH, then, before each before
#     item it scans, _SCAN and _OCC per place in the after range searched where
#     a matching run could go on, and _CUT when the item's places have to be cut
#     to that range (see _Matcher);
#   - pairing blocks or lines in order: _CALL, and _CELL per pair it weighs and
#     per old item;
#   - stripping a changed run's lines of their indentation, once each, before
#     they are matched and paired: _STRIP per character;
#   - a block to align, a hunk's line, and each string of an edited block: _ROW.
# MAX_WORK is about a fifth of a second of work, so a file that spends it all and
# then falls back still takes well under the half second a fallback may: the
# renderer gives a file whose fallback is itself slow (megabytes of HTML) less
# than MAX_WORK, by what that fallback costs (prh/review.py, _WHOLE).
MAX_WORK = 200000000
_LINE, _CHAR, _BAR, _FM, _WORDS = 3300, 8, 250, 300, 140
_CALL, _ITEM, _QUICK, _GROUPS, _SEARCH, _SCAN, _OCC, _CELL, _ROW = 3000, 100, 130, 500, 3000, 400, 120, 500, 1200
_STRIP, _SAME, _EACH, _CUT = 6, 4, 120, 800
_LONG = 100  # a sequence over this many items is searched by fours first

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


# The lines the parser recognises are read in one pass each: a pattern that can
# match the same run of spaces at two places would take time in the square of a
# long line's length, which no budget here pays for.
_FM_NAME = re.compile(r"[A-Za-z0-9_][\w .-]*")
_FM_COMMENT = re.compile(r"\s#")


def _fm_key(line):
    """(key, value) of a "key: value" line, or None when it is not one. value is
    the text after the colon, stripped, or None when the line ends at the colon."""
    head, colon, tail = line.partition(":")
    key = head.rstrip()
    if not colon or not _FM_NAME.fullmatch(key) or (tail and not tail[0].isspace()):
        return None
    return key, tail.strip() if tail else None


def _fm_item(line):
    """The text of a "- item" line ("" for a bare "-"), or None when it is not one."""
    s = line.lstrip()
    if not s.startswith("-") or (len(s) > 1 and not s[1].isspace()):
        return None
    return s[1:].strip()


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
    m = _FM_COMMENT.search(v)
    return v[:m.start()].rstrip() if m else v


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
        elif _fm_key(l):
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
        m = _fm_key(line) if not line[:1].isspace() else None
        if not m:
            pairs.append((None, RawText(line)))
            i += 1
            continue
        key, val = m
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
            items = [_fm_item(c) for c in cont if c.strip()]
            if cont and None not in items:
                value = []
                for it in items:
                    s = _fm_scalar(it)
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

_HEADING = re.compile(r" {0,3}(#{1,6})(?:[ \t]+|$)")
_FENCE = re.compile(r" {0,3}(`{3,}|~{3,})")
_WORD = re.compile(r"\S*")
_LIST = re.compile(r"([-*+]|(\d{1,9})[.)])(?:[ \t]+(.*)|[ \t]*$)")  # an item, after its indent
_TABLE_SEP = re.compile(r"[ \t]*:?-+:?[ \t]*")  # one cell of a delimiter row
_PIPE = re.compile(r"(?<!\\)\|")  # a cell boundary: a pipe that no backslash escapes
_QUOTE = re.compile(r"^ {0,3}>")
# A control character but TAB and LF. A reader is shown every one (the renderer
# draws its control picture), so the parser never takes one for white space: it
# trims spaces and tabs alone, and a line's ending is "\n" or CR LF, no other CR.
_CONTROL = re.compile("[\x00-\x08\x0b-\x1f\x7f]")


def _indent_width(s):
    return len(s.expandtabs(4))


def _heading(line):
    """(level, text) of an ATX heading line, or None. A closing run of "#" after
    a space is not part of the text."""
    m = _HEADING.match(line)
    if not m:
        return None
    text = line[m.end():].rstrip(" \t")
    body = text.rstrip("#")
    if body != text and body[-1:] in (" ", "\t"):
        text = body
    return len(m.group(1)), text.strip(" \t")


def _fence(line):
    """(opening run, language) of a line that opens a fence, or None: a run of
    backticks or tildes with no backtick after it, and no control character
    (the line is not shown, so it would not be either)."""
    m = _FENCE.match(line)
    if not m or "`" in line[m.end():] or _CONTROL.search(line, m.end()):
        return None
    return m.group(1), _WORD.match(line[m.end():].lstrip(" \t")).group()


def _closes(line, fence):
    """True when line closes a fence opened by the run fence."""
    run = line.rstrip(" \t").lstrip(" ")
    return (len(line) - len(line.lstrip(" ")) <= 3 and len(run) >= len(fence)
            and not run.strip(fence[0]))


def _list(line):
    """(indent, marker, number or None, text or None) of a line that opens a list
    item, or None."""
    s = line.lstrip(" \t")
    m = _LIST.match(s)
    return m and (line[:len(line) - len(s)],) + m.groups()


def _hr(line):
    """True for a rule: three or more of one of "-", "*" and "_", with only spaces
    and tabs between and after them, indented by at most three spaces."""
    s = line.lstrip(" ")
    return (len(line) - len(s) <= 3 and s[:1] in ("-", "*", "_")
            and s.count(s[0]) >= 3 and not s.strip(s[0] + " \t"))


def _table(line):
    """True for a line that starts with a pipe, after any spaces and tabs."""
    return line.lstrip(" \t").startswith("|")


def _table_cells(line):
    s = line.strip(" \t")
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|") and not s.endswith("\\|"):
        s = s[:-1]
    return [c.strip(" \t") for c in _PIPE.split(s)]


def _block(btype, lines, first, content, **extra):
    b = {"type": btype, "text": "\n".join(lines), "line": first,
         "end": first + len(lines) - 1, "content": content}
    b.update(extra)
    return b


def _is_table_sep(line):
    """True for a table's delimiter row: cells of dashes, each with an optional
    colon at either end, between pipes; the first and last pipe are optional."""
    if "|" not in line or "-" not in line:
        return False
    s = line.strip(" \t")
    s = s[1:] if s.startswith("|") else s
    s = s[:-1] if s.endswith("|") else s
    return all(_TABLE_SEP.fullmatch(c) for c in s.split("|"))


def _table_row(line, i):
    return _block("table_row", [line], i + 1, line.strip(" \t"), cells=_table_cells(line),
                  separator=_is_table_sep(line))


def _starts_block(line):
    """True when line opens a block that ends the current paragraph or item."""
    return bool(_HEADING.match(line) or _fence(line) or _list(line)
                or _hr(line) or _table(line) or _QUOTE.match(line))


def parse_blocks(md, budget=None):
    """Split markdown into a flat list of diffable blocks.

    Each block is a dict with:
      type     one of frontmatter, heading, paragraph, list_item, table_row,
               fence, quote, hr
      text     the source lines of the block, joined with "\\n" (a CR LF's CR
               left out)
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

    Blank lines (of spaces and tabs alone) separate blocks and are not blocks
    themselves. Lines that wrap a paragraph, list item or quote join that
    block. Only spaces and tabs are trimmed from a line, and only the CR of a
    CR LF is a line ending: any other control character is text, so it is in
    the content of the block its line is in (a renderer shows it). A list item's
    continuation lines must not open another block. Nested items are separate
    blocks with a larger indent. Never raises, unless budget, which is charged
    for the parsing before it starts, can't pay for it (Spent).
    """
    if budget:
        budget.charge(_LINE * (md.count("\n") + 1) + _CHAR * len(md) + _BAR * md.count("|"))
    raw = md.split("\n")
    # a CR is a line ending only before the "\n": one that ends the text, or comes
    # before a CR LF, is text
    lines = [l[:-1] if l.endswith("\r") else l for l in raw[:-1]] + ([raw[-1]] if raw[-1] else [])

    def exact(k1, k2):
        # md's lines k1..k2-1 as written: each with its own "\n", CRs kept
        return "".join(raw[k] + "\n" if k < len(raw) - 1 else raw[k] for k in range(k1, k2))

    blocks = []
    i = 0
    span = _frontmatter_span(md)
    if span is not None and lines[span[2] - 1] in ("---", "..."):  # (not closed by a line with a CR of its own)
        _, body, n = span
        if budget:
            budget.charge(_FM * (len(md) - len(body)))
        pairs, _ = parse_frontmatter(md)
        blocks.append(_block("frontmatter", lines[:n], 1, exact(1, n - 1), pairs=pairs))
        i = n
    while i < len(lines):
        line = lines[i]
        if not line.strip(" \t"):
            i += 1
            continue
        m = _fence(line)
        if m:
            fence, lang = m
            j = i + 1
            while j < len(lines) and not _closes(lines[j], fence):
                j += 1
            closed = j < len(lines)
            end = j + 1 if closed else j
            blocks.append(_block("fence", lines[i:end], i + 1, exact(i + 1, j),
                                 lang=lang, fence=fence, closed=closed))
            i = end
            continue
        m = _heading(line)
        if m:
            blocks.append(_block("heading", [line], i + 1, m[1], level=m[0]))
            i += 1
            continue
        if _hr(line):
            blocks.append(_block("hr", [line], i + 1, ""))
            i += 1
            continue
        if _table(line):
            blocks.append(_table_row(line, i))
            i += 1
            continue
        if "|" in line and i + 1 < len(lines) and _is_table_sep(lines[i + 1]):
            # a table without leading pipes, found by its delimiter row
            j = i + 2
            while j < len(lines) and lines[j].strip(" \t") and "|" in lines[j]:
                j += 1
            blocks.extend(_table_row(lines[k], k) for k in range(i, j))
            i = j
            continue
        m = _list(line)
        if m:
            indent, marker, num, text = m
            j = i + 1
            while j < len(lines) and lines[j].strip(" \t") and not _starts_block(lines[j]):
                j += 1
            parts = [text or ""] + [l.strip(" \t") for l in lines[i + 1:j]]
            blocks.append(_block("list_item", lines[i:j], i + 1, " ".join(p for p in parts if p),
                                 indent=_indent_width(indent), ordered=num is not None,
                                 start=int(num) if num is not None else None,
                                 marker=marker))
            i = j
            continue
        if _QUOTE.match(line):
            j = i + 1
            while j < len(lines) and lines[j].strip(" \t") and (
                    _QUOTE.match(lines[j]) or not _starts_block(lines[j])):
                j += 1
            parts = [re.sub(r"^ {0,3}>[ ]?", "", l).strip(" \t") for l in lines[i:j]]
            blocks.append(_block("quote", lines[i:j], i + 1, " ".join(p for p in parts if p)))
            i = j
            continue
        j = i + 1
        while j < len(lines) and lines[j].strip(" \t") and not _starts_block(lines[j]):
            j += 1
        blocks.append(_block("paragraph", lines[i:j], i + 1,
                             " ".join(l.strip(" \t") for l in lines[i:j])))
        i = j
    return blocks


# ─── alignment ────────────────────────────────────────────────────────────────

_TOKEN = re.compile(r"\s+|\w+(?:['’]\w+)*|[^\w\s]+", re.UNICODE)


def _tokens(s):
    return _TOKEN.findall(s)


def _shared(budget, items, seen):
    """items (lines, words, block texts or keys) with each distinct one as the
    one object seen holds for it, so that two equal items of a file are the same
    object. Comparing two, or looking one up, then costs the same whatever
    their length; without it, each candidate a long item is weighed against
    reads it again. The pass reads every item once, and budget is charged for it
    first: _EACH per item and _SAME per character."""
    budget.charge(_EACH * len(items) + _SAME * sum(map(len, items)))
    return [seen.setdefault(x, x) for x in items]


def _list_openers(blocks):
    """Indexes of ordered list items that open their list, whose number is
    the list's start number. Changing the delimiter ("." or ")") starts a
    new list, as in CommonMark."""
    out, above = set(), []  # above: the items of this run a later one can follow, by indent
    for idx, b in enumerate(blocks):
        if b["type"] != "list_item":
            above = []
            continue
        while above and above[-1]["indent"] > b["indent"]:
            above.pop()  # the previous item's nested items
        prev = above[-1] if above else None
        if b["ordered"] and not (prev and prev["ordered"] and prev["indent"] == b["indent"]
                                 and prev["marker"][-1] == b["marker"][-1]):
            out.add(idx)
        above.append(b)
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


def _similarity(a, b, words, budget):
    """Word-level difflib ratio of two blocks, 0.0 for different types.
    words(block) returns the block's word tokens; budget is charged the work."""
    if a["type"] != b["type"]:
        return 0.0
    if a["type"] in ("hr", "frontmatter"):
        return 1.0
    if a["type"] == "table_row" and a.get("separator") != b.get("separator"):
        return 0.0
    wa, wb = words(a), words(b)
    if not wa and not wb:
        return 1.0
    return _ratio(wa, wb, budget, max(len(a["content"]), len(b["content"])) > _MAX_CHARS)


def _ratio(a, b, budget, rough=False):
    """difflib's ratio of two sequences, charged to budget; 0.0 when it is plainly
    below SIMILARITY. rough gives the quick_ratio, from the items' counts alone.
    The charges are per item: equal items are one object (_shared), or single
    characters."""
    if 2.0 * min(len(a), len(b)) < SIMILARITY * (len(a) + len(b)):  # real_quick_ratio
        return 0.0
    sm = _Matcher(a, b, budget)
    budget.charge(_QUICK * (len(a) + len(b)))
    quick = sm.quick_ratio()
    if quick < SIMILARITY or rough:
        return quick if quick >= SIMILARITY else 0.0
    return sm.ratio()


def _pair_in_order(n, m, score, budget):
    """Best order-preserving pairing of n old and m new items.

    A small DP maximises the summed similarity of pairs at or above
    SIMILARITY, so pairs never cross and unrelated items stay unpaired.
    score(x, y) rates item x against item y. Returns [(x, y, score)] in order.
    Raises Spent, having done nothing, when budget can't pay for the DP.
    """
    budget.charge(_CALL + _CELL * n * (m + 1))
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


def align(before_blocks, after_blocks, budget=None):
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

    budget, when given, is charged all of this work, and align raises Spent at
    the first step it can't pay for. Without one the work is not bounded.
    """
    budget = budget or Budget(float("inf"))
    budget.charge(_ROW * (len(before_blocks) + len(after_blocks)))
    cache = {}  # id(block) -> word tokens; never stored on the caller's blocks
    seen = {}  # each distinct word and block text of the two files (see _shared)

    def words(b):
        w = cache.get(id(b))
        if w is None:
            budget.charge(_WORDS * len(b["content"]))
            w = cache[id(b)] = _shared(budget, [t for t in _tokens(b["content"]) if not t.isspace()], seen)
        return w

    def keys(blocks):
        openers = _list_openers(blocks)
        out = [_key(b, i in openers) for i, b in enumerate(blocks)]
        return [k[:-1] + (text,) for k, text in zip(out, _shared(budget, [k[-1] for k in out], seen))]

    def movable(b):
        return b["type"] not in ("hr", "frontmatter") and not b.get("separator") and words(b)

    keys_a, keys_b = keys(before_blocks), keys(after_blocks)
    opcodes, coarse = _opcodes(keys_a, keys_b, budget)
    if coarse:
        raise Spent()
    regions = [(i1, i2, j1, j2) for tag, i1, i2, j1, j2 in opcodes if tag != "equal"]

    left_a = [i for r in regions for i in range(r[0], r[1])]
    left_b = [j for r in regions for j in range(r[2], r[3])]
    moved_to = {}   # b index -> (a index, score)
    used_a = set()

    # Pass 1: exact twins anywhere among the leftovers are moves.
    by_key = {}
    for i in left_a:
        if movable(before_blocks[i]):
            by_key.setdefault(keys_a[i], collections.deque()).append(i)
    for j in left_b:
        cands = by_key.get(keys_b[j])
        if cands:
            i = cands.popleft()  # (a list's pop(0) moves every twin left in the queue)
            moved_to[j] = (i, 1.0)
            used_a.add(i)

    # Pass 2: similar blocks within the same region are edits.
    replaced = {}   # a index -> (b index, score)
    used_b = set(moved_to)
    for i1, i2, j1, j2 in regions:
        ra = [i for i in range(i1, i2) if i not in used_a]
        rb = [j for j in range(j1, j2) if j not in used_b]
        if ra and rb and len(ra) * len(rb) <= _MAX_PAIRS:
            sim = lambda x, y: _similarity(before_blocks[ra[x]], after_blocks[rb[y]], words, budget)
            for x, y, s in _pair_in_order(len(ra), len(rb), sim, budget):
                replaced[ra[x]] = (rb[y], s)
    used_a.update(replaced)
    used_b.update(j for j, _ in replaced.values())

    # Pass 3: similar blocks across regions are moved and edited.
    rest_a = [i for i in left_a if i not in used_a and movable(before_blocks[i])]
    rest_b = [j for j in left_b if j not in used_b and movable(after_blocks[j])]
    if rest_a and rest_b and len(rest_a) * len(rest_b) <= _MAX_PAIRS:
        budget.charge(_CELL * len(rest_a) * len(rest_b))
        cands = []
        for i in rest_a:
            for j in rest_b:
                s = _similarity(before_blocks[i], after_blocks[j], words, budget)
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
    return _word_diff(a, b, Budget(float("inf")))


def _word_diff(a, b, budget):
    """word_diff with its work charged to budget (raises Spent)."""
    budget.charge(_WORDS * (len(a) + len(b)))
    seen = {}
    ta, tb = _shared(budget, _tokens(a), seen), _shared(budget, _tokens(b), seen)
    sm = _Matcher(ta, tb, budget)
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


class Spent(Exception):
    """A file's budget can't pay for a step: the file is shown as a plain diff."""


class Budget:
    """A file's budget of work (see MAX_WORK): units of MAX_WORK when not given.
    Work is charged before it is done: charge refuses work the balance can't pay
    for by raising Spent, and takes nothing then. Every step of showing a file
    that costs more than a pass over its text is charged here, and nowhere else."""

    def __init__(self, units=None):
        self.left, self.spent = MAX_WORK if units is None else units, 0

    def charge(self, work):
        if work > self.left:
            raise Spent()
        self.left -= work
        self.spent += work


class _Matcher(difflib.SequenceMatcher):
    """A SequenceMatcher (no autojunk) whose work is charged to budget before it
    is done: the set-up, then each longest-match search (see MAX_WORK). Its
    charges are per item, so equal items must be one object (_shared), or as
    short as a character.

    The search gives difflib's result in less work. difflib visits every place
    where an item of a is also in b, in order of a then b, and keeps the first
    place where the run that ends there is the longest. A run of n items or
    more is a run of groups of n neighbours, n - 1 shorter, that ends n - 1
    places earlier in both, so the same loop over groups finds the same run;
    and groups match at far fewer places than items do (a blank line is in
    every part of a file; a blank line with the three lines after it is in
    one). So a search looks for a run of groups of four, then of pairs, and
    only when the ranges share no pair for one item, where the answer is the
    first item of a that is in the b range, at its first place there."""

    def __init__(self, a, b, budget):
        budget.charge(_CALL + _ITEM * (len(a) + len(b)))
        super().__init__(None, a, b, autojunk=False)
        self._budget, self._groups = budget, None

    def _grouped(self):
        """[(n, places, ends)] for groups of n = 4 (long sequences only) and 2
        neighbours. places[i] is the places in b of the group that starts at item
        i of a, or None for a group b lacks. ends[i] is where the stretch that
        starts at i ends: a stretch of groups b lacks, or of groups with one
        place each, every one a place after the last (the stretch is one
        matching run, and nothing else matches in it); else i + 1."""
        ids, out, n = {}, [], 1
        nb = [ids.setdefault(x, len(ids)) for x in self.b]
        na = [ids.get(x, -1) for x in self.a]
        while n < (4 if len(nb) > _LONG else 2):  # pairs, then pairs of pairs
            base, ids = len(ids), {}
            nb = [ids.setdefault(nb[j] * base + nb[j + n], len(ids)) for j in range(len(nb) - n)]
            na = [ids.get(na[i] * base + na[i + n], -1) if na[i] >= 0 and na[i + n] >= 0 else -1
                  for i in range(len(na) - n)]
            n *= 2
            index = [[] for _ in ids]
            for j, group in enumerate(nb):
                index[group].append(j)
            places = [index[group] if group >= 0 else None for group in na]
            ends, after = [0] * len(places), 0  # after: the next item's places (0 past the last)
            for i in range(len(places) - 1, -1, -1):
                js = places[i]
                if (after is None if js is None else
                        len(js) == 1 and after and len(after) == 1 and after[0] == js[0] + 1):
                    ends[i] = ends[i + 1]
                else:
                    ends[i] = i + 1
                after = js
            out.insert(0, (n, places, ends))
        return out

    def find_longest_match(self, alo=0, ahi=None, blo=0, bhi=None):
        """difflib's search for the longest matching run of a[alo:ahi] and
        b[blo:bhi], with the same result (with no junk, the run its loop finds
        can't be extended).

        Charged before the work: _SEARCH, then _SCAN for each stretch or item of
        a it takes, _OCC per place in the b range of an item's group, and _CUT
        when its places are cut to that range; in the search for one item, _SCAN
        per item. When the budget can't pay for the
        next step, it is charged the work done and refuses the step (Spent)."""
        ahi = len(self.a) if ahi is None else ahi
        bhi = len(self.b) if bhi is None else bhi
        budget = self._budget
        if self._groups is None:
            budget.charge(_GROUPS * ((2 if len(self.b) > _LONG else 1) * (len(self.a) + len(self.b)) + 4))
            self._groups = self._grouped()
        budget.charge(_SEARCH)
        room, used = budget.left, 0
        for n, places, ends in self._groups:
            stop, top = ahi - n + 1, bhi - n + 1
            besti, bestj, bestsize = alo, blo, 0
            i, row = alo, {}  # row: the length of the run that ends at item i - 1, by its place in b
            while i < stop:
                js, end = places[i], ends[i]
                cost, cut = _SCAN, None  # cut: the part of the item's places that is in the b range
                if js and end == i + 1:
                    if js[0] < blo or js[-1] >= top:
                        cut = bisect.bisect_left(js, blo), bisect.bisect_left(js, top)
                        cost += _CUT
                    cost += _OCC * (max(cut[1] - cut[0], 0) if cut else len(js))
                if used + cost > room:
                    budget.charge(used)
                    budget.charge(cost)  # more than is left: raises Spent
                used += cost
                if cut:
                    js = js[cut[0]:cut[1]]  # (copied only once it is paid for)
                if js is None:
                    row = {}
                elif end > i + 1:  # one run: its items from first to last have their place in the b range
                    j = js[0]
                    first, last = max(i, i + blo - j), min(end, stop, i + top - j) - 1
                    k = (row.get(j - 1, 0) if first == i else 0) + last - first + 1
                    if last >= first and k > bestsize:
                        besti, bestj, bestsize = last - k + 1, j + last - i - k + 1, k
                    row = {j + last - i: k} if first <= last == end - 1 else {}
                else:
                    get, row = row.get, {}
                    for j in js:
                        k = row[j] = get(j - 1, 0) + 1
                        if k > bestsize:
                            besti, bestj, bestsize = i - k + 1, j - k + 1, k
                i = end
            if bestsize:
                budget.charge(used)
                return difflib.Match(besti, bestj, bestsize + n - 1)
        a, b2j, nothing = self.a, self.b2j, ()
        for i in range(alo, ahi):
            if used + _SCAN > room:
                budget.charge(used)
                budget.charge(_SCAN)
            used += _SCAN
            js = b2j.get(a[i], nothing)
            at = bisect.bisect_left(js, blo)
            if at < len(js) and js[at] < bhi:
                budget.charge(used)
                return difflib.Match(i, js[at], 1)
        budget.charge(used)
        return difflib.Match(alo, blo, 0)


def _opcodes(a, b, budget, max_changed=None):
    """(opcodes, coarse) of sequence a against b, matched on budget.

    The shared prefix and suffix are taken as unchanged first, so an edit
    next to repeated items is anchored before the repeated run (difflib can
    place it elsewhere), and only the middle is matched, with its equal
    items made one object first (_shared). When its items whose counts differ
    already make more than max_changed changes, or the budget can't pay for
    matching it, the middle becomes one coarse replace and coarse is True: no
    matching ever runs unpaid.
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
            seen = {}
            mid = _Matcher(_shared(budget, ma, seen), _shared(budget, mb, seen), budget).get_opcodes()
        except Spent:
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


NO_EOL = "\n\\ No newline at end of file\n"  # after a last line that has no newline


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
    return "".join(l if l.endswith("\n") else l + NO_EOL for l in out)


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


def unified(before, after, line_ops, context=3):
    """The plain unified diff of two texts, given a structured result's
    "line_ops": what a renderer shows when its budget is spent after the engine's
    work. It only lays the lines out, so it costs a pass over the text."""
    return _unified(_lines(before), _lines(after), line_ops, context)


def _line_sim(old, new, budget):
    """Character-level difflib ratio of two lines, each already stripped of its
    indentation: a line is stripped once (see _hunks), not for each line it is
    weighed against."""
    return _ratio(old, new, budget, max(len(old), len(new)) > _MAX_CHARS)


def _line_words(old, new, budget):
    """Changed character ranges for a paired old/new line, or (None, None)
    when the lines share too little for word highlights to help, or a line is
    longer than _MAX_CHARS."""
    if max(len(old), len(new)) > _MAX_CHARS:
        return None, None
    tokens = _word_diff(old, new, budget)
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


def code_diff(before, after, context=3, max_changed=MAX_CHANGED_LINES, budget=None):
    """Line diff of two texts with line numbers and intra-line word ranges.

    budget is the file's Budget (a new one of MAX_WORK when not given), charged
    for the work before it is done.

    Returns a dict:
      too_large  True when removed + added lines exceed max_changed, or the
                 budget can't pay for a step; then hunks is [] and unified
                 holds a plain unified diff, whose middle is one coarse
                 replace when the budget ran out while the lines were matched
      unified    the plain unified diff (only when too_large)
      added, removed   line counts
      line_ops   the lines' opcodes, for unified() (not when too_large)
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
    budget = budget or Budget()
    a, b = _lines(before), _lines(after)
    opcodes, coarse = _opcodes(a, b, budget, max_changed)
    if not coarse and _changes(opcodes) <= max_changed:
        try:
            return _hunks(a, b, opcodes, context, budget)
        except Spent:
            pass
    return _too_large(a, b, opcodes, context)


def _hunks(a, b, opcodes, context, budget):
    """code_diff's structured result for line lists a and b and their opcodes;
    its lines, pairing them and their word diffs are charged to budget."""
    added = sum(j2 - j1 for tag, i1, i2, j1, j2 in opcodes if tag in ("insert", "replace"))
    removed = sum(i2 - i1 for tag, i1, i2, j1, j2 in opcodes if tag in ("delete", "replace"))
    result = {"too_large": False, "added": added, "removed": removed, "hunks": [],
              "hidden_after": 0, "line_ops": opcodes}

    def line(tag, old, new, text, words=None):
        return {"tag": tag, "old": old, "new": new, "text": text[:-1] if text.endswith("\n") else text,
                "words": words, "noeol": not text.endswith("\n")}

    shown_to = 0  # old-side index after the last hunk
    for group in _Opcodes(opcodes).get_grouped_opcodes(context):
        i1, i2, j1, j2 = group[0][1], group[-1][2], group[0][3], group[-1][4]
        budget.charge(_ROW * (i2 - i1 + j2 - j1))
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
            budget.charge(_STRIP * sum(len(l["text"]) for l in olds + news))
            seen = {}
            so = _shared(budget, [o["text"].strip() for o in olds], seen)
            sn = _shared(budget, [n["text"].strip() for n in news], seen)
            runs = _Matcher(so, sn, budget).get_opcodes()
            for ptag, p1, p2, q1, q2 in runs:
                pairs = []
                if ptag == "equal":
                    pairs = [(k, k) for k in range(p2 - p1)]
                elif ptag == "replace" and (p2 - p1) * (q2 - q1) <= _MAX_LINE_PAIRS:
                    ro, rn = so[p1:p2], sn[q1:q2]
                    pairs = [(x, y) for x, y, _ in _pair_in_order(
                        len(ro), len(rn), lambda x, y: _line_sim(ro[x], rn[y], budget), budget)]
                for x, y in pairs:
                    o, n = olds[p1 + x], news[q1 + y]
                    o["words"], n["words"] = _line_words(o["text"], n["text"], budget)
            out.extend(olds)
            out.extend(news)
        result["hunks"].append(hunk)
        shown_to = i2
    result["hidden_after"] = len(a) - shown_to
    return result


# ─── markdown ─────────────────────────────────────────────────────────────────

def _content(block):
    return block["cells"] if block["type"] == "table_row" else [block["content"]]


def _block_words(sa, sb, budget):
    """Word diffs of two blocks' strings, paired by position (a missing one is
    ""). A pair with a string longer than _MAX_CHARS is one whole replace."""
    budget.charge(_ROW * max(len(sa), len(sb)))
    out = []
    for k in range(max(len(sa), len(sb))):
        x, y = sa[k] if k < len(sa) else "", sb[k] if k < len(sb) else ""
        if x == y:
            out.append([("equal", x)] if x else [])
        elif max(len(x), len(y)) <= _MAX_CHARS:
            out.append(_word_diff(x, y, budget))
        else:
            out.append([(t, v) for t, v in (("del", x), ("ins", y)) if v])
    return out


def diff_markdown(before, after, max_changed=MAX_CHANGED_LINES, shown=None, budget=None):
    """Parse, align and word-diff two markdown texts in one call.

    budget is the file's Budget (a new one of MAX_WORK when not given), charged
    for the work before it is done.

    Returns {"too_large", "before": blocks, "after": blocks, "ops": ops,
    "line_ops": the lines' opcodes, for unified()} where blocks come from
    parse_blocks and ops from align. Every replace and every edited move
    (score < 1) also carries:
      words  for a text block, a list of word diffs (word_diff's form), one
             per string that shown(block) gives, compared by position: by
             default a table row's cells, or any other block's content. A
             renderer passes shown to compare the text a reader sees. A
             string longer than _MAX_CHARS is one whole replace (a "del" and
             an "ins")
      code   code_diff's structured result for the block's content, for
             fence and frontmatter blocks
    When more than max_changed lines changed, or the budget can't pay for a
    step (shown's own charges included), the result is instead
      {"too_large": True, "before": [], "after": [], "ops": [], "unified": str}
    where unified is a plain unified diff with 3 lines of context, laid out
    as in code_diff's fallback: of the lines as matched, or with one coarse
    replace in the middle when the budget ran out while they were matched.
    Unlike code_diff's, it has no added or removed counts: the plan.json entry
    already carries them.
    """
    shown = shown or _content
    budget = budget or Budget()
    la, lb = _lines(before), _lines(after)
    opcodes, coarse = _opcodes(la, lb, budget, max_changed)
    if not coarse and _changes(opcodes) <= max_changed:
        try:
            ba, bb = parse_blocks(before, budget), parse_blocks(after, budget)
            ops = align(ba, bb, budget)
            for op in ops:
                if op["op"] == "replace" or (op["op"] == "move" and op["score"] < 1.0):
                    x, y = ba[op["a"]], bb[op["b"]]
                    if x["type"] in ("fence", "frontmatter"):  # content keeps its line endings
                        ca, cb = _lines(x["content"]), _lines(y["content"])
                        inner, coarse = _opcodes(ca, cb, budget)
                        if coarse:
                            raise Spent()
                        op["code"] = _hunks(ca, cb, inner, 3, budget)
                    else:
                        op["words"] = _block_words(shown(x), shown(y), budget)
            return {"too_large": False, "before": ba, "after": bb, "ops": ops, "line_ops": opcodes}
        except Spent:
            pass
    return {"too_large": True, "before": [], "after": [], "ops": [],
            "unified": _unified(la, lb, opcodes, 3)}
