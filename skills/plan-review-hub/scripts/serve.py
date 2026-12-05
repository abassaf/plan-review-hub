#!/usr/bin/env python3
"""
plan-review-hub — Python stdlib server (zero dependencies beyond Python 3.9+).

Serves a styled LAN hub for reviewing and approving multi-step work plans,
collecting structured feedback, and tracking implementation progress.

GET  /                  hub index (all plans + status)
GET  /plan/<id>         single plan page (summary + docs + feedback form)
GET  /mock/<plan>/-/<f> UI mockup file from that plan's folder (sandboxed iframe)
GET  /assets/<path>     theme CSS and any other static assets
GET  /feedback          JSON dump of all collected feedback
GET  /healthz           200 {"status":"ok"}
POST /submit            write feedback JSON + mirror verdict into progress.json; returns {"ok":true}

Usage:
  python3 scripts/serve.py [--port 8770] [--host 0.0.0.0]
             [--plans plans] [--source auto|generic|openspec]
             [--theme assets/themes/default.css]
             [--state .planning-hub] [--token SECRET]

Environment variables override config file; CLI flags override env vars.
"""
import http.server
import socketserver
import io
import json
import os
import re
import html
import urllib.parse
import socket
import argparse
import sys
import http.cookies
import datetime
import threading
import uuid
import hashlib
import shutil
import xml.etree.ElementTree as ET

# ─── configuration ────────────────────────────────────────────────────────────

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)


def load_config():
    """Merge built-in defaults < config file < env vars. CLI flags applied later."""
    defaults = {
        "port":      8770,
        "host":      "0.0.0.0",
        "plansDir":  "plans",
        "source":    "auto",
        "themePath": "assets/themes/default.css",
        "stateDir":  ".planning-hub",
        "auditsDir": None,
        "token":     None,
        "title":     None,
    }
    cfg_path = os.path.join(REPO, "plan-review-hub.config.json")
    if os.path.isfile(cfg_path):
        try:
            with open(cfg_path) as f:
                file_cfg = json.load(f)
            for k in defaults:
                if k in file_cfg and not str(k).startswith("_"):
                    defaults[k] = file_cfg[k]
        except Exception:
            pass
    # env var overrides
    env_map = {
        "PLAN_HUB_PORT":      ("port",      int),
        "PLAN_HUB_HOST":      ("host",      str),
        "PLAN_HUB_PLANS_DIR": ("plansDir",  str),
        "PLAN_HUB_SOURCE":    ("source",    str),
        "PLAN_HUB_THEME":     ("themePath", str),
        "PLAN_HUB_STATE_DIR": ("stateDir",  str),
        "PLAN_HUB_AUDITS_DIR":("auditsDir", str),
        "PLAN_HUB_TOKEN":     ("token",     str),
        "PLAN_HUB_TITLE":     ("title",     str),
    }
    for env_key, (cfg_key, cast) in env_map.items():
        v = os.environ.get(env_key)
        if v is not None:
            defaults[cfg_key] = cast(v)
    return defaults


CFG = load_config()

# ─── plan loading ──────────────────────────────────────────────────────────────

def _abs(path):
    """Resolve path relative to REPO if not absolute."""
    return path if os.path.isabs(path) else os.path.join(REPO, path)


def _infer_title_tagline(text):
    """Extract title from first # heading and tagline from first plain paragraph."""
    title, tagline = "", ""
    lines = text.splitlines()
    for i, line in enumerate(lines):
        m = re.match(r"^#\s+(.+)$", line.strip())
        if m:
            title = m.group(1).strip()
            for rest in lines[i+1:]:
                rest = rest.strip()
                if rest and not rest.startswith("#"):
                    tagline = rest
                    break
            break
    return title or "Untitled plan", tagline


# ─── nested hubs ───────────────────────────────────────────────────────────────
# A plan entry is a SUB-HUB when its directory itself contains a `plans/` subtree:
#
#   plans/<leaf>/plan.json            -> leaf plan   (flat mode, unchanged)
#   plans/<sub>/plans/<leaf>/...      -> sub-hub containing its own plans
#   plans/<sub>/plan.json             -> optional metadata (title/tagline) for the sub-hub
#
# A sub-hub is routed and keyed by its directory name (an `id` in its plan.json is
# ignored) and never takes part in leaf lookups, so it cannot shadow a leaf plan.
# This recurses to arbitrary depth. A hub level is addressed by its tuple of
# directory segments: () is the root hub, ("a","b") is plans/a/plans/b/plans.
# Routing: /hub/<a>/<b> for a nested index, /hub/<a>/<b>/plan/<leaf> for a leaf.
# `plan` is reserved by that routing: a sub-hub directory named `plan` is skipped.
# Hub and plan directories that resolve (via symlinks) outside plansDir are too.
# State keys: root-level keys stay bare ids (backward compatible with existing
# state files); nested keys are "a/b/leaf", stored under _state_name(key).

_SEG_RE = re.compile(r"[A-Za-z0-9._-]+")


def is_sub_hub_dir(pdir):
    """True when this plan directory is itself a hub (contains a plans/ subtree)."""
    return os.path.isdir(os.path.join(pdir, "plans"))


def hub_plans_dir(segments):
    """Directory holding the plans for a hub level."""
    d = _abs(CFG["plansDir"])
    for seg in segments:
        d = os.path.join(d, seg, "plans")
    return d


def _within_plans_dir(path):
    """True when path, with symlinks resolved, is still under plansDir."""
    root = os.path.realpath(_abs(CFG["plansDir"]))
    return os.path.commonpath([root, os.path.realpath(path)]) == root


def _is_listable(pdir, is_hub):
    """Discovery filter for one plan or sub-hub directory; warns when skipping."""
    if is_hub and os.path.basename(pdir) == "plan":
        reason = "'plan' is a reserved sub-hub name"
    elif not _within_plans_dir(pdir) or (is_hub and not _within_plans_dir(os.path.join(pdir, "plans"))):
        reason = "resolves outside the plans directory"
    else:
        return True
    print(f"  [warning] skipping {pdir}: {reason}", file=sys.stderr)
    return False


def resolve_hub(raw):
    """'a/b' -> ('a','b') for an addressable nested hub, else None. The one check
    shared by GET routing and /submit: canonical safe segments (no empty, dot or
    reserved ones), spelled exactly as on disk (so a case-insensitive filesystem
    cannot fork state), and every level is a directory under plansDir."""
    segs = tuple(str(raw).split("/"))
    if any(s in (".", "..", "plan") or not _SEG_RE.fullmatch(s) for s in segs):
        return None
    for i in range(1, len(segs) + 1):
        parent = hub_plans_dir(segs[:i - 1])
        if not (os.path.isdir(parent) and segs[i - 1] in os.listdir(parent)):
            return None
        plans_dir = hub_plans_dir(segs[:i])
        if not (os.path.isdir(plans_dir) and _within_plans_dir(os.path.dirname(plans_dir))
                and _within_plans_dir(plans_dir)):
            return None
    return segs


def scoped_key(segments, pid):
    """Annotation/feedback key for a plan. Root-level -> bare id (unchanged)."""
    return "/".join(tuple(segments) + (pid,)) if segments else pid


def hub_url(segments):
    return "/" if not segments else "/hub/" + "/".join(segments)


def plan_url(segments, pid):
    return f"/plan/{pid}" if not segments else "/hub/" + "/".join(segments) + f"/plan/{pid}"


def hub_title(segments):
    """Display title for a hub level: the sub-hub's plan.json title, else its dir name."""
    if not segments:
        return CFG.get("title") or "Plan Review Hub"
    pdir = os.path.dirname(hub_plans_dir(segments))  # strip trailing /plans
    pjson = os.path.join(pdir, "plan.json")
    if os.path.isfile(pjson):
        try:
            with open(pjson) as f:
                t = (json.load(f) or {}).get("title")
            if t:
                return t
        except Exception:
            pass
    return segments[-1].replace("-", " ").title()


def hub_crumbs(segments, leaf_label=None):
    """Breadcrumb trail: Root > Sub > ... (each level clickable), optional leaf label."""
    root_label = html.escape(CFG.get("title") or "Hub")
    parts = [f"<a href='/'>{root_label}</a>"]
    for i in range(1, len(segments) + 1):
        seg = segments[:i]
        label = html.escape(hub_title(seg))
        if i == len(segments) and leaf_label is None:
            parts.append(f"<span>{label}</span>")
        else:
            parts.append(f"<a href='{html.escape(hub_url(seg))}'>{label}</a>")
    if leaf_label is not None:
        parts.append(f"<span>{html.escape(leaf_label)}</span>")
    return " &rsaquo; ".join(parts)


def leaf_plans(plans):
    """{id: plan} of a level's reviewable plans, leaving out its sub-hubs."""
    return {p["id"]: p for p in plans if not p.get("_is_hub")}


def is_sub_hub_name(plans, name):
    """True when this level has a sub-hub in the directory called name."""
    return any(p.get("_is_hub") and p["id"] == name for p in plans)


def load_plans(segments=()):
    """Return ordered list of plan dicts for a hub level.

    segments=() is the root hub and preserves the original source/auto behaviour.
    Nested levels are always generic-style (<plansDir>/<seg>/plans/<id>/)."""
    if segments:
        return _load_generic(hub_plans_dir(segments))

    source = CFG["source"]
    plans_dir = _abs(CFG["plansDir"])
    openspec_dir = os.path.join(REPO, "openspec", "changes")

    if source == "generic":
        return _load_generic(plans_dir)
    if source == "openspec":
        return _load_openspec(openspec_dir)
    # auto
    generic = _load_generic(plans_dir)
    if generic:
        return generic
    if os.path.isdir(openspec_dir):
        return _load_openspec(openspec_dir)
    return []


