"""Markdown to HTML, the inline HTML and SVG sanitisers, and the contained file lookups they rely on."""
import collections
import functools
import hashlib
import html
import html.entities
import html.parser
import os
import re
import sys
import unicodedata
import xml.etree.ElementTree as ET

from . import frontmatter
from .config import read_text


# ─── markdown renderer ─────────────────────────────────────────────────────────

def _allowed_link(url):
    """True for a link with no scheme (a relative path or #fragment) or an http:,
    https: or mailto: one. The scheme is read case-insensitively, ignoring any
    whitespace and control characters in it, as a browser does at least."""
    m = re.match(r"([a-z][a-z0-9+.-]*):", re.sub(r"[\x00-\x20\x7f-\x9f\s]", "", url), re.I)
    return not m or m.group(1).lower() in ("http", "https", "mailto")


def _md_link_pattern(destination, image=False):
    opener, label = (r"!\[", r"[^\]]*") if image else (r"\[", r"[^\]]+")
    # On failure keep the text unchanged (neither group captured). An unfinished
    # destination has no closing ')' for any link inside it either. Skip through
    # its last ']', leaving any later opener that could span a held item.
    # Otherwise skip just the label, since every opener there shares its ']'.
    return re.compile(rf"{opener}({label})\]\(({destination})\)|"
                      rf"{opener}{label}\]\({destination}\]|{opener}[^\]]*")


_MD_IMAGE = _md_link_pattern(r"[^)\0]*", image=True)
_MD_LINK = _md_link_pattern(r"[^)\0]+")
_MD_CODE = re.compile(r"`([^`]+)`")
_MD_BOLD = re.compile(r"\*\*([^*]+)\*\*")
# italics: a single * pair, not part of a ** run, wrapping non-space text
_MD_ITALIC = re.compile(r"(?<!\*)\*(?!\*)(?=\S)([^*\n]+?)(?<=\S)\*(?!\*)")
_MD_ABSOLUTE = _md_link_pattern(r"https?://[^)\0]+")
_MD_RELATIVE = _md_link_pattern(r"(?!https?://)[^)\0]+")
_MD_ANY_LINK = _md_link_pattern(r"[^)]+")
# a table row's cell borders, as GFM: a pipe not escaped by a backslash
_CELL_PIPE = re.compile(r"(?<!\\)\|")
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
        if not m.lastindex:
            return m[0]
        alt, src = m.group(1), m.group(2)
        raw.append(m.group(0))
        if re.fullmatch(r"(?:/|https?://|data:image/)[^\s]+", src):
            held.append(f'<img class="md-img" src="{src}" alt="{alt}" loading="lazy">')
        else:
            held.append(m.group(0))
        return f"\0{len(held) - 1}\0"

    # a link to any other scheme (javascript:, data:, file:...) stays literal text,
    # its label included, held aside before a rule could add markup to the label
    def hold_link(m):
        if not m.lastindex or _allowed_link(m.group(2)):
            return m.group(0)
        raw.append(_HELD.sub(lambda r: raw[int(r.group(1))], m.group(0)))
        held.append(raw[-1])
        return f"\0{len(held) - 1}\0"

    # Keep the formatting passes even for a plain checkbox, so it renders at
    # the same quote depth as before on Python 3.9 (test_nesting).
    maybe_link = "](" in s
    if maybe_link:
        s = _MD_IMAGE.sub(hold, s)
        s = _MD_LINK.sub(hold_link, s)
    s = _MD_CODE.sub(r"<code>\1</code>", s)
    s = _MD_BOLD.sub(r"<strong>\1</strong>", s)
    s = _MD_ITALIC.sub(r"<em>\1</em>", s)
    if not maybe_link:
        return s
    # markdown links [text](url)
    if links:
        # Each anchor is held aside as it is made, so a later scan cannot read a new
        # link out of one and the text beside it. Its destination is checked here
        # too, the last gate before an href is written.
        def anchor(attrs):
            def emit(m):
                if not m.lastindex or not _allowed_link(m.group(2)):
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
        s = _MD_ANY_LINK.sub(lambda m: m[1] if m.lastindex else m[0], s)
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
    try:
        full = os.path.realpath(os.path.join(root, rel))
        if _within(root, full) and os.path.isfile(full):
            return full
    except (OSError, ValueError):
        return None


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
    # texts: the text after the last element kept (or at the start), which a dropped
    # element's tail joins. Joined once, so many dropped elements cost linear work
    last, texts = None, [el.text or ""]

    def place():
        if last is None:
            out.text = "".join(texts) or None
        else:
            last.tail = "".join(texts) or None

    for child in el:
        child_name = _svg_name(child.tag)
        # <title>/<desc> are HTML integration points once inlined: text only
        if child_name and name not in ("title", "desc"):
            place()
            last = _clean_svg_element(child, child_name, ids, prefix)
            out.append(last)
            texts = [child.tail or ""]
        elif child.tail:  # drop the element and its subtree, keep the text after it
            texts.append(child.tail)
    place()
    return out


