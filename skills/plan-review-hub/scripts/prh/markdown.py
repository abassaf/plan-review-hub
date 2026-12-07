"""Markdown to HTML, the inline HTML and SVG sanitisers, and the contained file lookups they rely on."""
import collections
import functools
import hashlib
import html
import html.entities
import html.parser
import os
import re
import unicodedata
import xml.etree.ElementTree as ET

from .config import CFG, _abs, read_text


# ─── markdown renderer ─────────────────────────────────────────────────────────

def _allowed_link(url):
    """True for a link with no scheme (a relative path or #fragment) or an http:,
    https: or mailto: one. The scheme is read case-insensitively, ignoring any
    whitespace and control characters in it, as a browser does at least."""
    m = re.match(r"([a-z][a-z0-9+.-]*):", re.sub(r"[\x00-\x20\x7f-\x9f\s]", "", url), re.I)
    return not m or m.group(1).lower() in ("http", "https", "mailto")


_MD_IMAGE = re.compile(r"!\[([^\]]*)\]\(([^)\0]*)\)")
_MD_LINK = re.compile(r"\[([^\]]+)\]\(([^)\0]+)\)")
_MD_CODE = re.compile(r"`([^`]+)`")
_MD_BOLD = re.compile(r"\*\*([^*]+)\*\*")
# italics: a single * pair, not part of a ** run, wrapping non-space text
_MD_ITALIC = re.compile(r"(?<!\*)\*(?!\*)(?=\S)([^*\n]+?)(?<=\S)\*(?!\*)")
_MD_ABSOLUTE = re.compile(r"\[([^\]]+)\]\((https?://[^)\0]+)\)")
_MD_RELATIVE = re.compile(r"\[([^\]]+)\]\(((?!https?://)[^)\0]+)\)")
_MD_ANY_LINK = re.compile(r"\[([^\]]+)\]\([^)]+\)")
_HELD = re.compile(r"\0(\d+)\0")  # a held item's placeholder


def inline_md(s, links=True):
    """Render inline markdown (bold, italic, code, links) to HTML. Escapes HTML first.
    Pass links=False to collapse [text](url) to just the text — use inside <a> containers
    to avoid invalid nested anchors."""
    s = html.escape(s.replace("\0", ""))
    if "[" not in s and "`" not in s and "*" not in s:
        return s  # nothing any rule below can match: most lines of prose

    # markdown images ![alt](src) — src restricted to safe schemes (root-relative,
    # http(s), or data:image). A rejected one stays literal text, never a link.
    # Both are held aside so later rules cannot add markup to alt or src, or turn
    # a rejected image into a link.
    held, raw = [], []  # raw: each held item as written

    def hold(m):
        alt, src = m.group(1), m.group(2)
        raw.append(m.group(0))
        if re.fullmatch(r"(?:/|https?://|data:image/)[^\s]+", src):
            held.append(f'<img class="md-img" src="{src}" alt="{alt}" loading="lazy">')
        else:
            held.append(m.group(0))
        return f"\0{len(held) - 1}\0"

    s = _MD_IMAGE.sub(hold, s)

    # a link to any other scheme (javascript:, data:, file:...) stays literal text,
    # its label included, held aside before a rule could add markup to the label
    def hold_link(m):
        if _allowed_link(m.group(2)):
            return m.group(0)
        raw.append(_HELD.sub(lambda r: raw[int(r.group(1))], m.group(0)))
        held.append(raw[-1])
        return f"\0{len(held) - 1}\0"

    s = _MD_LINK.sub(hold_link, s)
    s = _MD_CODE.sub(r"<code>\1</code>", s)
    s = _MD_BOLD.sub(r"<strong>\1</strong>", s)
    s = _MD_ITALIC.sub(r"<em>\1</em>", s)
    # markdown links [text](url)
    if links:
        # Each anchor is held aside as it is made, so a later scan cannot read a new
        # link out of one and the text beside it. Its destination is checked here
        # too, the last gate before an href is written.
        def anchor(attrs):
            def emit(m):
                if not _allowed_link(m.group(2)):
                    return m.group(0)
                raw.append(m.group(0))
                held.append(_HELD.sub(lambda r: held[int(r.group(1))],
                                      f'<a href="{m.group(2)}"{attrs}>{m.group(1)}</a>'))
                return f"\0{len(held) - 1}\0"
            return emit

        # absolute http/https links — open in a new tab
        s = _MD_ABSOLUTE.sub(anchor(' target="_blank" rel="noopener"'), s)
        # relative and mailto: links, open in the same tab
        s = _MD_RELATIVE.sub(anchor(""), s)
    else:
        # collapse any [text](url) — absolute or relative — to just the link text
        s = _MD_ANY_LINK.sub(r"\1", s)
    return _HELD.sub(lambda m: held[int(m.group(1))], s)