def _load_generic(plans_dir):
    """Load plans from <plansDir>/<id>/plan.json subdirectories.

    A subdirectory that contains its own plans/ subtree is loaded as a SUB-HUB
    (marked _is_hub) even when it has no plan.json; plan.json remains optional
    metadata for it. Leaf loading is unchanged."""
    if not os.path.isdir(plans_dir):
        return []
    plans = []
    for name in sorted(os.listdir(plans_dir)):
        pdir = os.path.join(plans_dir, name)
        if not os.path.isdir(pdir):
            continue
        pjson = os.path.join(pdir, "plan.json")
        is_hub = is_sub_hub_dir(pdir)
        has_json = os.path.isfile(pjson)
        if not has_json and not is_hub:
            continue
        if not _is_listable(pdir, is_hub):
            continue
        p = {}
        if has_json:
            try:
                with open(pjson) as f:
                    p = json.load(f)
            except Exception:
                # a leaf with unreadable plan.json is skipped (as before); a sub-hub
                # still renders using defaults so the level stays navigable
                if not is_hub:
                    continue
                p = {}
        if is_hub:
            p["id"] = name
        p.setdefault("id", name)
        p.setdefault("num", f"{len(plans)+1:02d}")
        p.setdefault("title", name.replace("-", " ").title())
        p.setdefault("tagline", "")
        p.setdefault("branch", "")
        p.setdefault("effort", "")
        p.setdefault("risk", "")
        p.setdefault("headline", "")
        p.setdefault("docs", [])
        p.setdefault("decisions", [])
        p["_dir"] = pdir
        p["_is_hub"] = is_hub
        if is_hub:
            p["_child_count"] = _count_children(pdir)
        plans.append(p)
    return plans


def _count_children(pdir):
    """How many plan entries a sub-hub directly contains (for the index subtitle)."""
    sub = os.path.join(pdir, "plans")
    if not os.path.isdir(sub):
        return 0
    n = 0
    for name in sorted(os.listdir(sub)):
        d = os.path.join(sub, name)
        is_hub = is_sub_hub_dir(d)
        if os.path.isdir(d) and (os.path.isfile(os.path.join(d, "plan.json")) or is_hub) and _is_listable(d, is_hub):
            n += 1
    return n


def _load_openspec(changes_dir):
    """Load plans from openspec/changes/<id>/ directories."""
    if not os.path.isdir(changes_dir):
        return []
    plans = []
    for name in sorted(os.listdir(changes_dir)):
        cdir = os.path.join(changes_dir, name)
        if not os.path.isdir(cdir):
            continue
        # optional plan.json inside the change dir
        pjson_path = os.path.join(cdir, "plan.json")
        p = {}
        if os.path.isfile(pjson_path):
            try:
                with open(pjson_path) as f:
                    p = json.load(f)
            except Exception:
                p = {}
        # infer title/tagline from proposal.md if not set
        proposal_path = os.path.join(cdir, "proposal.md")
        if "title" not in p or "tagline" not in p:
            proposal_text = ""
            if os.path.isfile(proposal_path):
                with open(proposal_path) as f:
                    proposal_text = f.read()
            inf_title, inf_tagline = _infer_title_tagline(proposal_text)
            p.setdefault("title", inf_title)
            p.setdefault("tagline", inf_tagline)
        p.setdefault("id", name)
        p.setdefault("num", f"{len(plans)+1:02d}")
        p.setdefault("branch", "")
        p.setdefault("effort", "")
        p.setdefault("risk", "")
        p.setdefault("headline", "")
        p.setdefault("decisions", [])
        # docs: use all md files that exist in the change dir
        if "docs" not in p:
            candidate_docs = ["proposal.md", "design.md", "tasks.md"]
            p["docs"] = [d for d in candidate_docs if os.path.isfile(os.path.join(cdir, d))]
        p["_dir"] = cdir
        plans.append(p)
    return plans

# ─── markdown renderer ─────────────────────────────────────────────────────────

def inline_md(s, links=True):
    """Render inline markdown (bold, italic, code, links) to HTML. Escapes HTML first.
    Pass links=False to collapse [text](url) to just the text — use inside <a> containers
    to avoid invalid nested anchors."""
    s = html.escape(s.replace("\0", ""))

    # markdown images ![alt](src) — src restricted to safe schemes (root-relative,
    # http(s), or data:image). A rejected one stays literal text, never a link.
    # Both are held aside so later rules cannot add markup to alt or src, or turn
    # a rejected image into a link.
    held = []

    def hold(m):
        alt, src = m.group(1), m.group(2)
        if re.fullmatch(r"(?:/|https?://|data:image/)[^\s]+", src):
            held.append(f'<img class="md-img" src="{src}" alt="{alt}" loading="lazy">')
        else:
            held.append(m.group(0))
        return f"\0{len(held) - 1}\0"

    s = re.sub(r"!\[([^\]]*)\]\(([^)\0]*)\)", hold, s)
    s = re.sub(r"`([^`]+)`", r"<code>\1</code>", s)
    s = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", s)
    # italics: a single * pair, not part of a ** run, wrapping non-space text
    s = re.sub(r"(?<!\*)\*(?!\*)(?=\S)([^*\n]+?)(?<=\S)\*(?!\*)", r"<em>\1</em>", s)
    # markdown links [text](url)
    if links:
        # absolute http/https links — open in a new tab
        s = re.sub(
            r"\[([^\]]+)\]\((https?://[^)\0]+)\)",
            r'<a href="\2" target="_blank" rel="noopener">\1</a>',
            s,
        )
        # relative paths and file:// links — local resources, open in the same tab
        s = re.sub(
            r"\[([^\]]+)\]\(((?!https?://)[^)\0]+)\)",
            r'<a href="\2">\1</a>',
            s,
        )
    else:
        # collapse any [text](url) — absolute or relative — to just the link text
        s = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", s)
    return re.sub(r"\0(\d+)\0", lambda m: held[int(m.group(1))], s)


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

        # paragraph: reflow wrapped lines until a blank line or a new block
        parts = []
        while i < n and lines[i].strip() and not block_starts(lines[i]):
            parts.append(lines[i].strip())
            i += 1
        out.append(f"<p>{inline(' '.join(parts))}</p>")

    return "\n".join(out)


def read_plan_doc(plan, filename):
    pdir = plan.get("_dir", "")
    if not pdir:
        return ""
    path = os.path.join(pdir, filename)
    if not os.path.isfile(path):
        return ""
    with open(path) as f:
        return f.read()

# ─── state helpers ─────────────────────────────────────────────────────────────

def state_dir():
    return _abs(CFG["stateDir"])


def feedback_dir():
    d = os.path.join(state_dir(), "feedback")
    os.makedirs(d, exist_ok=True)
    return d


def feedback_file_path(key):
    """Feedback file for a plan key. A bare root-level id keeps its exact original
    filename (backward compatible); a nested 'a/b/leaf' key uses _state_name."""
    k = str(key or "")
    name = k if "/" not in k else _state_name(k)
    return os.path.join(feedback_dir(), f"{name}.json")


def get_feedback(plan_id):
    path = feedback_file_path(plan_id)
    legacy = "/" in str(plan_id) and not os.path.isfile(path)
    if legacy:
        path = os.path.join(feedback_dir(), f"{_safe_key(plan_id)}.json")
    if not os.path.isfile(path):
        return None
    try:
        with open(path) as f:
            data = json.load(f)
        # a bare or legacy flattened name can be shared: only accept this plan's own
        # review (an unowned one counts as the bare plan's)
        if legacy:
            owners = (plan_id,)
        elif "/" not in str(plan_id):
            owners = (plan_id, None, "")
        else:
            return data
        return data if data.get("planId") in owners else None
    except Exception:
        return None


def preserve_shared_feedback(key):
    """Before `key` overwrites a legacy flattened file holding a nested plan's
    review, copy that review to its owner's own file, unless it already has one."""
    path = feedback_file_path(key)
    try:
        with open(path) as f:
            owner = json.load(f).get("planId")
    except (OSError, ValueError, AttributeError):
        return
    if owner == key or "/" not in str(owner):
        return
    dest = feedback_file_path(owner)
    if not os.path.exists(dest):
        shutil.copyfile(path, dest + ".tmp")
        os.replace(dest + ".tmp", dest)


def get_progress():
    path = os.path.join(state_dir(), "progress.json")
    if not os.path.isfile(path):
        return {}
    try:
        with open(path) as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {}
    except Exception:
        return {}


_progress_lock = threading.Lock()

# Implementation has begun — do not overwrite these with a pure review verdict.
_IMPLEMENTATION_STATES = frozenset({"in_progress", "done", "done_merged"})

_VERDICT_LABELS = {
    "approve":              "Approve",
    "approve_with_changes": "Approve with changes",
    "hold":                 "Hold",
    "reject":               "Reject",
}