def sanitise_svg(source, drop_style=False):
    """Rebuild SVG markup from an allowlist. Returns '' if it cannot be trusted:
    declares a DTD or entities, does not parse, or its root is not <svg>. Also
    returns '' for SVG styled with <style>, class or non-presentation inline CSS,
    which the allowlist would strip; the caller then shows it as an <img>, which
    keeps its look. With drop_style, for SVG that has no <img> to fall back to,
    a <style> element is dropped with its CSS instead, like any element not
    allowed."""
    if re.search(r"<!(DOCTYPE|ENTITY)", source, re.I):
        return ""
    try:
        root = ET.fromstring(source)
        if _svg_name(root.tag) != "svg":
            return ""
        if any((not drop_style and el.tag.rsplit("}", 1)[-1] == "style") or "class" in el.attrib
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
    from .hub_assets import read_hub_asset

    found = read_hub_asset(name, inline=True)
    if not found:
        return ""
    try:
        source = found[1].decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
        return sanitise_svg(source)
    except UnicodeError:
        return ""


# a <figure> start tag, its attribute values quoted or not, as a browser reads one: only
# ASCII whitespace parts its attributes
_FIGURE_OPEN = re.compile(r"""<figure(?:\s+[^\s"'<>/=]+(?:\s*=\s*(?:"[^"]*"|'[^']*'|[^\s"'<>=`]+))?)*\s*>""", re.ASCII)


def svg_figure(line):
    """<figure class='md-svg'> for a line that is an <svg>…</svg>, or a <figure> holding one
    and then an optional <figcaption>, written as raw HTML in a document. The SVG is rebuilt
    by sanitise_svg with its <style> dropped, the caption by sanitise_html, and the figure's
    own attributes go. Returns '' for anything else, or an SVG sanitise_svg refuses."""
    caption = ""
    if line.startswith("<figure") and line.endswith("</figure>"):
        start = _FIGURE_OPEN.match(line)
        if not start:
            return ""
        line = line[start.end():-len("</figure>")].strip()
        if line.endswith("</figcaption>"):
            start = line.rfind("<figcaption>")
            caption = line[start + len("<figcaption>"):-len("</figcaption>")]
            if start < 0 or re.search(r"</?fig(?:ure|caption)\b", caption, re.I):
                return ""
            caption = sanitise_html(caption).strip()
            line = line[:start].rstrip()
    svg = sanitise_svg(line, drop_style=True) if line.startswith("<svg") and line.endswith("</svg>") else ""
    if not svg:
        return ""
    return f"<figure class='md-svg'>{svg}" + (f"<figcaption>{caption}</figcaption>" if caption else "") + "</figure>"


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
_BULLET_ITEM = re.compile(r"^\s*[-*]\s+(.*)$")
_OLIST = re.compile(r"^\s*\d+\.\s+")
_OLIST_ITEM = re.compile(r"^\s*\d+\.\s+(.*)$")
_TABLE_SEP = re.compile(r"^\s*\|[\s\|\-:]+\|\s*$")
_HR = re.compile(r"^\s*(-{3,}|\*{3,}|_{3,})\s*$")
_QUOTE_MARK = re.compile(r"^\s*>\s?")
_INLINE_SVG = re.compile(r"^!\[([^\]]*)\]\(/hub-assets/([\w.-]+\.svg)(?:\?[^)]*)?\)\s*$")
_LIST_ITEM = re.compile(r"(\s*)(?:[-*]|(\d+)\.)\s")  # _BULLET or _OLIST: the indent, and a number
NEST_MAX = 8  # the quotes around a run of lists plus the levels it reaches, at most, for it to nest


def _start(number):
    """An ordered item's number: digits of any script, less its leading zeros of any script,
    and 100 for more than two digits after them, so int() never reads a long one."""
    for k, c in enumerate(number):
        if int(c):
            return int(number[k:]) if len(number) - k <= 2 else 100
    return 0


def _spaced(tags, k):
    """tags with k newlines between and before them: one before each of the last k, and any
    more before the first. So a run's text keeps the newlines main's flat lists put there."""
    split = max(len(tags) - k, 1)
    return "\n" * (k - len(tags) + split) + "".join(tags[:split]) + "".join("\n" + t for t in tags[split:])


def _list_run(lines, first, end, entries, room):
    """A run of lists, lines[first:end], that main rendered as entries (flat lists, a new one
    at each change of kind), nested by each item's indent from the item above: or entries,
    if it would reach more than room levels or an ordered list would end past 99. An item's
    HTML is main's; only tags move, so the text stays main's to the character (#47)."""
    texts = (e[4:-5] for e in entries if e[:4] == "<li>")
    items, stack, lists, deepest = [], [], [], 0  # stack: [indent of its last item, tag, list]
    for line in lines[first:end]:
        m = _LIST_ITEM.match(line)
        if not m:
            continue  # a continuation, in its item's text already
        at, tag, tags = len(m.group(1).expandtabs(4)), "ol" if m.group(2) else "ul", []
        while len(stack) > 1 and at < stack[-2][0] + 2:
            tags += ["</li>", "</%s>" % stack.pop()[1]]
        if stack and at < stack[-1][0] + 2:  # the next item of the list above, or a list of the other kind
            tags.append("</li>")
            if tag == stack[-1][1]:
                stack[-1][0] = at
                stack[-1][2][2] += 1
            else:
                tags.append("</%s>" % stack.pop()[1])
        if not stack or tag != stack[-1][1] or at >= stack[-1][0] + 2:
            lists.append([tag, m.group(2), 1])  # its tag, first number and items
            stack.append([at, tag, lists[-1]])
            tags.append(lists[-1])  # its opening tag, once its items are counted
            deepest = max(deepest, len(stack))
        items.append((tags + ["<li>"], tag, next(texts)))
    if deepest > room:
        return entries
    for lst in lists:  # an ordered list keeps its first number while it ends by 99, else counts from 1
        first = _start(lst[1]) if lst[0] == "ol" else 1
        first = first if first + lst[2] - 1 <= 99 else 1
        if lst[0] == "ol" and first + lst[2] - 1 > 99:
            return entries  # a marker past 99 may not fit at 320 px: main's flat lists
        lst[1] = " start='%d'" % first if first != 1 else ""
    out, last = [], None
    for tags, tag, text in items:
        tags = [t if isinstance(t, str) else "<{0} class='md-{0}'{1}>".format(*t) for t in tags]
        out.append(_spaced(tags, 1 if last in (None, tag) else 3) + text)
        last = tag
    ends = []
    for entry in reversed(stack):
        ends += ["</li>", "</%s>" % entry[1]]
    return ["".join(out) + _spaced(ends, 1)]


def md_to_html(text, quotes=0):
    """
    Minimal Markdown → HTML.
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
    # a run of lists may nest while the quotes around it leave room (#47). Under NEST_MAX quotes
    # or more, the list loop is main's, but for one false test an item
    nest, run_end, odd = quotes < NEST_MAX, -1, False

    is_heading = _HEADING_START.match
    is_bullet = _BULLET.match
    is_olist = _OLIST.match
    is_quote = lambda s: s.lstrip().startswith(">")
    is_fence = lambda s: s.lstrip().startswith("```")
    is_table_row = lambda s: s.strip().startswith("|") and s.strip().endswith("|")
    is_table_sep = lambda s: bool(_TABLE_SEP.match(s))
    is_hr = lambda s: bool(_HR.match(s))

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
            inner = md_to_html("\n".join(q_lines), quotes + 1)  # an argument, not a stack frame
            out.append(f"<blockquote class='md-quote'>{inner}</blockquote>")
            continue

        # bullet or ordered ("1. ") list: each item may wrap across indented continuation
        # lines, and a bullet item may start with a checkbox
        listed = ("ul", _BULLET_ITEM, checkbox) if is_bullet(line) else (
            ("ol", _OLIST_ITEM, str) if is_olist(line) else None)
        if listed:
            tag, item, mark = listed
            if nest:  # a run nests if an item is indented, or an ordered list's first number is not 1
                if i != run_end:
                    run_first, run_out, odd = i, len(out), False
                odd = odd or tag == "ol" and not stripped.startswith("1.")
            out.append(f"<{tag} class='md-{tag}'>")
            while i < n:
                cur = lines[i]
                if not cur.strip():
                    break
                mm = item.match(cur)
                if not mm:
                    break
                if nest and cur[:1].isspace():
                    odd = True
                parts = [mm.group(1).strip()]
                i += 1
                while i < n and lines[i].strip() and not block_starts(lines[i]):
                    parts.append(lines[i].strip())
                    i += 1
                out.append(f"<li>{mark(inline(' '.join(parts)))}</li>")
            out.append(f"</{tag}>")
            if nest:  # the run ends at a line that starts no list
                run_end = i
                if odd and not (i < n and (is_bullet(lines[i]) or is_olist(lines[i]))):
                    out[run_out:] = _list_run(lines, run_first, i, out[run_out:], NEST_MAX - quotes)
            continue

        # horizontal rule: ---, ***, ___
        if is_hr(line):
            out.append("<hr class='md-hr'>")
            i += 1
            continue

        # GFM table: header row | separator row | data rows
        if is_table_row(line) and i + 1 < n and is_table_sep(lines[i + 1]):
            def split_row(r):
                # as GFM: one pipe opens the row and one closes it, and "\|" is a pipe in
                # its cell, in code too
                cells = _CELL_PIPE.split(r.strip()[1:])  # compiled: no frame on the stack
                if len(cells) > 1 and not cells[-1]:
                    cells.pop()
                cells = [c.strip().replace("\\|", "|") for c in cells]
                # Anchors saved before (v 1) are found in the text of main's cells, split at
                # every pipe. A row whose words that changes keeps main's cells too, in an inert
                # template that is not shown and adds no text to the row (#86).
                v1 = [c.strip() for c in r.strip().strip("|").split("|")]
                return cells, v1 if [c for c in v1 if c] != [c for c in cells if c] else []
            headers, was = split_row(lines[i])
            i += 2  # skip header + separator
            cells = []
            while i < n and is_table_row(lines[i]):
                cells.append(split_row(lines[i]))
                i += 1
            # inline() as deep on the stack as on main, in every Python (test_nesting)
            thead = "".join(f"<th>{inline(h)}</th>" for h in headers)
            if was:
                thead += "<template data-v1>" + "".join(f"<th>{inline(h)}</th>" for h in was) + "</template>"
            tbody = "".join(
                "<tr>" + "".join(f"<td>{inline(c)}</td>" for c in row) + ("<template data-v1>"
                + "".join(f"<td>{inline(c)}</td>" for c in v1) + "</template>" if v1 else "") + "</tr>"
                for row, v1 in cells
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

        # raw HTML diagram: a standalone line holding an <svg>, or a <figure> of one and a
        # caption. One that does not sanitise stays escaped text in the paragraph below.
        if stripped.startswith(("<figure", "<svg")):
            figure = svg_figure(stripped)
            if figure:
                out.append(figure)
                i += 1
                continue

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


# ─── frontmatter card ──────────────────────────────────────────────────────────
# Main renders a leading "---" block as a rule, a paragraph of its lines joined by spaces, and
# a rule. A card is that HTML with classes, spans and line breaks added (#47): every character
# of the text stays, visible, so notes keep their place. Frontmatter of any other shape, or
# whose text main renders with markup, leaves main's bytes.

def _card(text):
    """(the card, the rest of the text) for a document that opens with simple frontmatter,
    else ("", text). The rest is the text after the closing line, untouched, so it splits into
    exactly the lines main's renderer reads there; rejoining them would lose a last empty line,
    which an unclosed fence keeps. It is rendered on its own and joined on with a newline,
    which is how main's whole rendering reads."""
    if not text.startswith("---"):
        return "", text
    lines = text.splitlines()
    end = lines.index("---", 1) if lines[:1] == ["---"] and "---" in lines[1:] else 0
    fields = frontmatter.fields(lines[1:end])
    if not fields:
        return "", text
    joined = " ".join(lines[1:end])  # main's paragraph, which must hold no markup
    if inline_md(joined) != html.escape(joined):
        return "", text
    spans = frontmatter.spans(fields, " <br>")
    prefix = "".join(text.splitlines(True)[:end + 1])  # its lines with their own line breaks
    return ("<hr class='md-hr fm-hr'>\n%s%s</p>\n<hr class='md-hr fm-hr'>" % (frontmatter.CARD, spans),
            text[len(prefix):])


def _with_card(card, rendered):
    """As main joins blocks: a newline between the card and what follows it."""
    return card + "\n" + rendered if card and rendered else card or rendered


# ─── render cache ──────────────────────────────────────────────────────────────

# the render and outline caches take no string larger than this in memory
CACHE_MAX = 1 << 17


class _TooBig(Exception):
    """A rendering over CACHE_MAX, raised out of the cache, which keeps no exception."""


@functools.lru_cache(maxsize=256)
def _render_text(text):
    card, rest = _card(text)
    rendered = _with_card(card, md_to_html(rest))  # md_to_html called here, as main did: no new frame
    if sys.getsizeof(rendered) > CACHE_MAX:
        raise _TooBig(rendered)
    return rendered


class UnreadableDocument(OSError):
    """md_file_to_html could not read or decode its file: told apart from an error
    raised later, while the page around it is built."""


def md_file_to_html(path, encoding=None):
    """md_to_html of a file, with its frontmatter as a card if it has some, rendered once per
    distinct text, so an edit shows whatever it does to the file's size, times or inode. Text
    that uses hub assets renders every time: an inline SVG pulls in a file the text does not
    hold. So does text over CACHE_MAX, and text whose HTML is."""
    try:
        text = read_text(path, encoding)
    except (OSError, UnicodeDecodeError) as e:
        raise UnreadableDocument(f"could not read {path}") from e
    if "/hub-assets/" in text or sys.getsizeof(text) > CACHE_MAX:
        card, rest = _card(text)
        return _with_card(card, md_to_html(rest))
    try:
        return _render_text(text)
    except _TooBig as big:
        return big.args[0]