# ─── inline HTML sanitiser ─────────────────────────────────────────────────────
# A plan's headline and an audit's why are HTML from whoever wrote the plan, and
# that may be an untrusted branch, issue or brief. They are rebuilt from an
# allowlist: these tags, no attribute but a checked href on <a>, and the text.

_HTML_TAGS = frozenset("p br strong b em i code ul ol li a".split())
# never shown, so dropped with everything inside them, not just the tag
_HTML_DROP = frozenset("script style template iframe object noscript textarea title svg math "
                       "xmp noembed noframes plaintext select".split())
# a browser closes an open <p> before these, and would then read the </p> after
# them as a new, empty paragraph
_HTML_CLOSES_P = frozenset("p ul ol li".split())
# a character reference, as html.unescape finds one
_CHARREF = re.compile(r"&(#[0-9]+;?|#[xX][0-9a-fA-F]+;?|[^\t\n\f <&#;]{1,32};?)")
# the parser's own start-tag patterns, to read an href as it read the tag. They are
# not documented, so a Python without them leaves each link its text and no href
_TAGFIND, _ATTRFIND = (getattr(html.parser, n, None) for n in ("tagfind_tolerant", "attrfind_tolerant"))


def _attr_charref(m):
    """A reference in an attribute value decoded as a browser decodes it. A legacy
    name with no ";" (the longest that fits, as in &copy) decodes only when no "=",
    ASCII letter or digit follows it, so &copy=1 in a link stays as written."""
    name = m.group(1)
    if name[0] == "#":
        return _charref_number(name)
    if name in html.entities.html5:
        return html.unescape(m.group(0))
    for n in range(len(name) - 1, 1, -1):
        if name[:n] in html.entities.html5:
            after = name[n]
            return (m.group(0) if after == "=" or (after.isascii() and after.isalnum())
                    else html.entities.html5[name[:n]] + name[n:])
    return m.group(0)


def _charref_number(ref):
    """A numeric reference ("#65;", "#x41") as a browser decodes it: 0, a surrogate
    or past U+10FFFF is U+FFFD, the C1 range maps as windows-1252 where that has a
    character, and any other number is kept, the controls and noncharacters
    html.unescape drops too."""
    hexa = ref[1] in "xX"
    digits = ref[1 + hexa:].rstrip(";").lstrip("0")
    n = int(digits or "0", 16 if hexa else 10) if len(digits) < 9 else 0x110000  # never int()'s digit limit
    if n == 0 or n > 0x10FFFF or 0xD800 <= n <= 0xDFFF:
        return "�"
    if 0x80 <= n <= 0x9F:
        try:
            return bytes([n]).decode("cp1252")
        except UnicodeDecodeError:
            pass  # 81, 8D, 8F, 90 and 9D stay as they are
    return chr(n)


class _InlineHtml(html.parser.HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)  # references in text are decoded once
        # open: the allowed elements still open; skip: the dropped ones being skipped.
        # count says how many of each tag either holds, so no check scans them.
        self.out, self.open, self.skip, self.count = [], [], [], collections.Counter()

    def _pop_to(self, stack, tag):
        """Pop stack down to the last tag (all of it for None), closing what it held
        if it is the open stack."""
        while stack:
            last = stack.pop()
            self.count[last] -= 1
            if stack is self.open:
                self.out.append(f"</{last}>")
            if last == tag:
                return

    def _raw_href(self):
        """The first href in this start tag as written, found with the running
        parser's own patterns, or None. The parser's decoded value is not used:
        before Python 3.14 it decodes &copy=1 in an attribute, where a browser does not."""
        if _TAGFIND is None or _ATTRFIND is None:
            return None
        text = self.get_starttag_text()
        k = _TAGFIND.match(text, 1).end()
        while k < len(text):
            m = _ATTRFIND.match(text, k)
            if not m:
                return None
            name, rest, value = m.group(1, 2, 3)
            if name.lower() == "href":
                if not rest:
                    return None
                return value[1:-1] if value[:1] in ("'", '"') and value[:1] == value[-1:] else value
            k = m.end()
        return None

    def handle_starttag(self, tag, attrs):
        if self.skip or tag in _HTML_DROP:
            if tag in _HTML_DROP:
                self.skip.append(tag)
                self.count[tag] += 1
            return
        if tag not in _HTML_TAGS or (tag == "a" and self.count["a"]):
            return  # the tag goes, its text stays
        if tag in _HTML_CLOSES_P and self.count["p"]:
            self._pop_to(self.open, "p")
        if tag == "br":
            self.out.append("<br>")
            return
        href = self._raw_href() if tag == "a" else None
        if href is not None:  # what a browser reads, checked and then written out again
            href = _CHARREF.sub(_attr_charref, href)
        self.out.append(f'<a href="{html.escape(href)}">' if href is not None and _allowed_link(href)
                        else f"<{tag}>")
        self.open.append(tag)
        self.count[tag] += 1

    def handle_endtag(self, tag):
        if tag in _HTML_DROP:
            if self.count[tag]:
                self._pop_to(self.skip, tag)
        elif self.count[tag] and not self.skip:
            self._pop_to(self.open, tag)

    def handle_data(self, data):
        if not self.skip:
            self.out.append(html.escape(data, quote=False))