def write_progress(progress):
    """Atomically rewrite <stateDir>/progress.json."""
    path = os.path.join(state_dir(), "progress.json")
    os.makedirs(state_dir(), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(progress, f, indent=2)
        f.write("\n")
    os.replace(tmp, path)


def apply_verdict_to_progress(plan_id, verdict):
    """Mirror a submitted verdict into progress.json so the hub badge updates.

    If implementation has already started (in_progress / done / done_merged), keep
    that state and only record the last verdict. Otherwise set state/label to the
    verdict (including when a prior not_started entry would have hidden the chip).
    """
    if not plan_id or not verdict:
        return
    label = _VERDICT_LABELS.get(verdict, str(verdict).replace("_", " ").title())
    with _progress_lock:
        progress = get_progress()
        entry = dict(progress.get(plan_id) or {})
        current = entry.get("state")
        entry["verdict"] = verdict
        if current not in _IMPLEMENTATION_STATES:
            entry["state"] = verdict
            entry["label"] = label
            entry.setdefault("done", [])
            entry.setdefault("remaining", [])
        progress[plan_id] = entry
        write_progress(progress)


# ─── audit loading ─────────────────────────────────────────────────────────────
# A "findings audit" renders cross-file code findings (the same bug/anti-pattern
# repeated across many files) as before/after diffs with a per-finding status.
# Audits are standalone artefacts; an audit may optionally name a planId to link
# it to a plan. They are loaded from <auditsDir> (default <stateDir>/audits).

def audits_dir():
    if CFG.get("auditsDir"):
        return _abs(CFG["auditsDir"])
    return os.path.join(state_dir(), "audits")


def _normalise_audit(a, fallback_id):
    a.setdefault("id", fallback_id)
    a.setdefault("title", a["id"].replace("-", " ").title())
    a.setdefault("planId", None)
    a.setdefault("pattern", {})
    a.setdefault("why", "")
    a.setdefault("summary", "")
    a.setdefault("findings", [])
    return a


def load_audits():
    """Return ordered list of audit dicts from the audits directory."""
    d = audits_dir()
    if not os.path.isdir(d):
        return []
    audits = []
    for name in sorted(os.listdir(d)):
        if not name.endswith(".json"):
            continue
        path = os.path.join(d, name)
        try:
            with open(path) as f:
                a = json.load(f)
        except Exception:
            continue
        if not isinstance(a, dict):
            continue
        audits.append(_normalise_audit(a, name[:-len(".json")]))
    return audits


def get_audit(audit_id):
    for a in load_audits():
        if a["id"] == audit_id:
            return a
    return None


def audit_counts(audit):
    """Return (fixed, bug, fine, total) counts derived from findings."""
    fixed = bug = fine = 0
    for f in audit.get("findings", []):
        st = f.get("status", "bug")
        if st == "fixed":
            fixed += 1
        elif st == "fine":
            fine += 1
        else:
            bug += 1
    return fixed, bug, fine, len(audit.get("findings", []))

# ─── research docs ─────────────────────────────────────────────────────────────
# Markdown files in <plans_parent>/research/ (or <stateDir>/research/) are served
# as styled reference pages at /docs/<id> and linked from the hub index.

def research_dir():
    candidate = os.path.join(os.path.dirname((_abs(CFG["plansDir"]).rstrip(os.sep) or os.sep)), "research")
    if os.path.isdir(candidate):
        return candidate
    return os.path.join(state_dir(), "research")


def load_research_docs():
    d = research_dir()
    if not os.path.isdir(d):
        return []
    docs = []
    for fname in sorted(os.listdir(d)):
        if not fname.endswith(".md"):
            continue
        fpath = os.path.join(d, fname)
        try:
            text = open(fpath, encoding="utf-8").read()
        except Exception:
            continue
        doc_id = fname[:-3]
        title, tagline = _infer_title_tagline(text)
        docs.append({"id": doc_id, "title": title, "tagline": tagline, "text": text})
    return docs


def get_research_doc(doc_id):
    for d in load_research_docs():
        if d["id"] == doc_id:
            return d
    return None


def render_doc(doc, theme_css):
    crumb = f"<a href='/'>Hub</a> › <span>Research</span>"
    body = f"""
<div class='wrap'>
  <div class='with-sidebar'>
    <div class='sidebar'>
      <div class='eyebrow' style='margin-bottom:8px'>Research &amp; References</div>
{''.join(
    f"<a class='{'active' if d['id']==doc['id'] else ''}' href='/docs/{html.escape(d['id'])}'>"
    f"<span>{html.escape(d['title'])}</span></a>"
    for d in load_research_docs()
)}
    </div>
    <div class='main-col'>
      <div class='eyebrow'>Reference document</div>
      <h1 class='page-title'>{html.escape(doc['title'])}</h1>
      {'<p class="lead">'+inline_md(doc['tagline'])+'</p>' if doc['tagline'] else ''}
      <div class='card' style='margin-top:16px'>
        <div class='prose anno-content' data-srckey='{html.escape(doc['id'])}' data-srclabel='{html.escape(doc['title'])}'>{md_to_html(doc['text'])}</div>
      </div>
    </div>
  </div>
  <div class='footer'>{html.escape(CFG.get('title') or 'Plan Review Hub')} · <a href='/'>hub</a></div>
</div>"""
    # decision: scope_pages = plus_docs; note: research docs are feedback-only (no remove)
    return page_shell(doc['title'], crumb, body, theme_css, page_key=doc['id'], anno_mode="feedback-only")



def local_ips():
    ips = []
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            ips.append(s.getsockname()[0])
    except Exception:
        pass
    if not ips:
        ips.append("127.0.0.1")
    return ips

# ─── theming ───────────────────────────────────────────────────────────────────

def load_theme_css():
    theme_path = _abs(CFG["themePath"])
    if os.path.isfile(theme_path):
        with open(theme_path) as f:
            return f.read()
    # minimal built-in fallback (neutral indigo palette)
    with open(os.path.join(REPO, "assets", "fallback-theme.css"), encoding="utf-8") as f:
        return f.read()

# ─── HTML components ───────────────────────────────────────────────────────────

PROGRESS_STATE_CHIP = {
    "done":         ("chip-done",        "Done"),
    "done_merged":  ("chip-done",        "Done - Merged"),
    "in_progress":  ("chip-in-progress", "In progress"),
    "not_started":  ("chip-none",        "Not started"),
    # Reviewer verdicts — written into progress.json on /submit so hub badges update
    "approve":              ("chip-approve",   "Approve"),
    "approve_with_changes": ("chip-awc",       "Approve with changes"),
    "hold":                 ("chip-hold",      "Hold"),
    "reject":               ("chip-reject",    "Reject"),
}
VERDICT_CHIP = {
    "approve":              ("chip-approve",   "Approve"),
    "approve_with_changes": ("chip-awc",       "Approve with changes"),
    "hold":                 ("chip-hold",      "Hold"),
    "reject":               ("chip-reject",    "Reject"),
}


def chip(cls, label):
    return f"<span class='chip {html.escape(cls)}'>{html.escape(label)}</span>"


def render_progress_card(plan_id, progress):
    pr = progress.get(plan_id)
    if not pr:
        return ""
    state = pr.get("state", "not_started")
    chip_cls, chip_label = PROGRESS_STATE_CHIP.get(state, ("chip-none", state))
    done_items = pr.get("done", [])
    rem_items = pr.get("remaining", [])
    branch = html.escape(pr.get("branch", ""))

    done_rows = "".join(
        f"<li><span class='chk chk-done'>&#9745;</span> {html.escape(x)}</li>"
        for x in done_items
    )
    rem_rows = "".join(
        f"<li><span class='chk'>&#9744;</span> {html.escape(x)}</li>"
        for x in rem_items
    )
    done_col = f"<div class='prog-col'><div class='prog-h prog-done'>Completed</div><ul class='md-ul'>{done_rows}</ul></div>" if done_items else ""
    rem_col = f"<div class='prog-col'><div class='prog-h prog-rem'>Remaining</div><ul class='md-ul'>{rem_rows}</ul></div>" if rem_items else ""
    branch_note = f"<div class='branch-note'>Branch <code>{branch}</code></div>" if branch else ""
    return f"""
<div class='card'>
  <h2>Implementation progress {chip(chip_cls, chip_label)}</h2>
  {branch_note}
  <div class='prog-grid'>{done_col}{rem_col}</div>
</div>"""


# ─── annotation / review layer (feedback + removed) ────────────────────────────
# A select-text annotation layer that wraps the plan/audit content containers
# (any element carrying data-srckey). Two actions per selection: leave FEEDBACK
# (blue) or mark REMOVE/cut (red). Persisted server-side as append-only jsonl in
# the state dir, replayed on load, re-anchored by char offsets with a text
# fallback. Ported from the loop-engineering draft review hub; post-specific bits
# (LinkedIn cards, "see more" clamp, share-card image route) were left behind.

_anno_lock = threading.Lock()
_removed_lock = threading.Lock()


def _to_int(s):
    try:
        return int(s)
    except (TypeError, ValueError):
        return None


def _safe_key(key):
    """Filesystem-safe annotation file key (no path traversal)."""
    return re.sub(r"[^A-Za-z0-9._-]", "_", (key or "general"))[:120]


def _state_name(key):
    """State filename stem. Bare keys keep their original name; nested keys add a
    hash of the full key so flattening or truncation cannot merge two plans."""
    k = str(key or "")
    if "/" not in k:
        return _safe_key(k)
    return f"{_safe_key(k)[:100]}~{hashlib.sha1(k.encode('utf-8')).hexdigest()[:12]}"


def _owns_record(rec, key):
    """Whether a change made on page key may touch rec. A bare key's file is kept
    whole and can still hold a nested plan's records from the old flattened naming;
    a nested key only ever rewrites its own."""
    return "/" in str(key) or rec.get("srckey") in (key, None, "")


def _owned_lines(lines, key):
    """The lines of a shared log (a bare key's file, or the legacy flattened one a
    nested key falls back to) that belong to key. Records are owned by their
    srckey, and count as the bare plan's without one; an older cut undo or edit
    event without one follows the nearest add of that id before it."""
    owners = (key,) if "/" in str(key) else (key, None, "")
    owned, cuts = [], {}
    for line in lines:
        try:
            rec = json.loads(line)
        except ValueError:
            rec = None
        rec = rec if isinstance(rec, dict) else {}
        owner = rec.get("srckey")
        if rec.get("op") == "add":
            cuts[str(rec.get("id"))] = owner
        elif rec.get("op") in ("remove", "edit") and "srckey" not in rec:
            owner = cuts.get(str(rec.get("id")))
        if owner in owners:
            owned.append(line)
    return owned


def _open_jsonl(path, key, rewrite=False):
    """A page's jsonl log as a file object (empty if none), minus other keys'
    records. A nested key with no file yet falls back to the legacy flattened one.
    rewrite=True keeps a bare file whole, so rewriting it loses nothing."""
    nested = "/" in str(key)
    legacy = nested and not os.path.isfile(path)
    if legacy:
        path = os.path.join(os.path.dirname(path), f"{_safe_key(key)}.jsonl")
    if not os.path.isfile(path):
        return io.StringIO()
    with open(path, encoding="utf-8") as fh:
        lines = fh.read().split("\n")
    if legacy or not (nested or rewrite):
        lines = _owned_lines(lines, key)
    return io.StringIO("\n".join(lines))


def _carry_legacy_log(path, key):
    """Before the first append under the new name, copy any legacy records across."""
    if "/" in str(key) and not os.path.isfile(path):
        text = _open_jsonl(path, key).read().strip()
        if text:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(text + "\n")


def annotations_dir():
    d = os.path.join(state_dir(), "annotations")
    os.makedirs(d, exist_ok=True)
    return d


def annotation_path(key):
    return os.path.join(annotations_dir(), f"{_state_name(key)}.jsonl")


def removed_dir():
    d = os.path.join(state_dir(), "annotations-removed")
    os.makedirs(d, exist_ok=True)
    return d


def removed_path(key):
    """Per-page removed/cut event log (decision: removed_scope = per_page)."""
    return os.path.join(removed_dir(), f"{_state_name(key)}.jsonl")


def _anno_id(rec):
    """Stable id for a feedback annotation: its own id if present, else a content
    hash so notes written before ids existed can still be targeted for removal."""
    if rec.get("id"):
        return rec["id"]
    basis = "|".join((
        rec.get("ts", ""), rec.get("kind", ""), rec.get("text", ""),
        rec.get("selection", ""), rec.get("srckey", ""),
    ))
    return "f_" + hashlib.sha1(basis.encode("utf-8")).hexdigest()[:12]


def new_anno_id():
    return "fb_" + uuid.uuid4().hex[:12]


def load_annotations(key):
    """Selection-anchored feedback notes for one page key (plan id / audit id)."""
    p = annotation_path(key)
    notes = []
    with _open_jsonl(p, key) as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            rec["id"] = _anno_id(rec)
            notes.append(rec)
    return notes


def remove_annotation(key, rid):
    """Delete the note whose effective id == rid by rewriting the jsonl without it.
    Returns how many lines were removed; unparseable lines are preserved as-is."""
    p = annotation_path(key)
    with _anno_lock:
        kept, removed = [], 0
        with _open_jsonl(p, key, rewrite=True) as fh:
            for line in fh:
                s = line.strip()
                if not s:
                    continue
                try:
                    rec = json.loads(s)
                except json.JSONDecodeError:
                    kept.append(s)
                    continue
                if _owns_record(rec, key) and _anno_id(rec) == rid:
                    removed += 1
                    continue
                kept.append(s)
        if removed:
            with open(p, "w", encoding="utf-8") as fh:
                fh.write(("\n".join(kept) + "\n") if kept else "")
    return removed


def edit_annotation(key, rid, new_text):
    """Edit a feedback note in place: rewrite the jsonl with the matching record's text
    updated (mirrors remove_annotation's rewrite pattern). Returns how many were edited."""
    p = annotation_path(key)
    with _anno_lock:
        out, edited = [], 0
        with _open_jsonl(p, key, rewrite=True) as fh:
            for line in fh:
                s = line.strip()
                if not s:
                    continue
                try:
                    rec = json.loads(s)
                except json.JSONDecodeError:
                    out.append(s)
                    continue
                if _owns_record(rec, key) and _anno_id(rec) == rid:
                    rec["text"] = new_text
                    rec["edited_ts"] = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                    out.append(json.dumps(rec))
                    edited += 1
                else:
                    out.append(s)
        if edited:
            with open(p, "w", encoding="utf-8") as fh:
                fh.write(("\n".join(out) + "\n") if out else "")
    return edited


def _is_foreign_cut(path, key, rid):
    """True when page key's log holds the cut rid only for other owners."""
    owned = []
    with _open_jsonl(path, key, rewrite=True) as fh:
        for line in fh:
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if isinstance(rec, dict) and rec.get("op") == "add" and str(rec.get("id")) == rid:
                owned.append(_owns_record(rec, key))
    return bool(owned) and not any(owned)


def _append_removed_event(key, ev):
    """Append-only event log for removed/cut passages (add / remove-undo), per page.
    Returns the event written, or None for an undo or edit of another owner's cut."""
    ev = dict(ev)
    if ev.get("op") != "add":
        ev["srckey"] = key  # ids can collide in a shared log, so record the owner
    ev.setdefault("ts", datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    with _removed_lock:
        path = removed_path(key)
        _carry_legacy_log(path, key)
        if ev.get("op") != "add" and _is_foreign_cut(path, key, str(ev.get("id"))):
            return None
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(ev) + "\n")
    return ev


def load_removed(key):
    """Replay one page's removed-cut event log into its current ordered set."""
    p = removed_path(key)
    items, order = {}, []
    with _open_jsonl(p, key) as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue
            op = ev.get("op")
            if op == "add":
                i = ev.get("id")
                if not i:
                    continue
                items[i] = {
                    "id": i,
                    "srckey": ev.get("srckey", ""),
                    "srclabel": ev.get("srclabel", ""),
                    "text": ev.get("text", ""),
                    "gstart": ev.get("gstart"),
                    "gend": ev.get("gend"),
                    "reason": ev.get("reason", ""),
                    "ts": ev.get("ts", ""),
                }
                if i not in order:
                    order.append(i)
            elif op == "remove":
                i = ev.get("id")
                if i in items:
                    del items[i]
                    if i in order:
                        order.remove(i)
            elif op == "edit":
                i = ev.get("id")
                if i in items:
                    items[i]["reason"] = ev.get("reason", "")
    return [items[i] for i in order if i in items]


def annotation_ui_html():
    """Selection popup (feedback / remove), hover tooltip, and the Feedback/Removed tray."""
    return """
<div id="keep-pop" class="keep-pop" hidden>
  <textarea class="kp-comment" placeholder="Feedback..."></textarea>
  <div class="kp-row">
    <button type="button" class="kp-feedback" title="Submit feedback (Cmd/Ctrl+Enter)">&#10003;</button>
    <button type="button" class="kp-remove" title="Mark as removed/cut (Cmd+Option+Delete)">&times;</button>
  </div>
  <div class="kp-notice" hidden></div>
</div>
<div id="anno-tip" class="anno-tip" hidden></div>
<button id="cut-toggle" class="keep-toggle" type="button">Feedback / Removed <span class="keep-count anno-total">0</span></button>
<aside id="cut-tray" class="keep-tray" hidden>
  <div class="keep-tray-head"><strong>Feedback / Removed</strong>
  <button type="button" class="keep-tray-close" title="Close">&times;</button></div>
  <div class="anno-tabs">
    <button type="button" class="anno-tab on" data-tab="feedback">Feedback <span class="fb-count">0</span></button>
    <button type="button" class="anno-tab" data-tab="removed">Removed <span class="cut-count">0</span></button>
  </div>
  <div class="anno-pane" data-pane="feedback">
    <div class="fb-list"></div>
    <p class="fb-empty">No feedback yet. Select text in a plan or audit and press the blue tick.</p>
  </div>
  <div class="anno-pane" data-pane="removed" hidden>
    <div class="cut-list"></div>
    <p class="cut-empty">No removed sections yet. Select text and press the red cross.</p>
  </div>
</aside>
"""


def asset_url(name):
    """URL of a bundled asset. /assets/ is cached for an hour, so the content hash
    in the query is what makes an updated stylesheet or script load at once."""
    with open(os.path.join(REPO, "assets", name), "rb") as f:
        return f"/assets/{name}?v={hashlib.sha1(f.read()).hexdigest()[:8]}"


def page_shell(title, crumbs_html, body_html, theme_css, page_key="", anno_mode="full"):
    script = f'<script src="{asset_url("hub.js")}" defer></script>' if page_key else ""
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{html.escape(title)}</title>
<style>
{theme_css}
</style>
<link rel="stylesheet" href="{asset_url('hub.css')}">
</head>
<body data-page="{html.escape(page_key)}" data-anno-mode="{html.escape(anno_mode)}">
<div class="topbar">
  <div class="logo">&#9646;</div>
  <div class="title-block"><b>{html.escape(CFG.get('title') or 'Plan Review Hub')}</b><span class="sub">plan-review-hub</span></div>
  <div class="crumbs">{crumbs_html}</div>
</div>
{body_html}
{annotation_ui_html() if page_key else ""}
{script}
</body>
</html>"""

# ─── page renderers ────────────────────────────────────────────────────────────

def render_index(plans, theme_css, segments=()):
    """Hub index for a level. segments=() is the root hub (unchanged flat behaviour);
    a non-empty tuple renders that sub-hub's own isolated list."""
    progress = get_progress()
    leaves = [p for p in plans if not p.get("_is_hub")]
    subhubs = [p for p in plans if p.get("_is_hub")]
    total = len(leaves)
    decided = sum(1 for p in leaves if get_feedback(scoped_key(segments, p["id"])))
    done_count = sum(1 for p in leaves
                     if (progress.get(scoped_key(segments, p["id"])) or {}).get("state") in ("done", "done_merged"))
    this_title = hub_title(segments)

    if not plans:
        if segments:
            body = f"""
<div class='wrap'>
  <div class='empty-state'>
    <h2>No plans in this sub-hub</h2>
    <p>Add plan subfolders under <code>{html.escape(os.path.relpath(hub_plans_dir(segments), _abs(CFG['plansDir'])))}/</code> inside the plans directory.</p>
    <p><a href='{html.escape(hub_url(segments[:-1]))}'>&larr; Back up a level</a></p>
  </div>
</div>"""
            return page_shell(f"{this_title} — Plan Review Hub", hub_crumbs(segments), body, theme_css)
        body = """
<div class='wrap'>
  <div class='empty-state'>
    <h2>No plans found</h2>
    <p>Create a <code>plans/</code> directory with plan subfolders, or point the server at an existing directory:<br>
    <code>python3 scripts/serve.py --plans path/to/plans</code></p>
    <p>See <code>examples/plans/</code> for sample plans and <code>docs/plan-format.md</code> for the schema.</p>
  </div>
</div>"""
        return page_shell(CFG.get('title') or 'Plan Review Hub', "Hub", body, theme_css)

    rows = []
    for p in plans:
        pid = p["id"]
        key = scoped_key(segments, pid)

        # a sub-hub is a level, not a reviewable plan: it drills down instead
        if p.get("_is_hub"):
            n = p.get("_child_count", 0)
            sub = f"{n} sub-plan{'s' if n != 1 else ''}" if n else "empty"
            rows.append(f"""
<a class='index-row' href='{html.escape(hub_url(segments + (pid,)))}'>
  <div class='num'>&#128193;</div>
  <div class='body'>
    <h3>{html.escape(p['title'])}<span style='font-size:11.5px;color:var(--ink-500);margin-left:8px'>sub-hub</span></h3>
    <p>{html.escape(p['tagline'] or p.get('headline') or '')}</p>
  </div>
  <div class='aside'><div style='font-size:11px;color:var(--ink-500)'>{html.escape(sub)} &rarr;</div></div>
</a>""")
            continue

        fb = get_feedback(key) or {}
        verdict = fb.get("verdict")
        verdict_chip_html = ""
        if verdict:
            vcls, vlabel = VERDICT_CHIP.get(verdict, ("chip-none", verdict.replace("_", " ")))
            verdict_chip_html = chip(vcls, vlabel)

        # Badge precedence: active implementation progress > reviewer verdict >
        # leftover not_started progress entry. A seeded not_started must not hide
        # an Approve/Hold/etc. chip after feedback is submitted.
        pr = progress.get(key)
        aside_html = ""
        state = (pr or {}).get("state") or "not_started"
        if pr and state in _IMPLEMENTATION_STATES:
            pcls, plabel = PROGRESS_STATE_CHIP.get(state, ("chip-none", state))
            if pr.get("label") and state not in PROGRESS_STATE_CHIP:
                plabel = pr["label"]
            ndone = len(pr.get("done", []))
            nrem = len(pr.get("remaining", []))
            sub = f"{ndone} done · {nrem} remaining" if pr.get("done") else (f"{nrem} steps" if nrem else "")
            aside_html = f"<div style='margin-bottom:5px'>{chip(pcls, plabel)}</div>"
            if sub:
                aside_html += f"<div style='font-size:11px;color:var(--ink-500)'>{html.escape(sub)}</div>"
        elif verdict:
            aside_html = verdict_chip_html
        elif pr and state != "not_started":
            pcls, plabel = PROGRESS_STATE_CHIP.get(state, ("chip-none", state))
            if pr.get("label"):
                plabel = pr["label"]
            aside_html = chip(pcls, plabel)
        else:
            aside_html = chip("chip-none", "No feedback yet")

        effort_html = f"<span style='font-size:11.5px;color:var(--ink-500);margin-left:8px'>{html.escape(p['effort'])}</span>" if p.get('effort') else ""
        rows.append(f"""
<a class='index-row' href='{html.escape(plan_url(segments, pid))}'>
  <div class='num'>{html.escape(p['num'])}</div>
  <div class='body'>
    <h3>{html.escape(p['title'])}{effort_html}</h3>
    <p>{html.escape(p['tagline'] or p.get('headline') or '')}</p>
  </div>
  <div class='aside'>{aside_html}</div>
</a>""")

    # Audits and research docs are root-level artefacts: only surface them on the
    # root hub so sub-hub levels stay isolated to their own plans.
    audits = load_audits() if not segments else []
    # only emitted when this level actually has sub-hubs, so flat renders are unchanged
    subhub_stat = (f"\n  <div class='stat'><b>{len(subhubs)}</b> "
                   f"Sub-hub{'s' if len(subhubs) != 1 else ''}</div>") if subhubs else ""
    stats_html = f"""
<div class='hub-progress'>
  <div class='stat'><b>{total}</b> Plans</div>{subhub_stat}
  <div class='stat'><b>{decided}</b> Reviewed</div>
  <div class='stat'><b>{done_count}</b> Implemented</div>
  <div class='stat'><b>{total - done_count}</b> Remaining</div>
  {f"<div class='stat'><b>{len(audits)}</b> Audits</div>" if audits else ""}
</div>"""

    audits_section = ""
    if audits:
        audit_rows = []
        for a in audits:
            fixed, bug, fine, atotal = audit_counts(a)
            sub = f"{fixed} fixed · {bug} open · {atotal} scanned"
            audit_rows.append(f"""
<a class='index-row' href='/audit/{html.escape(a['id'])}'>
  <div class='num'>&#9670;</div>
  <div class='body'>
    <h3>{html.escape(a['title'])}</h3>
    <p>{html.escape((a.get('summary') or '').strip())}</p>
  </div>
  <div class='aside'><div style='font-size:11px;color:var(--ink-500)'>{html.escape(sub)}</div></div>
</a>""")
        audits_section = (
            "<div class='eyebrow' style='margin:26px 0 4px'>Findings audits</div>"
            + "".join(audit_rows)
        )

    research_docs = load_research_docs() if not segments else []
    research_section = ""
    if research_docs:
        doc_rows = []
        for d in research_docs:
            doc_rows.append(f"""
<a class='index-row' href='/docs/{html.escape(d['id'])}'>
  <div class='num'>&#128218;</div>
  <div class='body'>
    <h3>{html.escape(d['title'])}</h3>
    <p>{inline_md(d['tagline'], links=False)}</p>
  </div>
  <div class='aside'><div style='font-size:11px;color:var(--ink-500)'>reference</div></div>
</a>""")
        research_section = (
            "<div class='eyebrow' style='margin:26px 0 4px'>Research &amp; References</div>"
            + "".join(doc_rows)
        )

    eyebrow = (
        f"Planning · {total} plan{'s' if total!=1 else ''}"
        + (f" · {len(subhubs)} sub-hub{'s' if len(subhubs)!=1 else ''}" if subhubs else "")
    )
    if segments:
        lead = ("This sub-hub is reviewed on its own: its plans, feedback and annotations are "
                "scoped to this level. Use the breadcrumbs to go back up.")
        up_link = f"\n    <p style='margin-top:10px'><a href='{html.escape(hub_url(segments[:-1]))}'>&larr; Back to {html.escape(hub_title(segments[:-1]))}</a></p>"
        how_card = ""
    else:
        lead = "Review each plan, answer the decisions, set a verdict, and submit feedback. Approved plans will be dispatched to implementation."
        up_link = ""
        # kept inline (identical bytes to the pre-nesting flat render)
        how_card = """<div class='card' style='margin-top:20px'>
    <h2>How this works</h2>
    <p style='font-size:13.5px;color:var(--ink-700)'>
      Open a plan, read it, answer the decision questions, and submit your verdict + notes.
      Feedback is written to <code>.planning-hub/feedback/&lt;id&gt;.json</code>.
      When you are done, tell Claude <em>"read the feedback"</em> and it will: read every feedback file,
      apply your decisions, create a git worktree per approved plan on a fresh branch,
      and dispatch a dedicated subagent to each — nothing merges to <code>main</code> without you.
    </p>
  </div>
  """

    body = f"""
<div class='wrap'>
  <div class='hero'>
    <div class='eyebrow'>{eyebrow}</div>
    <h1 class='page-title'>{html.escape(this_title)}</h1>
    <p class='lead'>{lead}</p>{up_link}
  </div>
  {stats_html}
  {''.join(rows)}
  {audits_section}
  {research_section}
  {how_card}<div class='footer'>plan-review-hub · state in <code>.planning-hub/</code> · <a href='/feedback'>view raw feedback JSON</a></div>
</div>"""
    crumbs = hub_crumbs(segments) if segments else "Hub"
    shell_title = f"{this_title} — Plan Review Hub" if segments else "Plan Review Hub"
    return page_shell(shell_title, crumbs, body, theme_css)


# ─── UI mockups ────────────────────────────────────────────────────────────────
# A mockup is a self-contained HTML file inside a plan folder, rendered in a
# sandboxed iframe so the reviewer SEES the UI a decision is choosing between
# instead of reading a description of it. Attach one to a decision option
# (option.preview) and/or list them under plan.mockups. Files are served from
# the plan folder only.
#
# URL: /mock/<scoped-key>/-/<relpath>. The '/-/' separates the (slash-bearing)
# plan key from the (slash-bearing) file path.

MOCK_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css":  "text/css; charset=utf-8",
    ".svg":  "image/svg+xml",
    ".png":  "image/png",
    ".jpg":  "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif":  "image/gif",
}
# /hub-assets/ serves images and stylesheets only, never documents
HUB_ASSET_TYPES = {k: v for k, v in MOCK_TYPES.items() if k != ".html"}

