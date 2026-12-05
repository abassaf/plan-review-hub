"""Markdown to HTML, the inline HTML and SVG sanitisers, and the contained file lookups they rely on."""
import collections
import functools
import hashlib
import html
import html.entities
import html.parser
import os
import re
import xml.etree.ElementTree as ET

from .config import CFG, _abs, read_text


# ─── markdown renderer ─────────────────────────────────────────────────────────

def _allowed_link(url):
    """True for a link with no scheme (a relative path or #fragment) or an http:,
    https: or mailto: one. The scheme is read case-insensitively, ignoring any
    whitespace and control characters in it, as a browser does at least."""
    m = re.match(r"([a-z][a-z0-9+.-]*):", re.sub(r"[\x00-\x20\x7f-\x9f\s]", "", url), re.I)
    return not m or m.group(1).lower() in ("http", "https", "mailto")


def inline_md(s, links=True):
    """Render inline markdown (bold, italic, code, links) to HTML. Escapes HTML first.
    Pass links=False to collapse [text](url) to just the text — use inside <a> containers
    to avoid invalid nested anchors."""
    s = html.escape(s.replace("\0", ""))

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

    s = re.sub(r"!\[([^\]]*)\]\(([^)\0]*)\)", hold, s)

    # a link to any other scheme (javascript:, data:, file:...) stays literal text,
    # its label included, held aside before a rule could add markup to the label
    def hold_link(m):
        if _allowed_link(m.group(2)):
            return m.group(0)
        raw.append(re.sub(r"\0(\d+)\0", lambda r: raw[int(r.group(1))], m.group(0)))
        held.append(raw[-1])
        return f"\0{len(held) - 1}\0"

    s = re.sub(r"\[([^\]]+)\]\(([^)\0]+)\)", hold_link, s)
    s = re.sub(r"`([^`]+)`", r"<code>\1</code>", s)
    s = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", s)
    # italics: a single * pair, not part of a ** run, wrapping non-space text
    s = re.sub(r"(?<!\*)\*(?!\*)(?=\S)([^*\n]+?)(?<=\S)\*(?!\*)", r"<em>\1</em>", s)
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
                held.append(re.sub(r"\0(\d+)\0", lambda r: held[int(r.group(1))],
                                   f'<a href="{m.group(2)}"{attrs}>{m.group(1)}</a>'))
                return f"\0{len(held) - 1}\0"
            return emit

        # absolute http/https links — open in a new tab
        s = re.sub(r"\[([^\]]+)\]\((https?://[^)\0]+)\)", anchor(' target="_blank" rel="noopener"'), s)
        # relative and mailto: links, open in the same tab
        s = re.sub(r"\[([^\]]+)\]\(((?!https?://)[^)\0]+)\)", anchor(""), s)
    else:
        # collapse any [text](url) — absolute or relative — to just the link text
        s = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", s)
    return re.sub(r"\0(\d+)\0", lambda m: held[int(m.group(1))], s)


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


def contained_file(root, rel):
    """Realpath of the file rel (already URL-decoded once) under the resolved
    directory root, or None if rel is unsafe, missing, or resolves outside it."""
    if (not rel or rel.startswith("/") or "\\" in rel or "\0" in rel
            or ".." in rel.split("/")):
        return None
    full = os.path.realpath(os.path.join(root, rel))
    if not full.startswith(root + os.sep) or not os.path.isfile(full):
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


def md_to_html(text):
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
    def inline(s):
        return inline_md(s)

    def checkbox(rendered):
        # html.escape has already run; inject the span safely
        return re.sub(
            r"^\[([xX ])\]\s*",
            lambda mm: (
                "<span class='chk chk-done'>&#9745;</span> "
                if mm.group(1) in "xX"
                else "<span class='chk'>&#9744;</span> "
            ),
            rendered,
        )

    lines = text.splitlines()
    n = len(lines)
    out = []
    i = 0

    is_heading = lambda s: re.match(r"^#{1,4}\s+", s)
    is_bullet = lambda s: re.match(r"^\s*[-*]\s+", s)
    is_olist = lambda s: re.match(r"^\s*\d+\.\s+", s)
    is_quote = lambda s: s.lstrip().startswith(">")
    is_fence = lambda s: s.lstrip().startswith("```")
    is_table_row = lambda s: s.strip().startswith("|") and s.strip().endswith("|")
    is_table_sep = lambda s: bool(re.match(r"^\s*\|[\s\|\-:]+\|\s*$", s))
    is_hr = lambda s: bool(re.match(r"^\s*(-{3,}|\*{3,}|_{3,})\s*$", s))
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
                code.append(html.escape(lines[i]))
                i += 1
            i += 1  # consume the closing fence if present
            out.append(
                "<pre class='code-block'><code>" + "\n".join(code) + "</code></pre>"
            )
            continue

        # heading (single line)
        m = re.match(r"^(#{1,4})\s+(.+)$", stripped)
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
                q_lines.append(re.sub(r"^\s*>\s?", "", lines[i]))
                i += 1
            inner = md_to_html("\n".join(q_lines))
            out.append(f"<blockquote class='md-quote'>{inner}</blockquote>")
            continue

        # bullet list: each item may wrap across indented continuation lines
        if is_bullet(line):
            out.append("<ul class='md-ul'>")
            while i < n:
                cur = lines[i]
                if not cur.strip():
                    break
                mm = re.match(r"^\s*[-*]\s+(.*)$", cur)
                if not mm:
                    break
                parts = [mm.group(1).strip()]
                i += 1
                while i < n and lines[i].strip() and not block_starts(lines[i]):
                    parts.append(lines[i].strip())
                    i += 1
                out.append(f"<li>{checkbox(inline(' '.join(parts)))}</li>")
            out.append("</ul>")
            continue

        # ordered list: "1. ", "2. " … each item may wrap across lines
        if is_olist(line):
            out.append("<ol class='md-ol'>")
            while i < n:
                cur = lines[i]
                if not cur.strip():
                    break
                mm = re.match(r"^\s*\d+\.\s+(.*)$", cur)
                if not mm:
                    break
                parts = [mm.group(1).strip()]
                i += 1
                while i < n and lines[i].strip() and not block_starts(lines[i]):
                    parts.append(lines[i].strip())
                    i += 1
                out.append(f"<li>{inline(' '.join(parts))}</li>")
            out.append("</ol>")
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
        m_isvg = re.match(
            r"^!\[([^\]]*)\]\(/hub-assets/([\w.-]+\.svg)(?:\?[^)]*)?\)\s*$", stripped)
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


# ─── render cache ──────────────────────────────────────────────────────────────

def file_version(st):
    """What tells one version of a file from the next: a file replaced with text of
    the same size and its old mtime still has a new inode, and one rewritten in place
    and given its old mtime back has a new ctime."""
    return st.st_mtime_ns, st.st_size, st.st_ino, st.st_ctime_ns


@functools.lru_cache(maxsize=256)
def _render_version(path, version, encoding):
    """HTML of one version of a markdown file, or None when it uses hub assets:
    an inline SVG pulls in a file this key cannot see, so it renders every time."""
    text = read_text(path, encoding)
    return None if "/hub-assets/" in text else md_to_html(text)


def md_file_to_html(path, encoding=None):
    """md_to_html of a file, rendered once per version of it."""
    cached = _render_version(path, file_version(os.stat(path)), encoding)
    if cached is not None:
        return cached
    return md_to_html(read_text(path, encoding))
