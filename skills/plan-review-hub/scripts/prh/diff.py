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


def _frontmatter_span(md):
    """Return (yaml_lines, body, n_lines) when md opens with frontmatter."""
    text = md[1:] if md.startswith("﻿") else md
    if not (text.startswith("---\n") or text.startswith("---\r\n") or text.rstrip("\r\n") == "---"):
        return None
    lines = text.split("\n")
    for i in range(1, len(lines)):
        if lines[i].rstrip("\r") in ("---", "..."):
            body = "\n".join(lines[i + 1:])
            return [l.rstrip("\r") for l in lines[1:i]], body, i + 1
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
               space, a fence's inner code, the frontmatter's inner YAML
    and per type:
      heading    level (1-6)
      list_item  indent (columns, tabs = 4), ordered (bool), start (int for
                 ordered items, else None), marker ("-", "1." ...)
      table_row  cells (list of str), separator (True for |---|---| rows);
                 only rows that start with "|" count as table rows
      fence      lang ("" when none), fence (the opening run, e.g. "```"),
                 closed (False when the file ends inside the fence)
      frontmatter pairs (from parse_frontmatter)

    Blank lines separate blocks and are not blocks themselves. Lines that wrap
    a paragraph, list item or quote join that block. A list item's
    continuation lines must not open another block. Nested items are separate
    blocks with a larger indent. Never raises.
    """
    lines = md.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    lines = [l.rstrip("\r") for l in lines]
    blocks = []
    i = 0
    span = _frontmatter_span(md)
    if span is not None:
        fm_lines, _, n = span
        pairs, _ = parse_frontmatter(md)
        blocks.append(_block("frontmatter", lines[:n], 1, "\n".join(fm_lines), pairs=pairs))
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
            body = lines[i + 1:j]
            end = j + 1 if closed else j
            blocks.append(_block("fence", lines[i:end], i + 1, "\n".join(body),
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
            sep = bool(_TABLE_SEP.match(line)) and "-" in line
            blocks.append(_block("table_row", [line], i + 1, line.strip(),
                                 cells=_table_cells(line), separator=sep))
            i += 1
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


def _key(b):
    """Identity of a block for exact matching. Whitespace is normalised, and
    an ordered item's number is ignored so renumbering is not a change."""
    t = b["type"]
    if t == "heading":
        extra = b["level"]
    elif t == "list_item":
        extra = (b["indent"], b["ordered"])
    elif t == "fence":
        return (t, b["lang"], b["content"])
    elif t == "frontmatter":
        return (t, b["content"])
    else:
        extra = None
    return (t, extra, " ".join(b["content"].split()))


def _words(b):
    w = b.get("_w")
    if w is None:
        w = b["_w"] = [t for t in _tokens(b["content"]) if not t.isspace()]
    return w


def _similarity(a, b):
    """Word-level difflib ratio of two blocks, 0.0 for different types."""
    if a["type"] != b["type"]:
        return 0.0
    if a["type"] in ("hr", "frontmatter"):
        return 1.0
    if a["type"] == "table_row" and a.get("separator") != b.get("separator"):
        return 0.0
    wa, wb = _words(a), _words(b)
    if not wa and not wb:
        return 1.0
    sm = difflib.SequenceMatcher(None, wa, wb, autojunk=False)
    if sm.real_quick_ratio() < SIMILARITY or sm.quick_ratio() < SIMILARITY:
        return 0.0
    return sm.ratio()


def _movable(b):
    return b["type"] not in ("hr", "frontmatter") and not b.get("separator") and _words(b)


def _pair_region(a_idx, b_idx, before, after):
    """Best order-preserving pairing of similar blocks in one changed region.

    A small DP over the region maximises the summed similarity of pairs at or
    above SIMILARITY, so pairs never cross (crossings are moves, handled
    elsewhere). Returns [(i, j, score)] in order.
    """
    n, m = len(a_idx), len(b_idx)
    if not n or not m or n * m > _MAX_PAIRS:
        return []
    sim = [[_similarity(before[a_idx[x]], after[b_idx[y]]) for y in range(m)] for x in range(n)]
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
            pairs.append((a_idx[x], b_idx[y], s))
            x += 1
            y += 1
        elif best[x][y] == best[x + 1][y]:
            x += 1
        else:
            y += 1
    return pairs