# The iframe sandbox attribute does not apply when a file is opened directly
# ("Open full", or an SVG's own URL), so active types carry the sandbox as a
# response header too: without it their scripts would run in the hub's origin.
_ACTIVE_CSP = {
    ".html": "sandbox allow-scripts; default-src 'none'; script-src 'unsafe-inline'; "
             "style-src 'unsafe-inline'; img-src data:; font-src data:",
    ".svg":  "sandbox; default-src 'none'; style-src 'unsafe-inline'; img-src data:",
}


def file_security_headers(ext):
    headers = {"X-Content-Type-Options": "nosniff"}
    if ext in _ACTIVE_CSP:
        headers["Content-Security-Policy"] = _ACTIVE_CSP[ext]
    return headers


def mock_url(key, rel):
    return "/mock/" + urllib.parse.quote(key) + "/-/" + urllib.parse.quote(str(rel).lstrip("/"))


def resolve_mock_path(plan_dir, rel):
    """Absolute path of a mockup file, or None if it is missing, of a disallowed
    type, or resolves outside the plan folder (traversal / symlink escape), or the
    plan folder itself resolves outside the plans directory it was listed from."""
    if not plan_dir:
        return None
    openspec_dir = os.path.join(REPO, "openspec", "changes")
    root = openspec_dir if os.path.dirname(plan_dir) == openspec_dir else _abs(CFG["plansDir"])
    base = os.path.realpath(plan_dir)
    if not base.startswith(os.path.realpath(root) + os.sep):
        return None
    full = contained_file(base, str(rel or ""))
    if not full or os.path.splitext(full)[1].lower() not in MOCK_TYPES:
        return None
    return full