def sanitise_html(source):
    """Well-formed inline HTML from source, keeping only allowlisted tags. Comments,
    doctypes and processing instructions are dropped, and text is escaped again."""
    parser = _InlineHtml()
    try:
        parser.feed(str(source))
        parser.close()
    # how 3.9 to 3.12 reject a bad <![ section, and how int() refuses a reference
    # with more digits than Python 3.11 and later convert: show it all as text
    except (AssertionError, NotImplementedError, ValueError):
        return html.escape(str(source), quote=False)
    parser._pop_to(parser.open, None)
    return "".join(parser.out)


def _within(root, real):
    """True when the resolved path real is the resolved folder root, or inside it.
    A link may spell root's folders another way where the volume does not tell the
    spellings apart (case, or composed and decomposed accents, as macOS by default),
    so when the text does not match, real's folders are compared with root by identity."""
    try:
        if os.path.commonpath([root, real]) == root:
            return True
    except ValueError:  # on Windows, another drive: outside
        return False
    try:
        top = os.stat(root)
    except OSError:
        return False
    if not top.st_ino:  # a filesystem that gives no identity to compare
        return False
    while True:
        try:
            if os.path.samestat(os.stat(real), top):
                return True
        except OSError:
            pass
        parent = os.path.dirname(real)
        if parent == real:
            return False
        real = parent


def contained_file(root, rel):
    """Realpath of the file rel (already URL-decoded once) under the resolved
    directory root, or None if rel is unsafe, missing, or resolves outside it."""
    if (not rel or rel.startswith("/") or "\\" in rel or "\0" in rel
            or ".." in rel.split("/")):
        return None
    full = os.path.realpath(os.path.join(root, rel))
    if not _within(root, full) or not os.path.isfile(full):
        return None
    return full


def hub_asset_file(rel):
    """File under <plansDir>/../assets, or None. The assets directory itself must
    not be a symlink to somewhere else."""
    root = os.path.join(os.path.realpath(os.path.dirname((_abs(CFG["plansDir"]).rstrip(os.sep) or os.sep))), "assets")
    if os.path.realpath(root) != root:
        return None
    return contained_file(root, rel)


_SVG_NS = "{http://www.w3.org/2000/svg}"
_XLINK_HREF = "{http://www.w3.org/1999/xlink}href"


_SVG_ELEMENTS = frozenset(
    "svg g path rect circle ellipse line polyline polygon text tspan title desc defs "
    "linearGradient radialGradient stop clipPath mask marker symbol use pattern".split())


# geometry and presentation only: no on*, class, or anything that loads a resource
_SVG_ATTRS = frozenset(
    "id version viewBox preserveAspectRatio width height x y x1 y1 x2 y2 cx cy r rx ry "
    "fx fy fr d points dx dy rotate textLength lengthAdjust pathLength transform "
    "gradientUnits gradientTransform spreadMethod offset patternUnits patternContentUnits "
    "patternTransform clipPathUnits maskUnits maskContentUnits markerUnits markerWidth "
    "markerHeight refX refY orient role aria-label aria-labelledby aria-describedby "
    "aria-hidden style color fill fill-opacity fill-rule stroke stroke-width "
    "stroke-linecap stroke-linejoin stroke-miterlimit stroke-dasharray stroke-dashoffset "
    "stroke-opacity opacity stop-color stop-opacity clip-path clip-rule mask mask-type "
    "marker-start marker-mid marker-end font-family font-size font-style font-weight "
    "font-variant letter-spacing word-spacing text-anchor text-decoration "
    "dominant-baseline alignment-baseline baseline-shift vector-effect shape-rendering "
    "text-rendering paint-order visibility display overflow".split())