def align(before_blocks, after_blocks):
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

    Ops come in after order; deletes sit where the removed block used to be.
    Matching runs in three passes: exact LCS (difflib, no autojunk); exact
    twins left over across regions become moves; then within each changed
    region similar blocks pair up in order as replaces (so one edited bullet
    in a list is one replace and its neighbours stay equal); finally similar
    blocks left across regions become moves.
    """
    keys_a = [_key(b) for b in before_blocks]
    keys_b = [_key(b) for b in after_blocks]
    sm = difflib.SequenceMatcher(None, keys_a, keys_b, autojunk=False)
    regions = [(i1, i2, j1, j2) for tag, i1, i2, j1, j2 in sm.get_opcodes() if tag != "equal"]
    opcodes = sm.get_opcodes()

    left_a = [i for r in regions for i in range(r[0], r[1])]
    left_b = [j for r in regions for j in range(r[2], r[3])]
    moved_to = {}   # b index -> (a index, score)
    used_a = set()

    # Pass 1: exact twins anywhere among the leftovers are moves.
    by_key = {}
    for i in left_a:
        if _movable(before_blocks[i]):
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
        for i, j, s in _pair_region(ra, rb, before_blocks, after_blocks):
            replaced[i] = (j, s)
    used_a.update(replaced)
    used_b.update(j for j, _ in replaced.values())

    # Pass 3: similar blocks across regions are moved and edited.
    rest_a = [i for i in left_a if i not in used_a and _movable(before_blocks[i])]
    rest_b = [j for j in left_b if j not in used_b and _movable(after_blocks[j])]
    if rest_a and rest_b and len(rest_a) * len(rest_b) <= _MAX_PAIRS:
        cands = []
        for i in rest_a:
            for j in rest_b:
                s = _similarity(before_blocks[i], after_blocks[j])
                if s >= SIMILARITY:
                    cands.append((-s, i, j))
        cands.sort()
        for neg, i, j in cands:
            if i not in used_a and j not in used_b:
                moved_to[j] = (i, -neg)
                used_a.add(i)
                used_b.add(j)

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
                ops.append({"op": "replace", "a": pi, "b": j, "score": round(replaced[pi][1], 4)})
            elif j in moved_to:
                src, s = moved_to[j]
                ops.append({"op": "move", "a": src, "b": j, "score": round(s, 4)})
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
    ta, tb = _tokens(a), _tokens(b)
    sm = difflib.SequenceMatcher(None, ta, tb, autojunk=False)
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


def _changed_lines(sm):
    return sum(max(i2 - i1, 0) + max(j2 - j1, 0)
               for tag, i1, i2, j1, j2 in sm.get_opcodes() if tag != "equal")


def _unified(a, b, context, name_a, name_b):
    """difflib.unified_diff text; a last line without a newline gets git's
    "\\ No newline at end of file" marker instead of running into the next."""
    out = []
    for l in difflib.unified_diff(a, b, name_a, name_b, n=context):
        out.append(l if l.endswith("\n") else l + "\n\\ No newline at end of file\n")
    return "".join(out)


def _line_words(old, new):
    """Changed character ranges for a paired old/new line, or (None, None)
    when the lines share too little for word highlights to help."""
    tokens = word_diff(old, new)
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
      too_large  True when removed + added lines exceed max_changed; then
                 hunks is [] and unified holds difflib.unified_diff text
      unified    the plain unified diff (only when too_large)
      added, removed   line counts
      hunks      list of hunks, the same grouping difflib.unified_diff(n=context)
                 produces, each:
          header        "@@ -a,b +c,d @@" exactly as difflib writes it
          old_start, old_count, new_start, new_count (1-based starts)
          hidden_before lines of unchanged context collapsed above this hunk
                        (since the file start or the previous hunk)
          lines         [{"tag": " " | "-" | "+", "old": n | None,
                          "new": n | None, "text": str, "words": [[s, e], ...]
                          | None, "noeol": bool}]
                        text has no line ending; words are changed character
                        ranges for a removed line paired with an added line
                        (pairs keep order within one changed run, and
                        lines equal apart from indentation pair first); noeol
                        marks a last line without a trailing newline
      hidden_after  unchanged lines collapsed after the last hunk (the whole
                    file when nothing changed)
    """
    a = before.splitlines(True)
    b = after.splitlines(True)
    sm = difflib.SequenceMatcher(None, a, b, autojunk=False)
    added = sum(j2 - j1 for tag, i1, i2, j1, j2 in sm.get_opcodes() if tag in ("insert", "replace"))
    removed = sum(i2 - i1 for tag, i1, i2, j1, j2 in sm.get_opcodes() if tag in ("delete", "replace"))
    result = {"too_large": False, "added": added, "removed": removed, "hunks": [],
              "hidden_after": 0}
    if added + removed > max_changed:
        result.update(too_large=True, unified=_unified(a, b, context, "before", "after"))
        return result

    def line(tag, old, new, text, words=None):
        return {"tag": tag, "old": old, "new": new, "text": text.rstrip("\r\n"),
                "words": words, "noeol": not text.endswith("\n")}

    shown_to = 0  # old-side index after the last hunk
    for group in sm.get_grouped_opcodes(context):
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
            # Pair removed and added lines in order, matching on stripped text
            # first so a re-indented block pairs line for line.
            pm = difflib.SequenceMatcher(None, [o["text"].strip() for o in olds],
                                         [n["text"].strip() for n in news], autojunk=False)
            for ptag, p1, p2, q1, q2 in pm.get_opcodes():
                if ptag in ("equal", "replace"):
                    for o, n in zip(olds[p1:p2], news[q1:q2]):
                        o["words"], n["words"] = _line_words(o["text"], n["text"])
            out.extend(olds)
            out.extend(news)
        result["hunks"].append(hunk)
        shown_to = i2
    result["hidden_after"] = len(a) - shown_to
    return result