def render_mock_frame(key, rel, label="", height=320):
    """Sandboxed iframe tile for one mockup file.

    sandbox='allow-scripts' ONLY — never add allow-same-origin next to it, or
    mockup JS runs in the hub's origin and can read its cookies and state.
    """
    src = html.escape(mock_url(key, rel))
    return (
        "<div class='mock-frame'>"
        f"<iframe src='{src}' sandbox='allow-scripts' loading='lazy' "
        f"title='{html.escape(label or str(rel))} mockup' style='height:{int(height)}px'></iframe>"
        f"<a class='mock-open' href='{src}' target='_blank' rel='noopener'>Open full &#8599;</a>"
        "</div>"
    )


def render_mockups_card(key, mockups):
    """'Proposed UI' card for plan-level mockups (screens with no decision fork)."""
    cells = []
    for m in mockups or []:
        rel = m.get("file") if isinstance(m, dict) else m
        if not rel:
            continue
        title = (m.get("title") or "") if isinstance(m, dict) else ""
        caption = (m.get("caption") or "") if isinstance(m, dict) else ""
        head = f"<div class='mock-title'>{html.escape(title)}</div>" if title else ""
        cap = f"<div class='mock-cap'>{html.escape(caption)}</div>" if caption else ""
        cells.append(f"<div class='mock-cell'>{head}{render_mock_frame(key, rel, title, 420)}{cap}</div>")
    if not cells:
        return ""
    return f"<div class='card'><h2>Proposed UI</h2><div class='mock-grid'>{''.join(cells)}</div></div>"