# inline style: presentation properties only, nothing that positions, sizes or layers
_SVG_STYLE_PROPS = frozenset(
    "color fill fill-opacity fill-rule stroke stroke-width stroke-linecap stroke-linejoin "
    "stroke-miterlimit stroke-dasharray stroke-dashoffset stroke-opacity opacity stop-color "
    "stop-opacity clip-path clip-rule mask marker-start marker-mid marker-end font-family "
    "font-size font-style font-weight font-variant letter-spacing word-spacing text-anchor "
    "text-decoration dominant-baseline alignment-baseline baseline-shift vector-effect "
    "shape-rendering text-rendering paint-order visibility".split())


_CSS_LOCAL_URL = re.compile(r"""url\(\s*(["']?)#([\w.:-]+)\1\s*\)""", re.I)
_CSS_UNSAFE = re.compile(r"url\(|src\(|image\(|image-set\(|expression|@import|\\", re.I)


class _SvgNeedsImg(Exception):
    """The SVG relies on something the allowlist would strip; show it as <img>."""


def _svg_name(tag):
    """Local name of an SVG (or un-namespaced) element, else None."""
    if tag.startswith(_SVG_NS):
        tag = tag[len(_SVG_NS):]
    return tag if tag in _SVG_ELEMENTS else None


def _clean_svg_element(el, name, ids, prefix):
    """Copy of el holding only allowlisted attributes and descendants. ids are
    prefixed so they cannot clash with (and clobber) the hub page's own ids, and
    references to ids outside this SVG are dropped."""
    out = ET.Element(name)
    for key, value in el.attrib.items():
        if key in ("href", _XLINK_HREF):
            m = re.fullmatch(r"#([\w.:-]+)", value)
            if m and m.group(1) in ids:
                out.set("href", "#" + prefix + m.group(1))
            continue
        if key not in _SVG_ATTRS or _CSS_UNSAFE.search(_CSS_LOCAL_URL.sub(" ", value)):
            continue
        if key == "id":
            value = prefix + value
        elif key in ("aria-labelledby", "aria-describedby"):
            value = " ".join(prefix + t for t in value.split() if t in ids)
        else:
            if key == "style" and any(
                    d.strip() and d.split(":", 1)[0].strip().lower() not in _SVG_STYLE_PROPS
                    for d in value.split(";")):
                raise _SvgNeedsImg()
            if any(m.group(2) not in ids for m in _CSS_LOCAL_URL.finditer(value)):
                continue
            value = _CSS_LOCAL_URL.sub(lambda m: "url(#" + prefix + m.group(2) + ")", value)
        if value:
            out.set(key, value)
    out.text = el.text
    last = None
    for child in el:
        child_name = _svg_name(child.tag)
        # <title>/<desc> are HTML integration points once inlined: text only
        if child_name and name not in ("title", "desc"):
            last = _clean_svg_element(child, child_name, ids, prefix)
            last.tail = child.tail
            out.append(last)
        elif child.tail:  # drop the element and its subtree, keep the text after it
            if last is None:
                out.text = (out.text or "") + child.tail
            else:
                last.tail = (last.tail or "") + child.tail
    return out


def sanitise_svg(source):
    """Rebuild SVG markup from an allowlist. Returns '' if it cannot be trusted:
    declares a DTD or entities, does not parse, or its root is not <svg>. Also
    returns '' for SVG styled with <style>, class or non-presentation inline CSS,
    which the allowlist would strip; the caller then shows it as an <img>, which
    keeps its look."""
    if re.search(r"<!(DOCTYPE|ENTITY)", source, re.I):
        return ""
    try:
        root = ET.fromstring(source)
        if _svg_name(root.tag) != "svg":
            return ""
        if any(el.tag.rsplit("}", 1)[-1] == "style" or "class" in el.attrib
               for el in root.iter()):
            return ""
        ids = {el.get("id") for el in root.iter() if el.get("id")}
        prefix = "svg" + hashlib.sha1(source.encode("utf-8")).hexdigest()[:8] + "-"
        clean = _clean_svg_element(root, "svg", ids, prefix)
        clean.set("xmlns", _SVG_NS[1:-1])
        return ET.tostring(clean, encoding="unicode")
    except (ET.ParseError, ValueError, RecursionError, _SvgNeedsImg):
        return ""


def inline_svg_asset(name):
    """Sanitised markup of a .svg from the hub assets dir, for INLINE injection
    (so it inherits page CSS / theme via currentColor). Same containment as
    _serve_hub_asset. Returns '' if anything is off — never raw file content."""
    full = hub_asset_file(name)
    if not full or not full.lower().endswith(".svg"):
        return ""
    try:
        with open(full, encoding="utf-8-sig") as f:
            return sanitise_svg(f.read())
    except (OSError, UnicodeError):
        return ""