# ─── markdown ─────────────────────────────────────────────────────────────────

def diff_markdown(before, after, max_changed=MAX_CHANGED_LINES):
    """Parse, align and word-diff two markdown texts in one call.

    Returns {"too_large", "before": blocks, "after": blocks, "ops": ops}
    where blocks come from parse_blocks and ops from align. Every replace
    and every edited move (score < 1) also carries:
      words  word_diff(a.content, b.content), for text blocks
      code   code_diff(a.content, b.content), for fence and frontmatter blocks
    When more than max_changed lines changed, too_large is True, blocks and
    ops are empty, and "unified" holds a plain unified diff instead.
    """
    la, lb = before.splitlines(True), after.splitlines(True)
    sm = difflib.SequenceMatcher(None, la, lb, autojunk=False)
    if _changed_lines(sm) > max_changed:
        return {"too_large": True, "before": [], "after": [], "ops": [],
                "unified": _unified(la, lb, 3, "before", "after")}
    ba, bb = parse_blocks(before), parse_blocks(after)
    ops = align(ba, bb)
    for op in ops:
        if op["op"] == "replace" or (op["op"] == "move" and op["score"] < 1.0):
            x, y = ba[op["a"]], bb[op["b"]]
            if x["type"] in ("fence", "frontmatter"):
                op["code"] = code_diff(x["content"], y["content"])
            else:
                op["words"] = word_diff(x["content"], y["content"])
    for blk in ba + bb:
        blk.pop("_w", None)
    return {"too_large": False, "before": ba, "after": bb, "ops": ops}