def render_plan(plan, plans, theme_css, segments=()):
    """Render a leaf plan. segments is the hub path it lives under; () = root hub,
    which keeps the original bare-id state keys and /plan/<id> links."""
    pid = plan["id"]
    key = scoped_key(segments, pid)
    progress = get_progress()
    fb = get_feedback(key) or {}

    # side nav (siblings within this hub level only; sub-hubs link to their level)
    nav_items = []
    for p in plans:
        active = " active" if p["id"] == pid and not p.get("_is_hub") else ""
        href = hub_url(segments + (p["id"],)) if p.get("_is_hub") else plan_url(segments, p["id"])
        label = p["title"] + (" /" if p.get("_is_hub") else "")
        nav_items.append(
            f"<a class='{active}' href='{html.escape(href)}'>"
            f"<span>{html.escape(label)}</span>"
            f"<span class='n'>{html.escape(p['num'])}</span></a>"
        )

    # decision HTML
    dec_blocks = []
    for d in plan.get("decisions", []):
        saved = (fb.get("decisions") or {}).get(d["id"], d.get("default"))
        dec_id = html.escape(d["id"])
        # any option carrying a mockup turns the whole question into a visual grid
        visual = any(o.get("preview") for o in d.get("options", []))
        opts_html = []
        for o in d.get("options", []):
            opt_val = o.get("v") or o.get("value", "")
            is_sel = (saved == opt_val)
            sel_cls = " sel" if is_sel else ""
            checked = "checked" if is_sel else ""
            rec_badge = " <span style='font-size:10.5px;color:var(--green);font-weight:700'>recommended</span>" if o.get("recommended") else ""
            opt_v = html.escape(opt_val)
            opt_html = (
                f"<label class='opt{sel_cls}'>"
                f"<input type='radio' name='dec__{dec_id}' value='{opt_v}' {checked}>"
                f"<span>{html.escape(o['label'])}{rec_badge}</span></label>"
            )
            if visual:
                frame = render_mock_frame(key, o["preview"], o.get("label", "")) if o.get("preview") else ""
                opt_html = f"<div class='mock-cell'>{opt_html}{frame}</div>"
            opts_html.append(opt_html)
        if visual:
            opts_html = [f"<div class='mock-grid'>{''.join(opts_html)}</div>"]
        d_question = d.get("q") or d.get("question", "")
        # optional per-decision note, scoped to this plan's feedback under decisionNotes
        dnotes = fb.get("decisionNotes")
        dnote = dnotes.get(d["id"]) if isinstance(dnotes, dict) else None
        saved_dnote = html.escape(dnote if isinstance(dnote, str) else "")
        dnote_ph = html.escape(d.get("notePlaceholder") or "Why this choice / notes on this decision (optional)")
        dec_blocks.append(
            f"<label class='q'>{html.escape(d_question)}</label>"
            f"<div class='help-text'>{html.escape(d.get('help',''))}</div>"
            + "".join(opts_html)
            + f"<textarea class='dec-note' name='decnote__{dec_id}' rows='2' "
              f"placeholder='{dnote_ph}'>{saved_dnote}</textarea>"
        )

    # verdict radios
    verdicts = [
        ("approve",              "Approve — build it"),
        ("approve_with_changes", "Approve with changes (see notes)"),
        ("hold",                 "Hold — discuss first"),
        ("reject",               "Reject — do not build"),
    ]
    saved_v = fb.get("verdict")
    verdict_html = "".join(
        f"<label class='opt{' sel' if saved_v==v else ''}'>"
        f"<input type='radio' name='verdict' value='{v}' {'checked' if saved_v==v else ''}>"
        f"<span>{html.escape(lbl)}</span></label>"
        for v, lbl in verdicts
    )

    # rendered docs
    doc_sections = []
    for doc_file in plan.get("docs", []):
        raw = read_plan_doc(plan, doc_file)
        if not raw:
            continue
        section_name = doc_file.replace(".md", "").replace("-", " ").title()
        rendered = md_to_html(raw)
        # first doc open by default; rest collapsed
        open_attr = " open" if not doc_sections else ""
        doc_sections.append(
            f"<details class='spec-section card'{open_attr}>"
            f"<summary>{html.escape(section_name)}</summary>"
            f"<div style='margin-top:12px'>{rendered}</div>"
            f"</details>"
        )

    # metadata chips
    meta_items = []
    if plan.get("effort"):
        meta_items.append(f"<div class='kv'>Effort<b>{html.escape(plan['effort'])}</b></div>")
    if plan.get("risk"):
        meta_items.append(f"<div class='kv'>Risk<b>{html.escape(plan['risk'])}</b></div>")
    if plan.get("branch"):
        meta_items.append(f"<div class='kv'>Branch<b><code>{html.escape(plan['branch'])}</code></b></div>")
    meta_items.append(f"<div class='kv'>Plan ID<b><code>{html.escape(pid)}</code></b></div>")
    meta_html = f"<div class='meta'>{''.join(meta_items)}</div>" if meta_items else ""

    headline_html = ""
    if plan.get("headline"):
        headline_html = f"<div class='card'><h2>Overview</h2><div class='headline-box'>{plan['headline']}</div></div>"

    progress_card = render_progress_card(key, progress)
    mockups_card = render_mockups_card(key, plan.get("mockups"))

    # audits linked to this plan (root-level artefacts, as on the index)
    linked_audits = [a for a in load_audits() if a.get("planId") == pid] if not segments else []
    audits_card = ""
    if linked_audits:
        links = []
        for a in linked_audits:
            fixed, bug, fine, atotal = audit_counts(a)
            links.append(
                f"<li><a href='/audit/{html.escape(a['id'])}'>{html.escape(a['title'])}</a> "
                f"<span style='color:var(--ink-500);font-size:12px'>— {fixed} fixed · {bug} open · {atotal} scanned</span></li>"
            )
        audits_card = (
            "<div class='card'><h2>Findings audits</h2>"
            f"<ul class='md-ul'>{''.join(links)}</ul></div>"
        )

    saved_notes = html.escape(fb.get("notes", ""))
    saved_priority = html.escape(str(fb.get("priority", "")))
    saved_assignee = html.escape(fb.get("assignee", ""))

    body = f"""
<div class='wrap'>
  <div class='hero'>
    <div class='eyebrow'>Plan {html.escape(plan['num'])}</div>
    <h1 class='page-title'>{html.escape(plan['title'])}</h1>
    <p class='lead'>{html.escape(plan['tagline'])}</p>
    {meta_html}
  </div>
  <div class='two-col'>
    <div class='main-col'>
      {headline_html}
      {mockups_card}
      {progress_card}
      {audits_card}
      <div class='anno-content' data-srckey='{html.escape(key)}' data-srclabel='{html.escape(plan['title'])}'>{''.join(doc_sections)}</div>
      <div class='card fb'>
        <h2>Your feedback</h2>
        <form id='fbform'>
          <input type='hidden' name='planId' value='{html.escape(key)}'>
          <input type='hidden' name='title' value='{html.escape(plan['title'])}'>
          <label class='q'>Verdict</label>
          <div class='verdict-grid'>{verdict_html}</div>
          {''.join(dec_blocks)}
          <label class='q' style='margin-top:18px'>Notes</label>
          <textarea name='notes' placeholder='Guidance, caveats, decision rationale…'>{saved_notes}</textarea>
          <div class='field-row'>
            <div>
              <div class='field-label'>Priority</div>
              <input type='text' name='priority' value='{saved_priority}' placeholder='e.g. high, 1, urgent'>
            </div>
            <div>
              <div class='field-label'>Assignee</div>
              <input type='text' name='assignee' value='{saved_assignee}' placeholder='e.g. alice'>
            </div>
          </div>
          <div style='margin-top:16px;display:flex;gap:10px;align-items:center;flex-wrap:wrap'>
            <button class='btn' type='submit'>Submit feedback</button>
            <a class='btn ghost' href='/'>All plans</a>
          </div>
          <div id='receipt' class='receipt'></div>
        </form>
      </div>
    </div>
    <div class='sticky-side'>
      <div class='card'>
        <h2 style='font-size:13px;margin-bottom:8px'>All plans</h2>
        <div class='side-nav'>{''.join(nav_items)}</div>
      </div>
    </div>
  </div>
  <div class='footer'>plan-review-hub · <a href='/'>hub</a> · <a href='/feedback'>feedback JSON</a></div>
</div>"""

    crumbs = (hub_crumbs(segments, leaf_label=f"Plan {plan['num']}") if segments
              else f"<a href='/'>Hub</a> &nbsp;/&nbsp; Plan {html.escape(plan['num'])}")
    return page_shell(f"{plan['title']} — Plan Review Hub", crumbs, body, theme_css, page_key=key)


AUDIT_BADGE = {
    "fixed": ("badge-fixed", "Fixed"),
    "bug":   ("badge-bug",   "Bug"),
    "fine":  ("badge-fine",  "Fine"),
}
AUDIT_SECTIONS = [
    ("fixed", "&#9989; Fixed"),
    ("bug",   "&#9888;&#65039; Needs fixing"),
    ("fine",  "&#128064; Reviewed &mdash; confirmed fine"),
]


def _render_diff_lines(lines, default_kind):
    """Render code lines for one diff pane. A line is a string (uses default_kind)
    or a dict {"text":..., "kind": "removed"|"added"|"neutral"}."""
    out = []
    for ln in lines or []:
        if isinstance(ln, dict):
            text = ln.get("text", "")
            kind = ln.get("kind", default_kind)
        else:
            text, kind = ln, default_kind
        if kind not in ("removed", "added", "neutral"):
            kind = default_kind
        out.append(f"<span class='line line-{kind}'>{html.escape(text)}</span>")
    return "".join(out) or "<span class='line line-neutral'></span>"


def _render_finding(f):
    status = f.get("status", "bug")
    badge_cls, badge_label = AUDIT_BADGE.get(status, ("badge-bug", status))
    file_html = html.escape(f.get("file", "(unknown file)"))
    line_html = f"<span class='ac-line'>line {html.escape(str(f.get('line')))}</span>" if f.get("line") is not None else ""
    ref = f.get("ref")
    ref_html = f"<span class='ac-ref'><a href='{html.escape(ref)}' target='_blank' rel='noopener'>reference &#8599;</a></span>" if ref else ""

    before_html = _render_diff_lines(f.get("before"), "removed")
    after_html = _render_diff_lines(f.get("after"), "added")

    # verdict pill: explicit text wins, else derived from status (+ commit)
    if status == "fixed":
        commit = f.get("commit")
        vtext = f.get("verdict") or (f"Fixed in {commit}" if commit else "Fixed")
        vcls = "verdict-fixed"
    elif status == "fine":
        vtext = f.get("verdict") or "No change needed"
        vcls = "verdict-fine"
    else:
        vtext = f.get("verdict") or "To fix"
        vcls = "verdict-todo"

    explanation = html.escape(f.get("explanation", ""))
    return f"""
<div class='audit-card'>
  <div class='ac-head'>
    <span class='badge {badge_cls}'>{badge_label}</span>
    <span class='ac-file'>{file_html}</span>
    {line_html}
    {ref_html}
  </div>
  <div class='diff-wrap'>
    <div class='diff-pane'><h4>Before</h4><pre>{before_html}</pre></div>
    <div class='diff-pane'><h4>After</h4><pre>{after_html}</pre></div>
  </div>
  <div class='audit-explain'>
    <span class='text'>{explanation}</span>
    <span class='verdict {vcls}'>{html.escape(vtext)}</span>
  </div>
</div>"""