# ─── diff fences ───────────────────────────────────────────────────────────────

_HUNK = re.compile(r"@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@")  # closed, or it has no counts


def _diff_names(rows):
    """The numbers of a diff's lines that only name a file: those starting "--- " or
    "+++ " outside a hunk. A header's counts say how many lines are the hunk's, and
    a header without counts runs to the next "@@" or "diff " line."""
    old = new = 0  # lines the hunk has left
    names = []
    for k, row in enumerate(rows):
        if row.startswith("@@"):
            at = _HUNK.match(row)  # float: no limit on the digits; a count left out is 1
            old, new = (float(at[1] or 1), float(at[2] or 1)) if at else (float("inf"), float("inf"))
        elif row.startswith("diff "):
            old = new = 0
        elif old <= 0 and new <= 0:
            if row.startswith(("--- ", "+++ ")):
                names.append(str(k))
        elif row[:1] != "\\":  # "\ No newline at end of file" is no line of the hunk
            old -= row[:1] != "+"
            new -= row[:1] != "-"
    return " ".join(names)


_CHECKBOX = re.compile(r"^\[([xX ])\]\s*")
_HEADING_START = re.compile(r"^#{1,4}\s+")
_HEADING = re.compile(r"^(#{1,4})\s+(.+)$")
_BULLET = re.compile(r"^\s*[-*]\s+")
_OLIST = re.compile(r"^\s*\d+\.\s+")
_LIST_ITEM = re.compile(r"^(\s*)(?:[-*]|(\d+)\.)\s+(.*)$")  # indent, an ordered item's number, text
_TABLE_SEP = re.compile(r"^\s*\|[\s\|\-:]+\|\s*$")
_HR = re.compile(r"^\s*(-{3,}|\*{3,}|_{3,})\s*$")
_QUOTE_MARK = re.compile(r"^\s*>\s?")
_INLINE_SVG = re.compile(r"^!\[([^\]]*)\]\(/hub-assets/([\w.-]+\.svg)(?:\?[^)]*)?\)\s*$")


# ─── frontmatter ───────────────────────────────────────────────────────────────
# Only what a metadata card needs, not YAML: "key: value" scalars and simple lists.

_FM_KEY = re.compile(r"^(\w[\w .\t-]*):(?:[ \t]+(.*))?$")  # one class up to ":", so no backtracking
_FM_ITEM = re.compile(r"^[ \t]*-(?:[ \t]+(.*))?$")
# a plain string does not start with an indicator, nor hold ": " or " #", nor end with ":"
_FM_NOT_PLAIN = re.compile(r"""^[-?:,\[\]{}#&*!|>'"%@`]|:(?:\s|$)|\s#""")
_FENCE_OPEN = re.compile(r"\s*```| {0,3}~~~")  # "```" at any indent is a fence to this renderer
_FM_QUOTED = re.compile(r""""[^"\\]*(?:\\.[^"\\]*)*"|'[^']*(?:''[^']*)*'""")  # one string, nothing after it


def _fm_scalar(value):
    """The text of a value, or a list entry, that is clearly one string, quoted or plain,
    else None: YAML could read anything else as something more."""
    if _FM_QUOTED.fullmatch(value):
        return value[1:-1].replace("''", "'") if value[0] == "'" else re.sub(r'\\(["\\])', r"\1", value[1:-1])
    return None if _FM_NOT_PLAIN.search(value) else value


def _fm_pairs(lines):
    """[(key, text or [text, ...])] of a frontmatter block, or None if any of it
    is something else, or it holds no key."""
    pairs, keys, items = [], set(), None  # items: the list a "- " line belongs to
    for line in lines:
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        item = _FM_ITEM.match(line)
        if item and items is not None:
            items.append(_fm_scalar((item.group(1) or "").strip()))
            if items[-1] is None:
                return None
            continue
        m = _FM_KEY.match(line.rstrip())
        key = m.group(1).rstrip() if m else ""
        if not m or key.lower() in keys:
            return None
        keys.add(key.lower())
        raw, items = (m.group(2) or "").strip(), None
        if not raw:
            value = items = []
        elif raw[0] == "[" and raw[-1] == "]":
            # inside [ ] a plain string cannot hold brackets or braces either
            value = [None if v[0] not in "\"'" and set(v) & set("[]{}") else _fm_scalar(v)
                     for v in (v.strip() for v in raw[1:-1].split(",")) if v]
        else:
            value = _fm_scalar(raw)
        if value is None or (isinstance(value, list) and None in value):
            return None
        pairs.append((key, value))
    return pairs or None