def render_audit(audit, theme_css):
    aid = audit["id"]
    fixed, bug, fine, total = audit_counts(audit)

    pattern = audit.get("pattern") or {}
    pat_html = ""
    if pattern.get("buggy") or pattern.get("correct"):
        parts = []
        if pattern.get("buggy"):
            parts.append(f"buggy <code>{html.escape(pattern['buggy'])}</code>")
        if pattern.get("correct"):
            parts.append(f"correct <code>{html.escape(pattern['correct'])}</code>")
        pat_html = " &rarr; ".join(parts)

    why_html = f"<div class='why-box'>{audit['why']}</div>" if audit.get("why") else ""

    stats_html = f"""
<div class='audit-stats'>
  <div class='stat stat-fixed'><b>{fixed}</b><span>Fixed</span></div>
  <div class='stat stat-bug'><b>{bug}</b><span>Needs fixing</span></div>
  <div class='stat stat-total'><b>{total}</b><span>Total scanned</span></div>
</div>"""

    # group findings into sections by status, preserving file order within each
    by_status = {"fixed": [], "bug": [], "fine": []}
    for f in audit.get("findings", []):
        by_status.get(f.get("status", "bug"), by_status["bug"]).append(f)

    sections_html = []
    for status, label in AUDIT_SECTIONS:
        items = by_status.get(status, [])
        if not items:
            continue
        cards = "".join(_render_finding(f) for f in items)
        sections_html.append(
            f"<div class='audit-section-title'>{label} <span class='n'>{len(items)}</span></div>{cards}"
        )

    today = datetime.date.today().isoformat()
    summary = html.escape(audit.get("summary", "")) or f"{fixed} fixed · {bug} open · {total} scanned"

    plan_link = ""
    if audit.get("planId"):
        plan_link = f"<div class='kv'>Plan<b><a href='/plan/{html.escape(audit['planId'])}'>{html.escape(audit['planId'])}</a></b></div>"

    body = f"""
<div class='wrap'>
  <div class='hero'>
    <div class='eyebrow'>Findings audit</div>
    <h1 class='page-title'>{html.escape(audit['title'])}</h1>
    {f"<p class='lead'>{pat_html}</p>" if pat_html else ""}
    <div class='meta'>
      <div class='kv'>Audit ID<b><code>{html.escape(aid)}</code></b></div>
      {plan_link}
    </div>
  </div>
  {stats_html}
  {why_html}
  <div class='anno-content' data-srckey='{html.escape(aid)}' data-srclabel='{html.escape(audit['title'])}'>{''.join(sections_html) or "<div class='empty-state'><h2>No findings</h2><p>This audit has no findings yet.</p></div>"}</div>
  <div class='footer'>Generated {today} · audit <code>{html.escape(aid)}</code> · {summary}</div>
</div>"""

    crumbs = f"<a href='/'>Hub</a> &nbsp;/&nbsp; Audit"
    return page_shell(f"{audit['title']} — Findings audit", crumbs, body, theme_css, page_key=aid)

# ─── token / cookie auth ───────────────────────────────────────────────────────

COOKIE_NAME = "prh_token"


def _check_auth(handler):
    """Return True if the request is authorised (or no token configured)."""
    tok = CFG.get("token")
    if not tok:
        return True
    # check cookie
    cookie_header = handler.headers.get("Cookie", "")
    if cookie_header:
        c = http.cookies.SimpleCookie(cookie_header)
        if COOKIE_NAME in c and c[COOKIE_NAME].value == tok:
            return True
    # check ?token= query param
    parsed = urllib.parse.urlparse(handler.path)
    params = urllib.parse.parse_qs(parsed.query)
    if params.get("token", [""])[0] == tok:
        return True
    return False


def _set_token_cookie(handler, tok):
    """Return a Set-Cookie header value for the token."""
    return f"{COOKIE_NAME}={tok}; Path=/; HttpOnly; SameSite=Strict"


def nested_feedback(plans, segments=(), seen=()):
    """{scoped key: feedback} for every leaf below this level's sub-hubs."""
    data = {}
    for p in plans:
        if not p.get("_is_hub"):
            if segments:
                key = scoped_key(segments, p["id"])
                data[key] = get_feedback(key)
            continue
        segs = resolve_hub(scoped_key(segments, p["id"]))
        if segs is None:
            continue
        real = os.path.realpath(hub_plans_dir(segs))
        if real not in seen:  # a symlink back to an ancestor would never end
            data.update(nested_feedback(load_plans(segs), segs, seen + (real,)))
    return data


# ─── HTTP handler ──────────────────────────────────────────────────────────────

ASSET_TYPES = {".css": "text/css; charset=utf-8", ".js": "text/javascript; charset=utf-8"}