def _frontmatter(block):
    """The lines between a document's opening and closing "---" as a metadata
    card: title and date first, tags as badges, any other key as a row. A block
    that is not understood is shown as written, in a code block."""
    pairs = _fm_pairs(block)
    if pairs is None:
        code = html.escape("\n".join(block))
        return f"<pre class='code-block'><code>{code}</code></pre>" if code.strip() else ""
    named = {key.lower(): value for key, value in pairs}
    text = lambda value: html.escape(", ".join(value) if isinstance(value, list) else value)
    parts = [f"<p class='fm-{key}'>{text(named[key])}</p>" for key in ("title", "date") if named.get(key)]
    tags = named.get("tags")
    if tags:
        tags = tags if isinstance(tags, list) else [tags]
        badges = " ".join(f"<span class='badge'>{html.escape(tag)}</span>" for tag in tags)
        parts.append(f"<p class='fm-tags'>{badges}</p>")
    rows = "".join(f"<dt>{html.escape(key)}</dt><dd>{text(value)}</dd>"
                   for key, value in pairs if key.lower() not in ("title", "date", "tags"))
    if rows:
        parts.append(f"<dl>{rows}</dl>")
    return f"<div class='fm'>{''.join(parts)}</div>" if parts else ""


def md_to_html(text, document=True):
    """
    Minimal Markdown → HTML.
    A "---" block at the very start of a document (document=False for text quoted
    inside one) is frontmatter, shown as a metadata card. As in Pandoc, the line
    after the opening "---" is not blank; without that, or a closing "---", it is
    a horizontal rule.
    Block-level: ATX headings (#–####), bullet lists (- / *) with wrapped
    continuation lines, blockquotes (>), fenced code blocks, and paragraphs.
    Soft-wrapped source lines within a block are reflowed into one element, so
    hard-wrapped Markdown renders as continuous prose instead of one <p> per
    source line.
    Inline: **bold**, *italic*, `code`.
    Checkboxes: [ ] → ☐  [x]/[X] → ☑  (rendered AFTER html.escape so the
    span is never escaped).
    """
    inline = inline_md

    def checkbox(rendered):  # html.escape has already run; inject the span safely
        return _CHECKBOX.sub(lambda mm: "<span class='chk chk-done'>&#9745;</span> " if mm.group(1) in "xX"
                             else "<span class='chk'>&#9744;</span> ", rendered)

    lines = text.splitlines()
    n = len(lines)
    out = []
    i = 0

    if document and n > 1 and lines[0].lstrip("\ufeff").rstrip() == "---" and lines[1].strip():
        # never across a fence: a "---" inside one is code
        end = next((k for k in range(1, n) if lines[k].rstrip() == "---" or _FENCE_OPEN.match(lines[k])), 0)
        if end and lines[end].rstrip() == "---":
            card = _frontmatter(lines[1:end])
            if card:
                out.append(card)
            i = end + 1

    is_heading = _HEADING_START.match
    is_bullet = _BULLET.match
    is_olist = _OLIST.match
    is_quote = lambda s: s.lstrip().startswith(">")
    is_fence = lambda s: s.lstrip().startswith("```")
    is_table_row = lambda s: s.strip().startswith("|") and s.strip().endswith("|")
    is_table_sep = lambda s: bool(_TABLE_SEP.match(s))
    is_hr = lambda s: bool(_HR.match(s))
    # GFM table support — see references/provider-notes.md (GitHub Copilot CLI section)

    def block_starts(raw_line):
        cs = raw_line.strip()
        return (is_bullet(raw_line) or is_olist(raw_line) or is_heading(cs)
                or is_quote(raw_line) or is_fence(raw_line) or is_table_row(raw_line)
                or is_hr(raw_line))

    while i < n:
        line = lines[i]
        stripped = line.strip()

        # blank line → block separator
        if not stripped:
            i += 1
            continue

        # fenced code block (verbatim until the closing fence)
        if is_fence(line):
            i += 1
            code = []
            while i < n and not is_fence(lines[i]):
                code.append(lines[i])
                i += 1
            i += 1  # consume the closing fence if present
            attrs = "class='code-block'"
            if line.strip().lstrip("`").lower().split()[:1] == ["diff"]:
                # hub.js colours its lines. The text stays as written, because notes are
                # anchored to it, so data-pad says how far in an indented fence's signs are
                pad = len(line) - len(line.lstrip())
                names = _diff_names(code if not pad else
                                    (row[min(pad, len(row) - len(row.lstrip(" \t"))):] for row in code))
                attrs = ("class='code-block diff'" + (f" data-names='{names}'" if names else "")
                         + (f" data-pad='{pad}'" if pad else ""))
            out.append(
                f"<pre {attrs}><code>" + html.escape("\n".join(code)) + "</code></pre>"
            )
            continue

        # heading (single line)
        m = _HEADING.match(stripped)
        if m:
            lvl = min(len(m.group(1)) + 2, 6)
            out.append(f"<h{lvl} class='md-h'>{inline(m.group(2))}</h{lvl}>")
            i += 1
            continue

        # blockquote: gather consecutive '>' lines, strip the marker, then render
        # the de-quoted content recursively so nested block structures (GFM
        # tables, lists, headings, fenced code) inside the quote are parsed
        # instead of being flattened into prose paragraphs. Plain prose still
        # reflows correctly because the recursive paragraph handler reflows
        # soft-wrapped lines the same way.
        if is_quote(line):
            q_lines = []
            while i < n and is_quote(lines[i]):
                q_lines.append(_QUOTE_MARK.sub("", lines[i]))
                i += 1
            inner = md_to_html("\n".join(q_lines), document=False)
            out.append(f"<blockquote class='md-quote'>{inner}</blockquote>")
            continue

        # bullet or ordered ("1. ") list: each item may wrap across continuation lines, a
        # bullet item may start with a checkbox, and an item indented two or more past the
        # one above it is that one's sub-item. Blank lines end the list unless an indented
        # item follows them.
        if is_bullet(line) or is_olist(line):
            # Notes are anchored to the page's text, so a list's stays what it was when every
            # list was flat: a newline after each item, and three where a blank line or the
            # other kind of item had ended one list and begun the next. Only tags nest.
            lists = []  # (indent, tag) of each open list, outermost first; each has an open <li>
            markup, last, blank = [], None, False
            while i < n:
                cur = lines[i]
                if not cur.strip():
                    j = i + 1
                    while j < n and not lines[j].strip():
                        j += 1
                    mm = _LIST_ITEM.match(lines[j]) if j < n else None
                    if not mm or len(mm.group(1).expandtabs(4)) < lists[0][0] + 2:
                        break
                    i, blank = j, True
                    continue
                mm = _LIST_ITEM.match(cur)
                if not mm:
                    break
                space, number, body = mm.groups()
                indent, tag = len(space.expandtabs(4)) if space else 0, "ol" if number else "ul"
                ends, opens = "", ""  # tags to close, and to open, before this item
                while len(lists) > 1 and indent < lists[-2][0] + 2:
                    ends += f"</li></{lists.pop()[1]}>"
                nested = bool(lists) and indent >= lists[-1][0] + 2
                if lists and not nested and lists[-1][1] == tag:
                    ends += "</li>"  # the next item of this list
                    lists[-1] = (indent, tag)  # which its sub-items are measured from
                else:
                    if lists and not nested:
                        ends += f"</li></{lists.pop()[1]}>"  # the other kind takes its place
                    # a browser counts from 2147483647 at most; int() refuses thousands of
                    # digits, so leading zeroes (of any script) go first
                    digits = number.lstrip("".join(c for c in set(number) if not int(c))) if number else ""
                    first = int(digits or 0) if number and len(digits) <= 10 else 1
                    start = f" start='{first}'" if first != 1 and first < 2 ** 31 else ""
                    opens = f"<{tag} class='md-{tag}'{start}>"
                    lists.append((indent, tag))
                gap = "\n" if last in (None, tag) and not blank else "\n\n\n"
                if last is None:
                    markup.append(opens + gap)
                elif ends and opens and gap != "\n":
                    # a change of kind at one level: byte for byte as between two flat lists
                    markup.append(f"{ends[:-5]}\n{ends[-5:]}\n{opens}\n")
                else:
                    markup.append(ends + gap + opens)
                last, blank = tag, False
                parts = [body.strip()]
                i += 1
                while i < n and lines[i].strip() and not block_starts(lines[i]):
                    parts.append(lines[i].strip())
                    i += 1
                text = inline(" ".join(parts))
                markup.append(f"<li>{text if number else checkbox(text)}")
            ends = "".join(f"</li></{tag}>" for _, tag in reversed(lists))
            out.append("".join(markup) + ends[:5] + "\n" + ends[5:])
            continue

        # horizontal rule: ---, ***, ___
        if is_hr(line):
            out.append("<hr class='md-hr'>")
            i += 1
            continue

        # GFM table: header row | separator row | data rows
        if is_table_row(line) and i + 1 < n and is_table_sep(lines[i + 1]):
            def split_row(r):
                return [c.strip() for c in r.strip().strip("|").split("|")]
            headers = split_row(lines[i])
            i += 2  # skip header + separator
            cells = []
            while i < n and is_table_row(lines[i]):
                cells.append(split_row(lines[i]))
                i += 1
            thead = "".join(f"<th>{inline(h)}</th>" for h in headers)
            tbody = "".join(
                "<tr>" + "".join(f"<td>{inline(c)}</td>" for c in row) + "</tr>"
                for row in cells
            )
            out.append(f"<table class='md-table'><thead><tr>{thead}</tr></thead><tbody>{tbody}</tbody></table>")
            continue

        # contained inline SVG: a standalone image line pointing at a hub-assets .svg
        # with an ?inline flag renders the SVG markup inline (so it inherits the page
        # theme via currentColor) instead of an escaped <img>. Assets-only, .svg-only.
        m_isvg = _INLINE_SVG.match(stripped)
        if m_isvg:
            svg = inline_svg_asset(m_isvg.group(2))
            if svg:
                out.append(f"<figure class='md-svg'>{svg}</figure>")
                i += 1
                continue
            # fall through to normal handling if the asset is missing/invalid

        # paragraph: reflow wrapped lines until a blank line or a new block. Its
        # first line is always taken, so one that only looks like the start of a
        # block (a pipe row with no table separator) cannot stall the loop.
        parts = [stripped]
        i += 1
        while i < n and lines[i].strip() and not block_starts(lines[i]):
            parts.append(lines[i].strip())
            i += 1
        out.append(f"<p>{inline(' '.join(parts))}</p>")

    return "\n".join(out)


# ─── heading ids ───────────────────────────────────────────────────────────────

SLUG_MAX = 64  # characters in a slug, before any -1, -2 … that sets a repeat apart
_MD_HEADING = re.compile(r"<h([3-6]) class='md-h'>(.*?)</h\1>", re.S)
_TAG = re.compile(r"<[^<>]+>")  # never past another "<", so stripping stays linear
_SLUG_DROP = re.compile(r"[^\w\s-]")
_SLUG_GAP = re.compile(r"[\s_-]+")


def _keep_mark(m):
    """Nothing, unless m is an accent or vowel sign on the letter before it, which
    "\\w" does not count as part of a word."""
    mark = lambda c: unicodedata.category(c)[0] == "M"
    before = m.string[max(m.start() - 1, 0):m.start()]  # one character: no copy of all before it
    return m.group() if mark(m.group()) and before and (before.isalnum() or mark(before)) else ""


def slugify(text):
    """An id part from a heading's HTML (escape a file name first): lower-case words
    joined by single hyphens, so a slug never holds "--" (heading_ids joins its parts
    with that). Only the first 4096 characters of the text are read."""
    text = html.unescape(_TAG.sub("", text)[:4096]).lower()
    text = _SLUG_GAP.sub("-", _SLUG_DROP.sub(_keep_mark, text)).strip("-")
    return text[:SLUG_MAX].rstrip("-") or "section"