class HubHandler(http.server.BaseHTTPRequestHandler):

    def _send(self, code, body, ctype="text/html; charset=utf-8", extra_headers=None):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _401(self):
        self._send(401, "401 Unauthorised — supply ?token=<secret>", "text/plain")

    def _404(self, msg="404 Not Found"):
        self._send(404, f"<div style='font-family:sans-serif;padding:40px'><h1>404</h1><p>{html.escape(msg)}</p><a href='/'>Back to hub</a></div>")

    def do_GET(self):
        # reload plans on every request so file changes are picked up without restart
        plans = load_plans()
        theme_css = load_theme_css()

        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        params = urllib.parse.parse_qs(parsed.query)

        # auth gate
        if not _check_auth(self):
            return self._401()

        extra_headers = {}
        # set cookie if token param was supplied
        tok = CFG.get("token")
        if tok and params.get("token", [""])[0] == tok:
            extra_headers["Set-Cookie"] = _set_token_cookie(self, tok)

        if path in ("", "/"):
            return self._send(200, render_index(plans, theme_css), extra_headers=extra_headers)

        if path == "/healthz":
            return self._send(200, '{"status":"ok"}', "application/json", extra_headers=extra_headers)

        if path == "/feedback":
            # sub-hubs are not reviewable: a verdict left from before a plan became
            # a sub-hub must not be dispatched
            data = {p["id"]: get_feedback(p["id"]) for p in plans if not p.get("_is_hub")}
            data.update(nested_feedback(plans))
            return self._send(200, json.dumps(data, indent=2), "application/json", extra_headers=extra_headers)

        if path == "/audits":
            data = {a["id"]: a for a in load_audits()}
            return self._send(200, json.dumps(data, indent=2), "application/json", extra_headers=extra_headers)

        if path == "/anno-feedback":
            key = params.get("page", [""])[0]
            anns = [{
                "id": n["id"], "kind": n.get("kind", ""),
                "srckey": n.get("srckey", ""), "srclabel": n.get("srclabel", ""),
                "gstart": n.get("gstart"), "gend": n.get("gend"),
                "selection": n.get("selection", ""), "text": n.get("text", ""),
                "ts": n.get("ts", ""),
            } for n in load_annotations(key)]
            return self._send(200, json.dumps({"items": anns}), "application/json", extra_headers=extra_headers)

        if path == "/anno-removed":
            key = params.get("page", [""])[0]
            return self._send(200, json.dumps({"items": load_removed(key)}), "application/json", extra_headers=extra_headers)

        if path.startswith("/docs/"):
            did = path[len("/docs/"):].strip("/")
            doc = get_research_doc(did)
            if not doc:
                return self._404(f"Unknown research doc '{did}'")
            return self._send(200, render_doc(doc, theme_css), extra_headers=extra_headers)

        if path.startswith("/audit/"):
            aid = path[len("/audit/"):].strip("/")
            audit = get_audit(aid)
            if not audit:
                return self._404(f"Unknown audit '{aid}'")
            return self._send(200, render_audit(audit, theme_css), extra_headers=extra_headers)

        if path.startswith("/plan/"):
            pid = path[len("/plan/"):].strip("/")
            plan = leaf_plans(plans).get(pid)
            if not plan:
                # a root entry that is really a sub-hub belongs at its own level
                if is_sub_hub_name(plans, pid):
                    return self._redirect(hub_url((pid,)), extra_headers)
                return self._404(f"Unknown plan '{pid}'")
            return self._send(200, render_plan(plan, plans, theme_css), extra_headers=extra_headers)

        # ── nested hubs: /hub/<a>/<b> (level index) and /hub/<a>/<b>/plan/<leaf> ──
        if path.startswith("/hub/"):
            rest = path[len("/hub/"):]
            # split on the LAST '/plan/' so a leaf may itself be named 'plan'
            if "/plan/" in rest:
                hub_raw, leaf = rest.rsplit("/plan/", 1)
                segs = resolve_hub(hub_raw)
                leaf = leaf.strip("/")
                if segs is None:
                    return self._404(f"Unknown hub '{hub_raw}'")
                sub_plans = load_plans(segs)
                sub_plan = leaf_plans(sub_plans).get(leaf)
                if not sub_plan:
                    if is_sub_hub_name(sub_plans, leaf):
                        return self._redirect(hub_url(segs + (leaf,)), extra_headers)
                    return self._404(f"Unknown plan '{leaf}' in hub '{hub_raw}'")
                return self._send(200, render_plan(sub_plan, sub_plans, theme_css, segments=segs),
                                  extra_headers=extra_headers)
            segs = resolve_hub(rest)
            if segs is None:
                return self._404(f"Unknown hub '{rest}'")
            return self._send(200, render_index(load_plans(segs), theme_css, segments=segs),
                              extra_headers=extra_headers)

        # ── UI mockups: /mock/<scoped-plan-key>/-/<file inside the plan folder> ──
        if path.startswith("/mock/"):
            rest = urllib.parse.unquote(path[len("/mock/"):])
            if "/-/" not in rest:
                return self._404("Malformed mockup URL (expected /mock/<plan>/-/<file>)")
            key_raw, rel = rest.split("/-/", 1)
            hub_raw, sep, leaf = key_raw.rpartition("/")
            segs = resolve_hub(hub_raw) if sep else ()
            if segs is None or not leaf:
                return self._404(f"Unknown plan '{key_raw}'")
            plan = leaf_plans(load_plans(segs) if segs else plans).get(leaf)
            if not plan:
                return self._404(f"Unknown plan '{key_raw}'")
            full = resolve_mock_path(plan.get("_dir"), rel)
            if not full:
                return self._404(f"No mockup '{rel}' in plan '{key_raw}'")
            with open(full, "rb") as f:
                body = f.read()
            ext = os.path.splitext(full)[1].lower()
            return self._send(200, body, MOCK_TYPES[ext], file_security_headers(ext))

        if path.startswith("/assets/"):
            return self._serve_asset(path[len("/assets/"):], extra_headers)

        if path.startswith("/hub-assets/"):
            return self._serve_hub_asset(path[len("/hub-assets/"):], extra_headers)

        return self._404()

    def _redirect(self, location, extra_headers=None):
        self.send_response(302)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()

    def _serve_asset(self, rel, extra_headers=None):
        # prevent path traversal
        rel = re.sub(r"\.\./", "", rel).lstrip("/")
        full = os.path.join(REPO, "assets", rel)
        # the substitution above can itself leave a ".." behind, so check the result
        if ".." in rel.split("/") or not os.path.isfile(full):
            return self._send(404, "not found", "text/plain")
        ctype = ASSET_TYPES.get(os.path.splitext(full)[1], "application/octet-stream")
        with open(full, "rb") as f:
            body = f.read()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "max-age=3600")
        self.send_header("Content-Length", str(len(body)))
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _serve_hub_asset(self, rel, extra_headers=None):
        # image assets from <plansDir>/../assets only; realpath-contained, ext-whitelisted
        full = hub_asset_file(urllib.parse.unquote(rel))
        ext = os.path.splitext(full or "")[1].lower()
        if ext not in HUB_ASSET_TYPES:
            return self._send(404, "not found", "text/plain")
        with open(full, "rb") as f:
            body = f.read()
        self.send_response(200)
        self.send_header("Content-Type", HUB_ASSET_TYPES[ext])
        self.send_header("Cache-Control", "no-cache")
        for k, v in file_security_headers(ext).items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path.rstrip("/")

        if not _check_auth(self):
            return self._401()

        # ── annotation / review layer endpoints (form-encoded) ──
        if path in ("/anno-feedback-add", "/anno-feedback-remove", "/anno-feedback-edit",
                    "/anno-removed-add", "/anno-removed-undo", "/anno-removed-edit"):
            length = int(self.headers.get("Content-Length", 0))
            raw = self.rfile.read(length).decode("utf-8") if length else ""
            form = urllib.parse.parse_qs(raw, keep_blank_values=True)
            f = lambda name: form.get(name, [""])[0]

            if path == "/anno-feedback-add":
                page = f("page").strip()
                selection = f("text")
                comment = f("comment").strip()
                if not comment and not selection.strip():
                    return self._send(400, json.dumps({"ok": False, "error": "empty feedback"}), "application/json")
                rec = {
                    "id": new_anno_id(),
                    "ts": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    "kind": "selection",
                    "srckey": f("srckey").strip(),
                    "srclabel": f("srclabel").strip(),
                    "selection": selection,
                    "text": comment,
                    "gstart": _to_int(f("gstart")),
                    "gend": _to_int(f("gend")),
                }
                _carry_legacy_log(annotation_path(page), page)
                with _anno_lock, open(annotation_path(page), "a", encoding="utf-8") as fh:
                    fh.write(json.dumps(rec) + "\n")
                print(f"  [annotation] {page}/{rec['srclabel']}: {comment[:60]!r}")
                return self._send(200, json.dumps({"ok": True, "id": rec["id"]}), "application/json")

            if path == "/anno-feedback-remove":
                page = f("page").strip()
                rid = f("id").strip()
                if not rid:
                    return self._send(400, json.dumps({"ok": False, "error": "missing id"}), "application/json")
                removed = remove_annotation(page, rid)
                return self._send(200, json.dumps({"ok": removed > 0, "removed": removed}), "application/json")

            if path == "/anno-feedback-edit":
                page = f("page").strip()
                rid = f("id").strip()
                text = f("text")
                if not rid:
                    return self._send(400, json.dumps({"ok": False, "error": "missing id"}), "application/json")
                edited = edit_annotation(page, rid, text)
                print(f"  [annotation-edit] {page}/{rid}: {text[:60]!r}")
                return self._send(200, json.dumps({"ok": edited > 0, "edited": edited}), "application/json")

            if path == "/anno-removed-add":
                page = f("page").strip()
                i = f("id").strip()
                text = f("text")
                if not i or not text.strip():
                    return self._send(400, json.dumps({"ok": False, "error": "missing id or text"}), "application/json")
                item = {
                    "id": i,
                    "srckey": f("srckey").strip(),
                    "srclabel": f("srclabel").strip(),
                    "text": text,
                    "gstart": _to_int(f("gstart")),
                    "gend": _to_int(f("gend")),
                    "reason": f("reason"),
                }
                ev = _append_removed_event(page, {"op": "add", **item})
                item["ts"] = ev["ts"]
                print(f"  [removed] {page}/{item['srclabel']}: {text[:60]!r}")
                return self._send(200, json.dumps(item), "application/json")

            if path == "/anno-removed-undo":
                page = f("page").strip()
                i = f("id").strip()
                if not i:
                    return self._send(400, json.dumps({"ok": False, "error": "missing id"}), "application/json")
                ev = _append_removed_event(page, {"op": "remove", "id": i})
                return self._send(200, json.dumps({"ok": ev is not None}), "application/json")

            if path == "/anno-removed-edit":
                page = f("page").strip()
                i = f("id").strip()
                if not i:
                    return self._send(400, json.dumps({"ok": False, "error": "missing id"}), "application/json")
                ev = _append_removed_event(page, {"op": "edit", "id": i, "reason": f("reason")})
                print(f"  [removed-edit] {page}/{i}: {f('reason')[:60]!r}")
                return self._send(200, json.dumps({"ok": ev is not None}), "application/json")

        if path != "/submit":
            return self._send(404, json.dumps({"ok": False, "error": "not found"}), "application/json")

        length = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(length)
        status = 400
        try:
            data = json.loads(raw)
            pid = data.get("planId")
            if not pid:
                raise ValueError("missing planId")
            # validate plan exists. planId may be a scoped key ('sub/leaf') for a
            # plan inside a nested hub; a bare id resolves against the root hub.
            hub_raw, sep, leaf = str(pid).rpartition("/")
            segs = resolve_hub(hub_raw) if sep else ()
            if segs is None:
                status = 404
                raise ValueError(f"unknown hub for planId '{pid}'")
            if leaf not in leaf_plans(load_plans(segs)):
                raise ValueError(f"unknown planId '{pid}'")
            notes = data.get("decisionNotes")
            if notes is not None and not (isinstance(notes, dict)
                                          and all(isinstance(v, str) for v in notes.values())):
                raise ValueError("decisionNotes must map strings to strings")
        except Exception as e:
            return self._send(status, json.dumps({"ok": False, "error": str(e)}), "application/json")

        preserve_shared_feedback(pid)
        out_path = feedback_file_path(pid)
        with open(out_path, "w") as f:
            json.dump(data, f, indent=2)
        # Keep hub index badge in sync: progress.json is what the badge prefers
        # once any entry exists (e.g. agent-seeded not_started). Mirror verdict now.
        apply_verdict_to_progress(pid, data.get("verdict"))
        print(f"  [feedback] {pid}: verdict={data.get('verdict')} priority={data.get('priority')} assignee={data.get('assignee')}")
        return self._send(200, json.dumps({"ok": True, "planId": pid}), "application/json")

    def log_message(self, fmt, *args):
        msg = fmt % args
        if "GET /assets" not in msg and "GET /healthz" not in msg:
            super().log_message(fmt, *args)


# ─── CLI ───────────────────────────────────────────────────────────────────────

def parse_args():
    p = argparse.ArgumentParser(description="plan-review-hub server (Python)")
    p.add_argument("--port",   type=int, default=None)
    p.add_argument("--host",   default=None)
    p.add_argument("--plans",  dest="plansDir", default=None)
    p.add_argument("--source", choices=["auto", "generic", "openspec"], default=None)
    p.add_argument("--theme",  dest="themePath", default=None)
    p.add_argument("--state",  dest="stateDir", default=None)
    p.add_argument("--audits", dest="auditsDir", default=None)
    p.add_argument("--token",  default=None)
    p.add_argument("--title",  default=None)
    return p.parse_args()


def main():
    args = parse_args()
    # CLI flags override everything
    for attr, key in [("port","port"),("host","host"),("plansDir","plansDir"),
                      ("source","source"),("themePath","themePath"),
                      ("stateDir","stateDir"),("auditsDir","auditsDir"),("token","token"),
                      ("title","title")]:
        v = getattr(args, attr)
        if v is not None:
            CFG[key] = v

    host = CFG["host"]
    port = CFG["port"]

    # ensure state dir
    os.makedirs(state_dir(), exist_ok=True)
    os.makedirs(feedback_dir(), exist_ok=True)

    socketserver.TCPServer.allow_reuse_address = True
    with socketserver.TCPServer((host, port), HubHandler) as httpd:
        port = httpd.server_address[1]  # the real port when started with --port 0
        plans = load_plans()
        audits = load_audits()
        ips = local_ips()
        print(f"\nplan-review-hub running on {host}:{port}")
        print(f"  source: {CFG['source']}  plans: {_abs(CFG['plansDir'])}  state: {state_dir()}")
        if CFG.get("token"):
            print(f"  token:  set (required)")
        else:
            print(f"  token:  not set (open on LAN — see security note in README)")
        print()
        for ip in ips:
            print(f"  HUB    http://{ip}:{port}/")
            for p in plans:
                url = hub_url((p["id"],)) if p.get("_is_hub") else plan_url((), p["id"])
                print(f"    {p['num']}  http://{ip}:{port}{urllib.parse.quote(url)}")
            for a in audits:
                print(f"    audit  http://{ip}:{port}/audit/{urllib.parse.quote(a['id'])}")
        if not plans:
            print(f"  (no plans found — see examples/plans/ for sample plans)")
        print(flush=True)  # a parent reading a pipe or file needs the port now
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            print("\nStopped.")


if __name__ == "__main__":
    main()