def heading_ids(rendered, prefix):
    """Rendered markdown with an id on every heading, prefix--slug, and the headings
    as [(level, id, text as HTML)]. A repeated slug gets -1, -2 … Only attributes
    are added, so the text that notes are anchored to is unchanged; and an id
    depends on the heading's words (and, for a repeat, those above it in the same
    document), so it stays put as other documents change."""
    heads, used, tried = [], set(), {}

    def mark(m):
        level = int(m.group(1))
        base = f"{prefix}--{slugify(m.group(2))}"
        n = tried.get(base, 0)  # where the last repeat got to, so repeats stay linear
        hid = f"{base}-{n}" if n else base
        while hid in used:
            n += 1
            hid = f"{base}-{n}"
        tried[base] = n
        used.add(hid)
        heads.append((level, hid, _TAG.sub("", m.group(2))))
        # tabindex lets an outline link hand the heading the keyboard focus
        focus = " tabindex='-1'" if level < 5 else ""
        return f"<h{level} class='md-h' id='{hid}'{focus}>{m.group(2)}</h{level}>"

    return _MD_HEADING.sub(mark, rendered), heads


# ─── render cache ──────────────────────────────────────────────────────────────

@functools.lru_cache(maxsize=256)
def _render_text(text):
    return md_to_html(text)


def md_file_to_html(path, encoding=None):
    """md_to_html of a file, rendered once per distinct text, so an edit shows whatever
    it does to the file's size, times or inode. Text that uses hub assets renders every
    time: an inline SVG pulls in a file the text does not hold."""
    text = read_text(path, encoding)
    return md_to_html(text) if "/hub-assets/" in text else _render_text(text)
